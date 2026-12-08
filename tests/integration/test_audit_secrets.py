"""No secret reaches the audit journal (ADR-0017), by name and by value.

Two guards, because each misses what the other catches. A *name* guard fails when an event
carries a field called token, secret, password or key, at any depth, whatever its value:
it stops the next field before it holds anything. A *value* guard sets every GORA token and
secret to a sentinel, runs every operation an adapter audits, and fails when a sentinel
appears in the journal or in the events the journal missed and kept in ``unrecorded`` (what
a command prints when the journal fails): it stops a secret that arrives under an innocent
name.

Both run the real adapters against fake GitHub, Slack and GHCR transports, so the events they
inspect are the ones production writes; the GHCR tagger's ``ghcr.tag`` is sampled for
``created``, ``refused`` and ``failed``, with the GitHub adapter's sentinel as its token. The
event ``registration`` is sampled by a real run of ``gora register``: its journal, its actor, its
writer factory, its tagger factory, which reads ``GORA_REGISTRY_TOKEN``, and the service's
self-check, write and event are the real ones, and the tag goes through the real GitHub writer
on the same fake transport. Only the plan, which reads a git clone, is stood in by a
registration of outcome ``create``, with no registry tag: a module that runs git is one the
image's test stage must run (``tests/unit/test_build_pins.py``), and the plan's reads are
``tests/integration/test_register.py``'s. Each guard is shown to fail in the calibration tests
at the end, and the event types are taken from the source, so a new one cannot be left
unsampled.
"""

import ast
import base64
import contextlib
import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

import gora
import gora.transport.cli.commands as commands
from gora.adapters.ghcr import GhcrTagger
from gora.adapters.github import GitHubAdapter
from gora.audit.logger import AuditLogger
from gora.audit.sink import Attached, attach, resolve_journal
from gora.config.settings import Settings
from gora.domain.evidence.provenance import BuildLevel
from gora.domain.notification import Notification, Span
from gora.domain.release import holding
from gora.services import registration
from gora.services.ports.registry import RegistryError, RegistryTagMovedError
from gora.services.ports.tag_writer import TagWriter
from gora.services.reconcile import record_holding, record_merge
from gora.transport.cli.commands import app
from tests.audit_fakes import BASE_SHA, Remote, fail_writes, journal_events
from tests.integration.test_changes import DIGEST, PROJECT
from tests.registration_fakes import FakeHost
from tests.unit.test_registry import INDEX, INDEX_BYTES, PUSH_SERVED, VERSION, Ghcr
from tests.unit.test_registry import PATH as REGISTRY_PATH

SECRET_NAME = re.compile(r"token|secret|password|key", re.IGNORECASE)

# GORA reads no GitHub token from the environment: the adapter is given one by its caller, and it
# takes only an installation token (``ghs_``, a ``-`` after it so that no scan reads a token).
GITHUB_SENTINEL = "ghs_-fake-sentinel-audit-1"

NOTIFICATION = Notification(
    summary=(Span("Promoted ", "word"), Span("1.0.0", "value")),
    detail=(Span("Digest: ", "word"), Span("sha256:abc", "digest")),
)


def event_types_in_source() -> set[str]:
    """Every action string passed to ``.record(...)`` anywhere under ``src/gora``."""
    actions: set[str] = set()
    for path in Path(gora.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "record"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                actions.add(node.args[0].value)
    return actions


def secret_field_names(value: object, where: str = "") -> list[str]:
    """Paths of every field name, at any depth, that looks like a secret."""
    found: list[str] = []
    if isinstance(value, dict):
        for name, inner in value.items():
            here = f"{where}.{name}" if where else str(name)
            if SECRET_NAME.search(str(name)):
                found.append(here)
            found += secret_field_names(inner, here)
    elif isinstance(value, list):
        for index, inner in enumerate(value):
            found += secret_field_names(inner, f"{where}[{index}]")
    return found


def secret_variables() -> dict[str, str]:
    """Every GORA_*TOKEN and GORA_*SECRET Settings reads, each with its own fake value."""
    names = [
        f"GORA_{field.upper()}"
        for field in Settings.model_fields
        if field.endswith(("token", "secret"))
    ]
    return {name: f"fake-sentinel-{i:04d}-{name.lower()}" for i, name in enumerate(sorted(names))}


def leaks(sentinels: dict[str, str], *haystacks: bytes) -> list[str]:
    """The variables whose sentinel appears in any of the haystacks."""
    return [
        name
        for name, value in sentinels.items()
        if any(value.encode() in haystack for haystack in haystacks)
    ]


@pytest.fixture
def sentinels(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    values = secret_variables()
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return values


@pytest.fixture
def remote(monkeypatch: pytest.MonkeyPatch) -> Remote:
    return Remote(monkeypatch)


@pytest.fixture
def journal() -> Iterator[Attached]:
    """The sink attached to ``gora.audit``, writing where the isolation fixture points it."""
    attached = attach(resolve_journal(os.environ))
    yield attached
    attached.detach()


# The registration the stood-in plan answers: outcome ``create``, with a message whose trailer
# records the candidate, so that the service's own self-check passes it.
COMMIT = "1f" * 20
PLANNED = registration.Registration(
    project=PROJECT,
    artifact="api",
    digest=DIGEST,
    commit=COMMIT,
    version="0.1.0-rc",
    tag="v0.1.0-rc",
    outcome="create",
    level=BuildLevel.L3,
    message=f"api 0.1.0-rc\n\nGora-candidate: api 0.1.0-rc {DIGEST}\n",
    registered=None,
)


@pytest.fixture
def register(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], str]:
    """A real run of ``gora register`` that writes, its plan stood in by ``PLANNED`` and then
    written by the service's own ``_write`` with the writer and the audit logger the command
    built. Its journal is a file of its own, so each event reaches the test's journal once,
    through the handler the test attached. The run returns what the command printed on both
    streams."""

    def plan(*, writer: TagWriter, audit: AuditLogger, **_: object) -> object:
        return registration._write(PLANNED, prefix="", writer=writer, audit=audit)

    def run() -> str:
        monkeypatch.setattr(commands, "code_host", lambda *_, **__: FakeHost(COMMIT))
        monkeypatch.setattr(registration, "register", plan)
        monkeypatch.setenv("GORA_GITHUB_TOKEN", GITHUB_SENTINEL)
        monkeypatch.setenv("GORA_REGISTRY_TOKEN", GITHUB_SENTINEL)  # an installation token too
        monkeypatch.setenv("GORA_AUDIT_LOG", str(tmp_path / "command" / "audit.jsonl"))
        monkeypatch.chdir(tmp_path)
        result = CliRunner().invoke(app, ["-p", PROJECT, "register", "api", "--digest", DIGEST])
        assert result.exit_code in (0, 3), result.output  # made; 3 when the journal fails
        return result.stdout + result.stderr

    return run


def tag_the_registry(registries: list[Ghcr]) -> None:
    """The GHCR tagger's three outcomes that a run can leave in the journal besides
    ``present``: ``created``, ``refused`` and ``failed``, each on a fake GHCR of its own, which
    is appended to ``registries``. The registry token is the GitHub adapter's sentinel."""
    created, moved, failing = Ghcr(), Ghcr({VERSION: INDEX_BYTES + b"\n"}), Ghcr()
    failing.put_status = 503
    for ghcr in (created, moved, failing):
        registries.append(ghcr)
        tagger = GhcrTagger(REGISTRY_PATH, GITHUB_SENTINEL, transport=ghcr.transport())
        with contextlib.suppress(RegistryError, RegistryTagMovedError):
            tagger.tag(INDEX, VERSION)


def record_a_holding_read(github: GitHubAdapter) -> None:
    """The stage loop's holding read: the real adapter's read of the statuses of a setting commit
    (the token goes on the wire), what the pure rule makes of them, and the service's event."""
    read = holding.read(
        stage="dev",
        artifact="api",
        verify=("smoke",),
        reporters={"smoke": "app/gora-verify"},
        statuses=[
            holding.CommitStatus(s.context, s.state, s.creator)
            for s in github.commit_statuses(COMMIT, complete=True)
        ],
    )
    assert (read.finished, read.verified) == (True, True)  # the read was the one the event names
    record_holding(
        AuditLogger("cli"),
        stage="dev",
        artifact="api",
        version="0.1.0-rc",
        commit=COMMIT,
        read=read,
    )


def run_every_audited_operation(
    remote: Remote,
    slack_token: str,
    register: Callable[[], str],
    registries: list[Ghcr] | None = None,
) -> str:
    """The GitHub adapter's create_branch, commit_file, create_pull_request and create_tag (a
    tag object and its event), and the stage loop's create_tree, create_commit, write_branch,
    post_status, enable_auto_merge and close_pull_request, the merge check's event, Slack's
    post, the GHCR tagger's ``ghcr.tag`` (created, refused and failed), and ``gora register`` (a
    tag object, its event and the registration). Returns what the command printed."""
    github = remote.github("o/r", GITHUB_SENTINEL)
    github.create_branch("gora/promote-dev", "basesha")
    github.commit_file("state/dev/gora.yaml", "version: 1\n", "gora/promote-dev", "promote")
    pull_request = github.create_pull_request("gora/promote-dev", "main", "Promote", "body")
    github.create_tag("v1.0.0-rc", "1f" * 20, "gora 1.0.0-rc\n")
    # The stage loop's writes (``gora reconcile``), and the merge check's one event.
    tree = github.create_tree(BASE_SHA, "state/dev/gora.yaml", "version: 1\n")
    made = github.create_commit("promote(dev): gora 0.1.0-rc", tree, BASE_SHA)
    github.write_branch("gora/promote/dev/gora", made.sha)
    github.post_status(pull_request.head_sha, "pending", "GORA is preparing this promotion")
    github.enable_auto_merge(pull_request, "promote(dev): gora 0.1.0-rc (#7)", "Gora-promotion: x")
    github.close_pull_request(pull_request.number, "the evidence of the promotion no longer passes")
    record_merge(AuditLogger("cli"), commit=COMMIT, outcome="refused", problems=1)
    record_a_holding_read(github)
    remote.slack(slack_token).post_message("C1", NOTIFICATION)
    tag_the_registry([] if registries is None else registries)
    return register()


# --- the guards ----------------------------------------------------------------------


def test_every_event_type_in_the_source_is_sampled_and_has_no_secret_field_name(
    sentinels: dict[str, str], remote: Remote, journal: Attached, register: Callable[[], str]
) -> None:
    run_every_audited_operation(remote, Settings().slack_bot_token.get_secret_value(), register)

    assert journal.journal.path is not None  # a file, not the stream
    events = journal_events(journal.journal.path)

    # Every type in the source was produced by a real run. A new one fails here until it is
    # sampled; the AST scan, not a list kept in this file, says what "every" is.
    assert {str(e["action"]) for e in events} == event_types_in_source()
    # Calibration of the scan itself: it finds the types we know are there.
    assert {
        "github.create_branch",
        "github.commit_file",
        "github.create_pull_request",
        "github.create_tag_object",
        "github.create_tag",
        "github.create_tree",
        "github.create_commit",
        "github.write_branch",
        "github.post_status",
        "github.enable_auto_merge",
        "github.close_pull_request",
        "merge_check",
        "holding",
        "slack.post_message",
        "ghcr.tag",
        "registration",
    } <= event_types_in_source()
    outcomes = [
        e["details"]["outcome"]  # type: ignore[index]
        for e in events
        if e["action"] == "ghcr.tag"
    ]
    assert outcomes == ["created", "refused", "failed"]

    bad = {str(e["action"]): secret_field_names(e) for e in events if secret_field_names(e)}
    assert bad == {}, f"field names that look like secrets: {bad}"


def test_no_secret_value_reaches_the_journal_or_the_events_it_missed(
    sentinels: dict[str, str],
    remote: Remote,
    journal: Attached,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    register: Callable[[], str],
) -> None:
    basic = base64.b64encode(f"gora:{GITHUB_SENTINEL}".encode()).decode()
    every = {
        **sentinels,
        "the GitHub adapter's token": GITHUB_SENTINEL,
        "the registry token's Basic credential": basic,
        "the token GHCR answers": PUSH_SERVED,
    }
    slack_token = Settings().slack_bot_token.get_secret_value()
    registries: list[Ghcr] = []

    printed = run_every_audited_operation(remote, slack_token, register, registries)

    # The sentinels are really in play: the requests the transport received carry them, as the
    # adapters built them, so a leak was possible.
    sent = remote.authorization_headers()
    assert f"Bearer {GITHUB_SENTINEL}" in sent
    assert f"Bearer {sentinels['GORA_SLACK_BOT_TOKEN']}" in sent
    to_ghcr = {r.headers.get("authorization", "") for g in registries for r in g.requests}
    assert {f"Basic {basic}", f"Bearer {PUSH_SERVED}"} <= to_ghcr
    assert journal.journal.path is not None  # a file, not the stream
    events = journal_events(journal.journal.path)
    # thirteen of the adapters and the merge check, the holding's, three of the tagger, three of
    # the command
    assert len(events) == 20
    assert [e["action"] for e in events][-1] == "registration"
    assert leaks(every, journal.journal.path.read_bytes(), printed.encode()) == []
    assert journal.journal.unrecorded == []

    # The same operations with the journal failing: the events are kept, and the command prints
    # its own after its answer, with exit 3.
    fail_writes(monkeypatch)
    failing = attach(resolve_journal({"GORA_AUDIT_LOG": str(tmp_path / "again" / "audit.jsonl")}))
    try:
        printed = run_every_audited_operation(Remote(monkeypatch), slack_token, register)
        missed = list(failing.journal.unrecorded)
    finally:
        failing.detach()
    assert len(missed) == 20
    assert "3 events were not recorded" in printed  # calibration: the command printed them
    assert leaks(every, "\n".join(missed).encode(), printed.encode()) == []


def test_the_holding_event_carries_no_secret(
    sentinels: dict[str, str], remote: Remote, journal: Attached
) -> None:
    """The event of a holding read, made from the real adapter's read of the statuses of a setting
    commit: its fields are the ones the service names, none looks like a secret, and no token is in
    the journal. A verification's name is a value, never a field name."""
    github = remote.github("o/r", GITHUB_SENTINEL)

    record_a_holding_read(github)

    assert f"Bearer {GITHUB_SENTINEL}" in remote.authorization_headers()  # a leak was possible
    assert journal.journal.path is not None
    (event,) = journal_events(journal.journal.path)
    assert event["action"] == "holding"
    assert event["details"] == {
        "stage": "dev",
        "artifact": "api",
        "version": "0.1.0-rc",
        "commit": COMMIT,
        "results": [{"verification": "smoke", "result": "green"}],
        "finished": True,
        "verified": True,
    }
    assert secret_field_names(event) == []
    assert (
        leaks(
            {**sentinels, "the adapter's token": GITHUB_SENTINEL}, journal.journal.path.read_bytes()
        )
        == []
    )
    assert journal.journal.unrecorded == []


def test_the_secret_variables_are_the_ones_settings_reads() -> None:
    # Derived from Settings, so a secret field whose name does not end in token or secret turns
    # this red, and a new one is covered the day it is added.
    secrets = {
        f"GORA_{name.upper()}"
        for name, field in Settings.model_fields.items()
        if field.annotation is SecretStr
    }
    assert set(secret_variables()) == secrets


# --- calibration: each guard registers what it guards against -------------------------


def test_the_name_guard_flags_a_secret_field_at_any_depth() -> None:
    assert secret_field_names({"details": {"api_token": 1}}) == ["details.api_token"]
    assert secret_field_names({"a": [{"x": {"Password": 1}}]}) == ["a[0].x.Password"]
    assert secret_field_names({"details": {"signing_Secret": 1, "ssh_key": 2}}) == [
        "details.signing_Secret",
        "details.ssh_key",
    ]
    assert secret_field_names({"details": {"version": 1, "digest": "sha256:x"}}) == []


def test_the_value_guard_flags_a_planted_sentinel() -> None:
    sentinels = {"GORA_GITHUB_TOKEN": "fake-sentinel-0000", "GORA_SLACK_BOT_TOKEN": "fake-other"}
    assert leaks(sentinels, b'{"details": {"x": "fake-sentinel-0000"}}\n') == ["GORA_GITHUB_TOKEN"]
    assert leaks(sentinels, b'{"details": {"x": "nothing"}}\n') == []
