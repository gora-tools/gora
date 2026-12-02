"""The workflow that runs the stage loop holds its shape (ADR-023 sections 8 and 11, ADR-024
section 9, ADR-022 section 14).

``.github/workflows/stage-loop.yml`` runs ``gora reconcile``, one run of the stage loop, from the
pipeline's one image by digest, on the end of each Candidate run on ``main``, on a commit status
of a verification the release policy names, every thirty minutes and on a person's dispatch. Its
job ``guard`` refuses any ref but ``main`` and holds the status filter; its job ``reconcile``
checks the history out as data, holds ``GORA_VERSION`` to the rc tag of that version, mints GORA's
App token by client ID with the App's own four permissions and runs the command from the image.
No standard tool knows what holds it to its purpose, so this file reads the workflow and the
release files, offline (TESTING rule 6), and holds each statement the spec makes of it, each
shown red here on a defect of its class (ADR-016 rule 1), made as a change of the real file's
text, before it is trusted on the real file.

Two steps are run, not read. The step that runs the loop is run against a stand-in for ``docker``
for each event that starts it and for one that does not, and the step that holds the version is
run against real temporary git repositories, with real annotated and lightweight tags. The list
of verifications that start the loop is derived from the repository's own release files with
GORA's own loader.

What the test cannot hold: that the workflow runs. It runs on the default branch and nowhere
else, holds the App's key, and its first live run is the Candidate run of the merge that adds it,
which a person reads. Comments of the workflow are free: only the parsed file is read, its keys,
its values and its scripts.
"""

import functools
import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from gora.domain.release_repository import v1alpha1
from gora.domain.release_repository.tree import load_tree
from tests.integration.test_own_release_files import RELEASE_REPOSITORY, _layout_entries
from tests.unit.test_build_workflow import PINNED, _append, _found, _nth, _pin, _replace
from tests.unit.test_candidate import (
    ACTIONS_TOKEN,
    ANY_GITHUB_TOKEN,
    CLIENT_ID,
    DOCKER_RUN,
    GHCR,
    HANDED_OVER,
    IMAGE_DIGEST,
    MAIN,
    OTHER_PIN,
    OTHER_REFS,
    PIPELINE_IMAGE,
    PIPELINE_VERSION,
    PROJECT,
    REPINNED,
    ROOT,
    RUNNER_VARIABLES,
    SETTING,
    STAGE_LOOP_WORKFLOW,
    TOKEN_ACTION,
    Document,
    _guard_exit,
    _indexes,
    _job,
    _load,
    _named,
    _normal,
    _places,
    _scripts,
    _steps,
    _strings,
    _the_one,
    _uses,
    builds,
    checkout_problems,
    expected_argv,
    run_with_a_stand_in_for_docker,
)
from tests.unit.test_candidate import script_problems as candidate_script_problems

WORKFLOW = STAGE_LOOP_WORKFLOW
JOBS = {"guard", "reconcile"}
EXPECTED_TRIGGERS = {
    "workflow_run": {"workflows": ["Candidate"], "types": ["completed"], "branches": ["main"]},
    "status": None,
    "schedule": [{"cron": "17,47 * * * *"}],
    "workflow_dispatch": None,
}
HELD = ("IMAGE", "GORA_VERSION")
# What the App's token is made with: the App's own set, each permission used by the command.
TOKEN_INPUTS = {
    "client-id": CLIENT_ID,
    "private-key": "${{ secrets.GORA_APP_PRIVATE_KEY }}",
    "owner": "gora-tools",
    "repositories": "gora",
    "permission-contents": "write",
    "permission-pull-requests": "write",
    "permission-statuses": "write",
    "permission-metadata": "read",
}
CHECKOUT = "actions/checkout@"
TOKEN_SOURCE = "${{ steps.token.outputs.token }}"
APP_ID_SOURCE = "${{ vars.GORA_APP_ID }}"
SECRETS_READ = frozenset({"GORA_APP_PRIVATE_KEY", "GORA_SLACK_BOT_TOKEN"})
VARIABLES_READ = frozenset(
    {"GORA_APP_CLIENT_ID", "GORA_APP_ID", "GORA_SLACK_ENABLED", "GORA_SLACK_CHANNEL"}
)
SECRET = re.compile(r"secrets\s*\.\s*(\w+)")
VARIABLE = re.compile(r"vars\s*\.\s*(\w+)")
OTHER_SECRET_FORM = re.compile(r"secrets\s*\[|\binherit\b", re.I)
# The settings the container is given, by name and in this order.
LOOP_NAMES = (
    "GORA_PROJECT",
    "GORA_GITHUB_TOKEN",
    "GORA_GITHUB_APP_ID",
    "GORA_VERSION",
    "GORA_AUDIT_LOG",
    "GORA_SLACK_ENABLED",
    "GORA_SLACK_BOT_TOKEN",
    "GORA_SLACK_CHANNEL",
    "GITHUB_ACTIONS",
    "GITHUB_TRIGGERING_ACTOR",
)
# The values of the step's env that are the file's own to hold, each exactly.
LOOP_ENV = {
    "GORA_PROJECT": PROJECT,
    "GORA_GITHUB_TOKEN": TOKEN_SOURCE,
    "GORA_GITHUB_APP_ID": APP_ID_SOURCE,
    "GORA_AUDIT_LOG": "-",
    "GORA_SLACK_ENABLED": "${{ vars.GORA_SLACK_ENABLED }}",
    "GORA_SLACK_CHANNEL": "${{ vars.GORA_SLACK_CHANNEL }}",
    "GORA_SLACK_BOT_TOKEN": "${{ secrets.GORA_SLACK_BOT_TOKEN }}",
    "EVENT": "${{ github.event_name }}",
    "HEAD": "${{ github.event.workflow_run.head_sha }}",
    "CONTEXT": "${{ github.event.context }}",
}
STEP_KEYS_OF_THE_LOOP = {"name", "id", "shell", "env", "run"}
STEP_KEYS_OF_THE_VERSION = {"name", "id", "shell", "run"}
STEPS_IN_ORDER = ("checkout", "version", "token", "loop")


# --- the verifications the policy names ---------------------------------------------------


@functools.cache
def verification_contexts() -> tuple[str, ...]:
    """``<stage>/<artifact>/<name>`` over the stages of ``release-policy.yaml`` in their order,
    the declared artifacts and each stage's effective ``verify``, as GORA's own loader reads
    them: what ``gora reconcile`` acts for when a status event starts it (ADR-024 section 3)."""
    tree = load_tree(_layout_entries(), release_repository=RELEASE_REPOSITORY)
    policy = tree.policy.model
    assert isinstance(policy, v1alpha1.Policy)
    return tuple(
        f"{stage.name}/{artifact}/{name}"
        for stage in policy.spec.stages
        for artifact in sorted(tree.artifacts)
        for name in tree.stage_for(stage.name, artifact).verify
    )


def expected_filter(contexts: tuple[str, ...]) -> str:
    """The condition of the job `guard`: every event but a status, and a status only for a
    context the policy names."""
    listed = json.dumps(list(contexts))
    return f"github.event_name != 'status' || contains(fromJSON('{listed}'), github.event.context)"


# --- the checks: each returns its problems, each problem starts with the name of its check --


def trigger_problems(document: Document) -> list[str]:
    """The end of a Candidate run on main, a status, every thirty minutes and a person's run;
    YAML 1.1 reads the key `on` as true."""
    found = document.get("on", document.get(True))
    if found != EXPECTED_TRIGGERS:
        return [f"triggers: {found!r}, not the four the spec names"]
    return []


def permission_problems(document: Document) -> list[str]:
    """Nothing by default, none in the guard, `contents: read` in `reconcile` alone."""
    bad = []
    if document.get("permissions") != {}:
        bad.append(f"permissions: the workflow grants {document.get('permissions')!r}, not nothing")
    if "permissions" in _job(document, "guard"):
        bad.append(f"permissions: guard holds {_job(document, 'guard')['permissions']!r}")
    if _job(document, "reconcile").get("permissions") != {"contents": "read"}:
        bad.append(
            f"permissions: reconcile holds {_job(document, 'reconcile').get('permissions')!r},"
            " not contents read alone"
        )
    return bad


def guard_problems(document: Document) -> list[str]:
    """The guard checks out nothing, refuses any ref but main, and `reconcile` waits for it."""
    guard = _job(document, "guard")
    if not guard:
        return ["guard: the workflow has no job guard"]
    bad = []
    needs = _job(document, "reconcile").get("needs", [])
    if ([needs] if isinstance(needs, str) else needs) != ["guard"]:
        bad.append(f"guard: reconcile needs {needs!r}, not guard")
    if any("uses" in step for step in _steps(document, "guard")):
        bad.append("guard: the guard checks out or uses an action: it reads the ref alone")
    asked = [step for step in _steps(document, "guard") if step.get("id") == "guard"]
    if (
        len(asked) != 1
        or asked[0].get("shell") != "bash"
        or not isinstance(asked[0].get("run"), str)
    ):
        return [*bad, "guard: no one bash step with the id guard"]
    wrong = [ref for ref in OTHER_REFS if _guard_exit(asked[0]["run"], ref) != 1]
    if _guard_exit(asked[0]["run"], MAIN) != 0:
        wrong.append(MAIN)
    if wrong:
        bad.append(f"guard: the script answers wrongly for {wrong}")
    return bad


def filter_problems(document: Document, contexts: tuple[str, ...]) -> list[str]:
    """The status filter is the condition of the first job, the guard, and nowhere else: a status
    the policy does not name, `gora` included, starts no job. The literal is the set the policy
    names, in its order."""
    bad = []
    if "gora" in contexts:
        bad.append("filter: the policy names the context gora, GORA's own status")
    if _job(document, "guard").get("if") != expected_filter(contexts):
        bad.append(f"filter: the guard runs when {_job(document, 'guard').get('if')!r}")
    if "if" in _job(document, "reconcile"):
        bad.append("filter: reconcile has a condition of its own: it follows the guard")
    return bad


def timeout_problems(document: Document) -> list[str]:
    """The guard is limited to five minutes and `reconcile` to fifteen (TESTING rule 8)."""
    return [
        f"timeout: {name} has timeout-minutes {_job(document, name).get('timeout-minutes')!r},"
        f" not {minutes}"
        for name, minutes in (("guard", 5), ("reconcile", 15))
        if _job(document, name).get("timeout-minutes") != minutes
        or isinstance(_job(document, name).get("timeout-minutes"), bool)
    ]


def environment_problems(document: Document) -> list[str]:
    """`reconcile` is the only job with an environment, and it is `gora`."""
    found = {
        name: job["environment"]
        for name, job in (document.get("jobs") or {}).items()
        if isinstance(job, dict) and "environment" in job
    }
    if found != {"reconcile": "gora"}:
        return [f"environment: {found!r}, not gora on reconcile alone"]
    return []


def concurrency_problems(document: Document) -> list[str]:
    """One run of the loop at a time, none cancelled, on the job and nowhere else."""
    bad = []
    if _job(document, "reconcile").get("concurrency") != {
        "group": "stage-loop",
        "cancel-in-progress": False,
    }:
        bad.append(f"concurrency: reconcile has {_job(document, 'reconcile').get('concurrency')!r}")
    if "concurrency" in document or "concurrency" in _job(document, "guard"):
        bad.append("concurrency: the workflow or the guard has a group")
    return bad


def jobs_problems(document: Document) -> list[str]:
    """The file holds the guard and `reconcile` and no other job, which the checks of those two
    would not see."""
    jobs = document.get("jobs") or {}
    if set(jobs) != JOBS:
        return [f"jobs: {sorted(jobs)}, not guard and reconcile alone"]
    return []


def _step_at(steps: list[dict[str, Any]], name: str) -> int | None:
    if name == "checkout":
        return _the_one(steps, _uses(CHECKOUT))
    if name == "token":
        return _the_one(steps, _uses(TOKEN_ACTION))
    found = [number for number, step in enumerate(steps) if step.get("id") == name]
    return found[0] if len(found) == 1 else None


def order_problems(document: Document) -> list[str]:
    """The four steps in order and no other: the clone, the version, the token, the loop. The
    token is minted last before its use."""
    steps = _steps(document, "reconcile")
    at = [_step_at(steps, name) for name in STEPS_IN_ORDER]
    if at != list(range(len(STEPS_IN_ORDER))) or len(steps) != len(STEPS_IN_ORDER):
        return [f"order: the steps are not {list(STEPS_IN_ORDER)}, and no other"]
    return []


def image_problems(document: Document) -> list[str]:
    """The workflow's env is exactly `IMAGE`, the pipeline's image by digest and by no tag, and
    `GORA_VERSION`; no job, step or script sets either; no other reference to GHCR is named; and
    the one `docker run` is of `"$IMAGE"` and runs `reconcile`."""
    bad = []
    if document.get("env") != {"IMAGE": PIPELINE_IMAGE, "GORA_VERSION": PIPELINE_VERSION}:
        bad.append(f"image: the env is {document.get('env')!r}, not the image and its version")
    for name, job in (document.get("jobs") or {}).items():
        if not isinstance(job, dict):
            continue
        bad += [
            f"image: the job {name} sets {key}" for key in HELD if key in (job.get("env") or {})
        ]
        for step in _steps(document, name):
            bad += [
                f"image: a step of {name} sets {key}"
                for key in HELD
                if key in (step.get("env") or {})
            ]
            if re.search(r"(?<![\w])(?:IMAGE|GORA_VERSION)=", str(step.get("run", ""))):
                bad.append(f"image: a script of {name} sets the image or its version")
    for text in _strings(document):
        bad += [
            f"image: {found[0]!r} is a reference to GHCR beside the pinned image"
            for found in GHCR.finditer(text)
            if found[0] != PIPELINE_IMAGE
        ]
    scripts = [_normal(str(step.get("run", ""))) for step in _steps(document, "reconcile")]
    runs = [script for script in scripts if DOCKER_RUN.search(script)]
    if (
        sum(len(DOCKER_RUN.findall(script)) for script in scripts) != 1
        or len(runs) != 1
        or '"$IMAGE" reconcile' not in runs[0]
    ):
        bad.append('image: reconcile does not run its command once, from "$IMAGE"')
    return bad


def builds_problems(document: Document) -> list[str]:
    """Nothing in either job builds, signs or pushes: `docker` is refused but for `docker run` of
    `"$IMAGE"`."""
    return [
        f"builds: {text!r}"
        for name in sorted(JOBS)
        for text in _strings(_job(document, name))
        if builds(text)
    ]


def clone_problems(document: Document) -> list[str]:
    """The clone is the whole history and the tags, pinned, with no credential kept and nothing
    else asked of it: no ref, no path, no filter."""
    steps = _steps(document, "reconcile")
    checkout = _the_one(steps, _uses(CHECKOUT))
    if checkout is None:
        return ["clone: no one checkout step"]
    step = steps[checkout]
    bad = []
    if not PINNED.fullmatch(str(step["uses"])):
        bad.append(f"clone: {step['uses']} is not pinned by commit")
    given = step.get("with") or {}
    depth = given.get("fetch-depth")
    if type(depth) is not int or depth != 0:
        bad.append(f"clone: fetch-depth is {depth!r}, not 0")
    if given.get("persist-credentials") is not False:
        bad.append(f"clone: persist-credentials is {given.get('persist-credentials')!r}")
    if set(given) != {"fetch-depth", "persist-credentials"}:
        bad.append(f"clone: the checkout is given {sorted(given)}")
    return bad


def token_step_problems(document: Document) -> list[str]:
    """One step makes the token, pinned by commit, with exactly the eight inputs and no other."""
    found = [step for step in _steps(document, "reconcile") if _uses(TOKEN_ACTION)(step)]
    if len(found) != 1:
        return [f"token-step: {len(found)} steps of {TOKEN_ACTION}, not one"]
    bad = []
    if not PINNED.fullmatch(str(found[0]["uses"])):
        bad.append(f"token-step: {found[0]['uses']} is not pinned by commit")
    if found[0].get("id") != "token":
        bad.append(f"token-step: the step's id is {found[0].get('id')!r}, not token")
    given = found[0].get("with") or {}
    if given != TOKEN_INPUTS:
        differ = sorted(
            key for key in {*given, *TOKEN_INPUTS} if given.get(key) != TOKEN_INPUTS.get(key)
        )
        bad.append(f"inputs: the token step differs from the eight inputs in {differ}")
    return bad


def client_id_problems(document: Document) -> list[str]:
    """The token is made by the App's client ID and no `app-id`; the variable GORA_APP_ID is
    named once, as the value of GORA_GITHUB_APP_ID in the env of the step that runs the loop."""
    bad = []
    for step in _steps(document, "reconcile"):
        if _uses(TOKEN_ACTION)(step) and (step.get("with") or {}).get("client-id") != CLIENT_ID:
            bad.append(
                f"client-id: the token step takes {(step.get('with') or {}).get('client-id')!r}"
            )
    bad += [
        f"client-id: {text!r} names the App's numeric id as an input"
        for text in _strings(document)
        if re.search(r"(?<![\w-])app-id(?![\w-])", text)
    ]
    return bad


def app_id_problems(document: Document) -> list[str]:
    """GORA_GITHUB_APP_ID is `vars.GORA_APP_ID` of the environment and has no other source: the
    variable is named nowhere else, and no other text names the setting but the script that hands
    it to the container by name."""
    steps = _steps(document, "reconcile")
    loop = _step_at(steps, "loop")
    if loop is None:
        return ["app-id: no one step runs the loop"]
    bad = []
    env = steps[loop].get("env") or {}
    if env.get("GORA_GITHUB_APP_ID") != APP_ID_SOURCE:
        bad.append(f"app-id: GORA_GITHUB_APP_ID is {env.get('GORA_GITHUB_APP_ID')!r}")
    named = [where for where, text in _named(document) if "GORA_APP_ID" in text]
    if named != [f"/jobs/reconcile/steps/{loop}/env/GORA_GITHUB_APP_ID"]:
        bad.append(f"app-id: the variable GORA_APP_ID is named at {named}")
    return bad


def boundary_problems(document: Document) -> list[str]:
    """The App's token is set once, in the env of the step that runs the loop, from the output
    of the step that makes it; the token of Actions is named nowhere (no `github.token`, no
    `secrets.GITHUB_TOKEN`)."""
    bad = []
    steps = _steps(document, "reconcile")
    loop = _step_at(steps, "loop")
    places = sorted(_places(document))
    if loop is None or places != [f"/jobs/reconcile/steps/{loop}/env"]:
        bad.append(f"place: {SETTING} is set at {places}, not only in the env of the loop step")
    else:
        value = (steps[loop].get("env") or {}).get(SETTING)
        if value != TOKEN_SOURCE:
            bad.append(f"value: {SETTING} is {value!r}, not {TOKEN_SOURCE}")
    bad += [
        f"forbidden: the token of Actions is named in {text!r} at {where}"
        for where, text in _named(document)
        if ACTIONS_TOKEN.search(text) or ANY_GITHUB_TOKEN.search(text)
    ]
    return bad


def secrets_problems(document: Document) -> list[str]:
    """The only secrets read are the App's key and the Slack token, the only variables the four
    the spec names, and no secret is read by any other spelling or inherited."""
    texts = list(_strings(document))
    bad = []
    read = {name for text in texts for name in SECRET.findall(text)}
    if read != SECRETS_READ:
        bad.append(f"secrets: the file reads the secrets {sorted(read)}")
    variables = {name for text in texts for name in VARIABLE.findall(text)}
    if variables != VARIABLES_READ:
        bad.append(f"secrets: the file reads the variables {sorted(variables)}")
    if any(OTHER_SECRET_FORM.search(text) for text in texts):
        bad.append("secrets: a secret is read by another spelling, or inherited")
    return bad


def env_problems(document: Document) -> list[str]:
    """The env of the step that runs the loop is exactly the ten keys the spec names, and the
    ones the other checks do not hold are exactly their values: the project is a literal, the
    journal is standard error, the Slack settings and the three facts of the event. The values
    of the token and of the App's id are `boundary` and `app-id`'s."""
    steps = _steps(document, "reconcile")
    loop = _step_at(steps, "loop")
    if loop is None:
        return ["env: no one step runs the loop"]
    env = steps[loop].get("env") or {}
    bad = (
        [f"env: the step sets {sorted(set(env) ^ set(LOOP_ENV))}"]
        if set(env) != set(LOOP_ENV)
        else []
    )
    bad += [
        f"env: {key} is {env.get(key)!r}, not {want}"
        for key, want in LOOP_ENV.items()
        if key in env and env[key] != want and key not in {SETTING, "GORA_GITHUB_APP_ID"}
    ]
    return bad


def script_problems(document: Document) -> list[str]:
    """No expression in a script (every value reaches it through env), no trace, no echo of a
    token, and no job summary and no output: the pull request and Slack are the record."""
    bad = candidate_script_problems(document)
    bad += [
        f"script: a script writes the summary or an output: {script.splitlines()[0]!r}"
        for script in _scripts(document)
        if "GITHUB_STEP_SUMMARY" in script or "GITHUB_OUTPUT" in script
    ]
    return bad


# --- the command step, run against a stand-in for docker -------------------------------------

PUSHED = "0123456789abcdef0123456789abcdef01234567"
APP_ID = "1234567"
CHANNEL = "C0123456789"
SLACK_HANDED_OVER = "what-the-test-hands-to-slack"
A_CONTEXT = "dev/gora/smoke"
# A context the host could in principle send, which a shell must take as one word.
HOSTILE = 'a b; $(touch pwned) "x" `y` * \\'


def _resolved(
    document: Document, step: dict[str, Any], event: str, head: str, context: str
) -> dict[str, str]:
    """The env a step runs with, the workflow's under the job's under the step's, each expression
    the test knows replaced by its value and any other by a placeholder."""
    known = {
        "steps.token.outputs.token": HANDED_OVER,
        "vars.GORA_APP_ID": APP_ID,
        "vars.GORA_SLACK_ENABLED": "true",
        "vars.GORA_SLACK_CHANNEL": CHANNEL,
        "secrets.GORA_SLACK_BOT_TOKEN": SLACK_HANDED_OVER,
        "github.event_name": event,
        "github.event.workflow_run.head_sha": head,
        "github.event.context": context,
    }
    given: dict[str, Any] = {
        **(document.get("env") or {}),
        **(_job(document, "reconcile").get("env") or {}),
        **(step.get("env") or {}),
    }

    def substitute(match: re.Match[str]) -> str:
        return known.get(match[1], "(an expression the test does not know)")

    return {
        str(key): re.sub(r"\$\{\{\s*([^}]*?)\s*\}\}", substitute, str(value))
        for key, value in given.items()
    }


# (the event, the commit, the context, the arguments the command is given)
EVENTS: list[tuple[str, str, str, tuple[str, ...]]] = [
    ("workflow_run", PUSHED, "", ("reconcile", "--head", PUSHED)),
    ("status", "", A_CONTEXT, ("reconcile", "--status-context", A_CONTEXT)),
    ("status", "", HOSTILE, ("reconcile", "--status-context", HOSTILE)),
    ("schedule", "", "", ("reconcile",)),
    ("workflow_dispatch", "", "", ("reconcile",)),
]
# Events that start no run of the container: red, and docker never called.
OTHER_EVENTS = ["push", "pull_request", "pull_request_review", "release", "check_run", ""]
# What the stand-in answers: (exit code, standard output, standard error), each passed through.
ANSWERS = [
    (0, "a line of the log\n", "a note\n"),
    (1, "", "refused: no\n"),
    (2, "", "usage\n"),
    (3, "{}\n", "x\n"),
]


def loop_problems(document: Document) -> list[str]:
    steps = _steps(document, "reconcile")
    loop = _step_at(steps, "loop")
    if loop is None:
        return ["loop: no one step with the id loop"]
    step = steps[loop]
    bad = []
    extra = set(step) - STEP_KEYS_OF_THE_LOOP
    if extra or step.get("shell") != "bash" or not isinstance(step.get("run"), str):
        return [f"loop: the step is not a bash step with its env and no other key: {sorted(extra)}"]
    script = step["run"]
    for event, head, context, command in EVENTS:
        label = f"loop: for {event} with {context or head or 'nothing'!r}"
        env = {**_resolved(document, step, event, head, context)}
        ran = run_with_a_stand_in_for_docker(script, env, ANSWERS[0])
        settings = tuple(
            f"{name}={({**RUNNER_VARIABLES, **env})[name]}"
            for name in LOOP_NAMES
            if name in {**RUNNER_VARIABLES, **env}
        )
        if ran.calls != 1:
            bad.append(f"{label}, docker is called {ran.calls} times, not once")
        argv = expected_argv(env.get("IMAGE", "(no IMAGE)"), LOOP_NAMES, command)
        if ran.argv != argv:
            bad.append(f"{label}, docker is called with {list(ran.argv)!r}")
        if ran.container != settings or len(settings) != len(LOOP_NAMES):
            bad.append(f"{label}, the container is given {list(ran.container)!r}")
        if any(secret in part for part in ran.argv for secret in (HANDED_OVER, SLACK_HANDED_OVER)):
            bad.append(f"{label}, a token is on the command line")
        if ran.code != 0 or "a line of the log" not in ran.stdout or "a note" not in ran.stderr:
            bad.append(f"{label}, the answer is not passed through: {ran.code}")
        if any(
            secret in text
            for text in (ran.stdout, ran.stderr)
            for secret in (HANDED_OVER, SLACK_HANDED_OVER)
        ):
            bad.append(f"{label}, a token is in the log")
        for status, out, err in ANSWERS[1:]:
            failed = run_with_a_stand_in_for_docker(script, env, (status, out, err))
            if failed.code != status or err.strip() not in failed.stderr:
                bad.append(f"{label}, exit {status} of the command is exit {failed.code}")
    for event in OTHER_EVENTS:
        env = _resolved(document, step, event, PUSHED, A_CONTEXT)
        ran = run_with_a_stand_in_for_docker(script, env, ANSWERS[0])
        if ran.calls != 0 or ran.code != 1 or "::error::" not in ran.stdout:
            bad.append(
                f"loop: for the event {event!r} docker is called {ran.calls} times and the step "
                f"exits {ran.code}, not no call and 1"
            )
    return bad


# --- the version guard, run against real git repositories ------------------------------------

GIT = shutil.which("git")
OTHER_DIGEST = "sha256:" + "1" * 64
OTHER_IMAGE = f"ghcr.io/gora-tools/gora@{OTHER_DIGEST}"
VERSION_TAG = f"v{PIPELINE_VERSION}"
ANOTHER_VERSION = "0.6.2-rc"
PEELED = f"{PIPELINE_VERSION}^{{tag}}"
AFTER_THE_TRAILER = "Fixes: a-line-after-the-trailer-7f3a9c"
# The repositories the guard is run in, named by what their tag is.
REPOSITORIES = (
    "good",
    "none",
    "lightweight",
    "other-digest",
    "renamed",
    "not-last",
    "trailing-space",
    "peeled",
)
# (name, repository, IMAGE, GORA_VERSION, exit code); a value of None is not set at all.
GUARD_CASES: list[tuple[str, str, str | None, str | None, int]] = [
    ("the-record", "good", PIPELINE_IMAGE, PIPELINE_VERSION, 0),
    ("another-digest", "good", OTHER_IMAGE, PIPELINE_VERSION, 1),
    ("another-version-no-tag", "good", PIPELINE_IMAGE, ANOTHER_VERSION, 1),
    ("a-lightweight-tag", "lightweight", PIPELINE_IMAGE, PIPELINE_VERSION, 1),
    ("no-tag", "none", PIPELINE_IMAGE, PIPELINE_VERSION, 1),
    ("the-record-names-another-digest", "other-digest", PIPELINE_IMAGE, PIPELINE_VERSION, 1),
    ("the-record-names-another-version", "renamed", PIPELINE_IMAGE, ANOTHER_VERSION, 1),
    ("the-trailer-is-not-last", "not-last", PIPELINE_IMAGE, PIPELINE_VERSION, 1),
    ("a-space-ends-the-trailer", "trailing-space", PIPELINE_IMAGE, PIPELINE_VERSION, 1),
    # a record that names a version no rc has: only the form of the version refuses it, since
    # `0.6.1-rc^{tag}` is the annotated tag again
    ("the-record-names-a-peeled-version", "peeled", PIPELINE_IMAGE, PEELED, 1),
    ("no-version", "good", PIPELINE_IMAGE, None, 1),
    ("no-image", "good", None, PIPELINE_VERSION, 1),
    *[
        (f"the-version-{shape}", "good", PIPELINE_IMAGE, version, 1)
        for shape, version in {
            "empty": "",
            "without-rc": "0.6.1",
            "with-a-v": "v0.6.1-rc",
            "with-a-number-after-rc": "0.6.1-rc2",
            "with-a-new-line": "0.6.1-rc\n",
            "with-a-space": " 0.6.1-rc",
            "peeled-to-its-tag": "0.6.1-rc^{tag}",
            "peeled-to-its-commit": "0.6.1-rc^{}",
            "of-two-parts": "0.6-rc",
            "with-two-rc": "0.6.1-rc-rc",
        }.items()
    ],
    *[
        (f"the-image-{shape}", "good", image, PIPELINE_VERSION, 1)
        for shape, image in {
            "empty": "",
            "by-a-tag": "ghcr.io/gora-tools/gora:0.6.1-rc",
            "of-another-repository": f"ghcr.io/other/gora@{IMAGE_DIGEST}",
            "of-another-host": f"example.com/gora-tools/gora@{IMAGE_DIGEST}",
            "in-capitals": PIPELINE_IMAGE.replace(IMAGE_DIGEST, IMAGE_DIGEST.upper()),
            "with-a-short-digest": PIPELINE_IMAGE[:-1],
            "with-a-long-digest": PIPELINE_IMAGE + "0",
            "with-a-space": " " + PIPELINE_IMAGE,
            "of-a-digest-alone": IMAGE_DIGEST,
        }.items()
    ],
]


def _git(arguments: list[str], here: Path, env: dict[str, str]) -> None:
    assert GIT is not None, "git is not on the PATH: the version guard cannot be run"
    subprocess.run(
        [GIT, *arguments], cwd=here, env=env, check=True, capture_output=True, text=True, timeout=30
    )


def _message(version: str, digest: str, after: str = "", space: str = "") -> str:
    """A tag message as GORA writes one: a subject, the image, the policy, the fixes, the
    trailer last."""
    return (
        f"gora {version}\n\nImage: ghcr.io/gora-tools/gora@{digest}\n"
        f"Policy digest: sha256:{'0' * 64}\n\nFixes:\n- something (#1) 0123456789ab\n\n"
        f"Gora-candidate: gora {version} {digest}{space}\n{after}"
    )


def _make_repository(here: Path, kind: str, scratch: Path, env: dict[str, str]) -> None:
    """A repository with one commit and the tag the kind names."""
    _git(["init", "-q", "-b", "main"], here, env)
    _git(["commit", "-q", "--allow-empty", "-m", "a commit"], here, env)
    made = {
        "good": (VERSION_TAG, _message(PIPELINE_VERSION, IMAGE_DIGEST)),
        "other-digest": (VERSION_TAG, _message(PIPELINE_VERSION, OTHER_DIGEST)),
        "renamed": (f"v{ANOTHER_VERSION}", _message(PIPELINE_VERSION, IMAGE_DIGEST)),
        "not-last": (VERSION_TAG, _message(PIPELINE_VERSION, IMAGE_DIGEST, AFTER_THE_TRAILER)),
        "trailing-space": (VERSION_TAG, _message(PIPELINE_VERSION, IMAGE_DIGEST, space=" ")),
        "peeled": (VERSION_TAG, _message(PEELED, IMAGE_DIGEST)),
    }
    if kind == "lightweight":
        _git(["tag", VERSION_TAG], here, env)
    elif kind in made:
        name, message = made[kind]
        text = scratch / "message"
        text.write_text(message, encoding="utf-8")
        _git(["tag", "-a", "--cleanup=verbatim", "-F", str(text), name], here, env)
    else:
        assert kind == "none", kind


def run_the_guard(
    script: str, kind: str, image: str | None, version: str | None
) -> tuple[int, str]:
    """The step as GitHub runs a `shell: bash` step in a clone of the kind, with `IMAGE` and
    `GORA_VERSION` as the workflow's env gives them, and nothing else of its own."""
    assert GIT is not None, "git is not on the PATH: the version guard cannot be run"
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw).resolve()
        clone, scratch = root / "clone", root / "scratch"
        clone.mkdir()
        scratch.mkdir()
        env = {
            "PATH": f"{Path(GIT).parent}:/usr/bin:/bin",
            "HOME": str(root),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "a",
            "GIT_AUTHOR_EMAIL": "a@example.com",
            "GIT_COMMITTER_NAME": "a",
            "GIT_COMMITTER_EMAIL": "a@example.com",
        }
        _make_repository(clone, kind, scratch, env)
        given = {
            **env,
            **({} if image is None else {"IMAGE": image}),
            **({} if version is None else {"GORA_VERSION": version}),
        }
        done = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
            cwd=clone,
            env=given,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        return done.returncode, done.stdout + done.stderr


@functools.cache
def _guard_results(script: str) -> tuple[str, ...]:
    """The problems of a script of the version guard, over every case: its exit code is the one
    the case names, an error names the check and echoes nothing of the tag, and the one green case
    says so."""
    bad = []
    for name, kind, image, version, code in GUARD_CASES:
        got, shown = run_the_guard(script, kind, image, version)
        if got != code:
            bad.append(f"version: the case {name} exits {got}, not {code}")
        if code == 1 and "::error::" not in shown:
            bad.append(f"version: the case {name} is red with no error that names the check")
        if any(text in shown for text in (AFTER_THE_TRAILER, OTHER_DIGEST, "Policy digest")):
            bad.append(f"version: the case {name} echoes text of the tag")
    return tuple(bad)


def version_problems(document: Document) -> list[str]:
    """The step that holds the version to the record of its tag: a bash step with a script and
    nothing else of its own (its `IMAGE` and `GORA_VERSION` are the workflow's), which, run in
    real repositories, is green for an annotated tag whose last line is the trailer of this image
    and version, and red for anything else."""
    steps = _steps(document, "reconcile")
    found = _step_at(steps, "version")
    if found is None:
        return ["version: no one step with the id version"]
    step = steps[found]
    if step.get("shell") != "bash" or not isinstance(step.get("run"), str):
        return ["version: the step is not a bash step with a script"]
    extra = set(step) - STEP_KEYS_OF_THE_VERSION
    bad = [f"version: the step also holds {sorted(extra)}"] if extra else []
    return [*bad, *_guard_results(step["run"])]


CHECKS = (
    trigger_problems,
    permission_problems,
    guard_problems,
    timeout_problems,
    environment_problems,
    concurrency_problems,
    jobs_problems,
    order_problems,
    image_problems,
    builds_problems,
    clone_problems,
    token_step_problems,
    client_id_problems,
    app_id_problems,
    boundary_problems,
    secrets_problems,
    env_problems,
    script_problems,
    loop_problems,
    version_problems,
)


def problems(text: str) -> list[str]:
    document = _load(text)
    return [
        *[problem for check in CHECKS for problem in check(document)],
        *filter_problems(document, verification_contexts()),
        *checkout_problems(document, ("reconcile",)),
    ]


def names(found: list[str]) -> list[str]:
    """The check each problem came from, in order."""
    return [problem.split(":")[0] for problem in found]


# --- the real file -----------------------------------------------------------------------------


def _real() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_the_stage_loop_workflow_holds_its_shape() -> None:
    assert problems(_real()) == []


def test_each_thing_the_checks_hold_is_found_at_all() -> None:
    """A check that finds nothing is a gate that cannot fail: each thing is there, and the
    reading of it reads it."""
    text = _real()
    document = _load(text)
    assert document["name"] == "Stage loop"
    assert set(document["jobs"]) == JOBS
    steps = _steps(document, "reconcile")
    assert len(steps) == len(STEPS_IN_ORDER) == 4
    assert [_step_at(steps, name) for name in STEPS_IN_ORDER] == [0, 1, 2, 3]
    assert len(_indexes(steps, _uses(TOKEN_ACTION))) == 1
    assert len(CHECKS) == len({check.__name__ for check in CHECKS})
    # the guard, the version guard and the loop are the three scripts, and the guard runs here
    assert len(list(_scripts(document))) == 3
    assert _guard_exit(next(_scripts(document)), MAIN) == 0
    assert _guard_exit(next(_scripts(document)), "refs/heads/other") == 1
    # the image is by digest and by no tag, and its version is an rc
    assert re.fullmatch(r"ghcr\.io/gora-tools/gora@sha256:[0-9a-f]{64}", PIPELINE_IMAGE)
    assert document["env"] == {"IMAGE": PIPELINE_IMAGE, "GORA_VERSION": PIPELINE_VERSION}
    # the policy names three verifications, one for each stage, and never gora
    assert verification_contexts() == ("dev/gora/smoke", "staging/gora/smoke", "prod/gora/smoke")
    assert "gora" not in verification_contexts()
    # every set the checks compare with is non-empty, so no comparison is vacuous
    assert SECRETS_READ and VARIABLES_READ and LOOP_NAMES and EVENTS and OTHER_EVENTS
    assert {case[1] for case in GUARD_CASES} == set(REPOSITORIES)
    assert sum(1 for case in GUARD_CASES if case[4] == 0) == 1


def test_a_status_starts_the_loop_only_for_a_verification_the_policy_names() -> None:
    """The condition of the first job lets every event through but a status, and a status only
    for a context of `<stage>/<artifact>/<name>` the policy names: the literal is the set GORA's
    loader derives from the release files, and `gora`, GORA's own status, is not in it."""
    document = _load(_real())
    contexts = verification_contexts()
    assert filter_problems(document, contexts) == []
    condition = _job(document, "guard")["if"]
    assert condition == expected_filter(contexts)
    listed = json.loads(re.search(r"fromJSON\('(.*)'\)", condition)[1])  # type: ignore[index]
    assert listed == list(contexts)
    assert "gora" not in listed
    assert "if" not in _job(document, "reconcile")
    assert _job(document, "reconcile")["needs"] == "guard"
    line = f"    if: {condition}\n"
    moved = _replace(line, "")(_real()).replace("    needs: guard\n", f"    needs: guard\n{line}")
    for broken in (
        _replace('"prod/gora/smoke"]', '"prod/gora/smoke", "gora"]')(_real()),
        _replace(', "staging/gora/smoke"', "")(_real()),
        _replace(line, "")(_real()),
        moved,
    ):
        assert broken != _real()
        assert filter_problems(_load(broken), contexts) != []


def test_the_loop_runs_in_the_image_against_a_stand_in_for_docker() -> None:
    """The step that runs the loop, run against a stand-in for `docker` for each event that
    starts it and for the ones that do not: the exact argument vector, every setting by name and
    the value it has, no call for another event, and the command's status passed through."""
    assert loop_problems(_load(_real())) == []


def test_the_version_guard_refuses_a_tag_that_does_not_name_the_image() -> None:
    """The step that holds the version, run in real repositories: green for an annotated tag
    whose last non-empty line is the trailer of this image and version, red for any other digest,
    version, form of tag or shape of the settings, and the error echoes nothing of the tag."""
    document = _load(_real())
    assert version_problems(document) == []
    script = _steps(document, "reconcile")[1]["run"]
    code, shown = run_the_guard(script, "good", PIPELINE_IMAGE, PIPELINE_VERSION)
    assert code == 0
    assert f"the image is the record of v{PIPELINE_VERSION}" in shown
    for kind in ("lightweight", "none", "other-digest", "not-last", "trailing-space"):
        code, shown = run_the_guard(script, kind, PIPELINE_IMAGE, PIPELINE_VERSION)
        assert code == 1, kind
        assert shown.count("::error::") == 1, (kind, shown)
        assert AFTER_THE_TRAILER not in shown and OTHER_DIGEST not in shown, kind
    # a version that would name another object than the tag is refused by its form, whatever
    # the tag says
    code, shown = run_the_guard(script, "good", PIPELINE_IMAGE, f"{PIPELINE_VERSION}^{{tag}}")
    assert code == 1
    assert "GORA_VERSION is not an rc version" in shown
    code, shown = run_the_guard(
        script, "good", f"ghcr.io/other/gora@{IMAGE_DIGEST}", PIPELINE_VERSION
    )
    assert code == 1
    assert "IMAGE is not the GORA image by digest" in shown


# --- each statement is shown red on a defect of its class ------------------------------------

EXTRA_JOB = (
    "\n  extra:\n    runs-on: ubuntu-24.04\n    timeout-minutes: 5\n"
    "    permissions:\n      id-token: write\n    steps:\n      - run: echo hi\n"
)
FILTER_LINE = (
    f"    if: {expected_filter(('dev/gora/smoke', 'staging/gora/smoke', 'prod/gora/smoke'))}\n"
)
VERSION_COMMENT = "      # The workflow's IMAGE and GORA_VERSION are held"
TOKEN_COMMENT = "      # GORA's App, for the one repository"
LOOP_COMMENT = "      # GORA_PROJECT is a literal"
TOKEN_LINE = f"          {SETTING}: {TOKEN_SOURCE}\n"
# The line that opens the steps of `reconcile`, and the env that would hold the token for the job.
AFTER_STEPS = "      # The whole history"
STEPS_OPEN = f"    steps:\n{AFTER_STEPS}"
JOB_ENV_TOKEN = f"    env:\n      {SETTING}: {TOKEN_SOURCE}\n    steps:\n{AFTER_STEPS}"
LOOP_FIRST = '          case "${EVENT:-}" in\n'
LOOP_END = '"$IMAGE" reconcile "$@"\n'
STEP_SCRIPT = "\n      - name: Run it\n        run: {}\n"
LOOP_ENV_LINE = "          EVENT: ${{ github.event_name }}\n"
UNKNOWN_EVENT = (
    '              echo "::error::${EVENT:-(no event)} does not start the stage loop."\n'
    "              exit 1\n"
)
VERSION_ID = "        id: version\n"
NOT_ANNOTATED = (
    '            echo "::error::The rc tag of GORA_VERSION is not an annotated tag of the clone."\n'
)
APP_ID_LINE = f"          GORA_GITHUB_APP_ID: {APP_ID_SOURCE}\n"
CLIENT_LINE = f"          client-id: {CLIENT_ID}\n"
GUARD_STEPS = "    steps:\n      - name: Refuse"
GUARD_END = '          fi\n          echo "reconciling'


def _run_step(script: str) -> Callable[[str], str]:
    """A step that runs ``script`` at the end of the job `reconcile`, the last of the file."""
    return _append(STEP_SCRIPT.format(script))


def _use_step(action: str) -> Callable[[str], str]:
    return _append(f"\n      - name: Use it\n        uses: {action}\n")


def _token_before_the_version_guard(text: str) -> str:
    for anchor in (VERSION_COMMENT, TOKEN_COMMENT, LOOP_COMMENT):
        assert text.count(anchor) == 1, f"{anchor!r} is not in the workflow exactly once"
    version, token, loop = (text.index(a) for a in (VERSION_COMMENT, TOKEN_COMMENT, LOOP_COMMENT))
    assert version < token < loop
    return text[:version] + text[token:loop] + text[version:token] + text[loop:]


def _without_the_version_guard(text: str) -> str:
    assert text.count(VERSION_COMMENT) == 1 and text.count(TOKEN_COMMENT) == 1
    return text[: text.index(VERSION_COMMENT)] + text[text.index(TOKEN_COMMENT) :]


def _a_checkout_in_the_guard(text: str) -> str:
    step = f"      - uses: {_pin(text, 'actions/checkout')}\n"
    return _replace(GUARD_STEPS, f"    steps:\n{step}      - name: Refuse")(text)


# (id, the defect as a change of the real text, the checks that find it)
DEFECTS: list[tuple[str, Callable[[str], str], list[str]]] = [
    # the triggers
    (
        "a-pull-request",
        _replace("  workflow_dispatch:\n", "  workflow_dispatch:\n  pull_request:\n"),
        ["triggers"],
    ),
    (
        "a-pull-request-target",
        _replace("  workflow_dispatch:\n", "  workflow_dispatch:\n  pull_request_target:\n"),
        ["triggers"],
    ),
    (
        "a-review",
        _replace("  workflow_dispatch:\n", "  workflow_dispatch:\n  pull_request_review:\n"),
        ["triggers"],
    ),
    (
        "a-push",
        _replace("  workflow_dispatch:\n", "  workflow_dispatch:\n  push:\n    branches: [main]\n"),
        ["triggers"],
    ),
    ("no-status", _replace("  status:\n", ""), ["triggers"]),
    (
        "no-periodic-run",
        _replace('  schedule:\n    - cron: "17,47 * * * *"\n', ""),
        ["triggers"],
    ),
    ("another-cron", _replace("17,47 * * * *", "0 3 * * *"), ["triggers"]),
    ("no-person", _replace("  workflow_dispatch:\n", ""), ["triggers"]),
    (
        "another-workflow",
        _replace("workflows: [Candidate]", "workflows: [Candidate, CI]"),
        ["triggers"],
    ),
    ("any-branch", _replace("    branches: [main]\n", ""), ["triggers"]),
    ("another-type", _replace("types: [completed]", "types: [requested]"), ["triggers"]),
    # the permissions
    (
        "workflow-grants-read",
        _replace("permissions: {}\n", "permissions:\n  contents: read\n"),
        ["permissions"],
    ),
    (
        "reconcile-writes-contents",
        _replace(
            "      contents: read\n    concurrency:", "      contents: write\n    concurrency:"
        ),
        ["permissions"],
    ),
    (
        "reconcile-holds-id-token",
        _replace(
            "      contents: read\n    concurrency:",
            "      contents: read\n      id-token: write\n    concurrency:",
        ),
        ["permissions"],
    ),
    (
        "reconcile-holds-packages",
        _replace(
            "      contents: read\n    concurrency:",
            "      contents: read\n      packages: read\n    concurrency:",
        ),
        ["permissions", "builds"],
    ),
    (
        "permissions-in-the-guard",
        _replace(
            "    timeout-minutes: 5\n",
            "    timeout-minutes: 5\n    permissions:\n      contents: read\n",
        ),
        ["permissions"],
    ),
    # the guard
    ("guard-not-needed", _replace("    needs: guard\n", ""), ["guard"]),
    ("guard-checks-out", _a_checkout_in_the_guard, ["guard"]),
    ("guard-refuses-main", _replace('!= "refs/heads/main"', '== "refs/heads/main"'), ["guard"]),
    (
        "guard-never-refuses",
        _replace(f"            exit 1\n{GUARD_END}", f"            exit 0\n{GUARD_END}"),
        ["guard"],
    ),
    # the status filter
    ("gora-is-admitted", _replace('"prod/gora/smoke"]', '"prod/gora/smoke", "gora"]'), ["filter"]),
    ("a-context-is-removed", _replace(', "staging/gora/smoke"', ""), ["filter"]),
    (
        "a-context-is-added",
        _replace('"prod/gora/smoke"]', '"prod/gora/smoke", "dev/gora/e2e"]'),
        ["filter"],
    ),
    ("the-filter-is-dropped", _replace(FILTER_LINE, ""), ["filter"]),
    (
        "the-filter-is-on-reconcile",
        lambda text: _replace(FILTER_LINE, "")(text).replace(
            "    needs: guard\n", f"    needs: guard\n{FILTER_LINE}"
        ),
        ["filter"],
    ),
    (
        "every-status-is-admitted",
        _replace("github.event_name != 'status' || ", ""),
        ["filter"],
    ),
    # the limits
    ("guard-without-a-timeout", _replace("    timeout-minutes: 5\n", ""), ["timeout"]),
    ("reconcile-without-a-timeout", _replace("    timeout-minutes: 15\n", ""), ["timeout"]),
    (
        "reconcile-with-a-long-timeout",
        _replace("    timeout-minutes: 15\n", "    timeout-minutes: 360\n"),
        ["timeout"],
    ),
    # the environment
    ("environment-removed", _replace("    environment: gora\n", ""), ["environment"]),
    (
        "environment-renamed",
        _replace("    environment: gora\n", "    environment: prod\n"),
        ["environment"],
    ),
    (
        "environment-on-the-guard",
        _replace("    timeout-minutes: 5\n", "    timeout-minutes: 5\n    environment: gora\n"),
        ["environment"],
    ),
    # the group
    (
        "no-group",
        _replace(
            "    concurrency:\n      group: stage-loop\n      cancel-in-progress: false\n", ""
        ),
        ["concurrency"],
    ),
    (
        "a-running-loop-is-cancelled",
        _replace("cancel-in-progress: false", "cancel-in-progress: true"),
        ["concurrency"],
    ),
    ("another-group", _replace("group: stage-loop", "group: loop"), ["concurrency"]),
    (
        "a-group-of-the-workflow",
        _replace(
            "permissions: {}\n",
            "permissions: {}\n\nconcurrency:\n  group: stage-loop\n  cancel-in-progress: false\n",
        ),
        ["concurrency"],
    ),
    # the jobs and the order
    ("a-job-more", _append(EXTRA_JOB), ["jobs"]),
    (
        "a-step-between-the-token-and-the-loop",
        _replace(LOOP_COMMENT, f"      - name: Pause\n        run: echo pause\n\n{LOOP_COMMENT}"),
        ["order"],
    ),
    ("the-token-before-the-version-guard", _token_before_the_version_guard, ["order"]),
    ("no-version-guard", _without_the_version_guard, ["order", "version"]),
    # one image by digest, and its version
    ("image-by-a-tag", _replace(PIPELINE_IMAGE, "ghcr.io/gora-tools/gora:0.6.1-rc"), ["image"]),
    (
        "image-by-another-digest",
        _replace(PIPELINE_IMAGE, PIPELINE_IMAGE[:-1] + "1"),
        ["image"],
    ),
    ("another-version", _replace("GORA_VERSION: 0.6.1-rc", "GORA_VERSION: 0.6.2-rc"), ["image"]),
    ("no-version", _replace("  GORA_VERSION: 0.6.1-rc\n", ""), ["image", "loop"]),
    (
        "image-set-in-a-job",
        _replace(
            "    environment: gora\n",
            "    environment: gora\n    env:\n      IMAGE: ghcr.io/gora-tools/gora:latest\n",
        ),
        ["image"],
    ),
    (
        "version-set-in-a-job",
        _replace(
            "    environment: gora\n",
            "    environment: gora\n    env:\n      GORA_VERSION: 0.9.9-rc\n",
        ),
        ["image"],
    ),
    (
        "image-set-in-a-step",
        _replace(
            LOOP_ENV_LINE, f"{LOOP_ENV_LINE}          IMAGE: ghcr.io/gora-tools/gora:latest\n"
        ),
        ["image", "env"],
    ),
    (
        "version-set-in-a-step",
        _replace(LOOP_ENV_LINE, f"{LOOP_ENV_LINE}          GORA_VERSION: 0.9.9-rc\n"),
        ["image", "env"],
    ),
    (
        "image-set-in-a-script",
        _replace(LOOP_FIRST, f"          IMAGE=ghcr.io/gora-tools/gora:latest\n{LOOP_FIRST}"),
        ["image", "loop"],
    ),
    (
        "a-docker-run-of-another-image",
        _run_step("docker run --rm alpine version"),
        ["image", "builds", "order"],
    ),
    # A step after the loop is a fifth step, which the order refuses beside its own check.
    ("a-docker-build", _run_step("docker build -t x ."), ["builds", "order"]),
    ("a-docker-login", _run_step("docker login ghcr.io"), ["builds", "order"]),
    (
        "a-docker-push",
        _run_step("docker push ghcr.io/gora-tools/gora"),
        ["builds", "image", "order"],
    ),
    (
        "a-docker-pull-of-another-reference",
        _run_step("docker pull alpine"),
        ["builds", "order"],
    ),
    *[
        (f"a-step-that-runs-{word}", _run_step(f"{word} version"), ["builds", "order"])
        for word in ("crane", "cosign", "syft")
    ],
    # nothing of the checkout runs
    ("make", _run_step("make sync-run"), ["checkout", "order"]),
    ("uv-run", _run_step("uv run --no-sync gora version"), ["checkout", "order"]),
    ("a-script-of-the-gate", _run_step("scripts/gate/versions.sh"), ["checkout", "order"]),
    ("a-script-of-the-checkout", _run_step("./tools/ask.sh"), ["checkout", "order"]),
    ("python-of-the-checkout", _run_step("python3 tools/ask.py"), ["checkout", "order"]),
    ("a-setup-uv-step", _use_step("astral-sh/setup-uv@v10"), ["checkout", "order"]),
    ("a-local-action", _use_step("./.github/actions/ask"), ["checkout", "order"]),
    (
        "a-step-in-a-directory-of-the-checkout",
        _append("\n      - name: Run it\n        working-directory: tools\n        run: echo hi\n"),
        ["checkout", "order"],
    ),
    # the clone
    ("fetch-depth-removed", _replace("          fetch-depth: 0\n", ""), ["clone"]),
    ("a-shallow-clone", _replace("fetch-depth: 0", "fetch-depth: 1"), ["clone"]),
    (
        "a-partial-clone",
        _replace(
            "          fetch-depth: 0\n", "          fetch-depth: 0\n          filter: blob:none\n"
        ),
        ["clone"],
    ),
    (
        "credentials-persist",
        _replace("persist-credentials: false", "persist-credentials: true"),
        ["clone"],
    ),
    (
        "a-checkout-of-a-ref",
        _replace(
            "          persist-credentials: false\n",
            "          persist-credentials: false\n          ref: refs/heads/main\n",
        ),
        ["clone"],
    ),
    (
        "the-checkout-by-a-tag",
        _found(lambda t: _replace(_pin(t, "actions/checkout"), "actions/checkout@v7 # v7.0.1")),
        ["clone"],
    ),
    # the token step
    (
        "the-token-action-by-a-tag",
        _found(
            lambda t: _replace(
                _pin(t, "actions/create-github-app-token"),
                "actions/create-github-app-token@v3 # v3.4.0",
            )
        ),
        ["token-step"],
    ),
    (
        "contents-read",
        _replace("permission-contents: write", "permission-contents: read"),
        ["inputs"],
    ),
    (
        "no-pull-requests",
        _replace("          permission-pull-requests: write\n", ""),
        ["inputs"],
    ),
    ("no-statuses", _replace("          permission-statuses: write\n", ""), ["inputs"]),
    ("no-metadata", _replace("          permission-metadata: read\n", ""), ["inputs"]),
    (
        "a-fifth-permission",
        _replace(
            "          permission-metadata: read\n",
            "          permission-metadata: read\n          permission-issues: read\n",
        ),
        ["inputs"],
    ),
    (
        "administration",
        _replace(
            "          permission-metadata: read\n",
            "          permission-metadata: read\n          permission-administration: read\n",
        ),
        ["inputs"],
    ),
    (
        "packages-permission",
        _replace(
            "          permission-metadata: read\n",
            "          permission-metadata: read\n          permission-packages: read\n",
        ),
        ["inputs", "builds"],
    ),
    (
        "a-second-repository",
        _replace("repositories: gora\n", "repositories: gora,gora-infra\n"),
        ["inputs"],
    ),
    ("another-owner", _replace("owner: gora-tools", "owner: other"), ["inputs"]),
    (
        "skip-token-revoke",
        _replace(
            "          permission-metadata: read\n",
            "          permission-metadata: read\n          skip-token-revoke: true\n",
        ),
        ["inputs"],
    ),
    (
        "the-key-from-elsewhere",
        _replace("secrets.GORA_APP_PRIVATE_KEY", "secrets.OTHER_KEY"),
        ["inputs", "secrets"],
    ),
    # the App's client ID, and nowhere the numeric id as an input
    (
        "app-id-back",
        _replace(CLIENT_LINE, "          app-id: ${{ vars.GORA_APP_ID }}\n"),
        ["inputs", "client-id", "app-id", "secrets"],
    ),
    (
        "another-variable-for-the-client-id",
        _replace(CLIENT_ID, "${{ vars.GORA_APP_CLIENT }}"),
        ["inputs", "client-id", "secrets"],
    ),
    # the source of the App's id
    (
        "the-app-id-from-another-variable",
        _replace(APP_ID_SOURCE, "${{ vars.GORA_APPLICATION_ID }}"),
        ["app-id", "secrets"],
    ),
    (
        "the-app-id-is-a-literal",
        _replace(APP_ID_LINE, "          GORA_GITHUB_APP_ID: 1234567\n"),
        ["app-id", "secrets"],
    ),
    (
        "the-app-id-is-named-twice",
        _replace(APP_ID_LINE, f"{APP_ID_LINE}          OTHER_ID: {APP_ID_SOURCE}\n"),
        ["app-id", "env"],
    ),
    # the source of the token, and the token of Actions
    (
        "token-from-github-token",
        _replace(TOKEN_SOURCE, "${{ github.token }}"),
        ["value", "forbidden"],
    ),
    (
        "token-from-secrets-github-token",
        _replace(TOKEN_SOURCE, "${{ secrets.GITHUB_TOKEN }}"),
        ["value", "forbidden", "secrets"],
    ),
    (
        "token-from-another-step",
        _replace(TOKEN_SOURCE, "${{ steps.version.outputs.token }}"),
        ["value"],
    ),
    (
        "token-in-the-job-env",
        lambda text: _replace(STEPS_OPEN, JOB_ENV_TOKEN)(_replace(TOKEN_LINE, "")(text)),
        ["place", "env"],
    ),
    ("token-set-twice", _replace(STEPS_OPEN, JOB_ENV_TOKEN), ["place"]),
    (
        "the-token-by-value",
        _replace(
            "-e GORA_GITHUB_TOKEN -e GORA_GITHUB_APP_ID",
            "-e GORA_GITHUB_TOKEN=$GORA_GITHUB_TOKEN -e GORA_GITHUB_APP_ID",
        ),
        ["place", "loop"],
    ),
    (
        "actions-token-in-the-step-env",
        _replace(
            LOOP_ENV_LINE,
            f"{LOOP_ENV_LINE}          GORA_REGISTRY_TOKEN: ${{{{ github.token }}}}\n",
        ),
        ["forbidden", "env"],
    ),
    # no secret but the two, no variable but the four
    (
        "a-third-secret",
        _replace(LOOP_ENV_LINE, f"{LOOP_ENV_LINE}          OTHER: ${{{{ secrets.OTHER }}}}\n"),
        ["secrets", "env"],
    ),
    (
        "the-slack-token-from-elsewhere",
        _replace("secrets.GORA_SLACK_BOT_TOKEN", "secrets.SLACK"),
        ["secrets", "env"],
    ),
    (
        "a-fifth-variable",
        _replace(LOOP_ENV_LINE, f"{LOOP_ENV_LINE}          OTHER: ${{{{ vars.OTHER }}}}\n"),
        ["secrets", "env"],
    ),
    (
        "secrets-inherit",
        _replace(LOOP_ENV_LINE, f"{LOOP_ENV_LINE}          OTHER: inherit\n"),
        ["secrets", "env"],
    ),
    # the env of the loop
    (
        "the-project-from-the-repository",
        _replace(f"GORA_PROJECT: {PROJECT}", "GORA_PROJECT: ${{ github.repository }}"),
        ["env"],
    ),
    (
        "the-journal-is-a-file",
        _replace('GORA_AUDIT_LOG: "-"', "GORA_AUDIT_LOG: audit.log"),
        ["env"],
    ),
    (
        "slack-is-a-literal",
        _replace(
            "GORA_SLACK_ENABLED: ${{ vars.GORA_SLACK_ENABLED }}", 'GORA_SLACK_ENABLED: "true"'
        ),
        ["env", "secrets"],
    ),
    (
        "the-commit-from-elsewhere",
        _replace("HEAD: ${{ github.event.workflow_run.head_sha }}", "HEAD: ${{ github.sha }}"),
        ["env", "loop"],
    ),
    (
        "the-context-from-elsewhere",
        _replace(
            "CONTEXT: ${{ github.event.context }}", "CONTEXT: ${{ github.event.description }}"
        ),
        ["env", "loop"],
    ),
    (
        "the-event-from-the-ref",
        _replace("EVENT: ${{ github.event_name }}", "EVENT: ${{ github.ref }}"),
        ["env", "loop"],
    ),
    # the scripts
    (
        "expression-in-the-script",
        _replace('--head "$HEAD"', '--head "${{ github.event.workflow_run.head_sha }}"'),
        ["script", "loop"],
    ),
    ("trace", _replace(LOOP_FIRST, f"          set -x\n{LOOP_FIRST}"), ["script"]),
    (
        "echo-of-the-token",
        _replace(LOOP_END, f'{LOOP_END}          echo "$GORA_GITHUB_TOKEN"\n'),
        ["script", "loop"],
    ),
    (
        "dump-of-the-environment",
        _replace(LOOP_END, f"{LOOP_END}          printenv\n"),
        ["script", "loop"],
    ),
    (
        "a-job-summary",
        _replace(LOOP_END, f'{LOOP_END}          echo hi >> "$GITHUB_STEP_SUMMARY"\n'),
        ["script"],
    ),
    # the loop: the arguments come from the event alone, and the container is run as the spec says
    (
        "head-on-a-status",
        _replace('set -- --status-context "$CONTEXT"', 'set -- --head "$CONTEXT"'),
        ["loop"],
    ),
    (
        "status-context-on-a-run",
        _replace('set -- --head "$HEAD"', 'set -- --status-context "$HEAD"'),
        ["loop"],
    ),
    (
        "the-head-of-a-schedule",
        _replace(
            "schedule | workflow_dispatch) set -- ;;",
            'schedule | workflow_dispatch) set -- --head "$HEAD" ;;',
        ),
        ["loop"],
    ),
    (
        "an-unknown-event-runs-the-container",
        _replace(UNKNOWN_EVENT, "              set --\n"),
        ["loop"],
    ),
    (
        "the-status-of-the-command-is-lost",
        _replace('"$IMAGE" reconcile "$@"', '"$IMAGE" reconcile "$@" || true'),
        ["loop"],
    ),
    (
        "no-version-for-the-container",
        _replace("-e GORA_GITHUB_APP_ID -e GORA_VERSION \\", "-e GORA_GITHUB_APP_ID \\"),
        ["loop"],
    ),
    (
        "no-actor-for-the-journal",
        _replace(" -e GITHUB_ACTIONS -e GITHUB_TRIGGERING_ACTOR", " -e GITHUB_ACTIONS"),
        ["loop"],
    ),
    (
        "a-setting-by-value",
        _replace("-e GORA_PROJECT ", "-e GORA_PROJECT=$GORA_PROJECT "),
        ["loop"],
    ),
    (
        "the-slack-token-by-value",
        _replace("-e GORA_SLACK_BOT_TOKEN", "-e GORA_SLACK_BOT_TOKEN=$GORA_SLACK_BOT_TOKEN"),
        ["loop"],
    ),
    ("the-mount-is-writable", _replace(',readonly"', '"'), ["loop"]),
    ("the-image-is-not-read-only", _replace(" --read-only", ""), ["loop"]),
    (
        "the-working-directory-is-not-the-clone",
        _replace("--workdir /work", "--workdir /tmp"),
        ["loop"],
    ),
    (
        "another-command",
        _replace('"$IMAGE" reconcile "$@"', '"$IMAGE" reconcile --dry-run "$@"'),
        ["loop"],
    ),
    # the version guard
    (
        "the-version-guard-takes-a-lightweight-tag",
        _replace('[ "$kind" != "tag" ]', '[ -z "$kind" ]'),
        ["version"],
    ),
    (
        "the-version-guard-never-refuses-a-tag",
        _nth(f"{NOT_ANNOTATED}            exit 1\n", f"{NOT_ANNOTATED}            exit 0\n", 0, 1),
        ["version"],
    ),
    (
        "the-trailer-need-not-be-last",
        _replace(
            "awk 'NF { line = $0 } END { print line }'",
            "awk '/^Gora-candidate: / { line = $0 } END { print line }'",
        ),
        ["version"],
    ),
    (
        "the-trailer-is-any-digest",
        _replace(
            '[ "$last" != "Gora-candidate: gora ${GORA_VERSION} ${IMAGE#*@}" ]',
            '[[ "$last" != "Gora-candidate: gora ${GORA_VERSION} "* ]]',
        ),
        ["version"],
    ),
    (
        "the-version-is-any-rc",
        _replace(r"+-rc$ ]]", r"+-rc.*$ ]]"),
        ["version"],
    ),
    (
        "the-image-is-any-repository",
        _replace(r"^ghcr\.io/gora-tools/gora@sha256:", r"^ghcr\.io/[a-z-]+/[a-z-]+@sha256:"),
        ["version"],
    ),
    (
        "the-version-step-has-its-own-version",
        _replace(VERSION_ID, f"{VERSION_ID}        env:\n          GORA_VERSION: 0.9.9-rc\n"),
        ["version", "image"],
    ),
    (
        "the-version-step-continues-on-error",
        _replace(VERSION_ID, f"{VERSION_ID}        continue-on-error: true\n"),
        ["version"],
    ),
    (
        "the-version-step-has-a-condition",
        _replace(VERSION_ID, f"{VERSION_ID}        if: github.event_name == 'schedule'\n"),
        ["version"],
    ),
]


@pytest.mark.parametrize(
    ("text", "found"), [(d[1], d[2]) for d in DEFECTS], ids=[d[0] for d in DEFECTS]
)
def test_a_defect_is_found_by_the_check_it_is_for(
    text: Callable[[str], str], found: list[str]
) -> None:
    """Each defect is a change of the real file's text, made around the values it holds, and it
    is found by its own check and, but for the ones named, by no other: with that check deleted
    the case would pass."""
    real = _real()
    broken = text(real)
    assert broken != real
    assert set(names(problems(broken))) == set(found)


@pytest.mark.parametrize(
    ("text", "found"), [(d[1], d[2]) for d in DEFECTS], ids=[d[0] for d in DEFECTS]
)
def test_every_defect_is_found_whatever_the_pins(
    text: Callable[[str], str], found: list[str]
) -> None:
    """A defect finds the pins in the text it changes and copies none: with every action pin
    another commit and another version, it applies and is found by its own checks."""
    other = REPINNED.sub(OTHER_PIN, _real())
    assert other != _real()
    broken = text(other)
    assert broken != other
    assert set(names(problems(broken))) == set(found)


def test_the_defects_cover_every_check() -> None:
    """Every check of the file is the one a defect names, and no defect is made twice."""
    covered = {name for _, _, found in DEFECTS for name in found}
    assert covered == {
        "triggers",
        "permissions",
        "guard",
        "filter",
        "timeout",
        "environment",
        "concurrency",
        "jobs",
        "order",
        "image",
        "builds",
        "checkout",
        "clone",
        "token-step",
        "inputs",
        "client-id",
        "app-id",
        "place",
        "value",
        "forbidden",
        "secrets",
        "env",
        "script",
        "loop",
        "version",
    }
    assert len({d[0] for d in DEFECTS}) == len(DEFECTS)


def test_the_guard_script_is_the_one_the_candidate_workflow_runs() -> None:
    """The guard refuses any ref but main as the guard of candidate.yml does: the same test of
    the same ref, so one refusal is held by two files."""
    candidate = _load((ROOT / ".github" / "workflows" / "candidate.yml").read_text("utf-8"))
    ours = _steps(_load(_real()), "guard")[0]["run"]
    theirs = _steps(candidate, "guard")[0]["run"]
    test = 'if [ "${GITHUB_REF:-}" != "refs/heads/main" ]; then'
    assert test in ours and test in theirs
