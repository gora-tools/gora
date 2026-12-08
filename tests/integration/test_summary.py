"""``gora summary``: the verification summary of a digest's evidence check, computed again, end
to end (release-model section 11; ADR-018 section 4, ADR-023 section 2, ADR-026 section 15,
ADR-027 sections 1, 2 and 7).

The command runs as ``tests/integration/test_register.py`` runs ``gora register`` on GORA's own
first live build: its history up to the commit ``build.yml`` run 46029301799 built, the release
files at that commit, the real index and its eight bundles as the registry served them, and the
real Sigstore adapter with its pinned root. Only the host, the network and the clock are
replaced. No real signed summary exists yet, so where the index carries one, its bundle is
answered by ``AttesterVerifier`` and every other bundle by the real adapter
(``tests/registration_fakes.py``). The suite is offline (TESTING rule 6).
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

import gora.transport.cli.commands as commands
from gora.adapters.git import GitRepository
from gora.adapters.sigstore import SigstoreVerifier
from gora.api.schemas import schema
from gora.config.settings import Settings, get_settings
from gora.domain.evidence import summary as summary_domain
from gora.domain.evidence.provenance import BuildLevel
from gora.domain.release_repository import canonical
from gora.domain.release_repository.tree import is_layout_path, load_tree
from gora.services.changes import LAYOUT
from gora.services.evidence import IS_MISSING
from gora.services.ports.bundle_verifier import Signed
from gora.services.summary import Summary
from gora.transport.cli.commands import app
from tests.integration.test_git_adapter import GIT
from tests.integration.test_register import (
    BUILT,
    OWN,
    OWN_ATTESTER,
    OWN_INDEX,
    own_clone,
    recorded,
)
from tests.registration_fakes import (
    AttesterVerifier,
    FakeHost,
    Images,
    attester_certificate,
    summary_statement,
)

SENTINEL = "ghs_-fake-sentinel-summary-1"
NOW = datetime(2026, 11, 30, 12, 4, 5, tzinfo=UTC)
REPOSITORY_ID = "1205220004"
SUMMARY_BUNDLE = b"a summary bundle the fake verifier knows"
runner = CliRunner()


@dataclass
class Run:
    code: int
    out: str
    err: str

    @property
    def lines(self) -> list[str]:
        return self.out.splitlines()


class Gora:
    """``gora summary`` run in a directory, the host, the registry and the clock replaced."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.asked: list[str] = []
        monkeypatch.setenv("GORA_GIT", GIT)
        monkeypatch.setenv("GORA_GITHUB_TOKEN", SENTINEL)
        monkeypatch.setenv("COLUMNS", "1000")
        monkeypatch.setattr(commands, "clock", lambda: NOW)

    def __call__(
        self,
        *args: str,
        host: FakeHost,
        images: Images,
        cwd: Path,
        verifier: Any = None,
        project: str = OWN,
    ) -> Run:
        """``verifier`` replaces the command's verifier; with none, it is the real one."""

        def fake(repository: str, settings: Settings, **_: object) -> FakeHost:
            self.asked.append(repository)
            return host

        self.monkeypatch.setattr(commands, "code_host", fake)
        self.monkeypatch.setattr(commands, "registry", images)
        if verifier is not None:
            self.monkeypatch.setattr(commands, "SigstoreVerifier", lambda: verifier)
        return self.real(*args, cwd=cwd, project=project)

    def real(self, *args: str, cwd: Path, project: str = OWN) -> Run:
        self.monkeypatch.chdir(cwd)
        get_settings.cache_clear()
        result = runner.invoke(app, ["-p", project, "summary", *args])
        run = Run(result.exit_code, result.stdout, result.stderr)
        assert SENTINEL not in run.out + run.err + repr(result.exception)  # TESTING: threat 15
        return run

    def nothing_is_read(self) -> None:
        """Replace what the command reads with what fails the test that reaches it."""

        def reached(*_: object, **__: object) -> None:
            raise AssertionError("the command read something")

        for name in ("code_host", "registry", "SigstoreVerifier"):
            self.monkeypatch.setattr(commands, name, reached)


@pytest.fixture
def gora(monkeypatch: pytest.MonkeyPatch) -> Gora:
    return Gora(monkeypatch)


@pytest.fixture(scope="module")
def own(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_clone(tmp_path_factory.mktemp("own"))


def own_policy_digest(own: Path) -> str:
    """The policy digest of the release files at the built commit, as the loader gives them."""
    entries = GitRepository(own, git=GIT).entries(BUILT, LAYOUT)
    tree = load_tree([e for e in entries if is_layout_path(e.path)], release_repository=OWN)
    return canonical.policy_digest(tree.policy.document, tree.artifacts["gora"].document)


def expected_predicate(own: Path) -> dict[str, Any]:
    return {
        "verifier": {"id": "git+https://github.com/gora-tools/gora#attester/gora-attest"},
        "timeVerified": "2026-11-30T12:04:05Z",
        "resourceUri": f"oci://ghcr.io/gora-tools/gora@{OWN_INDEX}",
        "policy": {
            "uri": f"git+https://github.com/gora-tools/gora@{BUILT}",
            "digest": {"sha256": own_policy_digest(own).removeprefix("sha256:")},
        },
        "verificationResult": "PASSED",
        "verifiedLevels": ["SLSA_BUILD_LEVEL_3"],
    }


def schema_errors(body: object) -> list[str]:
    return [e.message for e in Draft202012Validator(schema("Summary")).iter_errors(body)]


def args(*more: str) -> list[str]:
    return ["gora", "--digest", OWN_INDEX, "--head", BUILT, *more]


def summarized(own: Path) -> AttesterVerifier:
    """The real verifier, with a right summary of ``gora-attest`` answered for its bundle."""
    signed = Signed(
        payload=summary_statement(OWN_INDEX, expected_predicate(own)),
        certificate=attester_certificate(OWN_ATTESTER, REPOSITORY_ID),
    )
    return AttesterVerifier(OWN_ATTESTER, {SUMMARY_BUNDLE: signed}, inner=SigstoreVerifier())


def with_summary() -> Images:
    registry = recorded()
    registry.attached[OWN_INDEX] = (*registry.attached[OWN_INDEX], SUMMARY_BUNDLE)
    return Images(registry)


# --- 1. the answer ----------------------------------------------------------------------------


def test_gora_s_own_build_gets_the_predicate_to_attest_as_json(gora: Gora, own: Path) -> None:
    host = FakeHost(BUILT, repository_id=REPOSITORY_ID)
    images = Images(recorded())

    run = gora(*args("--output", "json"), host=host, images=images, cwd=own)

    assert (run.code, run.err) == (0, ""), run.err
    assert run.out.count("\n") == 1
    body = json.loads(run.out)
    assert list(body) == [
        "project",
        "artifact",
        "digest",
        "commit",
        "level",
        "outcome",
        "predicateType",
        "predicate",
    ]
    assert body == {
        "project": OWN,
        "artifact": "gora",
        "digest": OWN_INDEX,
        "commit": BUILT,
        "level": "SLSA_BUILD_LEVEL_3",
        "outcome": "attest",
        "predicateType": "https://slsa.dev/verification_summary/v1",
        "predicate": expected_predicate(own),
    }
    assert Summary.model_validate_json(run.out).level is BuildLevel.L3
    assert schema_errors(body) == []
    assert gora.asked == [OWN] and images.asked == ["ghcr.io/gora-tools/gora"]
    assert "repository_id" in host.calls and "branch_head main" not in host.calls


def test_the_text_names_the_artifact_the_digest_the_outcome_and_the_predicate(
    gora: Gora, own: Path
) -> None:
    run = gora(
        *args(),
        host=FakeHost(BUILT, repository_id=REPOSITORY_ID),
        images=Images(recorded()),
        cwd=own,
    )

    assert (run.code, run.err) == (0, ""), run.err
    assert run.lines[:3] == [f"gora {OWN_INDEX}", "outcome: attest", "predicate:"]
    assert all(line.startswith("  ") for line in run.lines[3:])
    assert json.loads("\n".join(run.lines[3:])) == expected_predicate(own)


def test_a_summary_the_attester_signed_is_present(gora: Gora, own: Path) -> None:
    run = gora(
        *args("--output", "json"),
        host=FakeHost(BUILT, repository_id=REPOSITORY_ID),
        images=with_summary(),
        cwd=own,
        verifier=summarized(own),
    )

    assert (run.code, run.err) == (0, ""), run.err
    body = json.loads(run.out)
    assert (body["outcome"], body["predicate"], body["level"]) == (
        "present",
        None,
        "SLSA_BUILD_LEVEL_3",
    )
    assert schema_errors(body) == []

    text = gora(
        *args(),
        host=FakeHost(BUILT, repository_id=REPOSITORY_ID),
        images=with_summary(),
        cwd=own,
        verifier=summarized(own),
    )
    assert text.lines == [f"gora {OWN_INDEX}", "outcome: present"]


def test_the_head_of_main_is_the_host_s_when_none_is_given(gora: Gora, own: Path) -> None:
    host = FakeHost(BUILT, repository_id=REPOSITORY_ID)

    run = gora(
        "gora",
        "--digest",
        OWN_INDEX,
        "--output",
        "json",
        host=host,
        images=Images(recorded()),
        cwd=own,
    )

    assert run.code == 0, run.err
    assert "branch_head main" in host.calls
    assert json.loads(run.out)["predicate"]["policy"]["uri"] == f"git+https://{OWN}@{BUILT}"


# --- 2. what the command refuses --------------------------------------------------------------


def test_evidence_that_fails_is_exit_1_with_each_problem_on_its_own_line(
    gora: Gora, own: Path
) -> None:
    registry = recorded()
    registry.attached[OWN_INDEX] = registry.attached[OWN_INDEX][:1]

    run = gora(
        *args("--output", "json"),
        host=FakeHost(BUILT, repository_id=REPOSITORY_ID),
        images=Images(registry),
        cwd=own,
    )

    assert (run.code, run.out) == (1, "")
    assert len(run.err.splitlines()) == 1
    assert run.err.endswith(f": {IS_MISSING}\n")
    assert run.err.startswith(OWN_INDEX[:15])


def test_an_artifact_that_is_not_declared_is_exit_1(gora: Gora, own: Path) -> None:
    run = gora(
        "web",
        "--digest",
        OWN_INDEX,
        "--head",
        BUILT,
        host=FakeHost(BUILT, repository_id=REPOSITORY_ID),
        images=Images(recorded()),
        cwd=own,
    )
    assert (run.code, run.out) == (1, "")
    assert run.err.startswith("web: the artifact is not declared")


@pytest.mark.parametrize(
    ("given", "message"),
    [
        pytest.param(["GORA", "--digest", OWN_INDEX], "ARTIFACT must be", id="artifact"),
        pytest.param(["gora", "--digest", "sha256:abc"], "--digest must be", id="digest"),
        pytest.param(
            ["gora", "--digest", OWN_INDEX, "--head", "main"], "--head must be", id="head"
        ),
        pytest.param(
            ["gora", "--digest", OWN_INDEX, "--output", "xml"],
            "--output is text or json",
            id="output",
        ),
    ],
)
def test_a_value_outside_its_grammar_is_exit_2_before_any_request(
    gora: Gora, tmp_path: Path, given: list[str], message: str
) -> None:
    gora.nothing_is_read()

    run = gora.real(*given, cwd=tmp_path)

    assert (run.code, run.out) == (2, "")
    assert message in run.err


# --- 3. the domain's predicate ----------------------------------------------------------------
# That it writes nothing and creates no journal:
# tests/integration/test_version_creates_no_journal.py


def test_the_predicate_is_the_domain_s(own: Path) -> None:
    """The predicate the command prints is the one the domain builds for those values."""
    built = summary_domain.predicate(
        project=OWN,
        attester="gora-attest",
        image="ghcr.io/gora-tools/gora",
        digest=OWN_INDEX,
        head=BUILT,
        policy_digest=own_policy_digest(own),
        level=BuildLevel.L3,
        now=NOW,
    )
    assert built.model_dump(mode="json", by_alias=True) == expected_predicate(own)
