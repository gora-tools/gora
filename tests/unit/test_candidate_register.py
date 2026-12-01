"""The job that registers a candidate holds its shape (ADR-022 section 4, ADR-023 section 11,
ADR-024 section 1, ADR-027 section 3, ADR-006, the note on the reader's token).

The job ``register`` of ``.github/workflows/candidate.yml`` runs ``gora register``, which writes
the rc tag, on the digest that ``build`` made, as GORA's App, with a token of its own that may
create a tag in this repository, and then the registry tag of its version with the run's own
token and the job's ``packages: write`` (ADR-022 section 14), one registration at a time, with
the journal on standard error, and shows the answer in the job summary. What this file holds is
the job's invariants, read from the parsed file, offline (TESTING rule 6), and not its text: it
needs ``build`` alone and runs on a push; its environment, exactly ``contents: read`` and
``packages: write``, and its limit; its group; its token step and that token's ``write``, the
one place its token is set, and the order of its steps; the command's digest, that it is no dry
run, its registry token from ``${{ github.token }}``, and its journal; that a refusal is a red
run; and that nothing in it builds, signs or pushes, and nothing in it but its token's
permission and its own ``packages: write`` writes. The jobs ``guard``, ``changes`` and
``build``, the set of jobs and the places of the token across the file are
``tests/unit/test_candidate.py``'s, whose readers this file uses.

Each statement is shown red here on a defect of its class (ADR-0016 rule 1), made as a change of
the real file's text, in the text of the job alone, before it is trusted on the real file. What
this file cannot hold is that the job runs: a first live run on ``main`` is the only proof, and
a person reads it.
"""

import copy
import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from tests.unit.test_candidate import (
    BUILDS,
    COMMIT,
    EXPECTED_INPUTS,
    OTHER_PIN,
    PROJECT,
    REPINNED,
    SETTING,
    TOKEN_ACTION,
    TOKEN_LINE,
    TOKEN_SOURCE,
    WORKFLOW,
    WRITES,
    Document,
    _indexes,
    _job,
    _load,
    _places,
    _runs,
    _scripts,
    _split_register,
    _steps,
    _strings,
    _the_one,
    _uses,
)

JOB = "register"
# The one expression that gives the digest: the index `build.yml` outputs, the candidate that
# was built.
BUILD_INDEX = "${{ needs.build.outputs.index }}"
# A push, and no status function: when `build` is skipped or fails, the job does not run.
PUSH_ONLY = "github.event_name == 'push'"
# A statement of a script that gives the exit status away: an error ignored, or a fixed 0.
SWALLOWS = re.compile(r"\|\|\s*(?:true|:)(?!\w)|\bset\s+\+\w*e|\bexit\s+0\b")
# The inputs of this job's token: those of the read token, with contents to create the rc tag.
WRITE_INPUTS = {**EXPECTED_INPUTS, "permission-contents": "write"}
# One registration of the artifact at a time, and none cancelled (ADR-024 section 1).
GROUP = {"group": "register-gora", "cancel-in-progress": False}
# The journal on standard error (ADR-027 section 3).
AUDIT_LOG = "GORA_AUDIT_LOG"
STREAM = "-"
# The word of the command that would make it a dry run, and the flag that gives the digest.
DRY_RUN = re.compile(r"(?<!\S)--dry-run(?!\S)")
DIGEST_FLAG = '--digest "$DIGEST"'
HEAD_FLAG = '--head "$COMMIT"'
# What a job that reads never holds, besides what `WRITES` and `BUILDS` name.
PUSHES = re.compile(r"\bgit\s+(?:push|tag|commit)\b|\bgh\s")
# The job's permissions: the clone, and the registry tag with the run's own token.
PERMISSIONS = {"contents": "read", "packages": "write"}
# The registry tag's token: the run's own, set in the command's step alone (ADR-022 section 14).
REGISTRY_SETTING = "GORA_REGISTRY_TOKEN"
ACTIONS_SOURCE = "${{ github.token }}"


def _register(document: Document) -> dict[str, Any]:
    return _job(document, JOB)


def _keys(node: Any) -> Iterator[str]:
    """Every key of the parsed job, at any depth."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str):
                yield key
            yield from _keys(value)
    elif isinstance(node, list):
        for item in node:
            yield from _keys(item)


def _token_step(document: Document) -> dict[str, Any] | None:
    found = [step for step in _steps(document, JOB) if _uses(TOKEN_ACTION)(step)]
    return found[0] if len(found) == 1 else None


def _token_source(document: Document) -> str:
    step = _token_step(document)
    return "${{ steps." + str(step.get("id")) + ".outputs.token }}" if step else "(no token step)"


# --- the checks: each returns its problems, each problem starts with the name of its check -


def needs_problems(document: Document) -> list[str]:
    """The job needs `build` alone and runs on a push, with no status function: a skipped
    `build` (the commit is no candidate of gora) skips it, a failed one does not run it."""
    job = _register(document)
    if not job:
        return ["needs: the workflow has no job register"]
    bad = []
    needs = job.get("needs", [])
    if ([needs] if isinstance(needs, str) else needs) != ["build"]:
        bad.append(f"needs: {needs!r}, not build alone")
    if job.get("if") != PUSH_ONLY:
        bad.append(f"needs: runs when {job.get('if')!r}, not on a push alone")
    return bad


def scope_problems(document: Document) -> list[str]:
    """The environment `gora`, exactly `contents: read` and `packages: write` (the registry tag,
    with the run's own token), and a limit."""
    job = _register(document)
    bad = []
    if job.get("environment") != "gora":
        bad.append(f"scope: the environment is {job.get('environment')!r}, not gora")
    if job.get("permissions") != PERMISSIONS:
        bad.append(
            f"scope: permissions are {job.get('permissions')!r}, not exactly contents read and "
            "packages write"
        )
    minutes = job.get("timeout-minutes")
    if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes <= 0:
        bad.append(f"scope: timeout-minutes is {minutes!r}, not a limit")
    return bad


def group_problems(document: Document) -> list[str]:
    """One registration of the artifact at a time: the group register-gora, which cancels
    nothing."""
    found = _register(document).get("concurrency")
    if found != GROUP:
        return [f"concurrency: {found!r}, not {GROUP!r}"]
    return []


def token_step_problems(document: Document) -> list[str]:
    """One step makes the job's own token, with exactly the six inputs, `permission-contents:
    write` among them, and an id of its own."""
    found = [step for step in _steps(document, JOB) if _uses(TOKEN_ACTION)(step)]
    if len(found) != 1:
        return [f"token-step: {len(found)} steps of {TOKEN_ACTION}, not one"]
    bad = []
    if not found[0].get("id"):
        bad.append("token-step: the step has no id")
    given = found[0].get("with") or {}
    if given != WRITE_INPUTS:
        differ = sorted(
            key for key in {*given, *WRITE_INPUTS} if given.get(key) != WRITE_INPUTS.get(key)
        )
        bad.append(f"inputs: the token step differs from the six inputs in {differ}")
    return bad


def boundary_problems(document: Document) -> list[str]:
    """The token is set once in this job, in the env of the step that runs `gora register`, from
    the output of this job's own token step."""
    steps = _steps(document, JOB)
    running = _the_one(steps, _runs("gora register"))
    places = sorted(_places(_register(document)))
    if running is None or places != [f"/steps/{running}/env"]:
        return [f"place: {SETTING} is set at {places} of the job, not only in the env of the step"]
    value = (steps[running].get("env") or {}).get(SETTING)
    source = _token_source(document)
    if value != source:
        return [f"value: {SETTING} is {value!r}, not {source}"]
    return []


def order_problems(document: Document) -> list[str]:
    """The checkout, the versions, setup-uv and the sync come before the token step, and the
    step that runs the command comes right after it."""
    steps = _steps(document, JOB)
    wanted = {
        "checkout": _the_one(steps, _uses("actions/checkout@")),
        "versions": _the_one(steps, _runs("scripts/gate/versions.sh")),
        "setup-uv": _the_one(steps, _uses("astral-sh/setup-uv@")),
        "sync": _the_one(steps, _runs("make sync")),
        "token": _the_one(steps, _uses(TOKEN_ACTION)),
        "command": _the_one(steps, _runs("gora register")),
    }
    at = {name: found for name, found in wanted.items() if found is not None}
    missing = [name for name in wanted if name not in at]
    if missing:
        return [f"order: no one step for {missing}"]
    late = [name for name in ("checkout", "versions", "setup-uv", "sync") if at[name] > at["token"]]
    bad = []
    if late:
        bad.append(f"order: {late} come after the token step")
    if at["command"] != at["token"] + 1:
        bad.append("order: the command is not immediately after the token step")
    return bad


def sync_problems(document: Document) -> list[str]:
    """The environment is installed by exactly `make sync-run`: what the release image installs,
    in the job that can read the App's key."""
    steps = _steps(document, JOB)
    found = _indexes(steps, _runs("make sync"))
    if len(found) != 1:
        return [f"sync: {len(found)} steps run make sync, not one"]
    run = str(steps[found[0]].get("run", "")).strip()
    return [] if run == "make sync-run" else [f"sync: the step runs {run!r}, not make sync-run"]


def clone_problems(document: Document) -> list[str]:
    """The clone is the pushed commit's whole history, and keeps no credential."""
    steps = _steps(document, JOB)
    checkout = _the_one(steps, _uses("actions/checkout@"))
    if checkout is None:
        return ["clone: no one checkout step"]
    given = steps[checkout].get("with") or {}
    bad = []
    depth = given.get("fetch-depth")
    if type(depth) is not int or depth != 0:
        bad.append(f"clone: fetch-depth is {depth!r}, not 0")
    if given.get("persist-credentials") is not False:
        bad.append(f"clone: persist-credentials is {given.get('persist-credentials')!r}")
    return bad


def command_problems(document: Document) -> list[str]:
    """The command runs in bash, never with `--dry-run`, on `$DIGEST`, which is the index `build`
    output and nothing else, at the pushed commit, for the project's literal."""
    steps = _steps(document, JOB)
    running = _the_one(steps, _runs("gora register"))
    if running is None:
        return ["command: no one step runs gora register"]
    step = steps[running]
    script = str(step.get("run", ""))
    env = step.get("env") or {}
    bad = []
    if step.get("shell") != "bash":
        bad.append(f"command: the shell is {step.get('shell')!r}, not bash")
    if DRY_RUN.search(script):
        bad.append("dry-run: the command is run with --dry-run, and registers nothing")
    if env.get("DIGEST") != BUILD_INDEX:
        bad.append(f"digest: DIGEST is {env.get('DIGEST')!r}, not {BUILD_INDEX}")
    if DIGEST_FLAG not in script:
        bad.append(f"digest: the command does not take {DIGEST_FLAG}")
    if env.get("COMMIT") != COMMIT or HEAD_FLAG not in script:
        bad.append(f"command: the head is not the pushed commit ({HEAD_FLAG}, COMMIT {COMMIT})")
    if env.get("GORA_PROJECT") != PROJECT:
        bad.append(f"command: GORA_PROJECT is {env.get('GORA_PROJECT')!r}, not {PROJECT}")
    if env.get(REGISTRY_SETTING) != ACTIONS_SOURCE:
        bad.append(
            f"command: {REGISTRY_SETTING} is {env.get(REGISTRY_SETTING)!r}, not {ACTIONS_SOURCE}"
        )
    return bad


def audit_log_problems(document: Document) -> list[str]:
    """The step that runs the command sets `GORA_AUDIT_LOG` to `-`, the journal on standard error,
    and nothing else of the job sets it."""
    steps = _steps(document, JOB)
    running = _the_one(steps, _runs("gora register"))
    if running is None:
        return ["audit-log: no one step runs gora register"]
    value = (steps[running].get("env") or {}).get(AUDIT_LOG)
    if value != STREAM:
        return [f"audit-log: {AUDIT_LOG} is {value!r} in the step, not {STREAM!r}"]
    elsewhere = [
        number
        for number, step in enumerate(steps)
        if number != running and AUDIT_LOG in (step.get("env") or {})
    ]
    if elsewhere or AUDIT_LOG in (_register(document).get("env") or {}):
        return [f"audit-log: {AUDIT_LOG} is set outside the step that runs the command"]
    return []


def failure_problems(document: Document) -> list[str]:
    """A refusal is a red run: no `continue-on-error` anywhere in the job, and no statement of a
    script that gives the exit status away."""
    job = _register(document)
    bad = [
        f"failure: the job has {key}"
        for key in _keys(job)
        if key in ("continue-on-error", "continue_on_error")
    ]
    bad += [
        f"failure: a script gives the exit status away ({found.group(0)!r})"
        for script in _scripts({"jobs": {JOB: job}})
        for found in SWALLOWS.finditer(script)
    ]
    return bad


def _without_the_jobs_writes(job: dict[str, Any]) -> dict[str, Any]:
    """The job with its two writes taken out, each when it is there with that value: its token
    step's `permission-contents: write`, when there is one token step, and the job's own
    `permissions: packages: write`. Nothing else is exempt."""
    copied = copy.deepcopy(job)
    steps = [s for s in copied.get("steps") or [] if isinstance(s, dict) and _uses(TOKEN_ACTION)(s)]
    given = steps[0].get("with") if len(steps) == 1 else None
    if isinstance(given, dict) and given.get("permission-contents") == "write":
        del given["permission-contents"]
    permissions = copied.get("permissions")
    if isinstance(permissions, dict) and permissions.get("packages") == "write":
        del permissions["packages"]
    return copied


def builds_problems(document: Document) -> list[str]:
    """Nothing in the job builds, signs or pushes, and the word `write` appears in it exactly
    twice, and `packages` once: its token step's `permission-contents: write`, through which the
    command writes the rc tag, and the job's `packages: write`, through which it writes the
    registry tag with the run's own token. Nothing else of the job writes."""
    return [
        f"builds: {text!r}"
        for text in _strings(_without_the_jobs_writes(_register(document)))
        if BUILDS.search(text) or WRITES.search(text) or PUSHES.search(text)
    ]


CHECKS = (
    needs_problems,
    scope_problems,
    group_problems,
    token_step_problems,
    boundary_problems,
    order_problems,
    sync_problems,
    clone_problems,
    command_problems,
    audit_log_problems,
    failure_problems,
    builds_problems,
)


def problems(text: str) -> list[str]:
    document = _load(text)
    return [problem for check in CHECKS for problem in check(document)]


def names(found: list[str]) -> list[str]:
    """The check each problem came from, in order."""
    return [problem.split(":")[0] for problem in found]


# --- the real file -------------------------------------------------------------------------


def _real() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_the_register_job_holds_its_shape() -> None:
    assert problems(_real()) == []


def test_each_thing_the_checks_hold_is_found_at_all() -> None:
    """A check that finds nothing is a gate that cannot fail: each thing is there, and the
    reading of it reads it."""
    document = _load(_real())
    assert _register(document)
    steps = _steps(document, JOB)
    for match in (
        _uses("actions/checkout@"),
        _runs("scripts/gate/versions.sh"),
        _uses("astral-sh/setup-uv@"),
        _runs("make sync-run"),
        _uses(TOKEN_ACTION),
        _runs("gora register"),
    ):
        assert len(_indexes(steps, match)) == 1
    running = _the_one(steps, _runs("gora register"))
    assert running is not None
    assert list(_places(_register(document))) == [f"/steps/{running}/env"]
    assert _token_step(document) is not None
    assert _token_source(document) == TOKEN_SOURCE
    assert len(list(_strings(_register(document)))) > 20
    assert len(list(_scripts({"jobs": {JOB: _register(document)}}))) == 3
    assert len(CHECKS) == len({check.__name__ for check in CHECKS})
    # The two `write`s of the job are its token's and its own `packages`, and the exemption
    # takes those out alone.
    job = _register(document)
    assert [text for text in _strings(job) if WRITES.search(text)] == ["write", "write"]
    assert [text for text in _strings(job) if BUILDS.search(text)] == ["packages"]
    exempt = list(_strings(_without_the_jobs_writes(job)))
    assert [text for text in exempt if WRITES.search(text) or BUILDS.search(text)] == []
    assert (_token_step(document) or {}).get("with", {}).get("permission-contents") == "write"
    assert job.get("permissions") == PERMISSIONS
    assert (steps[running].get("env") or {}).get(REGISTRY_SETTING) == ACTIONS_SOURCE
    assert job.get("concurrency") == GROUP
    assert (steps[running].get("env") or {}).get(AUDIT_LOG) == STREAM


# --- each statement is shown red on a defect of its class ----------------------------------


def _in_job(old: str, new: str) -> Callable[[str], str]:
    """A change of the text of the job `register` alone, where the anchor is there once: the job
    repeats the anchors of the jobs before it, and the job `attest` after it is outside it."""

    def defect(text: str) -> str:
        before, job, after = _split_register(text)
        assert job.count(old) == 1, f"{old!r} is not in the job register exactly once"
        return before + job.replace(old, new) + after

    return defect


def _append(step: str) -> Callable[[str], str]:
    """A step at the end of the job `register`, which is not the end of the file: the job `attest`
    follows it."""

    def defect(text: str) -> str:
        before, job, after = _split_register(text)
        assert after, "the workflow has no job after the job register"
        return before + job + step + after

    return defect


SYNC_STEP = "      - name: Install the locked environment\n        run: make sync-run\n"
COMMAND_STEP = "      - name: Register the digest that was built\n"
JOB_ENV = f"    env:\n      {SETTING}: {TOKEN_SOURCE}\n"
LIMIT = "    timeout-minutes: 10\n"
AUDIT_LINE = f'          {AUDIT_LOG}: "-"\n'
GROUP_LINE = "    concurrency:\n      group: register-gora\n      cancel-in-progress: false\n"
PACKAGES_LINE = "      packages: write\n"
REGISTRY_LINE = f"          {REGISTRY_SETTING}: {ACTIONS_SOURCE}\n"
OTHER_ACTION = "actions/some-other-action@0123456789abcdef0123456789abcdef01234567 # v1.0.0"
TOKEN_PIN = re.compile(rf"{re.escape(TOKEN_ACTION)}[0-9a-f]{{40}} # v[\w.]+")


def _move_the_token_to_the_job(text: str) -> str:
    return _in_job(LIMIT, f"{LIMIT}{JOB_ENV}")(_in_job(TOKEN_LINE, "")(text))


def _sync_after_the_command(text: str) -> str:
    return _append(f"\n{SYNC_STEP}")(_in_job(SYNC_STEP, "")(text))


def _not_the_apps_action(text: str) -> str:
    """The token step runs another action: found by its form, never by a pin of this test."""
    before, job, after = _split_register(text)
    found = TOKEN_PIN.findall(job)
    assert len(found) == 1, "the token action is not pinned in the job register exactly once"
    return before + job.replace(found[0], OTHER_ACTION) + after


# (id, the defect as a change of the real text, the checks that find it, in order)
DEFECTS: list[tuple[str, Callable[[str], str], list[str]]] = [
    # what it waits for, and when it runs
    (
        "needs-changes-and-not-build",
        _in_job("    needs: build\n", "    needs: changes\n"),
        ["needs"],
    ),
    ("needs-nothing", _in_job("    needs: build\n", ""), ["needs"]),
    ("runs-on-a-dispatch-too", _in_job(f"    if: {PUSH_ONLY}\n", ""), ["needs"]),
    (
        "runs-when-build-failed-too",
        _in_job(f"    if: {PUSH_ONLY}\n", f"    if: always() && {PUSH_ONLY}\n"),
        ["needs"],
    ),
    # its scope
    ("environment-removed", _in_job("    environment: gora\n", ""), ["scope"]),
    (
        "environment-renamed",
        _in_job("    environment: gora\n", "    environment: prod\n"),
        ["scope"],
    ),
    (
        "contents-write",
        _in_job("      contents: read\n", "      contents: write\n"),
        ["scope", "builds"],
    ),
    (
        "id-token-write",
        _in_job("      contents: read\n", "      contents: read\n      id-token: write\n"),
        ["scope", "builds"],
    ),
    ("no-limit", _in_job(LIMIT, ""), ["scope"]),
    ("packages-removed", _in_job(PACKAGES_LINE, ""), ["scope"]),
    ("packages-read", _in_job(PACKAGES_LINE, "      packages: read\n"), ["scope", "builds"]),
    # the registry tag's token, the run's own
    ("registry-token-removed", _in_job(REGISTRY_LINE, ""), ["command"]),
    (
        "registry-token-from-secrets-github-token",
        _in_job(REGISTRY_LINE, f"          {REGISTRY_SETTING}: ${{{{ secrets.GITHUB_TOKEN }}}}\n"),
        ["command"],
    ),
    (
        "registry-token-from-the-apps-token",
        _in_job(REGISTRY_LINE, f"          {REGISTRY_SETTING}: {TOKEN_SOURCE}\n"),
        ["command"],
    ),
    (
        "packages-in-the-token-step",
        _in_job(
            "permission-metadata: read\n",
            "permission-metadata: read\n          permission-packages: write\n",
        ),
        ["inputs", "builds"],
    ),
    # one registration at a time
    ("no-group", _in_job(GROUP_LINE, ""), ["concurrency"]),
    (
        "another-group",
        _in_job("      group: register-gora\n", "      group: candidate-build\n"),
        ["concurrency"],
    ),
    (
        "the-group-cancels-a-registration",
        _in_job("      cancel-in-progress: false\n", "      cancel-in-progress: true\n"),
        ["concurrency"],
    ),
    # the source of the token
    (
        "token-from-the-job-changes",
        _in_job(TOKEN_LINE, f"          {SETTING}: ${{{{ needs.changes.outputs.token }}}}\n"),
        ["value"],
    ),
    # Another action given `permission-contents: write` is a write that is not the token's.
    (
        "no-token-step-of-the-apps",
        _not_the_apps_action,
        ["token-step", "value", "order", "builds"],
    ),
    ("token-in-the-job-env", _move_the_token_to_the_job, ["place"]),
    ("token-set-twice", _in_job(LIMIT, f"{LIMIT}{JOB_ENV}"), ["place"]),
    (
        "token-assigned-in-a-script",
        _in_job(
            '          errors="$RUNNER_TEMP/register.err"\n',
            f'          {SETTING}="$COMMIT"\n          errors="$RUNNER_TEMP/register.err"\n',
        ),
        ["place"],
    ),
    # the token step
    (
        "permission-contents-read",
        _in_job("permission-contents: write", "permission-contents: read"),
        ["inputs"],
    ),
    (
        "a-second-write-permission",
        _in_job(
            "permission-metadata: read\n",
            "permission-metadata: read\n          permission-issues: write\n",
        ),
        ["inputs", "builds"],
    ),
    (
        "metadata-write",
        _in_job("permission-metadata: read", "permission-metadata: write"),
        ["inputs", "builds"],
    ),
    (
        "another-permission",
        _in_job(
            "permission-metadata: read\n",
            "permission-metadata: read\n          permission-issues: read\n",
        ),
        ["inputs"],
    ),
    ("a-second-repository", _in_job("repositories: gora\n", "repositories: gora,x\n"), ["inputs"]),
    (
        "skip-token-revoke",
        _in_job(
            "permission-metadata: read\n",
            "permission-metadata: read\n          skip-token-revoke: true\n",
        ),
        ["inputs"],
    ),
    # the order
    (
        "a-step-between-the-token-and-the-command",
        _in_job(COMMAND_STEP, f"      - name: Pause\n        run: echo pause\n\n{COMMAND_STEP}"),
        ["order"],
    ),
    ("the-sync-after-the-command", _sync_after_the_command, ["order"]),
    ("sync-test-in-the-job", _in_job("run: make sync-run", "run: make sync-test"), ["sync"]),
    # the clone
    ("shallow-clone", _in_job("fetch-depth: 0", "fetch-depth: 1"), ["clone"]),
    (
        "credentials-persist",
        _in_job("persist-credentials: false", "persist-credentials: true"),
        ["clone"],
    ),
    # the command
    ("dry-run-added", _in_job(f" {HEAD_FLAG}", f" --dry-run {HEAD_FLAG}"), ["dry-run"]),
    (
        "digest-from-the-job-changes",
        _in_job(f"DIGEST: {BUILD_INDEX}", "DIGEST: ${{ needs.changes.outputs.body }}"),
        ["digest"],
    ),
    (
        "digest-a-literal",
        _in_job(f"DIGEST: {BUILD_INDEX}", f"DIGEST: sha256:{'0' * 64}"),
        ["digest"],
    ),
    (
        "digest-flag-removed",
        _in_job(f" {DIGEST_FLAG}", ""),
        ["digest"],
    ),
    (
        "commit-from-elsewhere",
        _in_job(f"COMMIT: {COMMIT}", "COMMIT: ${{ github.event.after }}"),
        ["command"],
    ),
    (
        "head-removed",
        _in_job(f" {HEAD_FLAG}", ""),
        ["command"],
    ),
    (
        "project-from-the-repository",
        _in_job(f"GORA_PROJECT: {PROJECT}", "GORA_PROJECT: ${{ github.repository }}"),
        ["command"],
    ),
    # the journal
    ("audit-log-removed", _in_job(AUDIT_LINE, ""), ["audit-log"]),
    (
        "audit-log-a-file",
        _in_job(AUDIT_LINE, f"          {AUDIT_LOG}: /tmp/audit.jsonl\n"),
        ["audit-log"],
    ),
    (
        "audit-log-set-again-in-the-job",
        _in_job(LIMIT, f'{LIMIT}    env:\n      {AUDIT_LOG}: "-"\n'),
        ["audit-log"],
    ),
    # a refusal is a red run
    (
        "the-step-continues-on-error",
        _in_job(
            "        id: register\n", "        id: register\n        continue-on-error: true\n"
        ),
        ["failure"],
    ),
    (
        "the-command-or-true",
        _in_job('2>"$errors")', '2>"$errors" || true)'),
        ["failure"],
    ),
    (
        "the-step-exits-zero",
        _in_job('          exit "$status"\n', "          exit 0\n"),
        ["failure"],
    ),
    (
        "errors-are-ignored",
        _in_job('          errors="$RUNNER_TEMP/register.err"\n', "          set +e\n"),
        ["failure"],
    ),
    # nothing builds, signs, writes or pushes
    *[
        (
            f"a-step-that-runs-{word}",
            _append(f"\n      - name: Run it\n        run: {word} x\n"),
            ["builds"],
        )
        for word in ("docker", "crane", "cosign", "syft", "git push", "gh pr create")
    ],
    (
        "a-step-that-writes",
        _append("\n      - name: Run it\n        run: echo write\n"),
        ["builds"],
    ),
]


@pytest.mark.parametrize(
    ("text", "found"), [(d[1], d[2]) for d in DEFECTS], ids=[d[0] for d in DEFECTS]
)
def test_a_defect_is_found_by_the_check_it_is_for(
    text: Callable[[str], str], found: list[str]
) -> None:
    """Each defect is a change of the real file's text, in the job alone, and it is found by
    its own check and, but for the ones named, by no other: with that check deleted the case
    would pass."""
    real = _real()
    broken = text(real)
    assert broken != real
    assert set(names(problems(broken))) == set(found)


def test_the_defects_cover_every_check() -> None:
    """Every check of the file is the one a defect names, and the defects are not made twice."""
    covered = {name for _, _, found in DEFECTS for name in found}
    assert covered >= {
        "needs",
        "scope",
        "concurrency",
        "token-step",
        "inputs",
        "place",
        "value",
        "order",
        "sync",
        "clone",
        "command",
        "dry-run",
        "digest",
        "audit-log",
        "failure",
        "builds",
    }
    assert len({d[0] for d in DEFECTS}) == len(DEFECTS)


@pytest.mark.parametrize(
    ("text", "found"), [(d[1], d[2]) for d in DEFECTS], ids=[d[0] for d in DEFECTS]
)
def test_every_defect_is_found_whatever_the_pins(
    text: Callable[[str], str], found: list[str]
) -> None:
    """A defect finds the pins in the text it changes and copies none: with every action pin
    another commit and another version, it applies and is found by its own checks."""
    real = _real()
    other = REPINNED.sub(OTHER_PIN, real)
    assert other != real
    broken = text(other)
    assert broken != other
    assert set(names(problems(broken))) == set(found)
