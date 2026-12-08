"""``gora.services.registration``: the registration of a build, computed, and written unless it is
a dry run (release-model section 11; ADR-018 sections 4 and 7, ADR-024 section 1, ADR-026
section 9).

The code host, the registry, the verifier, the writer, the registry tagger and the audit logger
are fakes (``tests/registration_fakes.py``), and where the tagger's own events matter the real
GHCR tagger runs on a fake GHCR (``tests/unit/test_registry.py``); the
clone is a real one, read by the real git, on histories built with git's plumbing as
``tests/integration/test_changes.py`` builds them (its ``POLICY``, its ``declaration`` and its
``Timeline``). The project is ``github.com/acme/mono`` with the artifact ``api``; its history is
``c1`` the policy and a README, ``c2`` the declaration, ``c3`` ``src/main.py`` (a ``feat``), ``c4``
the policy only, ``c5`` ``src/extra.py`` (a ``feat``), ``c6`` the README only (a ``docs``) and
``c7`` ``src/main.py`` again (a ``fix``).

What these tests are about is what registration does with what it reads: the version it computes,
the answer it gives for a commit that carries the newest tag, each refusal, and, with a writer,
the self-check, the write and its event, then the registry tag. The evidence
check is replaced by ``StubEvidence`` where a test is not about it; the real one runs on the real
bundles in ``tests/integration/test_register.py`` and ``tests/unit/test_evidence.py``, and here
against a verifier that refuses every bundle.
"""

import hashlib
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from gora.adapters.ghcr import GhcrTagger
from gora.adapters.git import GitRepository
from gora.adapters.git import adapter as git_adapter
from gora.domain.evidence.provenance import BuildLevel, EvidenceError
from gora.domain.release.candidates import L10_OLDER, RefusedError
from gora.domain.release.tags import NO_TRAILER, Tag, rc_tag_message
from gora.domain.release_repository import canonical
from gora.domain.release_repository.tree import InvalidReleaseTreeError, is_layout_path, load_tree
from gora.services import registration
from gora.services.candidacy import (
    L1_NOT_FIRST_PARENT,
    LIGHTWEIGHT,
    SEPARATE_SHAPE,
    TAG_OFF_HEAD,
)
from gora.services.changes import LAYOUT, RegisteredCandidate
from gora.services.evidence import DOES_NOT_VERIFY, IS_MISSING
from gora.services.ports.git_history import GitError
from gora.services.ports.registry import TAG_MOVED, RegistryError, RegistryTagger
from gora.services.registration import (
    GITHUB_BUILDER,
    KEY_BUILDER,
    L9_REVISION,
    L10_OTHER_DIGEST,
    L10_TAG_EXISTS,
    L10_TAG_FOUND,
    NOT_DECLARED,
    NOT_SELF_RECORDED,
    WRITER_AND_TAGGER,
    Registration,
    RegistrationError,
    RegistryTagError,
)
from tests.integration.test_changes import (
    DIGEST,
    POLICY,
    PROJECT,
    History,
    Timeline,
    annotated,
    declaration,
)
from tests.integration.test_git_adapter import GIT, Repo, text
from tests.integration.test_identifiers_against_git import hermetic_git_env
from tests.registration_fakes import (
    AMD64,
    ARM64,
    FakeHost,
    FakeRegistry,
    FakeTagger,
    FakeWriter,
    Images,
    Recorder,
    RefusingVerifier,
    StubEvidence,
    index_bytes,
)
from tests.unit.test_registry import TAGGER_SENTINEL, Ghcr
from tests.unit.test_release_keys import ED25519

OTHER_DIGEST = "sha256:" + "ef" * 32


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return hermetic_git_env(tmp_path / "home")


@pytest.fixture
def history(tmp_path: Path, env: dict[str, str]) -> History:
    return made_history(tmp_path, env)


def made_history(tmp_path: Path, env: dict[str, str], *, policy: bytes = POLICY) -> History:
    """The history of this module's docstring, built in ``tmp_path``, with ``policy`` as its
    policy (``c4`` changes its ``branchAgeDays``)."""
    line = Timeline(Repo(tmp_path / "mono", env))
    found = History(line)
    found.c[1] = line.commit(
        "chore: start", {"release-policy.yaml": policy, "README.md": b"readme"}
    )
    found.c[2] = line.commit(
        "feat: declare api", {"artifacts/api/artifact.yaml": declaration("api")}
    )
    found.c[3] = line.commit("feat: the first source", {"src/main.py": b"main 1"})
    found.c[4] = line.commit(
        "chore: tune the policy",
        {"release-policy.yaml": policy.replace(b"branchAgeDays: 30", b"branchAgeDays: 31")},
    )
    found.c[5] = line.commit("feat: more source", {"src/extra.py": b"extra"})
    found.c[6] = line.commit("docs: the readme", {"README.md": b"readme 2"})
    found.c[7] = line.commit("fix: the first source", {"src/main.py": b"main 2"})
    return found


@pytest.fixture
def evidence(monkeypatch: pytest.MonkeyPatch) -> StubEvidence:
    """The evidence check replaced by a stand-in that records its calls."""
    stub = StubEvidence()
    monkeypatch.setattr(registration, "verify_candidate", stub)
    return stub


def registry_of(commit: str | None, *, digest: str = DIGEST) -> Images:
    """The registry factory whose one index, at ``digest``, carries ``commit`` as its revision."""
    return Images(FakeRegistry({digest: index_bytes(commit)}))


def go(
    history: History,
    host: FakeHost,
    images: Images,
    *,
    artifact: str = "api",
    digest: str = DIGEST,
    head: str | None = None,
    verifier: RefusingVerifier | None = None,
    writer: FakeWriter | None = None,
    audit: Recorder | None = None,
    tagger: Callable[[str], RegistryTagger] | None = None,
) -> Registration:
    """A registration; one that writes is given a ``FakeTagger`` unless ``tagger`` is given."""
    if writer is not None and tagger is None:
        tagger = FakeTagger()
    return registration.register(
        project=PROJECT,
        artifact=artifact,
        digest=digest,
        head=head,
        host=host,
        open_clone=lambda: GitRepository(history.root, git=GIT),
        registry=images,
        verifier=verifier or RefusingVerifier(),
        writer=writer,
        audit=audit,
        tagger=tagger,
    )


def refusal(error: pytest.ExceptionInfo[RefusedError]) -> tuple[str, str]:
    return error.value.law, error.value.reason


def policy_digest_at(history: History, commit: str) -> str:
    """The policy digest of the two documents at ``commit``, as the loader gives them."""
    entries = GitRepository(history.root, git=GIT).entries(commit, LAYOUT)
    tree = load_tree([e for e in entries if is_layout_path(e.path)], release_repository=PROJECT)
    return canonical.policy_digest(tree.policy.document, tree.artifacts["api"].document)


# --- 1. the first candidate -------------------------------------------------------------------


def test_the_first_candidate_takes_the_initial_version_and_names_its_tag_and_message(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    host = FakeHost(c[7], repository_id="1205220004")
    images = registry_of(c[3])
    verifier = RefusingVerifier()

    found = go(history, host, images, verifier=verifier)

    policy = policy_digest_at(history, c[7])
    assert found == Registration(
        project=PROJECT,
        artifact="api",
        digest=DIGEST,
        commit=c[3],
        version="0.1.0-rc",
        tag="v0.1.0-rc",
        outcome="create",
        level=BuildLevel.L3,
        message=(
            "api 0.1.0-rc\n"
            "\n"
            f"Image: ghcr.io/acme/api@{DIGEST}\n"
            f"Policy digest: {policy}\n"
            "\n"
            "Features:\n"
            f"- the first source {c[3][:12]}\n"
            "\n"
            f"Gora-candidate: api 0.1.0-rc {DIGEST}\n"
        ),
        registered=None,
    )
    assert images.asked == ["ghcr.io/acme/api"]
    (call,) = evidence.calls
    assert call["image"] == "ghcr.io/acme/api" and call["digest"] == DIGEST
    assert call["commit"] == c[3] and call["repository"] == PROJECT
    assert call["repository_id"] == "1205220004"  # the host's, not a guess
    assert call["sbom_floor"] == "1.6"  # the policy's evidence.sbom.minVersion
    assert [(b.issuer, b.identity) for b in call["builders"]] == [
        (
            "https://token.actions.githubusercontent.com",
            "https://github.com/acme/cally-ci/.github/workflows/build.yml@refs/heads/main",
        )
    ]
    assert call["registry"] is images.registry and call["verifier"] is verifier
    assert call["attesters"] == []  # the policy's one attester is a key: decided, not built


def test_registration_passes_the_policy_s_attesters_of_the_public_instance(
    tmp_path: Path, env: dict[str, str], evidence: StubEvidence
) -> None:
    identity = "https://github.com/acme/mono/.github/workflows/attest.yml@refs/heads/main"
    head, rest = POLICY.split(b"  attesters:\n", 1)
    _, tail = rest.split(b"  requests:", 1)
    block = (
        "    gora-attest:\n"
        "      issuer: https://token.actions.githubusercontent.com\n"
        f"      identity: {identity}\n"
        "    other:\n"
        "      issuer: https://token.actions.githubusercontent.com\n"
        f"      identity: {identity.replace('attest.yml', 'other.yml')}\n"
        "      sigstore: github\n"
    )
    policy = head + b"  attesters:\n" + block.encode() + b"  requests:" + tail
    history = made_history(tmp_path, env, policy=policy)
    c = history.c

    found = go(history, FakeHost(c[7]), registry_of(c[3]))

    assert found.outcome == "create"
    (call,) = evidence.calls
    assert [(a.issuer, a.identity) for a in call["attesters"]] == [
        ("https://token.actions.githubusercontent.com", identity)
    ]


def test_the_head_given_is_the_head_judged_at_and_the_host_is_not_asked_for_it(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    host = FakeHost("f" * 40)

    found = go(history, host, registry_of(c[3]), head=c[7])

    assert found.outcome == "create" and "branch_head main" not in host.calls


def test_the_artifact_is_registered_at_the_commit_the_index_names(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    for commit in (c[3], c[5], c[7]):
        found = go(history, FakeHost(c[7]), registry_of(commit))
        assert (found.commit, found.version, found.tag) == (commit, "0.1.0-rc", "v0.1.0-rc")


# --- 2. a later candidate ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("registered", "commit", "version"),
    [
        pytest.param(3, 5, "0.2.0-rc", id="a-feat-after-the-tag"),
        pytest.param(3, 6, "0.2.0-rc", id="the-docs-commit-counts-the-feat-before-it"),
        pytest.param(3, 7, "0.2.0-rc", id="the-highest-bump-since-the-tag-counts"),
        pytest.param(5, 7, "0.2.1-rc", id="a-fix-patch"),
    ],
)
def test_a_later_candidate_takes_the_bump_of_the_commits_since_the_newest_registered_one(
    history: History, evidence: StubEvidence, registered: int, commit: int, version: str
) -> None:
    c = history.c
    tags = [annotated("v0.1.0-rc", c[3], "0.1.0-rc")]
    if registered == 5:
        tags.append(annotated("v0.2.0-rc", c[5], "0.2.0-rc"))
    images = registry_of(c[commit], digest=OTHER_DIGEST)

    found = go(history, FakeHost(c[7], tags), images, digest=OTHER_DIGEST)

    newest = tags[-1]
    assert found.version == version and found.tag == f"v{version}"
    assert found.registered == RegisteredCandidate(
        version=newest.name.removeprefix("v"), commit=c[registered]
    )
    assert found.outcome == "create" and found.level == BuildLevel.L3
    assert found.message.startswith(f"api {version}\n\nImage: ghcr.io/acme/api@{OTHER_DIGEST}\n")
    assert found.message.endswith(f"\nGora-candidate: api {version} {OTHER_DIGEST}\n")


# --- 3. the newest registered candidate's own commit ------------------------------------------


def test_the_newest_candidates_commit_with_its_own_digest_is_present_and_asks_nothing_more(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    tag = annotated("v0.1.0-rc", c[3], "0.1.0-rc")
    images = registry_of(c[3])
    verifier = RefusingVerifier()

    found = go(history, FakeHost(c[7], [tag]), images, verifier=verifier)

    assert found == Registration(
        project=PROJECT,
        artifact="api",
        digest=DIGEST,
        commit=c[3],
        version="0.1.0-rc",
        tag="v0.1.0-rc",
        outcome="present",
        level=None,
        message=tag.message or "",
        registered=RegisteredCandidate(version="0.1.0-rc", commit=c[3]),
    )
    # ADR-018 section 7: no evidence is checked again, and nothing of it is read.
    assert evidence.calls == [] and verifier.asked == []
    assert images.registry.manifest_reads == [DIGEST]  # the index, for its revision, and no more
    assert images.registry.bundle_reads == []


def test_the_newest_candidates_commit_with_another_digest_is_refused_by_l10(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    tag = annotated("v0.1.0-rc", c[3], "0.1.0-rc")
    images = registry_of(c[3], digest=OTHER_DIGEST)

    with pytest.raises(RefusedError) as refused:
        go(history, FakeHost(c[7], [tag]), images, digest=OTHER_DIGEST)

    assert refusal(refused) == ("L10", L10_OTHER_DIGEST)
    assert evidence.calls == [] and images.registry.bundle_reads == []


def test_a_commit_older_than_the_newest_candidate_is_refused_by_l10(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    tags = [annotated("v0.2.0-rc", c[5], "0.2.0-rc")]
    for commit in (c[3], c[4]):
        with pytest.raises(RefusedError) as refused:
            go(history, FakeHost(c[7], tags), registry_of(commit))
        assert refusal(refused) == ("L10", L10_OLDER)
    assert evidence.calls == []


def test_the_tag_of_the_computed_version_existing_already_is_refused_by_l10(
    history: History, evidence: StubEvidence
) -> None:
    """The host held no such tag when the newest was read and holds it at the second reading: a
    tag made between the two. ``v0.2.0-rc`` is the version a registration of ``c5`` computes."""
    c = history.c
    tags = [annotated("v0.1.0-rc", c[3], "0.1.0-rc")]
    host = FakeHost(c[7], tags, appears=["v0.2.0-rc"])

    with pytest.raises(RefusedError) as refused:
        go(history, host, registry_of(c[5], digest=OTHER_DIGEST), digest=OTHER_DIGEST)

    assert refusal(refused) == ("L10", L10_TAG_EXISTS)
    assert evidence.calls == []
    assert FakeHost(c[7], tags).tags.keys() == {"v0.1.0-rc"}  # calibration: it was no tag before


def test_a_commit_that_changes_only_release_paths_is_refused_by_l8(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    with pytest.raises(RefusedError) as refused:
        go(history, FakeHost(c[7]), registry_of(c[4]))
    assert refused.value.law == "L8" and evidence.calls == []


# --- 4. L1 ------------------------------------------------------------------------------------


def test_a_commit_off_the_first_parent_chain_of_the_head_is_refused_by_l1(
    history: History, evidence: StubEvidence
) -> None:
    repo, files, c = history.repo, dict(history.timeline.files), history.c
    unmerged = repo.commit({**files, b"src/side.py": text("s")}, b"feat: a branch\n", c[5])
    merged = repo.commit({**files, b"src/side2.py": text("s")}, b"feat: a merged branch\n", c[6])
    head = repo.commit({**files, b"src/side2.py": text("s")}, b"Merge side2\n", c[7], merged)

    for commit in (unmerged, merged):
        with pytest.raises(RefusedError) as refused:
            go(history, FakeHost(head), registry_of(commit))
        assert refusal(refused) == ("L1", L1_NOT_FIRST_PARENT)
    assert evidence.calls == []
    # Calibration: the head's own first parent is registered.
    assert go(history, FakeHost(head), registry_of(c[7])).commit == c[7]


def test_a_commit_the_clone_lacks_is_the_adapter_s_error(
    history: History, evidence: StubEvidence
) -> None:
    with pytest.raises(GitError, match=re.escape(git_adapter.MISSING)):
        go(history, FakeHost(history.c[7]), registry_of("f" * 40))
    assert evidence.calls == []


# --- 5. the index and its revision (L9) -------------------------------------------------------


@pytest.mark.parametrize("revision", [None, "", "main", "A" * 40, "a" * 41])
def test_an_index_without_a_source_commit_as_its_revision_is_refused_by_l9(
    history: History, evidence: StubEvidence, revision: str | None
) -> None:
    images = registry_of(revision)

    with pytest.raises(RefusedError) as refused:
        go(history, FakeHost(history.c[7]), images)

    assert refusal(refused) == ("L9", L9_REVISION)
    assert images.registry.bundle_reads == [] and evidence.calls == []


def test_a_document_that_is_no_index_is_an_evidence_error_that_names_the_digest(
    history: History, evidence: StubEvidence
) -> None:
    images = Images(FakeRegistry({DIGEST: b'{"mediaType": "application/json"}'}))

    with pytest.raises(EvidenceError) as refused:
        go(history, FakeHost(history.c[7]), images)

    problems = refused.value.problems
    assert problems and all(path.startswith("sha256:abababab.index") for path, _ in problems)
    assert evidence.calls == []


def test_the_registry_s_error_passes_through(history: History, evidence: StubEvidence) -> None:
    images = Images(FakeRegistry({}))
    with pytest.raises(RegistryError):
        go(history, FakeHost(history.c[7]), images)
    assert evidence.calls == []


# --- 6. the builders --------------------------------------------------------------------------

BUILDER = (
    b"      issuer: https://token.actions.githubusercontent.com\n"
    b"      identity: https://github.com/acme/cally-ci/.github/workflows/build.yml@refs/heads/main\n"
)
KEY_LINES = "      publicKey: |\n" + "".join(f"        {line}\n" for line in ED25519.splitlines())


@pytest.mark.parametrize(
    ("builder", "reason"),
    [
        pytest.param(KEY_LINES.encode(), KEY_BUILDER, id="a-public-key"),
        pytest.param(BUILDER + b"      sigstore: github\n", GITHUB_BUILDER, id="github-s-instance"),
    ],
)
def test_a_builder_decided_and_not_built_is_refused_by_name_before_any_registry_read(
    history: History, evidence: StubEvidence, builder: bytes, reason: str
) -> None:
    assert BUILDER in POLICY  # calibration: the replacement below changes the policy
    head = history.timeline.commit(
        "chore: change the builder", {"release-policy.yaml": POLICY.replace(BUILDER, builder)}
    )
    images = registry_of(history.c[3])

    with pytest.raises(RegistrationError) as refused:
        go(history, FakeHost(head), images)

    assert str(refused.value) == f"builder cally-ci {reason}"
    assert images.asked == [] and images.registry.reads == [] and evidence.calls == []


# --- 7. the artifact --------------------------------------------------------------------------


def test_an_artifact_that_is_not_declared_is_refused_before_any_registry_read(
    history: History, evidence: StubEvidence
) -> None:
    images = registry_of(history.c[3])

    with pytest.raises(RegistrationError) as refused:
        go(history, FakeHost(history.c[7]), images, artifact="web")

    assert str(refused.value) == f"web: {NOT_DECLARED}"
    assert images.asked == [] and evidence.calls == []


def test_the_separate_shape_is_refused_before_any_registry_read(
    history: History, evidence: StubEvidence
) -> None:
    head = history.timeline.commit(
        "feat: declare lib",
        {
            "artifacts/lib/artifact.yaml": declaration(
                "lib", repository="github.com/acme/other", inputs=["lib/**"]
            )
        },
    )
    images = registry_of(history.c[3])

    with pytest.raises(RegistrationError) as refused:
        go(history, FakeHost(head), images, artifact="lib")

    assert str(refused.value) == f"lib: {SEPARATE_SHAPE}"
    assert images.asked == [] and evidence.calls == []


def test_an_invalid_release_tree_is_refused_with_its_problems(
    history: History, evidence: StubEvidence
) -> None:
    head = history.timeline.commit(
        "fix: break the declaration",
        {"artifacts/api/artifact.yaml": declaration("api").replace(b"  stable: false\n", b"")},
    )

    with pytest.raises(InvalidReleaseTreeError) as refused:
        go(history, FakeHost(head), registry_of(history.c[3]))

    (problem,) = refused.value.problems
    assert str(problem).startswith("artifacts/api/artifact.yaml")


@pytest.mark.parametrize("case", ["lightweight", "no-record", "off-head"])
def test_a_newest_rc_tag_that_cannot_be_used_is_refused_and_no_older_tag_takes_its_place(
    history: History, evidence: StubEvidence, case: str
) -> None:
    c = history.c
    side = history.repo.commit({b"src/side.py": text("s")}, b"feat: a branch\n", c[5])
    newest = {
        "lightweight": Tag("v0.2.0-rc", c[5], None),
        "no-record": Tag("v0.2.0-rc", c[5], "A message that records no candidate.\n"),
        "off-head": annotated("v0.2.0-rc", side, "0.2.0-rc"),
    }[case]
    reason = {"lightweight": LIGHTWEIGHT, "no-record": NO_TRAILER, "off-head": TAG_OFF_HEAD}[case]
    host = FakeHost(c[7], [annotated("v0.1.0-rc", c[3], "0.1.0-rc"), newest])

    with pytest.raises(RegistrationError) as refused:
        go(history, host, registry_of(c[7]))

    assert str(refused.value) == f"api: {reason}"
    assert evidence.calls == []


# --- 8. the evidence --------------------------------------------------------------------------


def test_an_evidence_error_is_the_answer_and_lists_every_problem(history: History) -> None:
    """The real check, against a verifier that refuses every bundle and a registry that holds one
    bundle for the index and for each platform manifest: each bundle is a problem, and so is each
    piece of the set that is then missing."""
    c = history.c
    index = "sha256:" + "ab" * 32
    registry = FakeRegistry(
        {index: index_bytes(c[3])}, {index: [b"one"], AMD64: [b"two"], ARM64: [b"three"]}
    )
    verifier = RefusingVerifier()

    with pytest.raises(EvidenceError) as refused:
        go(history, FakeHost(c[7]), Images(registry), verifier=verifier, digest=index)

    assert verifier.asked == [b"one", b"two", b"three"]  # every bundle is asked, not the first
    expected = [
        ("sha256:abababab.bundle[0]", DOES_NOT_VERIFY),
        ("sha256:abababab.signature", IS_MISSING),
        ("sha256:abababab.provenance", IS_MISSING),
    ]
    for short in ("sha256:11111111", "sha256:22222222"):
        expected += [
            (f"{short}.bundle[0]", DOES_NOT_VERIFY),
            (f"{short}.signature", IS_MISSING),
            (f"{short}.provenance", IS_MISSING),
            (f"{short}.sbom", IS_MISSING),
        ]
    assert refused.value.problems == expected
    assert len(str(refused.value).split("\n")) == len(expected)  # one problem to a line


# --- 9. the write -----------------------------------------------------------------------------


def test_the_write_makes_the_tag_the_plan_names_and_records_the_registration(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    planned = go(history, FakeHost(c[7]), registry_of(c[3]))
    writer, audit = FakeWriter(), Recorder()

    written = go(history, FakeHost(c[7]), registry_of(c[3]), writer=writer, audit=audit)

    assert planned.outcome == "create"  # calibration: the dry run of the same build
    assert written == planned.model_copy(update={"outcome": "registered"})
    assert writer.asked == [(planned.tag, planned.commit, planned.message)]
    assert [(t.name, t.commit, t.message) for t in writer.made] == writer.asked
    (event,) = audit.events
    assert (event["action"], event["actor"]) == ("registration", "cli")
    assert event["details"] == {
        "artifact": "api",
        "version": "0.1.0-rc",
        "tag": "v0.1.0-rc",
        "commit": c[3],
        "digest": DIGEST,
        "level": "SLSA_BUILD_LEVEL_3",
        "outcome": "registered",
    }


def test_a_tag_found_made_identically_is_registered_and_writes_nothing_more(
    history: History, evidence: StubEvidence
) -> None:
    """The host's listing did not hold the tag yet, the writer finds it: a run that made it
    between the two, with this very commit and message (ADR-006, outcome ``present`` of the
    writer)."""
    c = history.c
    planned = go(history, FakeHost(c[7]), registry_of(c[3]))
    made = Tag(planned.tag, planned.commit, planned.message)
    writer, audit = FakeWriter([made]), Recorder()

    written = go(history, FakeHost(c[7]), registry_of(c[3]), writer=writer, audit=audit)

    assert written.outcome == "registered" and writer.made == []
    assert audit.actions == ["registration"]


def test_the_newest_candidates_own_commit_is_present_and_calls_no_writer(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    tag = annotated("v0.1.0-rc", c[3], "0.1.0-rc")
    writer, audit = FakeWriter(), Recorder()

    found = go(history, FakeHost(c[7], [tag]), registry_of(c[3]), writer=writer, audit=audit)

    assert found.outcome == "present"
    assert writer.asked == [] and audit.events == []


def test_a_tag_the_writer_finds_with_another_commit_or_message_is_refused_by_l10(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    planned = go(history, FakeHost(c[7]), registry_of(c[3]))
    for other in (
        Tag(planned.tag, c[5], planned.message),
        Tag(planned.tag, planned.commit, planned.message + "\n"),
        Tag(planned.tag, planned.commit, None),
    ):
        writer, audit = FakeWriter([other]), Recorder()

        with pytest.raises(RefusedError) as refused:
            go(history, FakeHost(c[7]), registry_of(c[3]), writer=writer, audit=audit)

        assert refusal(refused) == ("L10", L10_TAG_FOUND)
        assert len(writer.asked) == 1 and writer.made == []
        assert audit.events == []  # no registration


@pytest.mark.parametrize("case", ["no-trailer", "another-digest", "another-version"])
def test_a_message_that_does_not_record_its_candidate_is_refused_and_never_written(
    history: History, evidence: StubEvidence, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """The self-check: the message builder is replaced by one whose message would make every
    later registration and ``gora changes`` refuse the artifact."""

    def builder(*args: object, **given: str) -> str:
        message = rc_tag_message(*args, **given)  # type: ignore[arg-type]
        body, _, trailer = message.removesuffix("\n").rpartition("\n")
        if case == "no-trailer":
            return body + "\n"
        if case == "another-digest":
            return message.replace(f" {given['digest']}\n", f" {OTHER_DIGEST}\n")
        return f"{body}\n{trailer.replace('0.1.0-rc', '0.1.1-rc')}\n"

    monkeypatch.setattr(registration, "rc_tag_message", builder)
    writer, audit = FakeWriter(), Recorder()

    with pytest.raises(RegistrationError) as refused:
        go(history, FakeHost(history.c[7]), registry_of(history.c[3]), writer=writer, audit=audit)

    assert str(refused.value) == f"api: {NOT_SELF_RECORDED}"
    assert writer.asked == [] and audit.events == []


def test_the_self_check_passes_the_message_the_builder_makes(
    history: History, evidence: StubEvidence, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Calibration of the case above: the replaced builder, left as the real one, writes."""
    monkeypatch.setattr(registration, "rc_tag_message", rc_tag_message)
    writer = FakeWriter()

    found = go(
        history,
        FakeHost(history.c[7]),
        registry_of(history.c[3]),
        writer=writer,
        audit=Recorder(),
    )

    assert found.outcome == "registered" and len(writer.made) == 1


def test_a_refusal_of_the_plan_calls_no_writer(history: History, evidence: StubEvidence) -> None:
    c = history.c
    writer, audit = FakeWriter(), Recorder()
    tag = annotated("v0.1.0-rc", c[3], "0.1.0-rc")

    with pytest.raises(RefusedError):
        go(
            history,
            FakeHost(c[7], [tag]),
            registry_of(c[3], digest=OTHER_DIGEST),
            digest=OTHER_DIGEST,
            writer=writer,
            audit=audit,
        )

    assert writer.asked == [] and audit.events == []


def test_a_writer_without_an_audit_logger_is_the_caller_s_error_before_anything_is_read(
    history: History, evidence: StubEvidence
) -> None:
    host, images, writer = FakeHost(history.c[7]), registry_of(history.c[3]), FakeWriter()

    with pytest.raises(ValueError, match="audit is required"):
        go(history, host, images, writer=writer)

    assert host.calls == [] and images.asked == [] and writer.asked == []


# --- 10. the registry tag ---------------------------------------------------------------------


def test_the_registry_tag_follows_the_git_tag_and_its_event(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    order: list[str] = []
    writer, audit, tagger = FakeWriter(order=order), Recorder(order=order), FakeTagger(order=order)

    written = go(
        history, FakeHost(c[7]), registry_of(c[3]), writer=writer, audit=audit, tagger=tagger
    )

    assert written.outcome == "registered"
    assert order == ["git v0.1.0-rc", "event registration", "registry 0.1.0-rc"]
    assert tagger.images == ["ghcr.io/acme/api"]  # the declaration's image
    assert tagger.made == [(DIGEST, "0.1.0-rc")]  # the version, with no prefix, on the digest


@pytest.mark.parametrize("case", ["moved", "failed"])
def test_a_failure_of_the_registry_tag_leaves_the_git_tag_and_says_so(
    history: History, evidence: StubEvidence, case: str
) -> None:
    c = history.c
    writer, audit = FakeWriter(), Recorder()
    failure = "PUT /v2/acme/api/manifests/0.1.0-rc -> 503"
    tagger = (
        FakeTagger({"0.1.0-rc": OTHER_DIGEST}) if case == "moved" else FakeTagger(fails=failure)
    )

    with pytest.raises(RegistryTagError) as refused:
        go(history, FakeHost(c[7]), registry_of(c[3]), writer=writer, audit=audit, tagger=tagger)

    made = "api: the rc tag v0.1.0-rc is made, and the registry tag 0.1.0-rc is not: "
    if case == "moved":
        assert str(refused.value) == (
            f"{made}the registry tag 0.1.0-rc is on another digest: {TAG_MOVED}; "
            "a person decides it, and GORA never moves it"
        )
        assert "asked again" not in str(refused.value)
        assert tagger.held == {"0.1.0-rc": OTHER_DIGEST}  # where it was
    else:
        assert str(refused.value) == f"{made}{failure}; the registration asked again completes it"
    assert isinstance(refused.value, RegistrationError)
    assert [t.name for t in writer.made] == ["v0.1.0-rc"]  # the git tag stays
    assert audit.actions == ["registration"]  # the git tag is the record


def test_present_with_a_tagger_makes_a_missing_registry_tag_and_touches_no_git_tag(
    history: History, evidence: StubEvidence
) -> None:
    """A registration asked again completes a write that stopped between the two tags."""
    c = history.c
    tag = annotated("v0.1.0-rc", c[3], "0.1.0-rc")
    writer, audit, tagger = FakeWriter(), Recorder(), FakeTagger()

    found = go(
        history, FakeHost(c[7], [tag]), registry_of(c[3]), writer=writer, audit=audit, tagger=tagger
    )
    again = go(
        history, FakeHost(c[7], [tag]), registry_of(c[3]), writer=writer, audit=audit, tagger=tagger
    )

    assert (found.outcome, again.outcome) == ("present", "present")
    assert tagger.asked == [(DIGEST, "0.1.0-rc")] * 2
    assert tagger.made == [(DIGEST, "0.1.0-rc")]  # once: the second finds it on the digest
    assert writer.asked == [] and audit.events == []


def test_present_with_a_moved_registry_tag_is_a_registry_tag_error(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    tag = annotated("v0.1.0-rc", c[3], "0.1.0-rc")
    tagger = FakeTagger({"0.1.0-rc": OTHER_DIGEST})

    with pytest.raises(RegistryTagError, match="GORA never moves it"):
        go(
            history,
            FakeHost(c[7], [tag]),
            registry_of(c[3]),
            writer=FakeWriter(),
            audit=Recorder(),
            tagger=tagger,
        )


def test_the_dry_run_makes_no_tag_and_asks_for_no_tagger(
    history: History, evidence: StubEvidence
) -> None:
    c = history.c
    tagger = FakeTagger()

    found = go(history, FakeHost(c[7]), registry_of(c[3]))

    assert found.outcome == "create"
    assert tagger.images == [] and tagger.asked == []


@pytest.mark.parametrize("given", ["writer", "tagger"])
def test_a_writer_without_a_tagger_or_a_tagger_without_a_writer_is_a_value_error(
    history: History, evidence: StubEvidence, given: str
) -> None:
    host, images = FakeHost(history.c[7]), registry_of(history.c[3])
    writer, tagger = FakeWriter(), FakeTagger()

    with pytest.raises(ValueError) as refused:
        registration.register(
            project=PROJECT,
            artifact="api",
            digest=DIGEST,
            head=None,
            host=host,
            open_clone=lambda: GitRepository(history.root, git=GIT),
            registry=images,
            verifier=RefusingVerifier(),
            writer=writer if given == "writer" else None,
            audit=Recorder(),
            tagger=tagger if given == "tagger" else None,
        )

    assert str(refused.value) == WRITER_AND_TAGGER
    assert host.calls == [] and images.asked == [] and writer.asked == []
    assert tagger.images == [] and tagger.asked == []


@pytest.mark.parametrize("case", ["moved", "failed"])
def test_a_moved_tag_or_a_failed_write_leaves_the_adapter_s_event_beside_registration(
    history: History, evidence: StubEvidence, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """The real GHCR tagger on a fake GHCR: the journal holds ``registration`` and then the
    tagger's ``ghcr.tag``, ``refused`` or ``failed``."""
    monkeypatch.setattr("gora.adapters.egress._sleep", lambda seconds: None)
    c = history.c
    index = index_bytes(c[3])
    digest = "sha256:" + hashlib.sha256(index).hexdigest()  # the index's own: the tagger reads it
    ghcr = Ghcr(path="acme/api", indexes={digest: index})
    if case == "moved":
        ghcr.tags["0.1.0-rc"] = index + b"\n"
    else:
        ghcr.put_status = 503
    audit = Recorder()

    def taggers(image: str) -> RegistryTagger:
        assert image == "ghcr.io/acme/api"
        return GhcrTagger("acme/api", TAGGER_SENTINEL, audit=audit, transport=ghcr.transport())

    with pytest.raises(RegistryTagError):
        go(
            history,
            FakeHost(c[7]),
            Images(FakeRegistry({digest: index})),
            digest=digest,
            writer=FakeWriter(),
            audit=audit,
            tagger=taggers,
        )

    assert audit.actions == ["registration", "ghcr.tag"]
    details = audit.events[1]["details"]
    assert details["outcome"] == ("refused" if case == "moved" else "failed")
    if case == "failed":
        assert (details["operation"], details["status"]) == (
            "PUT /v2/acme/api/manifests/0.1.0-rc",
            503,
        )
