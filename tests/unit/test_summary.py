"""GORA's verification summary of the evidence check: the predicate, its reading back, and the
service ``gora summary`` calls (ADR-018 section 4, ADR-026 section 15, ADR-027 sections 1, 2
and 7; ``gora.domain.evidence.summary``, ``attestations.summary_problems``,
``gora.services.summary``).

The predicate is built for a fixed clock and compared field by field. A summary's reading is
held one condition at a time, on a statement every other field of which is right. The service
runs on the histories of ``tests/unit/test_registration.py``, whose policy here names one
attester, a Sigstore identity of the public instance; the evidence check is replaced by
``StubEvidence`` where a test is not about it, and the real one runs where it is. No real signed
summary exists, so a summary's bundle is served by ``AttesterVerifier``, which answers a given
statement and certificate for the attester's signers and refuses any other
(``tests/registration_fakes.py``). The suite is offline (TESTING rule 6).
"""

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from gora.adapters.git import GitRepository
from gora.domain.evidence import attestations, summary
from gora.domain.evidence import certificate as cert
from gora.domain.evidence.provenance import (
    ANOTHER_DIGEST,
    NOT_JSON,
    ONE_ENTRY,
    BuildLevel,
    EvidenceError,
)
from gora.domain.release.identifiers import DIGEST as DIGEST_GRAMMAR
from gora.domain.release_repository.v1alpha1 import IdentitySigner
from gora.services import summary as service
from gora.services.evidence import IS_MISSING
from gora.services.ports.bundle_verifier import Signed
from gora.services.registration import NOT_DECLARED, RegistrationError, declared_at
from gora.services.summary import (
    GITHUB_ATTESTER,
    KEY_ATTESTER,
    ONE_ATTESTER,
    Summary,
    SummaryError,
)
from tests.integration.test_changes import DIGEST, POLICY, PROJECT, History
from tests.integration.test_git_adapter import GIT
from tests.integration.test_identifiers_against_git import hermetic_git_env
from tests.registration_fakes import (
    AttesterVerifier,
    FakeHost,
    FakeRegistry,
    Images,
    RefusingVerifier,
    StubEvidence,
    attester_certificate,
    index_bytes,
    summary_statement,
)
from tests.unit.test_registration import made_history, policy_digest_at
from tests.unit.test_release_keys import ED25519

ISSUER = "https://token.actions.githubusercontent.com"
ATTESTER = IdentitySigner.model_validate(
    {
        "issuer": ISSUER,
        "identity": "https://github.com/acme/mono/.github/workflows/attest.yml@refs/heads/main",
    }
)
OTHER = IdentitySigner.model_validate(
    {
        "issuer": ISSUER,
        "identity": "https://github.com/acme/mono/.github/workflows/other.yml@refs/heads/main",
    }
)
REPOSITORY_ID = "1205220004"
IMAGE = "ghcr.io/acme/api"
NOW = datetime(2026, 11, 30, 12, 4, 5, tzinfo=UTC)
POLICY_DIGEST = "sha256:" + "cd" * 32
HEAD = "c" * 40
SUMMARY_BUNDLE = b"a summary bundle the fake verifier knows"
SECOND_BUNDLE = b"another summary bundle the fake verifier knows"


def attesters(block: str) -> bytes:
    """``POLICY`` with its attesters replaced by ``block``, the lines under ``attesters:``."""
    head, rest = POLICY.split(b"  attesters:\n", 1)
    _, tail = rest.split(b"  requests:", 1)
    return head + b"  attesters:\n" + block.encode() + b"  requests:" + tail


IDENTITY_POLICY = attesters(
    f"    gora-attest:\n      issuer: {ISSUER}\n      identity: {ATTESTER.identity}\n"
)


# --- 1. the predicate -------------------------------------------------------------------------


def predicate(**changes: Any) -> summary.Predicate:
    given: dict[str, Any] = {
        "project": PROJECT,
        "attester": "gora-attest",
        "image": IMAGE,
        "digest": DIGEST,
        "head": HEAD,
        "policy_digest": POLICY_DIGEST,
        "level": BuildLevel.L3,
        "now": NOW,
    }
    given.update(changes)
    return summary.predicate(**given)


def test_the_predicate_names_exactly_the_fields_of_the_evidence_check() -> None:
    built = predicate()
    assert json.loads(built.model_dump_json(by_alias=True)) == {
        "verifier": {"id": "git+https://github.com/acme/mono#attester/gora-attest"},
        "timeVerified": "2026-11-30T12:04:05Z",
        "resourceUri": f"oci://ghcr.io/acme/api@{DIGEST}",
        "policy": {
            "uri": f"git+https://github.com/acme/mono@{HEAD}",
            "digest": {"sha256": "cd" * 32},
        },
        "verificationResult": "PASSED",
        "verifiedLevels": ["SLSA_BUILD_LEVEL_3"],
    }


def test_the_time_is_written_in_utc_with_whole_seconds() -> None:
    later = datetime(2026, 11, 30, 14, 4, 5, 999999, tzinfo=timezone(timedelta(hours=2)))
    assert predicate(now=later).time_verified == "2026-11-30T12:04:05Z"


def test_gora_s_own_verifier_is_its_attester() -> None:
    built = predicate(project="github.com/gora-tools/gora", image="ghcr.io/gora-tools/gora")
    assert built.verifier.id == "git+https://github.com/gora-tools/gora#attester/gora-attest"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        pytest.param({"now": datetime(2026, 11, 30)}, "aware of its zone", id="naive-time"),
        pytest.param({"digest": "sha256:abc"}, "digest must be", id="digest"),
        pytest.param({"head": "main"}, "head must be", id="head"),
        pytest.param({"attester": "Gora"}, "attester must be", id="attester"),
        pytest.param({"project": "acme/mono"}, "project must be", id="project"),
        pytest.param({"policy_digest": "cd" * 32}, "policy digest must be", id="policy-digest"),
    ],
)
def test_a_value_outside_its_grammar_is_the_caller_s_error(
    changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        predicate(**changes)


def test_the_model_refuses_another_field_and_another_result() -> None:
    body = json.loads(predicate().model_dump_json(by_alias=True))
    with pytest.raises(ValueError):
        summary.Predicate.model_validate({**body, "slsaVersion": "1.1"})
    with pytest.raises(ValueError):
        summary.Predicate.model_validate({**body, "verificationResult": "FAILED"})
    with pytest.raises(ValueError):
        summary.Predicate.model_validate({**body, "verifiedLevels": []})


# --- 2. a summary read back -------------------------------------------------------------------

EXPECTED = summary.expected(
    project=PROJECT,
    attester="gora-attest",
    image=IMAGE,
    digest=DIGEST,
    policy_digest=POLICY_DIGEST,
    level=BuildLevel.L3,
)


def body(**changes: Any) -> dict[str, Any]:
    """The predicate of a right summary, as JSON, the fields ``changes`` names replaced."""
    found: dict[str, Any] = json.loads(predicate().model_dump_json(by_alias=True))
    found.update(changes)
    return found


def problems(
    payload: bytes | None = None,
    *,
    certificate: cert.Certificate | None = None,
    attester: IdentitySigner = ATTESTER,
    now: datetime = NOW,
) -> list[tuple[str, str]]:
    return attestations.summary_problems(
        payload if payload is not None else summary_statement(DIGEST, body()),
        certificate or attester_certificate(ATTESTER, REPOSITORY_ID),
        digest=DIGEST,
        expected=EXPECTED,
        attester=attester,
        repository_id=REPOSITORY_ID,
        now=now,
    )


def test_a_right_summary_counts() -> None:
    assert problems() == []


def test_a_summary_at_another_commit_of_the_same_policy_digest_counts() -> None:
    other = body(
        policy={"uri": f"git+https://{PROJECT}@{'e' * 40}", "digest": {"sha256": "cd" * 32}}
    )
    assert problems(summary_statement(DIGEST, other)) == []


def test_a_right_predicate_of_another_identity_is_not_counted() -> None:
    assert problems(certificate=attester_certificate(OTHER, REPOSITORY_ID)) == [
        ("certificate.identity", cert.NOT_A_SIGNER)
    ]


def test_a_summary_of_another_policy_digest_is_not_counted() -> None:
    other = body(policy={"uri": f"git+https://{PROJECT}@{HEAD}", "digest": {"sha256": "ef" * 32}})
    assert problems(summary_statement(DIGEST, other)) == [
        ("predicate.policy.digest.sha256", attestations.ANOTHER_POLICY_DIGEST)
    ]


READINGS = [
    pytest.param(
        summary_statement(DIGEST, body(), subject=[]), ("subject", ONE_ENTRY), id="no-subject"
    ),
    pytest.param(
        summary_statement("sha256:" + "ef" * 32, body()),
        ("subject[0].digest.sha256", ANOTHER_DIGEST),
        id="another-subject",
    ),
    pytest.param(
        summary_statement(DIGEST, body(), _type="https://in-toto.io/Statement/v0.1"),
        ("_type", attestations.WRONG_SUMMARY_STATEMENT),
        id="statement-v0.1",
    ),
    pytest.param(
        summary_statement(DIGEST, body(), predicateType="https://slsa.dev/provenance/v1"),
        ("predicateType", attestations.WRONG_SUMMARY_TYPE),
        id="predicate-type",
    ),
    pytest.param(
        summary_statement(
            DIGEST, body(verifier={"id": f"git+https://{PROJECT}#attester/gora-pipeline"})
        ),
        ("predicate.verifier.id", attestations.NOT_THE_VERIFIER),
        id="verifier",
    ),
    pytest.param(
        summary_statement(DIGEST, body(resourceUri=f"oci://ghcr.io/acme/web@{DIGEST}")),
        ("predicate.resourceUri", attestations.ANOTHER_RESOURCE),
        id="resource",
    ),
    pytest.param(
        summary_statement(
            DIGEST,
            body(
                policy={
                    "uri": f"git+https://{PROJECT}@{HEAD}#stage-verification/qa/api/e2e",
                    "digest": {"sha256": "cd" * 32},
                }
            ),
        ),
        ("predicate.policy.uri", attestations.NOT_THE_POLICY_URI),
        id="fragment",
    ),
    pytest.param(
        summary_statement(
            DIGEST,
            body(
                policy={
                    "uri": f"git+https://github.com/acme/other@{HEAD}",
                    "digest": {"sha256": "cd" * 32},
                }
            ),
        ),
        ("predicate.policy.uri", attestations.NOT_THE_POLICY_URI),
        id="another-repository",
    ),
    pytest.param(
        summary_statement(DIGEST, body(verificationResult="FAILED")),
        ("predicate.verificationResult", attestations.NOT_PASSED),
        id="failed",
    ),
    pytest.param(
        summary_statement(DIGEST, body(verifiedLevels=["SLSA_BUILD_LEVEL_2"])),
        ("predicate.verifiedLevels", attestations.ANOTHER_LEVEL),
        id="another-level",
    ),
    pytest.param(
        summary_statement(
            DIGEST, body(verifiedLevels=["SLSA_BUILD_LEVEL_3", "SLSA_BUILD_LEVEL_2"])
        ),
        ("predicate.verifiedLevels", attestations.ANOTHER_LEVEL),
        id="two-levels",
    ),
    pytest.param(
        summary_statement(DIGEST, body(timeVerified="2026-11-30T12:10:06Z")),
        ("predicate.timeVerified", attestations.AFTER_THE_READING),
        id="more-than-five-minutes-ahead",
    ),
    pytest.param(
        summary_statement(DIGEST, body(timeVerified="2026-11-30 12:04:05")),
        ("predicate.timeVerified", attestations.NOT_A_TIME),
        id="not-a-time",
    ),
    pytest.param(b"not json", ("", NOT_JSON), id="not-json"),
]


@pytest.mark.parametrize(("payload", "found"), READINGS)
def test_a_summary_that_breaks_one_condition_is_not_counted(
    payload: bytes, found: tuple[str, str]
) -> None:
    assert problems(payload) == [found]


def test_five_minutes_ahead_is_the_skew_allowed() -> None:
    ahead = summary_statement(DIGEST, body(timeVerified="2026-11-30T12:09:05Z"))
    assert problems(ahead) == []


@pytest.mark.parametrize(
    ("fields", "found"),
    [
        pytest.param(
            {"repository_id": "1205220005"},
            ("certificate.sourceRepositoryIdentifier", cert.ANOTHER_REPOSITORY),
            id="repository",
        ),
        pytest.param(
            {"source_ref": "refs/heads/other"},
            ("certificate.sourceRepositoryRef", cert.NOT_MAIN),
            id="ref",
        ),
    ],
)
def test_a_summary_counts_only_with_the_attester_s_binding(
    fields: dict[str, str], found: tuple[str, str]
) -> None:
    assert problems(certificate=attester_certificate(ATTESTER, REPOSITORY_ID, **fields)) == [found]


def test_a_naive_time_of_reading_is_the_caller_s_error() -> None:
    with pytest.raises(ValueError, match="aware of its zone"):
        problems(now=datetime(2026, 11, 30))


# --- 3. the service ---------------------------------------------------------------------------


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return hermetic_git_env(tmp_path / "home")


@pytest.fixture
def history(tmp_path: Path, env: dict[str, str]) -> History:
    return made_history(tmp_path, env, policy=IDENTITY_POLICY)


@pytest.fixture
def evidence(monkeypatch: pytest.MonkeyPatch) -> StubEvidence:
    stub = StubEvidence()
    monkeypatch.setattr(service, "verify_candidate", stub)
    return stub


def signed(predicate_body: dict[str, Any], **certificate: str) -> Signed:
    return Signed(
        payload=summary_statement(DIGEST, predicate_body),
        certificate=attester_certificate(ATTESTER, REPOSITORY_ID, **certificate),
    )


def go(
    history: History,
    *,
    attached: list[bytes] | None = None,
    verifier: Any = None,
    head: str | None = None,
    host: FakeHost | None = None,
    images: Images | None = None,
) -> Summary:
    c = history.c
    return service.summarize(
        project=PROJECT,
        artifact="api",
        digest=DIGEST,
        head=head,
        host=host or FakeHost(c[7], repository_id=REPOSITORY_ID),
        open_clone=lambda: GitRepository(history.root, git=GIT),
        registry=images
        or Images(FakeRegistry({DIGEST: index_bytes(c[3])}, {DIGEST: attached or []})),
        verifier=verifier if verifier is not None else AttesterVerifier(ATTESTER, {}),
        clock=lambda: NOW,
    )


def right(history: History, head: str) -> dict[str, Any]:
    """The predicate the service computes at ``head``, as JSON."""
    found: dict[str, Any] = json.loads(
        predicate(head=head, policy_digest=policy_digest_at(history, head)).model_dump_json(
            by_alias=True
        )
    )
    return found


def test_a_digest_with_no_summary_gets_the_predicate_to_attest(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c

    found = go(history)

    assert found == Summary.model_validate_json(
        json.dumps(
            {
                "project": PROJECT,
                "artifact": "api",
                "digest": DIGEST,
                "commit": c[3],
                "level": "SLSA_BUILD_LEVEL_3",
                "outcome": "attest",
                "predicateType": "https://slsa.dev/verification_summary/v1",
                "predicate": right(history, c[7]),
            }
        )
    )
    (call,) = evidence.calls
    assert call["commit"] == c[3] and call["repository_id"] == REPOSITORY_ID
    assert call["attesters"] == [ATTESTER]
    assert [(b.issuer, b.identity) for b in call["builders"]] == [
        (ISSUER, "https://github.com/acme/cally-ci/.github/workflows/build.yml@refs/heads/main")
    ]


def test_a_right_summary_of_the_attester_is_present_with_no_predicate(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    verifier = AttesterVerifier(ATTESTER, {SUMMARY_BUNDLE: signed(right(history, c[7]))})

    found = go(history, attached=[b"a builder's bundle", SUMMARY_BUNDLE], verifier=verifier)

    assert (found.outcome, found.predicate, found.level) == ("present", None, BuildLevel.L3)
    assert [bundle for bundle, _ in verifier.asked] == [b"a builder's bundle", SUMMARY_BUNDLE]
    assert {ids for _, ids in verifier.asked} == {(ATTESTER.identity,)}


def checked(history: History, verifier: Any, attached: list[bytes]) -> service.Checked:
    """The evidence check as the stage loop calls it, on the release files already loaded."""
    c = history.c
    return service.check_evidence(
        project=PROJECT,
        artifact="api",
        digest=DIGEST,
        head=c[7],
        found_at=declared_at(
            GitRepository(history.root, git=GIT), c[7], project=PROJECT, artifact="api"
        ),
        host=FakeHost(c[7], repository_id=REPOSITORY_ID),
        registry=Images(FakeRegistry({DIGEST: index_bytes(c[3])}, {DIGEST: attached})),
        verifier=verifier,
        clock=lambda: NOW,
    )


def test_the_pointer_to_a_summary_is_the_sha256_of_its_decoded_dsse_payload(
    history: History, evidence: StubEvidence
) -> None:
    """ADR-026 section 6: the same value whichever store a bundle comes from, since a whole
    bundle may be serialised differently by each. A digest taken over the base64 text of the
    payload is another value, and is not the pointer."""
    c = history.c
    payload = summary_statement(DIGEST, right(history, c[7]))
    envelope = {
        "payloadType": "application/vnd.in-toto+json",
        "payload": base64.b64encode(payload).decode(),
    }
    decoded = base64.b64decode(envelope["payload"])
    verifier = AttesterVerifier(ATTESTER, {SUMMARY_BUNDLE: signed(right(history, c[7]))})

    found = checked(history, verifier, [SUMMARY_BUNDLE])

    assert found.summary.outcome == "present"
    assert found.vsa == "sha256:" + hashlib.sha256(decoded).hexdigest()
    assert found.vsa == service.vsa_digest(decoded)
    assert found.vsa != service.vsa_digest(envelope["payload"].encode())
    assert DIGEST_GRAMMAR.is_valid(found.vsa)
    assert found.policy_digest == policy_digest_at(history, c[7])
    assert found.image == IMAGE


def test_a_digest_with_no_summary_has_no_pointer(history: History, evidence: StubEvidence) -> None:
    found = checked(history, AttesterVerifier(ATTESTER, {}), [])

    assert (found.summary.outcome, found.vsa) == ("attest", None)


def test_a_right_predicate_of_another_identity_is_not_present(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    other = Signed(
        payload=summary_statement(DIGEST, right(history, c[7])),
        certificate=attester_certificate(OTHER, REPOSITORY_ID),
    )
    verifier = AttesterVerifier(ATTESTER, {SUMMARY_BUNDLE: other})

    found = go(history, attached=[SUMMARY_BUNDLE], verifier=verifier)

    assert found.outcome == "attest" and found.predicate is not None


def test_a_summary_of_another_policy_digest_is_not_present(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    stale = right(history, c[3])  # the policy of c1, which c4 changed
    assert stale["policy"]["digest"] != right(history, c[7])["policy"]["digest"]
    verifier = AttesterVerifier(ATTESTER, {SUMMARY_BUNDLE: signed(stale)})

    found = go(history, attached=[SUMMARY_BUNDLE], verifier=verifier)

    assert found.outcome == "attest"
    assert found.predicate is not None
    assert (
        found.predicate.policy.digest.sha256 == right(history, c[7])["policy"]["digest"]["sha256"]
    )


def test_a_summary_of_another_level_is_not_present(
    history: History, evidence: StubEvidence
) -> None:
    """A summary every other field of which is right, recording L2 where the evidence check now
    computes L3, records another result: the answer is the predicate of L3."""
    c = history.c
    lower = right(history, c[7]) | {"verifiedLevels": ["SLSA_BUILD_LEVEL_2"]}
    verifier = AttesterVerifier(ATTESTER, {SUMMARY_BUNDLE: signed(lower)})

    found = go(history, attached=[SUMMARY_BUNDLE], verifier=verifier)

    assert found.outcome == "attest"
    assert found.predicate is not None
    assert found.predicate.verified_levels == [BuildLevel.L3]


def test_a_summary_without_the_attester_s_binding_is_not_present(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    verifier = AttesterVerifier(
        ATTESTER, {SUMMARY_BUNDLE: signed(right(history, c[7]), source_ref="refs/heads/x")}
    )
    assert go(history, attached=[SUMMARY_BUNDLE], verifier=verifier).outcome == "attest"


def test_one_right_summary_among_others_is_present(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    failed = right(history, c[7]) | {"verificationResult": "FAILED"}
    verifier = AttesterVerifier(
        ATTESTER,
        {SECOND_BUNDLE: signed(failed), SUMMARY_BUNDLE: signed(right(history, c[5]))},
    )
    # c5's policy is c4's, the same as c7's: a summary at another commit of the same digest.
    found = go(history, attached=[SECOND_BUNDLE, SUMMARY_BUNDLE], verifier=verifier)
    assert found.outcome == "present"


def test_a_digest_whose_evidence_fails_gets_no_predicate(history: History) -> None:
    """The real evidence check, on a digest that carries no evidence: its refusal is the answer,
    and no summary is read or computed."""
    c = history.c
    registry = FakeRegistry(
        {DIGEST: index_bytes(c[3])},
        {DIGEST: [SUMMARY_BUNDLE], "sha256:" + "11" * 32: [], "sha256:" + "22" * 32: []},
    )
    verifier = AttesterVerifier(ATTESTER, {SUMMARY_BUNDLE: signed(right(history, c[7]))})

    with pytest.raises(EvidenceError) as caught:
        go(history, verifier=verifier, images=Images(registry))

    # The attester's summary is left out of the set, and the set is not there.
    assert caught.value.problems[:2] == [
        (f"{DIGEST[:15]}.signature", IS_MISSING),
        (f"{DIGEST[:15]}.provenance", IS_MISSING),
    ]
    assert registry.bundle_reads.count(DIGEST) == 1  # the summary was not read again


def test_the_service_reads_the_release_files_of_the_head_it_is_given(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    host = FakeHost("f" * 40, repository_id=REPOSITORY_ID)

    at_c3 = go(history, head=c[3], host=host)
    at_c7 = go(history, head=c[7], host=host)

    assert "branch_head main" not in host.calls
    assert at_c3.predicate is not None and at_c7.predicate is not None
    assert json.loads(at_c3.predicate.model_dump_json(by_alias=True)) == right(history, c[3])
    assert json.loads(at_c7.predicate.model_dump_json(by_alias=True)) == right(history, c[7])
    assert at_c3.predicate.policy.digest != at_c7.predicate.policy.digest


def test_with_no_head_given_the_host_s_head_of_main_is_read(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    host = FakeHost(c[7], repository_id=REPOSITORY_ID)
    found = go(history, host=host)
    assert "branch_head main" in host.calls
    assert found.predicate is not None
    assert found.predicate.policy.uri == f"git+https://{PROJECT}@{c[7]}"


@pytest.mark.parametrize(
    ("block", "reason"),
    [
        pytest.param(
            "    gora-attest:\n      publicKey: |\n"
            + "".join(f"        {line}\n" for line in ED25519.strip().splitlines()),
            f"attester gora-attest {KEY_ATTESTER}",
            id="key",
        ),
        pytest.param(
            f"    gora-attest:\n      issuer: {ISSUER}\n      identity: {ATTESTER.identity}\n"
            "      sigstore: github\n",
            f"attester gora-attest {GITHUB_ATTESTER}",
            id="github-instance",
        ),
        pytest.param(
            f"    gora-attest:\n      issuer: {ISSUER}\n      identity: {ATTESTER.identity}\n"
            f"    second:\n      issuer: {ISSUER}\n      identity: {OTHER.identity}\n",
            ONE_ATTESTER,
            id="two-attesters",
        ),
    ],
)
def test_a_policy_whose_attester_is_not_built_is_refused_by_name_before_any_registry_read(
    tmp_path: Path, env: dict[str, str], evidence: StubEvidence, block: str, reason: str
) -> None:
    history = made_history(tmp_path, env, policy=attesters(block))
    images = Images(FakeRegistry({}))

    with pytest.raises(SummaryError) as caught:
        go(history, images=images)

    assert str(caught.value) == reason
    assert images.asked == [] and evidence.calls == []


def test_an_artifact_that_is_not_declared_is_refused(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    with pytest.raises(RegistrationError, match=NOT_DECLARED):
        service.summarize(
            project=PROJECT,
            artifact="web",
            digest=DIGEST,
            head=None,
            host=FakeHost(c[7]),
            open_clone=lambda: GitRepository(history.root, git=GIT),
            registry=Images(FakeRegistry({})),
            verifier=RefusingVerifier(),
            clock=lambda: NOW,
        )


@pytest.mark.parametrize(
    ("given", "message"),
    [
        pytest.param({"artifact": "API"}, "artifact must be", id="artifact"),
        pytest.param({"digest": "sha256:abc"}, "digest must be", id="digest"),
        pytest.param({"head": "main"}, "head must be", id="head"),
    ],
)
def test_a_value_outside_its_grammar_is_refused_before_any_read(
    tmp_path: Path, given: dict[str, Any], message: str
) -> None:
    host = FakeHost("f" * 40)
    arguments: dict[str, Any] = {
        "project": PROJECT,
        "artifact": "api",
        "digest": DIGEST,
        "head": None,
        "host": host,
        # no clone: a read would fail
        "open_clone": lambda: GitRepository(tmp_path, git=GIT),
        "registry": Images(FakeRegistry({})),
        "verifier": RefusingVerifier(),
        "clock": lambda: NOW,
    }
    arguments.update(given)
    with pytest.raises(ValueError, match=message):
        service.summarize(**arguments)
    assert host.calls == []


def test_the_body_holds_a_predicate_for_attest_and_none_for_present(
    history: History, evidence: StubEvidence
) -> None:
    found = json.loads(go(history).model_dump_json(by_alias=True))
    assert Summary.model_validate_json(json.dumps(found)).outcome == "attest"
    with pytest.raises(ValueError, match="attest holds its predicate"):
        Summary.model_validate_json(json.dumps({**found, "outcome": "present"}))
    with pytest.raises(ValueError, match="attest holds its predicate"):
        Summary.model_validate_json(json.dumps({**found, "predicate": None}))
