"""``gora register --dry-run``: the command, and the registration of GORA's own first live build
(release-model section 11; ADR-018, ADR-023 section 2, ADR-024 section 1).

The command is run on the histories of ``tests/unit/test_registration.py`` with fakes for the code
host, the registry and the verifier, which replace what the CLI module names (TESTING rule 6). The
end-to-end test replaces none of what registration reads but the host and the network: it runs on
GORA's own history up to the commit ``build.yml`` run 46029301799 built, the release files at that
commit, the real index and its eight bundles as the registry served them, and the real Sigstore
adapter with its pinned root.
"""

import ast
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

import gora.transport.cli.commands as commands
from gora.adapters.git import GitRepository
from gora.adapters.git import adapter as git_adapter
from gora.api.schemas import schema
from gora.config.settings import Settings, get_settings
from gora.domain.evidence.provenance import BuildLevel
from gora.domain.release_repository import canonical, v1alpha1
from gora.domain.release_repository.tree import is_layout_path, load_tree
from gora.services import registration
from gora.services.changes import LAYOUT
from gora.services.registration import L9_REVISION, L10_OTHER_DIGEST, NOT_DECLARED, Registration
from gora.transport.cli.commands import app
from tests.integration.test_changes import DIGEST, PROJECT, History, annotated
from tests.integration.test_git_adapter import GIT, REAL_HISTORY, Repo
from tests.integration.test_identifiers_against_git import hermetic_git_env
from tests.registration_fakes import (
    AMD64,
    ARM64,
    FakeHost,
    FakeRegistry,
    Images,
    RefusingVerifier,
    StubEvidence,
    index_bytes,
)
from tests.unit.test_registration import made_history

SENTINEL = "ghs_-fake-sentinel-register-1"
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
    """``gora register`` run in a directory, with what the command reads replaced by fakes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.asked: list[str] = []  # the repositories ``code_host`` was asked to read
        monkeypatch.setenv("GORA_GIT", GIT)
        monkeypatch.setenv("GORA_GITHUB_TOKEN", SENTINEL)
        monkeypatch.setenv("COLUMNS", "1000")  # Typer's error box does not wrap a message

    def __call__(
        self,
        *args: str,
        host: FakeHost,
        images: Images,
        cwd: Path,
        project: str | None = PROJECT,
        verifier: bool = False,
    ) -> Run:
        def fake(repository: str, settings: Settings, **_: object) -> FakeHost:
            self.asked.append(repository)
            return host

        self.monkeypatch.setattr(commands, "code_host", fake)
        self.monkeypatch.setattr(commands, "registry", images)
        if not verifier:
            self.monkeypatch.setattr(commands, "SigstoreVerifier", RefusingVerifier)
        return self.real(*args, cwd=cwd, project=project)

    def real(self, *args: str, cwd: Path, project: str | None = PROJECT) -> Run:
        self.monkeypatch.chdir(cwd)
        get_settings.cache_clear()
        flag = ["-p", project] if project is not None else []
        result = runner.invoke(app, [*flag, "register", *args])
        run = Run(result.exit_code, result.stdout, result.stderr)
        assert SENTINEL not in run.out + run.err + repr(result.exception)  # TESTING: threat 15
        return run

    def nothing_is_read(self) -> None:
        """Replace what the command reads with what fails the test that reaches it."""

        def reached(*_: object, **__: object) -> None:
            raise AssertionError("the command read something")

        self.monkeypatch.setattr(commands, "code_host", reached)
        self.monkeypatch.setattr(commands, "registry", reached)
        self.monkeypatch.setattr(commands, "SigstoreVerifier", reached)


@pytest.fixture
def gora(monkeypatch: pytest.MonkeyPatch) -> Gora:
    return Gora(monkeypatch)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return hermetic_git_env(tmp_path / "home")


@pytest.fixture
def history(tmp_path: Path, env: dict[str, str]) -> History:
    return made_history(tmp_path, env)


@pytest.fixture
def evidence(monkeypatch: pytest.MonkeyPatch) -> StubEvidence:
    stub = StubEvidence()
    monkeypatch.setattr(registration, "verify_candidate", stub)
    return stub


@pytest.fixture
def elsewhere(tmp_path: Path) -> Path:
    """A directory that is no clone: a command that opened one would fail here."""
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    return nowhere


def registry_of(commit: str, digest: str = DIGEST) -> Images:
    return Images(FakeRegistry({digest: index_bytes(commit)}))


def given(digest: str = DIGEST) -> list[str]:
    return ["api", "--digest", digest, "--dry-run"]


def schema_errors(body: object) -> list[str]:
    return [e.message for e in Draft202012Validator(schema("Registration")).iter_errors(body)]


# --- 1. the answer ----------------------------------------------------------------------------


def test_the_text_names_the_artifact_the_tag_the_level_and_the_message_line_by_line(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    c = history.c

    run = gora(*given(), host=FakeHost(c[7]), images=registry_of(c[3]), cwd=history.root)

    assert (run.code, run.err) == (0, "")
    assert run.lines[:4] == [
        "api 0.1.0-rc",
        f"tag:     v0.1.0-rc at {c[3]} (create)",
        "level:   SLSA_BUILD_LEVEL_3",
        "message:",
    ]
    assert (
        run.lines[4:]
        == [
            "  api 0.1.0-rc",
            "",
            f"  Image: ghcr.io/acme/api@{DIGEST}",
            run.lines[7],  # the policy digest, which the unit tests check against the loader
            "",
            "  Features:",
            f"  - the first source {c[3][:12]}",
            "",
            f"  Gora-candidate: api 0.1.0-rc {DIGEST}",
        ]
    )
    assert run.lines[7].startswith("  Policy digest: sha256:")


def test_the_json_body_is_the_model_on_one_line_and_validates_against_the_schema(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    c = history.c

    run = gora(
        *given(),
        "--output",
        "json",
        host=FakeHost(c[7]),
        images=registry_of(c[3]),
        cwd=history.root,
    )

    body = json.loads(run.out)
    assert (run.code, run.err) == (0, "") and run.out.count("\n") == 1
    assert list(body) == [
        "project",
        "artifact",
        "digest",
        "commit",
        "version",
        "tag",
        "outcome",
        "level",
        "message",
        "registered",
    ]
    assert (body["outcome"], body["level"], body["registered"]) == (
        "create",
        "SLSA_BUILD_LEVEL_3",
        None,
    )
    assert schema_errors(body) == []
    assert Registration.model_validate_json(run.out).model_dump_json() + "\n" == run.out


def test_a_registration_that_is_present_and_one_that_follows_a_candidate_validate_too(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    c = history.c
    host = FakeHost(c[7], [annotated("v0.1.0-rc", c[3], "0.1.0-rc")])

    present = gora(
        *given(), "--output", "json", host=host, images=registry_of(c[3]), cwd=history.root
    )
    later = gora(
        *given("sha256:" + "ef" * 32),
        "--output",
        "json",
        host=host,
        images=registry_of(c[5], "sha256:" + "ef" * 32),
        cwd=history.root,
    )

    assert (present.code, later.code) == (0, 0)
    assert json.loads(present.out)["outcome"] == "present"
    assert json.loads(present.out)["level"] is None
    assert json.loads(later.out)["registered"] == {"version": "0.1.0-rc", "commit": c[3]}
    for run in (present, later):
        assert schema_errors(json.loads(run.out)) == []
        assert Registration.model_validate_json(run.out).model_dump_json() + "\n" == run.out
    text_run = gora(*given(), host=host, images=registry_of(c[3]), cwd=history.root)
    assert text_run.code == 0
    assert text_run.lines[:3] == [
        "api 0.1.0-rc",
        f"tag:     v0.1.0-rc at {c[3]} (present)",
        "level:   none",
    ]


def test_the_schema_refuses_what_the_model_would(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    c = history.c
    run = gora(
        *given(),
        "--output",
        "json",
        host=FakeHost(c[7]),
        images=registry_of(c[3]),
        cwd=history.root,
    )
    good = json.loads(run.out)
    assert schema_errors(good) == []  # calibration: each defect below is the only thing wrong
    for defect in (
        {**good, "extra": 1},
        {k: v for k, v in good.items() if k != "level"},
        {**good, "outcome": "created"},
        {**good, "level": "SLSA_BUILD_LEVEL_1"},
        {**good, "digest": "sha256:" + "AB" * 32},
        {**good, "commit": good["commit"][:7]},
        {**good, "version": "0.1.0"},
        {**good, "registered": {}},
    ):
        assert schema_errors(defect) != [], defect
        with pytest.raises(ValueError):
            Registration.model_validate(defect)


# --- 2. the option that is required -----------------------------------------------------------


def test_a_call_without_dry_run_is_a_usage_error_the_parser_raises_and_reads_nothing(
    gora: Gora, elsewhere: Path
) -> None:
    gora.nothing_is_read()

    run = gora.real("api", "--digest", DIGEST, cwd=elsewhere)

    assert run.code == 2 and run.out == ""
    assert "Missing option '--dry-run'" in run.err


def test_the_help_marks_dry_run_as_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "1000")

    helped = runner.invoke(app, ["register", "--help"])

    assert helped.exit_code == 0, helped.output
    (line,) = [line for line in helped.stdout.splitlines() if "--dry-run" in line]
    assert "required" in line


def test_no_branch_of_the_command_is_for_a_call_without_dry_run() -> None:
    """The option has no default, so the parser refuses its absence; a body that read the option
    would be a branch of ``--dry-run`` that is not built (B2b makes it optional)."""
    tree = ast.parse(Path(commands.__file__).read_text(encoding="utf-8"))
    (command,) = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "register_command"
    ]
    assert "dry_run" in [argument.arg for argument in command.args.args]  # calibration
    reads = [
        node
        for statement in command.body
        for node in ast.walk(statement)
        if isinstance(node, ast.Name) and node.id == "dry_run"
    ]
    assert reads == []


# --- 3. the values, checked before anything is read -------------------------------------------


@pytest.mark.parametrize(
    ("args", "message"),
    [
        pytest.param(["API", "--digest", DIGEST, "--dry-run"], "ARTIFACT must be", id="artifact"),
        pytest.param(
            ["api", "--digest", "sha256:abc", "--dry-run"], "--digest must be", id="digest"
        ),
        pytest.param(
            ["api", "--digest", "ab" * 32, "--dry-run"], "--digest must be", id="no-algorithm"
        ),
        pytest.param(
            ["api", "--digest", DIGEST, "--dry-run", "--head", "abc1234"],
            "--head must be",
            id="abbreviated-head",
        ),
        pytest.param(
            ["api", "--digest", DIGEST, "--dry-run", "--head", "main"],
            "--head must be",
            id="branch",
        ),
        pytest.param(
            ["api", "--digest", DIGEST, "--dry-run", "--output", "xml"],
            "--output is text or json",
            id="output",
        ),
    ],
)
def test_a_value_outside_its_grammar_is_a_usage_error_before_a_setting_a_request_or_a_clone(
    gora: Gora, elsewhere: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], message: str
) -> None:
    gora.nothing_is_read()
    monkeypatch.setenv("GORA_GIT", "relative-sentinel-git")  # a setting that is refused

    run = gora.real(*args, cwd=elsewhere)

    assert run.code == 2 and run.out == ""
    assert message in run.err
    assert "GORA_GIT" not in run.err and "relative-sentinel-git" not in run.err
    for value in ("API", "abc1234", "xml"):
        assert f"'{value}'" not in run.err and f'"{value}"' not in run.err


def test_no_project_is_a_usage_error_that_names_both_ways_to_give_one(
    gora: Gora, elsewhere: Path
) -> None:
    gora.nothing_is_read()

    run = gora.real(*given(), cwd=elsewhere, project=None)

    assert run.code == 2 and run.out == ""
    assert "-p/--project" in run.err and "GORA_PROJECT" in run.err


def test_an_invalid_setting_is_a_usage_error_with_its_variable_and_no_value(
    gora: Gora, elsewhere: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gora.nothing_is_read()
    monkeypatch.setenv("GORA_GIT", "relative-sentinel-git")

    run = gora.real(*given(), cwd=elsewhere)

    assert run.code == 2 and run.out == ""
    assert "GORA_GIT: must be an absolute path" in run.err
    assert "relative-sentinel-git" not in run.err


# --- 4. what the command refuses --------------------------------------------------------------


def test_a_refusal_by_a_law_is_exit_1_with_the_law_and_its_reason(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    c = history.c
    host = FakeHost(c[7], [annotated("v0.1.0-rc", c[3], "0.1.0-rc")])
    other = "sha256:" + "ef" * 32

    run = gora(*given(other), host=host, images=registry_of(c[3], other), cwd=history.root)

    assert (run.code, run.out, run.err.splitlines()) == (1, "", [f"L10: {L10_OTHER_DIGEST}"])
    assert evidence.calls == []


def test_an_index_without_its_revision_is_refused_by_l9(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    images = Images(FakeRegistry({DIGEST: index_bytes(None)}))

    run = gora(*given(), host=FakeHost(history.c[7]), images=images, cwd=history.root)

    assert (run.code, run.out, run.err.splitlines()) == (1, "", [f"L9: {L9_REVISION}"])


def test_an_artifact_that_is_not_declared_is_refused_by_name(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    run = gora(
        "web",
        "--digest",
        DIGEST,
        "--dry-run",
        host=FakeHost(history.c[7]),
        images=registry_of(history.c[3]),
        cwd=history.root,
    )

    assert (run.code, run.out, run.err.splitlines()) == (1, "", [f"web: {NOT_DECLARED}"])


def test_an_evidence_error_is_exit_1_with_each_problem_on_its_own_line(
    gora: Gora, history: History
) -> None:
    c = history.c
    index = "sha256:" + "ab" * 32
    registry = FakeRegistry(
        {index: index_bytes(c[3])}, {index: [b"one"], AMD64: [b"two"], ARM64: [b"three"]}
    )

    run = gora(*given(index), host=FakeHost(c[7]), images=Images(registry), cwd=history.root)

    assert run.code == 1 and run.out == ""
    lines = run.err.splitlines()
    assert len(lines) == 11, run.err  # three bundles and eight pieces of the sets
    assert lines[0] == (
        "sha256:abababab.bundle[0]: does not verify against the builders the policy names"
    )
    assert all(line.startswith("sha256:") and ": " in line for line in lines)


def test_an_invalid_release_tree_is_exit_1_with_one_problem_to_a_line(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    broken = history.timeline.commit(
        "fix: break two declarations",
        {
            "artifacts/api/artifact.yaml": history.timeline.files[b"artifacts/api/artifact.yaml"][
                1
            ].replace(b"  stable: false\n", b""),
            "artifacts/web/artifact.yaml": history.timeline.files[b"artifacts/api/artifact.yaml"][
                1
            ].replace(b"name: api", b"name: web")
            + b"extra: 1\n",
        },
    )

    run = gora(*given(), host=FakeHost(broken), images=registry_of(history.c[3]), cwd=history.root)

    assert run.code == 1 and run.out == ""
    lines = run.err.splitlines()
    assert len(lines) == 2, run.err
    assert lines[0].startswith("artifacts/api/artifact.yaml")
    assert lines[1].startswith("artifacts/web/artifact.yaml")


def test_a_failure_of_the_clone_the_registry_or_the_host_is_exit_1_with_the_adapter_s_message(
    gora: Gora, history: History, elsewhere: Path, evidence: StubEvidence
) -> None:
    c = history.c
    nowhere = gora(*given(), host=FakeHost(c[7]), images=registry_of(c[3]), cwd=elsewhere)
    absent = gora(
        *given(),
        host=FakeHost(c[7]),
        images=registry_of(c[3], "sha256:" + "01" * 32),
        cwd=history.root,
    )
    lacking = gora(*given(), host=FakeHost(c[7]), images=registry_of("f" * 40), cwd=history.root)

    assert [run.code for run in (nowhere, absent, lacking)] == [1, 1, 1]
    assert nowhere.err.splitlines() == [
        f"{os.path.realpath(elsewhere)} {git_adapter.NOT_A_REPOSITORY}"
    ]
    assert absent.err.splitlines() == ["the manifest is not in the registry"]
    assert lacking.err.splitlines() == [f"{'f' * 40} {git_adapter.MISSING}"]
    assert (nowhere.out, absent.out, lacking.out) == ("", "", "")


# --- 5. nothing is written --------------------------------------------------------------------


def test_register_creates_no_audit_journal(
    gora: Gora,
    history: History,
    evidence: StubEvidence,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "fresh"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    monkeypatch.delenv("GORA_AUDIT_LOG")
    c = history.c
    host = FakeHost(c[7])

    answered = gora(*given(), host=host, images=registry_of(c[3]), cwd=history.root)
    refused = gora(
        "web",
        "--digest",
        DIGEST,
        "--dry-run",
        host=host,
        images=registry_of(c[3]),
        cwd=history.root,
    )

    assert (answered.code, refused.code) == (0, 1)
    assert list(home.iterdir()) == []

    monkeypatch.setenv("GORA_AUDIT_LOG", str(tmp_path / "never" / "j.jsonl"))
    assert gora(*given(), host=host, images=registry_of(c[3]), cwd=history.root).code == 0
    assert not (tmp_path / "never").exists()


# --- 6. GORA's own first live build, end to end -----------------------------------------------

# GORA's own main from the head of gora-main.bundle up to the commit build.yml run 46029301799
# built, as an incremental bundle that needs that bundle as its prerequisite: the history the
# release files and the first candidate are read from. Recorded once with
# record_history_bundle.py; the test clones the first bundle and fetches this one into the clone.
BUILT_HISTORY = (
    Path(__file__).resolve().parents[1] / "fixtures" / "git" / "gora-main-b7381742.bundle"
)
BUILT = "b7381742aef72c1d22d9a00bfd62c014f22b38f3"
OWN = "github.com/gora-tools/gora"
OWN_INDEX = "sha256:2001a74729cdbfcde78bc50c216cce4783966fa56f618416ee8fb0770389c7d7"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture(scope="module")
def own(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """GORA's own ``main`` up to the commit of the first live build, cloned whole."""
    root = tmp_path_factory.mktemp("own") / "gora"
    env = hermetic_git_env(root.parent / "home")
    subprocess.run(
        [GIT, "clone", "-q", "--no-checkout", str(REAL_HISTORY), str(root)],
        env=env,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        [
            GIT,
            "fetch",
            "-q",
            "--update-head-ok",
            str(BUILT_HISTORY),
            "+refs/heads/main:refs/heads/main",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        check=True,
    )
    repo = Repo(root, env, init=False)
    assert repo.git("rev-parse", "refs/heads/main").decode().strip() == BUILT  # calibration
    return root


def recorded() -> FakeRegistry:
    """The registry as recorded: the index and its two bundles, and the six of its platform
    manifests (``tests/fixtures/evidence/README.md``)."""
    ghcr, evidence = FIXTURES / "registry" / "ghcr", FIXTURES / "evidence"
    amd64 = "sha256:70287dfb8128158ace293fa9341af2b216a21193fe3215bbe289424ae61cb7f6"
    arm64 = "sha256:92b117f166ad8b0afe37cda790f80dcf421e0e3b50bdab4e6511ba663e1b7ff8"

    def bundles(platform: str) -> list[bytes]:
        kinds = ("signature", "provenance", "sbom")
        return [(evidence / f"manifest-{platform}-{kind}.json").read_bytes() for kind in kinds]

    return FakeRegistry(
        {OWN_INDEX: (ghcr / "index.json").read_bytes()},
        {
            OWN_INDEX: [
                (ghcr / "bundle-1.json").read_bytes(),
                (ghcr / "bundle-2.json").read_bytes(),
            ],
            amd64: bundles("amd64"),
            arm64: bundles("arm64"),
        },
    )


def test_gora_s_first_live_build_registers_at_its_initial_version_with_its_message(
    gora: Gora, own: Path
) -> None:
    # What the files of that commit say, read as the command reads them: the version is not a
    # second literal, and the policy digest is the one of the two documents as loaded.
    entries = GitRepository(own, git=GIT).entries(BUILT, LAYOUT)
    tree = load_tree([e for e in entries if is_layout_path(e.path)], release_repository=OWN)
    declared = tree.artifacts["gora"]
    assert isinstance(declared.model, v1alpha1.Artifact)
    version = declared.model.spec.initial_version
    policy = canonical.policy_digest(tree.policy.document, declared.document)
    host = FakeHost(BUILT, repository_id="1205220004")  # a host that holds no rc tag
    images = Images(recorded())

    run = gora(
        "gora",
        "--digest",
        OWN_INDEX,
        "--dry-run",
        "--output",
        "json",
        host=host,
        images=images,
        cwd=own,
        project=OWN,
        verifier=True,  # the real SigstoreVerifier, with its pinned root
    )

    assert (run.code, run.err) == (0, ""), run.err
    expected = (
        f"gora {version}\n"
        "\n"
        f"Image: ghcr.io/gora-tools/gora@{OWN_INDEX}\n"
        f"Policy digest: {policy}\n"
        "\n"
        "Other changes:\n"
        "- build, sign and attest the candidate on push to main (#186) (build) b7381742aef7\n"
        "\n"
        f"Gora-candidate: gora {version} {OWN_INDEX}\n"
    )
    assert Registration.model_validate_json(run.out) == Registration(
        project=OWN,
        artifact="gora",
        digest=OWN_INDEX,
        commit=BUILT,
        version=version,
        tag=f"v{version}",
        outcome="create",
        level=BuildLevel.L3,
        message=expected,
        registered=None,
    )
    assert schema_errors(json.loads(run.out)) == []
    assert gora.asked == [OWN] and images.asked == ["ghcr.io/gora-tools/gora"]
    assert "repository_id" in host.calls
    assert not any(call.startswith("tag ") for call in host.calls)  # no tag to read: none held
