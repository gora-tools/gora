"""``gora reconcile``: the command, with and without ``--dry-run`` (release-model section 11;
ADR-017, ADR-023 sections 2, 5, 7 and 8, ADR-026 section 8).

The command runs on the histories of ``tests/unit/test_reconcile.py`` with fakes for what the CLI
module names: the code host, the host of the promotions, the registry, the verifier and the
notifier (TESTING rule 6). What is held here is what the command does around the service: its
exit codes, its streams, its JSON, its usage refusals, the journal it attaches first and what it
does with a status event that is its own. The journal is the real one, at the path the isolation
fixture gives ``GORA_AUDIT_LOG``.
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest
from typer.testing import CliRunner

import gora.transport.cli.commands as commands
from gora.audit.logger import AuditLogger
from gora.config.settings import Settings, get_settings
from gora.services import reconcile as loop
from gora.services import summary as summary_service
from gora.services.notifier import Notifier
from gora.services.ports.slack_poster import SlackError
from gora.transport.cli.commands import NO_VERSION, app
from tests.audit_fakes import fail_writes, journal_events
from tests.integration.test_changes import PROJECT
from tests.integration.test_git_adapter import GIT
from tests.reconcile_fakes import GORA_APP, FakePromotions, rules
from tests.registration_fakes import AttesterVerifier, StubEvidence
from tests.unit.test_reconcile import BRANCH, DIGEST1, DIGEST2, World, build
from tests.unit.test_summary import ATTESTER, IDENTITY_POLICY, NOW

SENTINEL = "ghs_-fake-sentinel-reconcile-1"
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
    """``gora reconcile`` run in a directory, with what the command reads replaced by fakes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, world: World) -> None:
        self.monkeypatch = monkeypatch
        self.world = world
        self.asked: list[str] = []  # the repositories ``code_host`` was asked to read
        self.hosts: list[str] = []  # the repositories ``promotion_host`` was asked for
        self.audits: list[AuditLogger] = []
        self.notifier: Notifier | None = Notifier(world.poster, "C1")
        monkeypatch.setenv("GORA_GIT", GIT)
        monkeypatch.setenv("GORA_GITHUB_TOKEN", SENTINEL)
        monkeypatch.setenv("GORA_GITHUB_APP_ID", str(GORA_APP))
        monkeypatch.setenv("GORA_VERSION", "0.5.0")
        monkeypatch.setenv("COLUMNS", "1000")  # Typer's error box does not wrap a message
        monkeypatch.setattr(summary_service, "verify_candidate", StubEvidence())
        monkeypatch.setattr(commands, "clock", lambda: NOW)

    def __call__(self, *args: str, project: str | None = PROJECT, cwd: Path | None = None) -> Run:
        world = self.world

        def reads(repository: str, settings: Settings, **_: object) -> object:
            self.asked.append(repository)
            return world.host

        def promotes(
            repository: str, settings: Settings, *, audit: AuditLogger, **_: object
        ) -> object:
            self.hosts.append(repository)
            self.audits.append(audit)
            world.promotions.audit = audit  # the host's events go to the command's journal
            return world.promotions

        self.monkeypatch.setattr(commands, "code_host", reads)
        self.monkeypatch.setattr(commands, "promotion_host", promotes)
        self.monkeypatch.setattr(commands, "registry", world._registry())
        self.monkeypatch.setattr(
            commands, "SigstoreVerifier", lambda: AttesterVerifier(ATTESTER, dict(world.summaries))
        )
        self.monkeypatch.setattr(commands, "build_notifier", lambda settings, poster: self.notifier)
        return self.real(*args, project=project, cwd=cwd)

    def real(self, *args: str, project: str | None = PROJECT, cwd: Path | None = None) -> Run:
        self.monkeypatch.chdir(cwd if cwd is not None else self.world.history.root)
        get_settings.cache_clear()
        flag = ["-p", project] if project is not None else []
        result = runner.invoke(app, [*flag, "reconcile", *args])
        run = Run(result.exit_code, result.stdout, result.stderr)
        assert SENTINEL not in run.out + run.err + repr(result.exception)  # TESTING: threat 15
        return run

    def nothing_is_read(self) -> None:
        def reached(*_: object, **__: object) -> None:
            raise AssertionError("the command read something")

        for name in ("code_host", "promotion_host", "registry", "SigstoreVerifier"):
            self.monkeypatch.setattr(commands, name, reached)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return build(tmp_path, IDENTITY_POLICY)


@pytest.fixture
def gora(monkeypatch: pytest.MonkeyPatch, world: World) -> Gora:
    return Gora(monkeypatch, world)


def journal() -> Path:
    """The journal the isolation fixture points ``GORA_AUDIT_LOG`` at."""
    return Path(os.environ["GORA_AUDIT_LOG"])


def actions() -> list[str]:
    """The action of every event in the journal, in order; none when there is no file."""
    return [str(e["action"]) for e in journal_events(journal())] if journal().exists() else []


# --- 1. the answer ----------------------------------------------------------------


def test_the_text_is_the_head_then_one_line_for_each_artifact_and_stage(
    gora: Gora, world: World
) -> None:
    run = gora()

    url = "https://github.com/acme/mono/pull/1"
    tip = world.promotions.branches[BRANCH]
    assert (run.code, run.err) == (0, "")
    assert run.lines == [
        f"head: {world.c[7]}",
        f"dev/api: opened 0.1.0-rc {DIGEST1} #1 {url} (verified)",
        f"qa/api: not-built: {loop.NOT_BUILT}",
        f"staging/api: not-built: {loop.NOT_BUILT}",
        f"prod/api: not-built: {loop.NOT_BUILT}",
        "slack: posted to C1",
    ]
    assert gora.asked == [PROJECT] and gora.hosts == [PROJECT]
    assert tip in world.promotions.commits


def test_the_json_body_is_the_model_on_one_line(gora: Gora, world: World) -> None:
    run = gora("--output", "json")

    body = json.loads(run.out)
    assert (run.code, run.out.count("\n")) == (0, 1)
    assert list(body) == ["outcome", "head", "merged", "pairs"]
    assert (body["outcome"], body["head"], body["merged"]) == ("reconciled", world.c[7], None)
    assert [(p["stage"], p["artifact"], p["outcome"]) for p in body["pairs"]] == [
        ("dev", "api", "opened"),
        ("qa", "api", "not-built"),
        ("staging", "api", "not-built"),
        ("prod", "api", "not-built"),
    ]
    assert list(body["pairs"][0]) == [
        "stage",
        "artifact",
        "outcome",
        "version",
        "digest",
        "pull_request",
        "reason",
        "commit",
        "signature",
    ]
    assert body["pairs"][0]["pull_request"] == {
        "number": 1,
        "url": "https://github.com/acme/mono/pull/1",
    }
    # What is not a body is on standard error, so a pipe reads JSON and nothing else.
    assert run.err.splitlines() == ["slack: posted to C1"]
    assert "problems" not in body and "warnings" not in body and "posted" not in body


def test_a_pair_that_is_blocked_or_in_sync_is_an_answer_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    queued = build(tmp_path, IDENTITY_POLICY, rule=rules(queue=True, gora=GORA_APP))

    run = Gora(monkeypatch, queued)()

    assert run.code == 0
    assert run.lines[1] == f"dev/api: blocked: {loop.MERGE_QUEUE}"
    assert queued.promotions.writes == []


def test_a_verifying_pair_through_the_cli(gora: Gora, world: World) -> None:
    """A holding that has not finished its verifications is an answer: the outcome ``verifying``
    with its reason, in the text and in the JSON, exit 0, nothing written, and the one event of
    the holding read in the journal."""
    world.merge(finished=False)
    world.add_candidate("0.2.0-rc", 5, DIGEST2)
    reason = (
        "the version dev holds, 0.1.0-rc, has not finished its verifications: "
        "deploy none, integration none"
    )

    run = gora()

    assert (run.code, run.err) == (0, "")
    assert run.lines == [
        f"head: {world.history.timeline.chain[-1]}",
        f"dev/api: verifying: {reason}",
        f"qa/api: not-built: {loop.NOT_BUILT}",
        f"staging/api: not-built: {loop.NOT_BUILT}",
        f"prod/api: not-built: {loop.NOT_BUILT}",
    ]
    assert world.promotions.writes == [] and world.poster.posted == []
    assert actions() == ["holding"]

    again = gora("--output", "json")

    body = json.loads(again.out)
    assert (again.code, again.err) == (0, "")
    assert body["pairs"][0] == {
        "stage": "dev",
        "artifact": "api",
        "outcome": "verifying",
        "version": None,
        "digest": None,
        "pull_request": None,
        "reason": reason,
        "commit": None,
        "signature": None,
    }
    assert actions() == ["holding", "holding"]
    # The same through a dry run: the answer, the exit code, and no journal attached.
    dry = gora("--dry-run")
    assert (dry.code, dry.err) == (0, "")
    assert dry.lines[1] == f"dev/api: verifying: {reason}"
    assert actions() == ["holding", "holding"]


# --- 2. a dry run, and GORA's own status -------------------------------------------


def test_a_dry_run_writes_nothing_and_attaches_no_journal(gora: Gora, world: World) -> None:
    run = gora("--dry-run")

    assert (run.code, run.err) == (0, "")
    assert run.lines[1] == f"dev/api: opened 0.1.0-rc {DIGEST1}"
    assert world.promotions.writes == [] and world.poster.posted == []
    assert not journal().exists()
    assert "slack: posted to C1" not in run.lines


def test_the_status_gora_is_ignored_before_anything_is_read_or_written(
    gora: Gora, world: World
) -> None:
    """GORA's own status is posted with the token that starts workflows: a run it started must do
    nothing, and exit 0 with no clone, no host, no journal."""
    gora.nothing_is_read()

    run = gora.real("--status-context", "gora", cwd=world.history.root.parent)

    assert (run.code, run.lines, run.err) == (0, ["ignored"], "")
    assert not journal().exists()
    again = gora.real("--status-context", "gora", "--output", "json")
    assert json.loads(again.out) == {
        "outcome": "ignored",
        "head": None,
        "merged": None,
        "pairs": [],
    }


def test_a_status_that_is_no_verification_of_a_stage_is_ignored_with_exit_zero(
    gora: Gora, world: World
) -> None:
    run = gora("--status-context", "dev/api/unknown")

    assert (run.code, run.lines, run.err) == (0, ["ignored"], "")
    assert world.promotions.writes == [] and world.promotions.calls == []


def test_a_status_that_is_a_verification_of_a_stage_runs_the_loop(gora: Gora, world: World) -> None:
    run = gora("--status-context", "dev/api/integration")

    assert run.code == 0 and run.lines[1].startswith("dev/api: opened")


# --- 3. the journal ---------------------------------------------------------------


def test_the_journal_is_attached_before_anything_is_written_and_holds_what_the_host_did(
    gora: Gora,
) -> None:
    run = gora()

    assert run.code == 0
    assert actions() == ["github.create_commit"]


def test_a_journal_that_cannot_be_used_stops_the_command_before_anything_is_read(
    gora: Gora, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("not a directory")
    monkeypatch.setenv("GORA_AUDIT_LOG", str(blocker / "audit.jsonl"))
    gora.nothing_is_read()

    run = gora.real()

    assert run.code == 1
    assert "the audit journal cannot be used, and nothing is written" in run.err


def test_events_the_journal_missed_are_printed_after_the_answer_with_exit_three(
    gora: Gora, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_writes(monkeypatch)

    run = gora()

    assert run.code == 3
    assert run.lines[1].startswith("dev/api: opened 0.1.0-rc")  # the answer is printed as on 0
    assert "the run completed; 1 events were not recorded in the audit journal" in run.err
    assert any(
        line.startswith("{") and "github.create_commit" in line for line in run.err.splitlines()
    )
    assert world.promotions.open  # the pull request was made


# --- 4. a problem is exit one, after the answer and the journal -------------------


def test_an_unverified_commit_exits_one_after_the_answer_and_the_journal(
    gora: Gora, world: World
) -> None:
    world.promotions.verified = False

    run = gora()

    assert run.code == 1
    assert run.lines[1].startswith("dev/api: blocked")
    assert "(unsigned)" in run.lines[1]
    # The problem is on standard error, after the answer; nothing was posted to Slack.
    assert run.err.splitlines() == [
        f"dev/api: the commit {world.promotions.commits and next(iter(world.promotions.commits))}"
        " is not verified (unsigned)"
    ]
    (event,) = [e for e in journal_events(journal()) if e["action"] == "github.create_commit"]
    assert event["details"]["verified"] is False  # type: ignore[index]
    assert world.promotions.branches == {}


def test_an_auto_merge_that_reads_back_otherwise_exits_one(gora: Gora, world: World) -> None:
    from gora.services.ports.promotion_host import AutoMerge

    world.promotions.reads_back = AutoMerge(merge_method="MERGE", headline="h", body="b")

    run = gora()

    assert run.code == 1
    assert "auto-merge reads back otherwise than it was enabled" in run.err
    assert run.lines[1].startswith("dev/api: opened")


def test_a_failure_of_the_host_exits_one_with_its_words_and_no_traceback(
    gora: Gora, world: World
) -> None:
    from gora.adapters.github import GitHubError

    world.promotions.fails["branch_rules"] = GitHubError("GET /rules failed: 502")

    run = gora()

    assert (run.code, run.out) == (1, "")
    assert run.err.strip() == "GET /rules failed: 502"


def test_a_tree_that_does_not_hold_exits_one_and_prints_its_problems(
    gora: Gora, world: World
) -> None:
    world.advance("chore: break the policy", {"release-policy.yaml": b"not: a policy\n"})

    run = gora()

    assert (run.code, run.out) == (1, "")
    assert "release-policy.yaml" in run.err


# --- 5. the merge check -----------------------------------------------------------


def test_a_merged_promotion_is_checked_posted_and_shown(gora: Gora, world: World) -> None:
    merged = world.merge()

    run = gora("--head", merged)

    assert (run.code, run.err) == (0, "")
    assert run.lines[:2] == [f"head: {merged}", f"merged: {merged} (promotion)"]
    assert run.lines[2] == "dev/api: in-sync"
    assert "merge_check" in actions()
    ((_, notification),) = world.poster.posted
    assert notification.plain()[0] == "Promoted 0.1.0-rc to dev"


def test_a_state_change_without_a_trailer_exits_one_and_names_the_commit(
    gora: Gora, world: World
) -> None:
    changed = world.advance(
        "fix: by hand", {"state/dev/api.yaml": world.state_text("0.1.0-rc", DIGEST1).encode()}
    )

    run = gora("--head", changed)

    assert run.code == 1
    assert run.lines[1] == f"merged: {changed} (refused)"
    assert f"{changed}: the state changed outside a GORA pull request (L16)" in run.err


def test_a_merged_promotion_with_more_than_the_trailers_exits_one(gora: Gora, world: World) -> None:
    each = f"Gora-promotion: dev api 0.1.0-rc {DIGEST1}"
    changed = world.advance(
        f"promote(dev): api 0.1.0-rc (#1)\n\nA change log\n\n{each}",
        {"state/dev/api.yaml": world.state_text("0.1.0-rc", DIGEST1).encode()},
    )

    run = gora("--head", changed, "--output", "json")

    assert run.code == 1
    assert json.loads(run.out)["merged"] == {
        "commit": changed,
        "outcome": "refused",
        "promotions": [],
    }
    assert "the body is not exactly GORA's trailers" in run.err


# --- 6. Slack ---------------------------------------------------------------------


def test_a_slack_failure_leaves_the_exit_code_and_is_a_warning(gora: Gora, world: World) -> None:
    world.poster.error = SlackError("channel_not_found")

    run = gora()

    assert run.code == 0
    assert run.err.splitlines() == ["(slack notify failed: channel_not_found)"]
    assert "slack: posted to C1" not in run.lines


def test_slack_enabled_but_incomplete_says_what_is_empty_once_and_exits_zero(gora: Gora) -> None:
    gora.notifier = Notifier(None, "", enabled=False, missing=("GORA_SLACK_BOT_TOKEN",))

    run = gora()

    assert run.code == 0
    assert run.err.splitlines() == [
        "(slack notify skipped: GORA_SLACK_ENABLED is true but GORA_SLACK_BOT_TOKEN empty)"
    ]


# --- 7. what the command refuses --------------------------------------------------


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--output", "yaml"], "--output is text or json"),
        (["--head", "main"], "--head must be a git object name"),
        (["--head", "A" * 40], "--head must be a git object name"),
        (["--status-context", ""], "--status-context: a status context is printable ASCII"),
        (["--status-context", "x" * 256], "--status-context: a status context is printable"),
        (["--status-context", "dev/api/déploy"], "--status-context: a status context"),
        (["--status-context", "dev/api/a\tb"], "--status-context: a status context"),
        (["extra"], "Got unexpected extra argument(s) (extra)"),
    ],
)
def test_a_value_outside_its_grammar_is_a_usage_error_before_anything_is_read(
    gora: Gora, args: list[str], message: str
) -> None:
    gora.nothing_is_read()

    run = gora.real(*args)

    assert (run.code, run.out) == (2, "")
    assert message in run.err


def test_no_project_is_a_usage_error(gora: Gora, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GORA_PROJECT", raising=False)
    gora.nothing_is_read()

    run = gora.real("--dry-run", project=None)

    assert run.code == 2 and "no project" in run.err


@pytest.mark.parametrize("value", ["0", "-3", "x", "1.5", "007", str(2**63)])
def test_an_app_id_that_is_not_a_positive_integer_is_a_usage_error_without_its_value(
    gora: Gora, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("GORA_GITHUB_APP_ID", value)
    gora.nothing_is_read()

    run = gora.real("--dry-run")

    assert run.code == 2
    assert "GORA_GITHUB_APP_ID: must be a positive integer" in run.err
    # The rule is named, the value is not: the error holds no text that is the value alone.
    assert f"={value}" not in run.err and f"'{value}'" not in run.err


def test_a_token_that_is_not_set_is_a_usage_error_naming_the_variable(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GORA_GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GORA_GIT", GIT)
    monkeypatch.setenv("GORA_VERSION", "0.5.0")
    get_settings.cache_clear()
    monkeypatch.chdir(world.history.root)

    result = runner.invoke(app, ["-p", PROJECT, "reconcile", "--dry-run"])

    assert result.exit_code == 2
    assert "GORA_GITHUB_TOKEN is required" in result.stderr


def test_a_missing_version_stops_a_run_that_writes_and_not_a_dry_run(
    gora: Gora, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GORA_VERSION", raising=False)
    gora.nothing_is_read()

    run = gora.real()

    assert (run.code, run.err.strip()) == (1, NO_VERSION)
    assert not journal().exists() or actions() == []


def test_a_dry_run_without_a_version_still_answers(
    gora: Gora, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    gora("--dry-run")  # the fakes in place
    monkeypatch.delenv("GORA_VERSION", raising=False)

    run = gora.real("--dry-run")

    assert run.code == 0 and run.lines[1].startswith("dev/api: opened")


def test_a_triggering_actor_that_is_no_login_stops_a_run_that_writes(
    gora: Gora, monkeypatch: pytest.MonkeyPatch, world: World
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_TRIGGERING_ACTOR", "not a login")

    run = gora()

    assert run.code == 1 and "GITHUB_TRIGGERING_ACTOR is not a GitHub login" in run.err
    assert world.promotions.writes == []


def test_the_actor_of_the_journal_is_the_one_github_actions_names(
    gora: Gora, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_TRIGGERING_ACTOR", "octocat")

    run = gora()

    assert run.code == 0
    (event,) = journal_events(journal())
    assert event["actor"] == "github:octocat"


def test_the_host_of_the_promotions_is_given_the_audit_logger_of_the_command(
    gora: Gora, world: World
) -> None:
    gora()

    (audit,) = gora.audits
    assert isinstance(audit, AuditLogger) and world.promotions.audit is audit


def test_a_second_run_is_current_and_adds_no_event_of_a_commit(gora: Gora, world: World) -> None:
    gora()
    run = gora()

    assert run.code == 0 and run.lines[1].startswith("dev/api: current 0.1.0-rc")
    assert actions() == ["github.create_commit"]
    assert isinstance(world.promotions, FakePromotions)
