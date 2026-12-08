"""``gora register``: the command, with and without ``--dry-run``, and the registration of GORA's
own first live build (release-model section 11; ADR-017, ADR-018, ADR-023 sections 2 and 7,
ADR-024 section 1).

The command is run on the histories of ``tests/unit/test_registration.py`` with fakes for the code
host, the registry, the verifier, the writer and the registry tagger, which replace what the CLI
module names (TESTING rule 6; the real factory of the tagger still checks its token); where the
writer's events matter, the real GitHub writer runs on a fake transport (``FakeGitHub``). The
journal is the real one, at the path the isolation fixture gives ``GORA_AUDIT_LOG``. The
end-to-end test replaces none of what registration reads but the host and the network: it runs
on GORA's own history up to the commit ``build.yml`` run 46029301799 built, the release files at
that commit, the real index and its eight bundles as the registry served them, and the real
Sigstore adapter with its pinned root; its write goes to a fake writer and a fake tagger, which
receive both tags.
"""

import json
import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx2
import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

import gora.transport.cli.commands as commands
from gora.adapters import code_hosts, registries
from gora.adapters.git import GitRepository
from gora.adapters.git import adapter as git_adapter
from gora.adapters.github._http import NOT_INSTALLATION
from gora.adapters.registries import NO_REGISTRY_TOKEN
from gora.adapters.sigstore import SigstoreVerifier
from gora.api.schemas import schema
from gora.audit.logger import AuditLogger
from gora.audit.sink import NON_BLOCKING
from gora.config.settings import Settings, get_settings
from gora.domain.evidence import summary as summary_domain
from gora.domain.evidence.provenance import BuildLevel
from gora.domain.release.tags import rc_tag_message
from gora.domain.release_repository import canonical, v1alpha1
from gora.domain.release_repository.tree import is_layout_path, load_tree
from gora.services import registration
from gora.services.changes import LAYOUT
from gora.services.ports.bundle_verifier import Signed
from gora.services.ports.tag_writer import TagWriter
from gora.services.registration import (
    L9_REVISION,
    L10_OTHER_DIGEST,
    L10_TAG_FOUND,
    NOT_DECLARED,
    NOT_SELF_RECORDED,
    Registration,
)
from gora.transport.cli.commands import NOT_A_LOGIN, app
from tests.audit_fakes import fail_writes, journal_events, mock_transport
from tests.integration.test_changes import DIGEST, PROJECT, History, annotated
from tests.integration.test_git_adapter import GIT, REAL_HISTORY, Repo
from tests.integration.test_identifiers_against_git import hermetic_git_env
from tests.registration_fakes import (
    AMD64,
    ARM64,
    AttesterVerifier,
    FakeHost,
    FakeRegistry,
    FakeTagger,
    FakeWriter,
    Images,
    RefusingVerifier,
    StubEvidence,
    attester_certificate,
    index_bytes,
    summary_statement,
)
from tests.unit.test_registration import made_history

SENTINEL = "ghs_-fake-sentinel-register-1"
runner = CliRunner()
# The tag object GitHub makes, by its object name.
TAG_OBJECT = "7a" * 20


class FakeGitHub:
    """GitHub as the writer reaches it: the tags it holds, each a lightweight ref to a commit, and
    the tag object and the ref it makes, which it holds from then on. Every request is kept."""

    def __init__(self, held: Mapping[str, str] | None = None) -> None:
        self.held = dict(held or {})
        self.requests: list[str] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path, method = request.url.path, request.method
        self.requests.append(f"{method} {path}")
        body = json.loads(request.content) if request.content else {}
        if method == "GET" and "/git/matching-refs/tags/" in path:
            asked = "refs/tags/" + path.partition("/git/matching-refs/tags/")[2]
            refs = [f"refs/tags/{name}" for name in self.held]
            return httpx2.Response(200, json=[{"ref": r} for r in refs if r.startswith(asked)])
        if method == "GET" and "/git/ref/tags/" in path:
            name = path.partition("/git/ref/tags/")[2]
            target = {"type": "commit", "sha": self.held[name]}
            return httpx2.Response(200, json={"ref": f"refs/tags/{name}", "object": target})
        if method == "POST" and path.endswith("/git/tags"):
            return httpx2.Response(
                201,
                json={
                    "sha": TAG_OBJECT,
                    "tag": body["tag"],
                    "message": body["message"],
                    "object": {"type": "commit", "sha": body["object"]},
                },
            )
        if method == "POST" and path.endswith("/git/refs"):
            return httpx2.Response(
                201, json={"ref": body["ref"], "object": {"type": "tag", "sha": body["sha"]}}
            )
        return httpx2.Response(500, json={"message": f"unexpected {method} {path}"})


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
        self.writers: list[str] = []  # the repositories ``tag_writer`` was asked to write to
        self.audits: list[AuditLogger] = []  # the audit logger each writer was given
        self.tagger: FakeTagger | None = None  # the registry tagger of the last run that wrote
        monkeypatch.setenv("GORA_GIT", GIT)
        monkeypatch.setenv("GORA_GITHUB_TOKEN", SENTINEL)
        monkeypatch.setenv("GORA_REGISTRY_TOKEN", SENTINEL)
        monkeypatch.setenv("COLUMNS", "1000")  # Typer's error box does not wrap a message

    def __call__(
        self,
        *args: str,
        host: FakeHost,
        images: Images,
        cwd: Path,
        project: str | None = PROJECT,
        verifier: bool = False,
        writer: FakeWriter | FakeGitHub | None = None,
        tagger: FakeTagger | None = None,
    ) -> Run:
        """``writer`` is a fake writer, or a fake GitHub the real writer is built on; with none,
        a command that builds a writer, or a registry tagger, fails the test. ``tagger`` is the
        registry tagger, a new ``FakeTagger`` by default; the real factory runs first, so the
        token it reads is checked as the command checks it."""

        def fake(repository: str, settings: Settings, **_: object) -> FakeHost:
            self.asked.append(repository)
            return host

        real = code_hosts.tag_writer

        def writes(
            repository: str, settings: Settings, *, audit: AuditLogger, **_: object
        ) -> TagWriter:
            self.writers.append(repository)
            self.audits.append(audit)
            if isinstance(writer, FakeGitHub):
                return real(repository, settings, audit=audit, transport=mock_transport(writer))
            if writer is None:
                raise AssertionError("the command built a writer")
            return writer

        self.tagger = tagger if tagger is not None else FakeTagger()

        def taggers(settings: Settings, *, audit: AuditLogger, **_: object) -> FakeTagger:
            if writer is None:
                raise AssertionError("the command built a registry tagger")
            registries.registry_tagger(settings, audit=audit)  # the real check of the token
            assert self.tagger is not None
            return self.tagger

        self.monkeypatch.setattr(commands, "code_host", fake)
        self.monkeypatch.setattr(commands, "tag_writer", writes)
        self.monkeypatch.setattr(commands, "registry_tagger", taggers)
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
        self.monkeypatch.setattr(commands, "tag_writer", reached)
        self.monkeypatch.setattr(commands, "registry_tagger", reached)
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
    """The arguments of a dry run."""
    return ["api", "--digest", digest, "--dry-run"]


def writing(digest: str = DIGEST) -> list[str]:
    """The arguments of a registration that writes."""
    return ["api", "--digest", digest]


def journal() -> Path:
    """The journal the isolation fixture points ``GORA_AUDIT_LOG`` at."""
    return Path(os.environ["GORA_AUDIT_LOG"])


def actions() -> list[str]:
    """The action of every event in the journal, in order; none when there is no file."""
    return [str(e["action"]) for e in journal_events(journal())] if journal().exists() else []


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


# --- 2. the option that makes a dry run -------------------------------------------------------


def test_the_help_shows_dry_run_as_an_option_that_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "1000")

    helped = runner.invoke(app, ["register", "--help"])

    assert helped.exit_code == 0, helped.output
    # The option's own line: the command's help names the option too.
    (line,) = [line for line in helped.stdout.splitlines() if "--dry-run  " in line]
    assert "required" not in line and "write nothing" in line


def test_a_dry_run_builds_no_writer_and_attaches_no_journal(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    """``Gora`` fails a command that builds a writer when none is given; the journal's file is
    the one a write would open."""
    c = history.c

    run = gora(*given(), host=FakeHost(c[7]), images=registry_of(c[3]), cwd=history.root)

    assert run.code == 0 and "(create)" in run.lines[1]
    assert gora.writers == [] and not journal().exists()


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
        "sha256:abababab.bundle[0]: does not verify against the builders or the attesters the "
        "policy names"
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


# --- 6. the write -----------------------------------------------------------------------------


def test_the_write_makes_the_planned_tag_answers_registered_and_journals_it_in_order(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    c = history.c
    planned = gora(
        *given(),
        "--output",
        "json",
        host=FakeHost(c[7]),
        images=registry_of(c[3]),
        cwd=history.root,
    )
    github = FakeGitHub()

    run = gora(
        *writing(),
        "--output",
        "json",
        host=FakeHost(c[7]),
        images=registry_of(c[3]),
        cwd=history.root,
        writer=github,
    )

    assert (run.code, run.err) == (0, ""), run.err
    plan, body = json.loads(planned.out), json.loads(run.out)
    assert body == {**plan, "outcome": "registered"}
    assert schema_errors(body) == []
    assert Registration.model_validate_json(run.out).model_dump_json() + "\n" == run.out
    assert gora.writers == [PROJECT]
    assert github.requests == [
        "GET /repos/acme/mono/git/matching-refs/tags/v",
        "POST /repos/acme/mono/git/tags",
        "POST /repos/acme/mono/git/refs",
    ]
    events = journal_events(journal())
    assert [e["action"] for e in events] == [
        "github.create_tag_object",
        "github.create_tag",
        "registration",
    ]
    assert {e["actor"] for e in events} == {"cli"}
    assert events[1]["details"] == {
        "repo": "acme/mono",
        "name": "v0.1.0-rc",
        "commit": c[3],
        "outcome": "created",
        "object": TAG_OBJECT,
    }
    assert events[2]["details"] == {
        "artifact": "api",
        "version": "0.1.0-rc",
        "tag": "v0.1.0-rc",
        "commit": c[3],
        "digest": DIGEST,
        "level": "SLSA_BUILD_LEVEL_3",
        "outcome": "registered",
    }


def test_the_text_of_a_write_names_the_outcome_registered(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    c = history.c
    writer = FakeWriter()

    run = gora(
        *writing(), host=FakeHost(c[7]), images=registry_of(c[3]), cwd=history.root, writer=writer
    )

    assert (run.code, run.err) == (0, "")
    assert run.lines[1] == f"tag:     v0.1.0-rc at {c[3]} (registered)"
    ((tag, commit, message),) = writer.asked
    assert (tag, commit) == ("v0.1.0-rc", c[3])
    assert [f"  {line}" if line else "" for line in message.removesuffix("\n").split("\n")] == (
        run.lines[4:]
    )


def test_the_newest_candidates_own_commit_is_present_calls_no_writer_and_records_nothing(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    c = history.c
    host = FakeHost(c[7], [annotated("v0.1.0-rc", c[3], "0.1.0-rc")])
    writer = FakeWriter()

    run = gora(*writing(), host=host, images=registry_of(c[3]), cwd=history.root, writer=writer)

    assert run.code == 0 and "(present)" in run.lines[1]
    assert writer.asked == [] and actions() == []


def test_a_tag_found_with_another_commit_is_refused_by_l10_and_records_no_registration(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    """The real writer finds the tag of the computed version, a lightweight tag on another
    commit: it never moves it, and records the refusal; the registration records nothing."""
    c = history.c
    github = FakeGitHub({"v0.1.0-rc": c[5]})
    host = FakeHost(c[7])  # its listing, read before, held no such tag

    run = gora(*writing(), host=host, images=registry_of(c[3]), cwd=history.root, writer=github)

    assert (run.code, run.out, run.err.splitlines()) == (1, "", [f"L10: {L10_TAG_FOUND}"])
    assert not any(request.startswith("POST") for request in github.requests)
    (event,) = journal_events(journal())
    assert event["action"] == "github.create_tag"
    assert isinstance(event["details"], dict) and event["details"]["outcome"] == "refused"


def test_a_message_that_does_not_record_its_candidate_is_refused_and_never_written(
    gora: Gora, history: History, evidence: StubEvidence, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The self-check, with the message builder replaced by one that drops the trailer."""

    def builder(*args: object, **given: str) -> str:
        message = rc_tag_message(*args, **given)  # type: ignore[arg-type]
        return message.removesuffix("\n").rpartition("\n")[0] + "\n"

    monkeypatch.setattr(registration, "rc_tag_message", builder)
    c = history.c
    writer = FakeWriter()

    run = gora(
        *writing(), host=FakeHost(c[7]), images=registry_of(c[3]), cwd=history.root, writer=writer
    )

    assert (run.code, run.out, run.err.splitlines()) == (1, "", [f"api: {NOT_SELF_RECORDED}"])
    assert writer.asked == [] and actions() == []
    assert gora.tagger is not None and gora.tagger.asked == []


# --- 6b. the registry tag ---------------------------------------------------------------------


def test_the_write_makes_the_rc_tag_and_then_the_registry_tag_of_the_version(
    gora: Gora, history: History, evidence: StubEvidence
) -> None:
    c = history.c
    order: list[str] = []
    writer, tagger = FakeWriter(order=order), FakeTagger(order=order)

    run = gora(
        *writing(),
        host=FakeHost(c[7]),
        images=registry_of(c[3]),
        cwd=history.root,
        writer=writer,
        tagger=tagger,
    )

    assert (run.code, run.err) == (0, ""), run.err
    assert order == ["git v0.1.0-rc", "registry 0.1.0-rc"]
    assert tagger.images == ["ghcr.io/acme/api"] and tagger.made == [(DIGEST, "0.1.0-rc")]


@pytest.mark.parametrize(
    ("token", "message"),
    [
        pytest.param(None, NO_REGISTRY_TOKEN, id="missing"),
        pytest.param("", NO_REGISTRY_TOKEN, id="empty"),
        pytest.param("ghp_-fake-register-2", NOT_INSTALLATION, id="classic"),
        pytest.param("github_pat_-fake-register-2", NOT_INSTALLATION, id="fine-grained"),
    ],
)
def test_a_missing_or_a_person_s_registry_token_is_a_usage_error_before_anything_is_read(
    gora: Gora,
    history: History,
    evidence: StubEvidence,
    monkeypatch: pytest.MonkeyPatch,
    token: str | None,
    message: str,
) -> None:
    if token is None:
        monkeypatch.delenv("GORA_REGISTRY_TOKEN")
    else:
        monkeypatch.setenv("GORA_REGISTRY_TOKEN", token)
    c = history.c
    host, images, writer = FakeHost(c[7]), registry_of(c[3]), FakeWriter()

    run = gora(*writing(), host=host, images=images, cwd=history.root, writer=writer)

    assert run.code == 2 and run.out == ""
    assert message in run.err
    assert host.calls == [] and images.asked == [] and writer.asked == []
    if token:
        assert token not in run.err
    assert actions() == []


def test_a_failed_registry_tag_is_exit_1_and_says_the_rc_tag_is_made(
    gora: Gora, history: History, evidence: StubEvidence, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The journal fails too: its report says the rc tag is made and the registry tag is not,
    never that the registration did not complete."""
    c = history.c
    fail_writes(monkeypatch)
    failure = "PUT /v2/acme/api/manifests/0.1.0-rc -> 503"
    writer = FakeWriter()

    run = gora(
        *writing(),
        host=FakeHost(c[7]),
        images=registry_of(c[3]),
        cwd=history.root,
        writer=writer,
        tagger=FakeTagger(fails=failure),
    )

    assert run.code == 1 and run.out == ""
    lines = run.err.splitlines()
    assert lines[:2] == [
        "api: the rc tag v0.1.0-rc is made, and the registry tag 0.1.0-rc is not: "
        f"{failure}; the registration asked again completes it",
        "the rc tag is made and the registry tag is not; "
        "1 events were not recorded in the audit journal",
    ]
    assert "did not complete" not in run.err
    assert [t.name for t in writer.made] == ["v0.1.0-rc"]
    (missed,) = [json.loads(line) for line in lines[2:]]
    assert missed["action"] == "registration"


# --- 7. the journal first ---------------------------------------------------------------------


def test_a_journal_that_cannot_be_opened_is_exit_1_and_nothing_is_read_or_written(
    gora: Gora, elsewhere: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gora.nothing_is_read()
    blocker = tmp_path / "a-file"
    blocker.write_text("not a directory\n")
    monkeypatch.setenv("GORA_AUDIT_LOG", str(blocker / "audit.jsonl"))

    run = gora.real(*writing(), cwd=elsewhere)

    assert run.code == 1 and run.out == ""
    assert run.err.startswith("the audit journal cannot be used, and nothing is written: ")


def test_a_journal_is_attached_before_the_values_are_checked(gora: Gora, elsewhere: Path) -> None:
    """A value outside its grammar is still a usage error, after the journal is opened: the
    journal comes before anything else the command does (ADR-017, failure policy rule 1)."""
    gora.nothing_is_read()

    run = gora.real("API", "--digest", DIGEST, cwd=elsewhere)

    assert run.code == 2 and "ARTIFACT must be" in run.err
    assert journal().exists() and journal().read_bytes() == b""


def test_a_journal_location_the_environment_gives_wrongly_is_a_usage_error(
    gora: Gora, elsewhere: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gora.nothing_is_read()
    monkeypatch.setenv("GORA_AUDIT_LOG", "relative/audit.jsonl")

    run = gora.real(*writing(), cwd=elsewhere)

    assert run.code == 2 and run.out == ""
    assert "GORA_AUDIT_LOG must be an absolute path" in run.err


def test_a_stream_that_is_not_usable_is_exit_1_and_nothing_is_read_or_written(
    gora: Gora, elsewhere: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``GORA_AUDIT_LOG=-`` on a standard error that is non-blocking: the real check refuses it.
    File descriptor 2 is the process's, here pytest's capture; its flag is put back after."""
    gora.nothing_is_read()
    monkeypatch.setenv("GORA_AUDIT_LOG", "-")
    blocking = os.get_blocking(2)
    os.set_blocking(2, False)
    try:
        run = gora.real(*writing(), cwd=elsewhere)
    finally:
        os.set_blocking(2, blocking)

    assert run.code == 1 and run.out == ""
    assert NON_BLOCKING in run.err


# --- 8. an incomplete audit -------------------------------------------------------------------


def test_events_the_journal_could_not_write_after_the_write_are_printed_and_exit_3(
    gora: Gora, history: History, evidence: StubEvidence, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = history.c
    fail_writes(monkeypatch)

    run = gora(
        *writing(),
        "--output",
        "json",
        host=FakeHost(c[7]),
        images=registry_of(c[3]),
        cwd=history.root,
        writer=FakeGitHub(),
    )

    assert run.code == 3
    assert json.loads(run.out)["outcome"] == "registered"  # the answer, as on exit 0
    lines = run.err.splitlines()
    assert lines[0] == (
        "the registration completed; 3 events were not recorded in the audit journal"
    )
    assert [json.loads(line)["action"] for line in lines[1:]] == [
        "github.create_tag_object",
        "github.create_tag",
        "registration",
    ]
    assert journal().read_bytes() == b""


def test_a_refusal_with_a_broken_journal_stays_exit_1_and_prints_what_was_missed(
    gora: Gora, history: History, evidence: StubEvidence, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = history.c
    fail_writes(monkeypatch)

    run = gora(
        *writing(),
        host=FakeHost(c[7]),
        images=registry_of(c[3]),
        cwd=history.root,
        writer=FakeGitHub({"v0.1.0-rc": c[5]}),
    )

    assert run.code == 1 and run.out == ""
    lines = run.err.splitlines()
    assert lines[:2] == [
        f"L10: {L10_TAG_FOUND}",
        "the registration did not complete; 1 events were not recorded in the audit journal",
    ]
    (missed,) = [json.loads(line) for line in lines[2:]]
    assert (missed["action"], missed["details"]["outcome"]) == ("github.create_tag", "refused")


# --- 9. who asked -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("environment", "expected"),
    [
        pytest.param({}, "cli", id="a-terminal"),
        pytest.param({"GITHUB_TRIGGERING_ACTOR": "octo-cat"}, "cli", id="outside-actions"),
        pytest.param({"GITHUB_ACTIONS": "false", "GITHUB_TRIGGERING_ACTOR": "x"}, "cli", id="no"),
        pytest.param(
            {"GITHUB_ACTIONS": "true", "GITHUB_TRIGGERING_ACTOR": "octo-cat"},
            "github:octo-cat",
            id="a-person-in-actions",
        ),
        pytest.param(
            {"GITHUB_ACTIONS": "true", "GITHUB_TRIGGERING_ACTOR": "gora-release[bot]"},
            "github:gora-release[bot]",
            id="an-app-in-actions",
        ),
    ],
)
def test_the_actor_is_the_transport_s(
    gora: Gora,
    history: History,
    evidence: StubEvidence,
    monkeypatch: pytest.MonkeyPatch,
    environment: dict[str, str],
    expected: str,
) -> None:
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    c = history.c

    run = gora(
        *writing(),
        host=FakeHost(c[7]),
        images=registry_of(c[3]),
        cwd=history.root,
        writer=FakeGitHub(),
    )

    assert run.code == 0, run.err
    assert {e["actor"] for e in journal_events(journal())} == {expected}


@pytest.mark.parametrize(
    "login",
    [
        "",
        "-octo",
        "octo-",
        "octo--cat",
        "octo_cat",
        "octo cat",
        "a" * 40,
        "octo[bot]x",
        "[bot]",
        "octo" + chr(0x212A),  # KELVIN SIGN, which lowers to an ASCII k
        "octo\n",
    ],
)
def test_a_triggering_actor_that_is_not_a_login_refuses_before_anything_is_read_or_written(
    gora: Gora, elsewhere: Path, monkeypatch: pytest.MonkeyPatch, login: str
) -> None:
    gora.nothing_is_read()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_TRIGGERING_ACTOR", login)

    run = gora.real(*writing(), cwd=elsewhere)

    assert (run.code, run.out, run.err.splitlines()) == (1, "", [NOT_A_LOGIN])
    assert journal().read_bytes() == b""


def test_a_login_of_39_characters_is_one() -> None:
    """Calibration of the case of 40 above: the longest login, and a bot's, pass."""
    longest = "a" + "-b" * 19
    assert len(longest) == 39
    for login in (longest, f"{longest}[bot]", "a", "A1-b2"):
        assert commands.actor({"GITHUB_ACTIONS": "true", "GITHUB_TRIGGERING_ACTOR": login}) == (
            f"github:{login}"
        )


# --- 10. GORA's own first live build, end to end ----------------------------------------------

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
    return own_clone(tmp_path_factory.mktemp("own"))


def own_clone(parent: Path) -> Path:
    """GORA's own ``main`` up to the commit of the first live build, cloned whole into
    ``parent``; ``tests/integration/test_summary.py`` reads it too."""
    root = parent / "gora"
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
        "- build: build, sign and attest the candidate on push to main (#186) b7381742aef7\n"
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

    # The write of the same registration: the writer receives exactly the tag, the commit and
    # the message the dry run answered, and the answer is the dry run's, registered.
    planned = Registration.model_validate_json(run.out)
    writer = FakeWriter()
    written = gora(
        "gora",
        "--digest",
        OWN_INDEX,
        "--output",
        "json",
        host=FakeHost(BUILT, repository_id="1205220004"),
        images=Images(recorded()),
        cwd=own,
        project=OWN,
        verifier=True,
        writer=writer,
    )

    assert (written.code, written.err) == (0, ""), written.err
    assert writer.asked == [(planned.tag, planned.commit, planned.message)]
    assert Registration.model_validate_json(written.out) == planned.model_copy(
        update={"outcome": "registered"}
    )
    assert gora.writers == [OWN]
    assert actions() == ["registration"]  # the fake writer and tagger record nothing of their own
    # Both tags: the registry tag of the version on the digest the build made.
    assert gora.tagger is not None
    assert gora.tagger.images == ["ghcr.io/gora-tools/gora"]
    assert gora.tagger.made == [(OWN_INDEX, version)]


OWN_ATTESTER = v1alpha1.IdentitySigner.model_validate(
    {
        "issuer": "https://token.actions.githubusercontent.com",
        "identity": "https://github.com/gora-tools/gora/.github/workflows/attest.yml@refs/heads/main",
    }
)
SUMMARY_BUNDLE = b"a summary bundle the fake verifier knows"


def with_summary(monkeypatch: pytest.MonkeyPatch, policy: str) -> Images:
    """The recorded registry with a summary of ``gora-attest`` on the index, and the command's
    verifier the real one with the summary's bundle answered for the attester."""
    predicate = summary_domain.predicate(
        project=OWN,
        attester="gora-attest",
        image="ghcr.io/gora-tools/gora",
        digest=OWN_INDEX,
        head=BUILT,
        policy_digest=policy,
        level=BuildLevel.L3,
        now=datetime(2026, 11, 30, 12, 0, tzinfo=UTC),
    )
    signed = Signed(
        payload=summary_statement(OWN_INDEX, predicate.model_dump(mode="json", by_alias=True)),
        certificate=attester_certificate(OWN_ATTESTER, "1205220004"),
    )
    monkeypatch.setattr(
        commands,
        "SigstoreVerifier",
        lambda: AttesterVerifier(OWN_ATTESTER, {SUMMARY_BUNDLE: signed}, inner=SigstoreVerifier()),
    )
    registry = recorded()
    registry.attached[OWN_INDEX] = (*registry.attached[OWN_INDEX], SUMMARY_BUNDLE)
    return Images(registry)


def test_a_digest_whose_index_carries_the_attester_s_summary_registers_as_before(
    gora: Gora, own: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A registration of a digest whose commit has no rc tag yet, and whose index already
    carries a summary of GORA's attester: the evidence check leaves the summary out of the set,
    and both the dry run and the write register it at Build L3."""
    entries = GitRepository(own, git=GIT).entries(BUILT, LAYOUT)
    tree = load_tree([e for e in entries if is_layout_path(e.path)], release_repository=OWN)
    declared = tree.artifacts["gora"]
    assert isinstance(declared.model, v1alpha1.Artifact)
    version = declared.model.spec.initial_version
    policy = canonical.policy_digest(tree.policy.document, declared.document)

    planned = gora(
        "gora",
        "--digest",
        OWN_INDEX,
        "--dry-run",
        "--output",
        "json",
        host=FakeHost(BUILT, repository_id="1205220004"),  # a host that holds no rc tag
        images=with_summary(monkeypatch, policy),
        cwd=own,
        project=OWN,
        verifier=True,  # the patched verifier stays
    )

    assert (planned.code, planned.err) == (0, ""), planned.err
    plan = Registration.model_validate_json(planned.out)
    assert (plan.outcome, plan.level, plan.version) == ("create", BuildLevel.L3, version)

    writer = FakeWriter()
    written = gora(
        "gora",
        "--digest",
        OWN_INDEX,
        "--output",
        "json",
        host=FakeHost(BUILT, repository_id="1205220004"),
        images=with_summary(monkeypatch, policy),
        cwd=own,
        project=OWN,
        verifier=True,
        writer=writer,
    )

    assert (written.code, written.err) == (0, ""), written.err
    assert writer.asked == [(plan.tag, plan.commit, plan.message)]
    assert Registration.model_validate_json(written.out).outcome == "registered"
