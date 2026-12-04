"""The workflow that asks GORA which artifacts a commit is a candidate of holds its shape
(ADR-022 sections 4 and 14, ADR-006, the note on the reader's token).

``.github/workflows/candidate.yml`` mints GORA's App token, narrowed to read, in the job
``changes`` of the environment ``gora``, and hands it to ``gora changes`` as
``GORA_GITHUB_TOKEN``; its job ``register`` mints one of its own for ``gora register``, and
hands that command the token of Actions as ``GORA_REGISTRY_TOKEN``, for the registry tag
(ADR-022 section 14): the one place, and the one spelling, the file names that token. The core
passes any installation token, so what the token is, is decided where it is made: this file.
Read from the file itself, offline (TESTING rule 6): each check is a function of the workflow's
text, and each statement is shown red here on a defect of its class (ADR-0016 rule 1), made as a
change of the real file's text, before it is trusted on the real file.

The jobs ``changes`` and ``register``, which hold the App's key, run GORA from one image by digest,
the pipeline's own, the same as ``attest.yml``'s, with the checkout mounted read-only as data and
nothing of it run: no script, no ``make``, no ``uv``, no local action, no ``setup-uv``. The one
use of ``docker`` is ``docker run`` of ``"$IMAGE"``. Each of the two command steps is run here
against a stand-in for ``docker`` (``run_with_a_stand_in_for_docker``, which
``test_candidate_register.py`` uses too), and every token the file mints is made by the App's
client ID.

The file has five jobs: ``guard`` and ``changes``, which read and neither build nor sign, and
``build``, a call of ``build.yml`` that holds the registry and the OIDC token for it and no GORA
identity (no environment, no secret passed or inherited); what ``build.yml`` holds is
``tests/unit/test_build_workflow.py``'s. The fourth, ``register``, builds and signs nothing,
writes the rc tag through its own token and the registry tag through the run's own, and the
invariants of its own, its two ``write``s included, are ``tests/unit/test_candidate_register.py``'s:
this file holds the set of jobs, the environments, the places the tokens are set, the limits and
what no job that reads holds, ``register``'s ``packages: write`` the one exemption. The fifth,
``attest``, is a call of ``attest.yml`` as ``build`` is of ``build.yml``, the last job of the file:
it holds the four permissions of the called job, which signs and pushes GORA's verification
summary, and no GORA identity, and ``tests/unit/test_attest_workflow.py`` holds it and the
workflow it calls. The defects of this file change the text of the file before the job
``register``, where each anchor appears once, and keep the rest, but for the places of the token of
Actions and the step ``packages`` appends, which change the job ``register`` alone.

What the test holds is the token's source in this file. The core still passes any installation
token, and a first live run on ``main`` is the only proof that the job runs. Comments of the
workflow are free: only the parsed file is read, its keys, its values and its scripts.
"""

import copy
import functools
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "candidate.yml"
ATTEST_WORKFLOW = ROOT / ".github" / "workflows" / "attest.yml"
STAGE_LOOP_WORKFLOW = ROOT / ".github" / "workflows" / "stage-loop.yml"

# The pipeline's one image, by digest and by no tag: the image of v0.7.0-rc, registered on 28958a2
# (the merge of #227) by Candidate run 47184784783. candidate.yml, attest.yml and stage-loop.yml
# each name exactly it, and stage-loop.yml names its version, which a state file records as the
# GORA that wrote it (the image does not carry it, L9).
IMAGE_DIGEST = "sha256:2f710aea68f63a5c6fc54a7dfa69b48737629d0169975aa3e14e3e7e0d59f66f"
PIPELINE_IMAGE = f"ghcr.io/gora-tools/gora@{IMAGE_DIGEST}"
PIPELINE_VERSION = "0.7.0-rc"
# The jobs that hold the App's key, and the one command each runs from the image.
KEY_JOBS = ("changes", "register")
ASK_COMMAND = '"$IMAGE" changes'
REGISTER_COMMAND = '"$IMAGE" register'

TOKEN_ACTION = "actions/create-github-app-token@"
SETTING = "GORA_GITHUB_TOKEN"
EXPECTED_TRIGGERS = {"push": {"branches": ["main"]}, "workflow_dispatch": None}
CLIENT_ID = "${{ vars.GORA_APP_CLIENT_ID }}"
EXPECTED_INPUTS = {
    "client-id": CLIENT_ID,
    "private-key": "${{ secrets.GORA_APP_PRIVATE_KEY }}",
    "owner": "gora-tools",
    "repositories": "gora",
    "permission-contents": "read",
    "permission-metadata": "read",
}
PROJECT = "github.com/gora-tools/gora"
COMMIT = "${{ github.sha }}"
# How the step that asks gives the pushed commit as the head.
ASK_HEAD = '--head "$COMMIT"'
# The refs the guard is run with: only the first passes.
MAIN = "refs/heads/main"
OTHER_REFS = [
    "refs/heads/feature",
    "refs/heads/main2",
    "refs/heads/Main",
    "refs/tags/v0.2.1-rc",
    "refs/pull/1/merge",
    "main",
    "",
]

# A setting of the token: a key of that name, or a script that assigns it.
ASSIGNS = re.compile(rf"{SETTING}\s*=")
# The token of Actions, in any spelling a workflow has: `github.token`, `secrets.GITHUB_TOKEN`
# and a GITHUB_TOKEN that is not GORA's variable. It is named once, in one spelling: the value of
# GORA_REGISTRY_TOKEN in the step of `register` that runs `gora register`.
ACTIONS_TOKEN = re.compile(r"github\s*\.\s*token|github\s*\[\s*['\"]token['\"]\s*\]", re.I)
ANY_GITHUB_TOKEN = re.compile(r"(?<!GORA_)GITHUB_TOKEN")
REGISTRY_SETTING = "GORA_REGISTRY_TOKEN"
ACTIONS_SOURCE = "${{ github.token }}"
EXPRESSION = re.compile(r"\$\{\{")
TRACE = re.compile(r"(?m)^\s*set\s+(?:-\w*\s+)*[-+]\w*x|xtrace")
ECHOES_TOKEN = re.compile(r"(?mi)^\s*(?:echo|printf)\b.*token")
DUMPS_ENV = re.compile(r"(?m)^\s*(?:env|printenv|export\s+-p)\s*$")
BUILDS = re.compile(r"crane|cosign|syft|packages", re.I)
# `docker` has a rule of its own, which `builds` applies with BUILDS: the one use a job that reads
# may make is `docker run` of the pipeline's image, `"$IMAGE"`, and any other word `docker` (a
# build, a push, a login, a pull, a run of another reference) is refused.
DOCKER = re.compile(r"docker", re.I)
DOCKER_USE = re.compile(r'(?<![\w./-])docker run [^|;&]*?"\$IMAGE"(?= )')
DOCKER_RUN = re.compile(r"(?<![\w./-])docker run\b")
# What neither `guard` nor `changes` holds: they neither build, sign nor write; the job `build`
# calls the workflow that does, and holds the registry and the OIDC token for it. `register`
# holds two `write`s, its token's `permission-contents: write` and its own `packages: write`,
# which tests/unit/test_candidate_register.py holds to those two.
WRITES = re.compile(r"id-token|\bwrite\b")
# The jobs that run steps, and build nothing: `register` writes two tags, and builds nothing.
READING_JOBS = ("guard", "changes", "register")
# The jobs `jobs` reads for a write: `register` writes the rc tag through its token and the
# registry tag through the run's own token, and is read by test_candidate_register.py.
NEVER_WRITING_JOBS = tuple(name for name in READING_JOBS if name != "register")
CALLER_PERMISSIONS = {"contents": "read", "packages": "write", "id-token": "write"}
CALLED = "./.github/workflows/build.yml"
# spec.image of artifacts/gora/artifact.yaml, the image the called workflow pushes to.
IMAGE = "ghcr.io/gora-tools/gora"
BUILD_IF = (
    "github.event_name == 'push' && "
    "contains(fromJSON(needs.changes.outputs.body).artifacts.*.name, 'gora')"
)
# A read of a secret in an expression, in any spelling.
SECRET = re.compile(r"secrets\s*[.\[]|\binherit\b", re.I)
# A reference to GHCR with a path: the pipeline's image and the artifact's repository alone.
GHCR = re.compile(r"ghcr\.io/[^\s\"']*")
ALLOWED_REFERENCES = frozenset({PIPELINE_IMAGE, IMAGE})
# What runs a file of the checkout, or a tool that would: a path, a script, a build tool, an
# interpreter, a sourced file. The container's read-only mount of the workspace is the one place
# the workspace is named.
RUNS_THE_CHECKOUT = re.compile(
    r"(?<![\w$/.-])\.{1,2}/|(?<![\w/])scripts/|\.sh\b"
    r"|(?<![\w-])(?:make|uv|uvx|pip3?|python3?|node|npm|npx|source|bash|sh|eval|exec)(?![\w-])"
)
MOUNT = re.compile(r'--mount "type=bind,source=\$\{GITHUB_WORKSPACE\},target=/work[^"]*"')
# The actions a job that holds the key may use: the checkout, and the App's token.
KEY_ACTIONS = ("actions/checkout@", TOKEN_ACTION)

Document = dict[Any, Any]


# --- reading the workflow ------------------------------------------------------------------


def _load(text: str) -> Document:
    document: Document = yaml.safe_load(text)
    return document


def _job(document: Document, name: str) -> dict[str, Any]:
    job = (document.get("jobs") or {}).get(name)
    return job if isinstance(job, dict) else {}


def _steps(document: Document, name: str) -> list[dict[str, Any]]:
    return [step for step in _job(document, name).get("steps") or [] if isinstance(step, dict)]


def _strings(node: Any) -> Iterator[str]:
    """Every key and every value of the parsed file that is text: keys, values and scripts."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str):
                yield key
            yield from _strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _strings(item)
    elif isinstance(node, str):
        yield node


def _scripts(document: Document) -> Iterator[str]:
    for name in document.get("jobs") or {}:
        for step in _steps(document, name):
            if isinstance(step.get("run"), str):
                yield step["run"]


def _places(node: Any, path: str = "") -> Iterator[str]:
    """Where the token is set: the mapping that holds a key of its name, or the script that
    assigns it."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == SETTING:
                yield path
            yield from _places(value, f"{path}/{key}")
    elif isinstance(node, list):
        for number, item in enumerate(node):
            yield from _places(item, f"{path}/{number}")
    elif isinstance(node, str) and ASSIGNS.search(node):
        yield path


def _indexes(steps: list[dict[str, Any]], match: Callable[[dict[str, Any]], bool]) -> list[int]:
    return [number for number, step in enumerate(steps) if match(step)]


def _uses(prefix: str) -> Callable[[dict[str, Any]], bool]:
    return lambda step: str(step.get("uses", "")).startswith(prefix)


def _runs(part: str) -> Callable[[dict[str, Any]], bool]:
    return lambda step: part in str(step.get("run", ""))


def _the_one(steps: list[dict[str, Any]], match: Callable[[dict[str, Any]], bool]) -> int | None:
    found = _indexes(steps, match)
    return found[0] if len(found) == 1 else None


# --- the checks: each returns its problems, each problem starts with the name of its check -


def trigger_problems(document: Document) -> list[str]:
    """Only a push to main and a person's run; YAML 1.1 reads the key `on` as true."""
    found = document.get("on", document.get(True))
    if found != EXPECTED_TRIGGERS:
        return [f"triggers: {found!r}, not a push to main and workflow_dispatch alone"]
    return []


def permission_problems(document: Document) -> list[str]:
    """Nothing by default, `contents: read` in `changes` alone: no write, no id-token (the two
    jobs that read neither build nor sign), none in the guard; the job `build`, which calls the
    workflow that does, holds the registry and the OIDC token and nothing else."""
    bad = []
    if document.get("permissions") != {}:
        bad.append(f"permissions: the workflow grants {document.get('permissions')!r}, not nothing")
    if "permissions" in _job(document, "guard"):
        bad.append(f"permissions: guard holds {_job(document, 'guard')['permissions']!r}")
    if _job(document, "changes").get("permissions") != {"contents": "read"}:
        bad.append(
            f"permissions: changes holds {_job(document, 'changes').get('permissions')!r},"
            " not contents read alone"
        )
    if _job(document, "build").get("permissions") != CALLER_PERMISSIONS:
        bad.append(
            f"permissions: build holds {_job(document, 'build').get('permissions')!r},"
            " not contents read, packages write and id-token write alone"
        )
    return bad


def _guard_exit(script: str, ref: str) -> int:
    """The guard's script as GitHub runs a `shell: bash` step, with nothing but the ref set."""
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        env={"PATH": "/usr/bin:/bin", "GITHUB_REF": ref},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return done.returncode


def guard_problems(document: Document) -> list[str]:
    """The guard checks out nothing, refuses any ref but main, and `changes` waits for it."""
    guard = _job(document, "guard")
    if not guard:
        return ["guard: the workflow has no job guard"]
    bad = []
    needs = _job(document, "changes").get("needs", [])
    if "guard" not in ([needs] if isinstance(needs, str) else needs):
        bad.append("guard: changes does not need guard")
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


def timeout_problems(document: Document) -> list[str]:
    """A limit on the jobs that run steps (TESTING rule 8; the generic test holds it for every
    workflow)."""
    bad = []
    for name in READING_JOBS:
        minutes = _job(document, name).get("timeout-minutes")
        if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes <= 0:
            bad.append(f"timeout: {name} has no timeout-minutes")
    return bad


def environment_problems(document: Document) -> list[str]:
    """`changes` and `register` are the only jobs with an environment, and it is `gora`."""
    found = {
        name: job["environment"]
        for name, job in (document.get("jobs") or {}).items()
        if isinstance(job, dict) and "environment" in job
    }
    if found != {"changes": "gora", "register": "gora"}:
        return [f"environment: {found!r}, not gora on changes and register alone"]
    return []


def jobs_problems(document: Document) -> list[str]:
    """The file holds no job but `guard`, `changes`, `build`, `register` and `attest`, and no
    `id-token` or `write` appears under `guard` or `changes`: a sixth job, which the checks of the
    five named would not see, is found. `build` may hold `packages: write` and `id-token: write`,
    which `permissions` holds to exactly those; `register` its token's `permission-contents:
    write`, which tests/unit/test_candidate_register.py holds to that one; `attest` the four
    permissions of the job it calls, which tests/unit/test_attest_workflow.py holds."""
    jobs = document.get("jobs") or {}
    bad = []
    if set(jobs) != {"guard", "changes", "build", "register", "attest"}:
        bad.append(f"jobs: {sorted(jobs)}, not guard, changes, build, register and attest alone")
    bad += [
        f"jobs: {text!r} appears under {name}"
        for name in NEVER_WRITING_JOBS
        for text in _strings(_job(document, name))
        if WRITES.search(text)
    ]
    return bad


def build_problems(document: Document) -> list[str]:
    """The job `build` is a call of build.yml and holds no GORA identity: it waits for
    `changes`, runs on a push when the answer names gora, passes the image alone, has no
    environment, no secret passed or inherited, one group that cancels nothing, and no limit of
    its own (GitHub refuses one on a call)."""
    job = _job(document, "build")
    if not job:
        return ["build: the workflow has no job build"]
    needs = job.get("needs", [])
    bad = []
    if ([needs] if isinstance(needs, str) else needs) != ["changes"]:
        bad.append(f"build: needs {needs!r}, not changes")
    if job.get("uses") != CALLED:
        bad.append(f"build: uses {job.get('uses')!r}, not {CALLED}")
    if job.get("with") != {"image": IMAGE}:
        bad.append(f"build: passes {job.get('with')!r}, not the image alone")
    if job.get("if") != BUILD_IF:
        bad.append(f"build: runs when {job.get('if')!r}")
    if job.get("concurrency") != {"group": "candidate-build", "cancel-in-progress": False}:
        bad.append(f"build: concurrency is {job.get('concurrency')!r}")
    bad += [
        f"build: has {key}"
        for key in ("environment", "secrets", "timeout-minutes", "steps", "runs-on")
        if key in job
    ]
    if any(SECRET.search(text) for text in _strings(job)):
        bad.append("build: reads a secret")
    return bad


def _normal(script: str) -> str:
    """A script as one line: continued lines joined, every run of white space one space."""
    return " ".join(script.replace("\\\n", " ").split())


def builds(text: str) -> bool:
    """Whether a string of a job that reads builds, signs or pushes: a tool of BUILDS, or a word
    `docker` that is not part of `docker run` of `"$IMAGE"`."""
    normal = _normal(text)
    return bool(BUILDS.search(normal)) or len(DOCKER.findall(normal)) != len(
        DOCKER_USE.findall(normal)
    )


def workflow_image_problems(label: str, document: Document) -> list[str]:
    """The workflow's env is exactly `IMAGE`, the pipeline's image by digest and by no tag, and
    no job, step or script sets it: one image for every job, the same in both files."""
    bad = []
    if document.get("env") != {"IMAGE": PIPELINE_IMAGE}:
        bad.append(f"image: the env of {label} is {document.get('env')!r}, not the pinned image")
    for name, job in (document.get("jobs") or {}).items():
        if not isinstance(job, dict):
            continue
        if "IMAGE" in (job.get("env") or {}):
            bad.append(f"image: the job {name} of {label} sets IMAGE")
        for step in _steps(document, name):
            if "IMAGE" in (step.get("env") or {}):
                bad.append(f"image: a step of {name} of {label} sets IMAGE")
            if re.search(r"(?<![\w])IMAGE=", str(step.get("run", ""))):
                bad.append(f"image: a script of {name} of {label} sets IMAGE")
    return bad


def image_problems(document: Document) -> list[str]:
    """The jobs that hold the key run the pipeline's one image: the workflow's `IMAGE` is it, no
    other reference to GHCR is named beside the artifact's repository, and each job runs its
    command, once, as `docker run ... "$IMAGE" <command>`."""
    bad = workflow_image_problems("candidate.yml", document)
    for text in _strings(document):
        bad += [
            f"image: {found[0]!r} is a reference to GHCR beside the pinned image"
            for found in GHCR.finditer(text)
            if found[0] not in ALLOWED_REFERENCES
        ]
    for name, command in (("changes", ASK_COMMAND), ("register", REGISTER_COMMAND)):
        scripts = [_normal(str(step.get("run", ""))) for step in _steps(document, name)]
        runs = [script for script in scripts if DOCKER_RUN.search(script)]
        if (
            sum(len(DOCKER_RUN.findall(script)) for script in scripts) != 1
            or len(runs) != 1
            or command not in runs[0]
        ):
            bad.append(f'image: {name} does not run its command once, from "$IMAGE"')
    return bad


def checkout_problems(document: Document, jobs: tuple[str, ...] = KEY_JOBS) -> list[str]:
    """Nothing of the checkout runs in a job that holds the App's key: the only actions are the
    checkout and the App's token action (no local action, no `setup-uv`), no step runs in a
    directory of the checkout, and no script names a path, a script, `make`, `uv`, an interpreter
    or the workspace beside the container's read-only mount."""
    bad = []
    for name in jobs:
        if "working-directory" in set(_strings(_job(document, name))):
            bad.append(f"checkout: a step of {name} runs in a directory of the checkout")
        for step in _steps(document, name):
            used = str(step.get("uses", ""))
            if used and not used.startswith(KEY_ACTIONS):
                bad.append(
                    f"checkout: {name} uses {used.split('@')[0]}, "
                    "no action but the checkout and the App's token"
                )
            script = MOUNT.sub("", _normal(str(step.get("run", ""))))
            if RUNS_THE_CHECKOUT.search(script):
                bad.append(f"checkout: a script of {name} may run a file of the checkout")
            if "GITHUB_WORKSPACE" in script or "github.workspace" in script:
                bad.append(f"checkout: a script of {name} names the workspace beside its mount")
    return bad


def client_id_problems(document: Document) -> list[str]:
    """Every token step of the file takes the App's client ID, and no text of the file names
    `app-id` or the variable GORA_APP_ID."""
    bad = []
    for name in document.get("jobs") or {}:
        for step in _steps(document, name):
            if _uses(TOKEN_ACTION)(step):
                given = (step.get("with") or {}).get("client-id")
                if given != CLIENT_ID:
                    bad.append(f"client-id: the token step of {name} takes {given!r}, not it")
    bad += [
        f"client-id: {text!r} names the App's numeric id"
        for text in _strings(document)
        if "GORA_APP_ID" in text or re.search(r"(?<![\w-])app-id(?![\w-])", text)
    ]
    return bad


def token_step_problems(document: Document) -> list[str]:
    """One step makes the token, with exactly the six inputs and no other."""
    steps = _steps(document, "changes")
    found = [step for step in steps if _uses(TOKEN_ACTION)(step)]
    if len(found) != 1:
        return [f"token-step: {len(found)} steps of {TOKEN_ACTION}, not one"]
    given = found[0].get("with") or {}
    if given != EXPECTED_INPUTS:
        differ = sorted(
            key for key in {*given, *EXPECTED_INPUTS} if given.get(key) != EXPECTED_INPUTS.get(key)
        )
        return [f"inputs: the token step differs from the six inputs in {differ}"]
    return []


def _token_step_id(document: Document) -> str:
    steps = _steps(document, "changes")
    found = [step for step in steps if _uses(TOKEN_ACTION)(step)]
    return str(found[0].get("id")) if len(found) == 1 else "(no token step)"


def _named(node: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Every key and every value of the parsed file that is text, with where it is: a value
    at the path of its key, and a key at its own path."""
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}/{key}"
            if isinstance(key, str):
                yield here, key
            yield from _named(value, here)
    elif isinstance(node, list):
        for number, item in enumerate(node):
            yield from _named(item, f"{path}/{number}")
    elif isinstance(node, str):
        yield path, node


def boundary_problems(document: Document) -> list[str]:
    """The token is set once in the env of the step that runs `gora changes`, from the output
    of the step that makes it, and once in the env of the step of `register` that runs
    `gora register` (which `tests/unit/test_candidate_register.py` holds), each from the image.
    The token of Actions is named in exactly one place of the parsed file, in exactly one
    spelling: the value `${{ github.token }}` of GORA_REGISTRY_TOKEN in the env of the step of
    `register` that runs `gora register`, for the registry tag (ADR-022 section 14)."""
    bad = []
    steps = _steps(document, "changes")
    asking = _the_one(steps, _runs(ASK_COMMAND))
    registering = _the_one(_steps(document, "register"), _runs(REGISTER_COMMAND))
    want = (
        []
        if asking is None or registering is None
        else [f"/jobs/changes/steps/{asking}/env", f"/jobs/register/steps/{registering}/env"]
    )
    places = sorted(_places(document))
    if asking is None or places != want:
        bad.append(f"place: {SETTING} is set at {places}, not only in the env of the steps asking")
    else:
        value = (steps[asking].get("env") or {}).get(SETTING)
        source = "${{ steps." + _token_step_id(document) + ".outputs.token }}"
        if value != source:
            bad.append(f"value: {SETTING} is {value!r}, not {source}")
    allowed = (
        None
        if registering is None
        else (f"/jobs/register/steps/{registering}/env/{REGISTRY_SETTING}", ACTIONS_SOURCE)
    )
    named = [
        (where, text)
        for where, text in _named(document)
        if ACTIONS_TOKEN.search(text) or ANY_GITHUB_TOKEN.search(text)
    ]
    bad += [
        f"forbidden: the token of Actions is named in {text!r} at {where}"
        for where, text in named
        if (where, text) != allowed
    ]
    if allowed not in named:
        bad.append(
            f"forbidden: the token of Actions is not {REGISTRY_SETTING} in the step that runs "
            "gora register"
        )
    return bad


def order_problems(document: Document) -> list[str]:
    """The checkout comes before the token step, and the step that asks comes right after it."""
    steps = _steps(document, "changes")
    wanted = {
        "checkout": _the_one(steps, _uses("actions/checkout@")),
        "token": _the_one(steps, _uses(TOKEN_ACTION)),
        "ask": _the_one(steps, _runs(ASK_COMMAND)),
    }
    at = {name: found for name, found in wanted.items() if found is not None}
    missing = [name for name in wanted if name not in at]
    if missing:
        return [f"order: no one step for {missing}"]
    late = [name for name in ("checkout",) if at[name] > at["token"]]
    bad = []
    if late:
        bad.append(f"order: {late} come after the token step")
    if at["ask"] != at["token"] + 1:
        bad.append("order: the step that asks is not immediately after the token step")
    return bad


def clone_problems(document: Document) -> list[str]:
    """The clone is full (the Git adapter reads a full clone, ADR-006) and keeps no credential."""
    steps = _steps(document, "changes")
    checkout = _the_one(steps, _uses("actions/checkout@"))
    if checkout is None:
        return ["clone: no one checkout step"]
    given = steps[checkout].get("with") or {}
    bad = []
    depth = given.get("fetch-depth")
    if type(depth) is not int or depth != 0:
        bad.append(f"fetch-depth is {depth!r}, not 0")
    if given.get("persist-credentials") is not False:
        bad.append(f"persist-credentials is {given.get('persist-credentials')!r}, not false")
    bad += [
        f"{key} is set: the clone is partial"
        for key in ("filter", "sparse-checkout")
        if key in given
    ]
    return [f"clone: {problem}" for problem in bad]


def ask_env_problems(document: Document) -> list[str]:
    """The project is the literal (README) and the commit is the pushed one."""
    steps = _steps(document, "changes")
    asking = _the_one(steps, _runs(ASK_COMMAND))
    if asking is None:
        return ["ask-env: no one step runs gora changes"]
    env = steps[asking].get("env") or {}
    return [
        f"ask-env: {key} is {env.get(key)!r}, not {want}"
        for key, want in (("GORA_PROJECT", PROJECT), ("COMMIT", COMMIT))
        if env.get(key) != want
    ]


def ask_head_problems(document: Document) -> list[str]:
    """The step that runs `gora changes` gives it the pushed commit as the head, `--head "$COMMIT"`
    (with `ask-env`, which holds COMMIT as `github.sha`, the head's source is the pushed commit):
    not the head of main the host gives when the step runs, which a merge after the checkout makes
    a commit the clone lacks."""
    steps = _steps(document, "changes")
    asking = _the_one(steps, _runs(ASK_COMMAND))
    if asking is None:
        return ["ask-head: no one step runs gora changes"]
    if ASK_HEAD not in str(steps[asking].get("run", "")):
        return [f"ask-head: the step does not run gora changes with {ASK_HEAD}"]
    return []


def script_problems(document: Document) -> list[str]:
    """No expression in a script (every value reaches it through env), no trace, and no
    echo of the token."""
    bad = []
    for script in _scripts(document):
        first = script.splitlines()[0] if script.strip() else "(empty)"
        if EXPRESSION.search(script):
            bad.append(f"script: an expression in the script that begins {first!r}")
        if TRACE.search(script):
            bad.append(f"script: a trace in the script that begins {first!r}")
        if ECHOES_TOKEN.search(script) or DUMPS_ENV.search(script):
            bad.append(f"script: the token may be printed by the script that begins {first!r}")
    return bad


def _without_the_registry_permission(job: dict[str, Any]) -> dict[str, Any]:
    """The job with its `permissions: packages: write` taken out, when that is its value: the
    one place `packages` may appear in `register`, for the registry tag."""
    copied = copy.deepcopy(job)
    permissions = copied.get("permissions")
    if isinstance(permissions, dict) and permissions.get("packages") == "write":
        del permissions["packages"]
    return copied


def builds_problems(document: Document) -> list[str]:
    """Nothing in `guard`, `changes` or `register` builds, signs or pushes: they ask, and the
    job `build` calls the workflow that builds. The one exemption is the job `register`'s
    `permissions: packages: write`, for the registry tag the command writes (which
    `tests/unit/test_candidate_register.py` exempts the same way); `packages` anywhere else in
    `register` is found. `docker` is refused but for `docker run` of `"$IMAGE"` (see `builds`):
    no build, push, login or pull, and no run of another reference."""
    return [
        f"builds: {text!r}"
        for name in READING_JOBS
        for text in _strings(
            _without_the_registry_permission(_job(document, name))
            if name == "register"
            else _job(document, name)
        )
        if builds(text)
    ]


# --- the command steps, run against a stand-in for docker -----------------------------------

HANDED_OVER = "the-apps-token-as-the-test-makes-it"
RUNS_OWN = "the-token-of-the-run-as-the-test-makes-it"
PUSHED = "0123456789abcdef0123456789abcdef01234567"
BUILT = "sha256:" + "0123456789abcdef" * 4
ACTOR = "octocat"
EXPRESSION_IN_ENV = re.compile(r"\$\{\{\s*([^}]*?)\s*\}\}")
PLACEHOLDER = "(an expression the test does not know)"
KNOWN_EXPRESSIONS = {
    "steps.token.outputs.token": HANDED_OVER,
    "github.token": RUNS_OWN,
    "github.sha": PUSHED,
    "needs.build.outputs.index": BUILT,
}
# The runner's own variables, which the step is run with and the command may be handed by name.
RUNNER_VARIABLES = {"GITHUB_ACTIONS": "true", "GITHUB_TRIGGERING_ACTOR": ACTOR}

# What `docker run` does with `-e NAME` and `-e NAME=value`: the first hands the container the
# value NAME has in the client's environment (nothing, when it is unset), the second the value
# written. The stand-in records the argument vector, what the container would be given, in
# order, and how many times it was called, and answers as the files of its directory say.
FAKE_DOCKER = r"""#!/bin/bash
here=$(dirname "$0")
echo called >> "$here/calls"
printf '%s\n' "$@" > "$here/argv"
: > "$here/container"
previous=
for argument in "$@"; do
  if [ "$previous" = "-e" ]; then
    case "$argument" in
      *=*) printf '%s\n' "$argument" >> "$here/container" ;;
      *) if [ -n "${!argument+x}" ]; then
           printf '%s=%s\n' "$argument" "${!argument}" >> "$here/container"
         fi ;;
    esac
  fi
  previous=$argument
done
cat "$here/stdout"
cat "$here/stderr" >&2
exit "$(cat "$here/status")"
"""
# The two filters the register step gives jq: the summary's lines, and the lines of standard
# error that are no JSON object. The job runs the real jq, which a gate container may lack.
FAKE_JQ_PY = r"""import json
import sys

args = sys.argv[1:]
if args[:3] == ["-r", "--arg", "image"]:
    image = args[3]
    body = json.load(sys.stdin)
    registered = body.get("registered")
    newest = f"`{registered['version']}` at `{registered['commit']}`" if registered else "none"
    print(f"- Outcome: `{body['outcome']}`")
    print(f"- Version: `{body['version']}`")
    print(f"- Tag: `{body['tag']}` at `{body['commit']}`")
    print(f"- Registry tag: `{image}:{body['version']}`")
    print(f"- Build level: `{body.get('level') or 'none'}`")
    print(f"- Newest registered candidate: {newest}")
    print()
    print("Message of the tag:")
    print()
    lines = body["message"].rstrip("\n").split("\n")
    print("\n".join("    " + line if line else "" for line in lines))
elif args[:2] == ["-R", "-r"]:
    for line in open(args[3], encoding="utf-8").read().splitlines():
        if not line:
            continue
        try:
            kind = json.loads(line)
        except ValueError:
            kind = None
        if not isinstance(kind, dict):
            print("    " + line)
else:
    raise SystemExit(f"the stand-in for jq does not know {args!r}")
"""


@dataclass(frozen=True)
class Ran:
    """What a script did against the stand-in: its exit code, its standard output and error, the
    files it wrote, and what the stand-in for docker saw. The temporary paths are the names @WORK@
    and @RUNNER@."""

    code: int
    stdout: str
    stderr: str
    outputs: str
    summary: str
    calls: int
    argv: tuple[str, ...]
    container: tuple[str, ...]


def _write(path: Path, text: str, executable: bool = False) -> None:
    path.write_text(text, encoding="utf-8")
    if executable:
        path.chmod(0o755)


@functools.cache
def _run_with_a_stand_in(
    script: str, env: tuple[tuple[str, str], ...], answer: tuple[int, str, str]
) -> Ran:
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw).resolve()
        stands, work, runner = root / "bin", root / "work", root / "runner"
        for directory in (stands, work, runner):
            directory.mkdir()
        _write(stands / "docker", FAKE_DOCKER, executable=True)
        _write(stands / "jq.py", FAKE_JQ_PY)
        _write(
            stands / "jq", f'#!/bin/bash\nexec "{sys.executable}" -I "{stands}/jq.py" "$@"\n', True
        )
        status, stdout, stderr = answer
        _write(stands / "status", f"{status}\n")
        _write(stands / "stdout", stdout)
        _write(stands / "stderr", stderr)
        outputs, summary = root / "output", root / "summary"
        _write(outputs, "")
        _write(summary, "")
        environment = {
            "PATH": f"{stands}:/usr/bin:/bin",
            "GITHUB_WORKSPACE": str(work),
            "GITHUB_OUTPUT": str(outputs),
            "GITHUB_STEP_SUMMARY": str(summary),
            "RUNNER_TEMP": str(runner),
            **RUNNER_VARIABLES,
            **dict(env),
        }
        done = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
            env=environment,
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

        def masked(text: str) -> str:
            return text.replace(str(work), "@WORK@").replace(str(runner), "@RUNNER@")

        def lines(name: str) -> tuple[str, ...]:
            path = stands / name
            return (
                tuple(masked(line) for line in path.read_text().splitlines())
                if path.exists()
                else ()
            )

        return Ran(
            code=done.returncode,
            stdout=masked(done.stdout),
            stderr=masked(done.stderr),
            outputs=outputs.read_text(encoding="utf-8"),
            summary=summary.read_text(encoding="utf-8"),
            calls=len(lines("calls")),
            argv=lines("argv"),
            container=lines("container"),
        )


def run_with_a_stand_in_for_docker(
    script: str, env: dict[str, str], answer: tuple[int, str, str]
) -> Ran:
    """The script of a step as GitHub runs a `shell: bash` step: the stand-ins for `docker` and
    `jq` first on the PATH, the runner's own variables and `env` set, and the one answer of
    `docker` (its exit code, its standard output and its standard error)."""
    return _run_with_a_stand_in(script, tuple(sorted(env.items())), answer)


def resolved_env(document: Document, job: str, step: dict[str, Any]) -> dict[str, str]:
    """The env a step runs with, the workflow's under the job's under the step's, each expression
    the test knows replaced by its value and any other by a placeholder: what a value is, is the
    business of the checks of the env, and this one holds what the step does with it."""
    given: dict[str, Any] = {
        **(document.get("env") or {}),
        **(_job(document, job).get("env") or {}),
        **(step.get("env") or {}),
    }

    def substitute(match: re.Match[str]) -> str:
        return KNOWN_EXPRESSIONS.get(match[1], PLACEHOLDER)

    return {str(key): EXPRESSION_IN_ENV.sub(substitute, str(value)) for key, value in given.items()}


def expected_argv(image: str, names: tuple[str, ...], command: tuple[str, ...]) -> tuple[str, ...]:
    """What `docker` is called with by a step that runs GORA: the image by digest, read-only, the
    checkout mounted read-only as the working directory, each setting by name, and the command."""
    return (
        "run",
        "--rm",
        "--read-only",
        "--mount",
        "type=bind,source=@WORK@,target=/work,readonly",
        "--workdir",
        "/work",
        *[part for name in names for part in ("-e", name)],
        image,
        *command,
    )


def docker_call_problems(
    label: str, ran: Ran, env: dict[str, str], names: tuple[str, ...], command: tuple[str, ...]
) -> list[str]:
    """The one call of `docker` a run made: the image of the env by digest, read-only, the mount
    read-only, each setting by name and nothing else, and the command; the container is given the
    value each setting has in the step's env, and no token is on the command line or in the log."""
    bad = []
    if ran.calls != 1:
        bad.append(f"{label}: the step calls docker {ran.calls} times, not once")
    argv = expected_argv(env.get("IMAGE", "(no IMAGE)"), names, command)
    if ran.argv != argv:
        bad.append(f"{label}: docker is called with {list(ran.argv)!r}")
    if any(token in part for part in ran.argv for token in (HANDED_OVER, RUNS_OWN)):
        bad.append(f"{label}: a token is on the command line")
    if any(token in text for text in (ran.stdout, ran.stderr) for token in (HANDED_OVER, RUNS_OWN)):
        bad.append(f"{label}: a token is in the log")
    settings = tuple(f"{name}={env[name]}" for name in names if name in env)
    if ran.container != settings or len(settings) != len(names):
        bad.append(
            f"{label}: the container is given {list(ran.container)!r}, not {list(settings)!r}"
        )
    return bad


def question_problems(document: Document) -> list[str]:
    """The step that asks, run against a stand-in for `docker`: it calls it as the spec says,
    writes the body of the answer to the output and shows it, and fails with the command's own
    status, writing nothing."""
    steps = _steps(document, "changes")
    asking = _the_one(steps, _runs(ASK_COMMAND))
    if asking is None:
        return ["question: no one step runs gora changes from the image"]
    step = steps[asking]
    env = resolved_env(document, "changes", step)
    script = str(step.get("run", ""))
    body = '{"artifacts":[{"name":"gora"}]}'
    names = ("GORA_PROJECT", "GORA_GITHUB_TOKEN")
    command = ("changes", "--output", "json", "--head", env.get("COMMIT", "(no COMMIT)"))
    answered = run_with_a_stand_in_for_docker(script, env, (0, f"{body}\n", "a line of the log\n"))
    bad = docker_call_problems("question", answered, env, names, command)
    if answered.code != 0 or answered.outputs != f"body={body}\n":
        bad.append(
            f"question: after an answer it exits {answered.code} with the outputs "
            f"{answered.outputs!r}"
        )
    if body not in answered.stdout:
        bad.append("question: the body of the answer is not in the log")
    if "a line of the log" not in answered.stderr:
        bad.append("question: the standard error of the command is not in the log")
    failed = run_with_a_stand_in_for_docker(script, env, (5, "", "refused: no\n"))
    if failed.code != 5 or failed.outputs:
        bad.append(f"question: after exit 5 it exits {failed.code} with {failed.outputs!r}")
    if "refused: no" not in failed.stderr:
        bad.append("question: the standard error of a refusal is not in the log")
    return bad


CHECKS = (
    trigger_problems,
    permission_problems,
    guard_problems,
    timeout_problems,
    environment_problems,
    jobs_problems,
    build_problems,
    image_problems,
    checkout_problems,
    client_id_problems,
    token_step_problems,
    boundary_problems,
    order_problems,
    clone_problems,
    ask_env_problems,
    ask_head_problems,
    question_problems,
    script_problems,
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


def test_the_candidate_workflow_holds_its_shape() -> None:
    assert problems(_real()) == []


def test_each_thing_the_checks_hold_is_found_at_all() -> None:
    """A check that finds nothing is a gate that cannot fail: each thing is there, and the
    reading of it reads it."""
    document = _load(_real())
    assert document["name"] == "Candidate"
    assert set(document["jobs"]) == {"guard", "changes", "build", "register", "attest"}
    assert list(document["jobs"])[-1] == "attest"
    assert _job(document, "build")["uses"] == CALLED
    assert _job(document, "attest")["uses"] == "./.github/workflows/attest.yml"
    steps = _steps(document, "changes")
    # the checkout as data, the token, and the question: the three steps of `changes`, and no other
    assert len(steps) == 3
    for match in (_uses("actions/checkout@"), _uses(TOKEN_ACTION), _runs(ASK_COMMAND)):
        assert len(_indexes(steps, match)) == 1
    asking = _the_one(steps, _runs(ASK_COMMAND))
    assert asking is not None
    registering = _the_one(_steps(document, "register"), _runs(REGISTER_COMMAND))
    assert registering is not None
    assert len(_steps(document, "register")) == 3
    assert list(_places(document)) == [
        f"/jobs/changes/steps/{asking}/env",
        f"/jobs/register/steps/{registering}/env",
    ]
    assert len(list(_strings(document))) > 30
    # the guard, the question of `changes` and the registration of `register`
    assert len(list(_scripts(document))) == 3
    assert _guard_exit(next(_scripts(document)), MAIN) == 0
    assert _guard_exit(next(_scripts(document)), "refs/heads/other") == 1
    assert len(CHECKS) == len({check.__name__ for check in CHECKS})
    # The image is by digest and by no tag, the key jobs each run `docker run` of it once, and
    # the one word `docker` of each is that run.
    assert re.fullmatch(r"ghcr\.io/gora-tools/gora@sha256:[0-9a-f]{64}", PIPELINE_IMAGE)
    assert document["env"] == {"IMAGE": PIPELINE_IMAGE}
    for name in KEY_JOBS:
        scripts = [str(s["run"]) for s in _steps(document, name) if "run" in s]
        assert len([s for s in scripts if DOCKER.search(s)]) == 1
        assert len(DOCKER_USE.findall(_normal(next(s for s in scripts if DOCKER.search(s))))) == 1
        assert not any(builds(text) for text in _strings(_job(document, name)) if "docker" in text)
    # the token steps are the two of this file, each by client ID
    token_steps = [
        s for n in document["jobs"] for s in _steps(document, n) if _uses(TOKEN_ACTION)(s)
    ]
    assert len(token_steps) == 2
    assert all(s["with"]["client-id"] == CLIENT_ID for s in token_steps)


# --- each statement is shown red on a defect of its class ----------------------------------


# The line that opens the job `register`, the one before the last of the file. The job repeats
# the anchors of the jobs before it (the environment, the limit, the token inputs, the clone, the
# sync), so a defect of this file's table changes the text before it, where each anchor appears
# once, and keeps the job as it is: the job's own defects are
# tests/unit/test_candidate_register.py's. The job `attest` follows it, and is outside it.
REGISTER_JOB = "\n  register:\n"
# A line that opens a job: a name at the two-space indent of `jobs`, and nothing after it.
JOB_LINE = re.compile(r"  [\w-]+:\n")


def _split_register(text: str) -> tuple[str, str, str]:
    """The text up to and including the line that opens the job `register`, the job's own text,
    and the text after it: the next job of the file, with the comment lines at the two-space
    indent just above it, which belong to that job, or nothing when `register` is the last."""
    before, opens, rest = text.partition(REGISTER_JOB)
    assert opens, "the workflow has no job register"
    lines = rest.splitlines(keepends=True)
    end = len(lines)
    for number, line in enumerate(lines):
        if JOB_LINE.fullmatch(line):
            end = number
            while end > 0 and lines[end - 1].startswith("  #"):
                end -= 1
            break
    return before + opens, "".join(lines[:end]), "".join(lines[end:])


def _replace(old: str, new: str) -> Callable[[str], str]:
    def defect(text: str) -> str:
        before, opens, job = text.partition(REGISTER_JOB)
        assert opens, "the workflow has no job register"
        assert before.count(old) == 1, f"{old!r} is not in the workflow exactly once"
        return before.replace(old, new) + opens + job

    return defect


def _append(step: str) -> Callable[[str], str]:
    return lambda text: text + step


TOKEN_SOURCE = "${{ steps.token.outputs.token }}"
TOKEN_LINE = f"          {SETTING}: {TOKEN_SOURCE}\n"
# A job that is none of the five, which holds what the jobs that ask never hold: the checks of the
# jobs the file names saw nothing of it.
EXTRA_JOB = (
    "\n  extra:\n    runs-on: ubuntu-24.04\n    timeout-minutes: 5\n"
    "    permissions:\n      id-token: write\n    steps:\n      - run: echo hi\n"
)
CALLED_LINE = f"    uses: {CALLED}\n"
BUILD_PERMISSIONS = "      contents: read\n      packages: write\n      id-token: write\n"
CHANGES_END = '          echo "$body"\n'


def _run_in_changes(script: str) -> Callable[[str], str]:
    """A step that runs ``script`` at the end of the job `changes`, which asks and builds
    nothing."""
    return _replace(CHANGES_END, f"{CHANGES_END}\n      - name: Run it\n        run: {script}\n")


def _step_in_changes(word: str) -> Callable[[str], str]:
    return _run_in_changes(f"{word} version")


def _uses_in_changes(action: str) -> Callable[[str], str]:
    """A step of an action at the end of the job `changes`."""
    return _replace(CHANGES_END, f"{CHANGES_END}\n      - name: Use it\n        uses: {action}\n")


ASK_SCRIPT = (
    "          body=$(docker run --rm --read-only \\\n"
    '            --mount "type=bind,source=${GITHUB_WORKSPACE},target=/work,readonly" \\\n'
    "            --workdir /work \\\n"
    "            -e GORA_PROJECT -e GORA_GITHUB_TOKEN \\\n"
    '            "$IMAGE" changes --output json --head "$COMMIT")\n'
)
JOB_ENV = f"    env:\n      {SETTING}: {TOKEN_SOURCE}\n    outputs:\n"
OTHER_DIGEST = PIPELINE_IMAGE[:-1] + "1"
TAGGED = "ghcr.io/gora-tools/gora:0.7.0-rc"
CLIENT_LINE = f"          client-id: {CLIENT_ID}\n"
APP_ID_LINE = "          app-id: ${{ vars.GORA_APP_ID }}\n"


def _move_the_token_to_the_job(text: str) -> str:
    return _replace("    outputs:\n", JOB_ENV)(_replace(TOKEN_LINE, "")(text))


def _a_step_between(text: str) -> str:
    return _replace(
        "      # GORA_PROJECT is a literal",
        "      - name: Pause\n        run: echo pause\n\n      # GORA_PROJECT is a literal",
    )(text)


def _in_register(old: str, new: str) -> Callable[[str], str]:
    """A change of the text of the job `register` alone, where the anchor is there once: the
    places of the token of Actions are in that job. The job `attest` after it is outside it."""

    def defect(text: str) -> str:
        before, job, after = _split_register(text)
        assert job.count(old) == 1, f"{old!r} is not in the job register exactly once"
        return before + job.replace(old, new) + after

    return defect


def _at_the_end_of_register(step: str) -> Callable[[str], str]:
    """A step at the end of the job `register`, which is not the end of the file: the job
    `attest` follows it."""

    def defect(text: str) -> str:
        before, job, after = _split_register(text)
        assert after, "the workflow has no job after the job register"
        return before + job + step + after

    return defect


REGISTRY_LINE = f"          {REGISTRY_SETTING}: {ACTIONS_SOURCE}\n"
# A step at the end of the job `register`, which sets the token of Actions in its env.
REGISTRY_STEP = (
    "\n      - name: Run it\n        shell: bash\n        env:\n"
    f"{REGISTRY_LINE}        run: echo hi\n"
)


def _actions_token_in_the_register_job_env(text: str) -> str:
    limit = "    timeout-minutes: 10\n"
    job_env = f"{limit}    env:\n      {REGISTRY_SETTING}: {ACTIONS_SOURCE}\n"
    return _in_register(limit, job_env)(_in_register(REGISTRY_LINE, "")(text))


CHECKOUT_BLOCK = re.compile(
    r"      - uses: actions/checkout@[0-9a-f]{40} # v[\w.]+\n        with:\n"
    r"          fetch-depth: 0\n          persist-credentials: false\n\n"
)
ASK_COMMENT = "      # GORA_PROJECT is a literal"


def _checkout_after_the_token(text: str) -> str:
    """The clone of the job `changes` moved to after the token step, whatever the pin is."""
    before, opens, job = text.partition(REGISTER_JOB)
    assert opens, "the workflow has no job register"
    found = CHECKOUT_BLOCK.findall(before)
    assert len(found) == 1, "the checkout of the job changes is not in the workflow exactly once"
    moved = CHECKOUT_BLOCK.sub("", before)
    assert moved.count(ASK_COMMENT) == 1
    return moved.replace(ASK_COMMENT, found[0] + ASK_COMMENT) + opens + job


def _a_checkout_in_the_guard(text: str) -> str:
    step = "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
    return _replace("    steps:\n      - name: Refuse", f"    steps:\n{step}      - name: Refuse")(
        text
    )


# (id, the defect as a change of the real text, the checks that find it, in order)
DEFECTS: list[tuple[str, Callable[[str], str], list[str]]] = [
    # the source of the token
    (
        "token-from-github-token",
        _replace(TOKEN_SOURCE, "${{ github.token }}"),
        ["value", "forbidden"],
    ),
    (
        "token-from-secrets-github-token",
        _replace(TOKEN_SOURCE, "${{ secrets.GITHUB_TOKEN }}"),
        ["value", "forbidden"],
    ),
    (
        "token-from-another-step",
        _replace(TOKEN_SOURCE, "${{ steps.ask.outputs.body }}"),
        ["value"],
    ),
    ("token-in-the-job-env", _move_the_token_to_the_job, ["place"]),
    # the token of Actions: one place, one spelling
    (
        "actions-token-in-the-register-job-env",
        _actions_token_in_the_register_job_env,
        ["forbidden"],
    ),
    (
        "actions-token-in-another-step-of-register",
        _at_the_end_of_register(REGISTRY_STEP),
        ["forbidden"],
    ),
    (
        "actions-token-in-changes",
        _replace(TOKEN_LINE, f"{TOKEN_LINE}{REGISTRY_LINE}"),
        ["forbidden"],
    ),
    (
        "secrets-github-token-as-the-registry-token",
        _in_register(REGISTRY_LINE, REGISTRY_LINE.replace("github.token", "secrets.GITHUB_TOKEN")),
        ["forbidden"],
    ),
    (
        "token-set-twice",
        _replace("    outputs:\n", JOB_ENV),
        ["place"],
    ),
    (
        "token-assigned-in-a-script",
        _replace(ASK_SCRIPT, f'          {SETTING}="$COMMIT"\n{ASK_SCRIPT}'),
        ["place", "question"],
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
    # the triggers
    (
        "pull-request",
        _replace(
            "  workflow_dispatch:\n",
            "  workflow_dispatch:\n  pull_request:\n    branches: [main]\n",
        ),
        ["triggers"],
    ),
    (
        "pull-request-target",
        _replace("  workflow_dispatch:\n", "  workflow_dispatch:\n  pull_request_target:\n"),
        ["triggers"],
    ),
    (
        "schedule",
        _replace(
            "  workflow_dispatch:\n", "  workflow_dispatch:\n  schedule:\n    - cron: '0 3 * * *'\n"
        ),
        ["triggers"],
    ),
    ("second-branch", _replace("branches: [main]", "branches: [main, dev]"), ["triggers"]),
    ("tags", _replace("branches: [main]", "branches: [main]\n    tags: ['v*']"), ["triggers"]),
    # the permissions of the workflow
    (
        "write-in-changes",
        _replace("      contents: read\n    outputs:", "      contents: write\n    outputs:"),
        ["permissions", "jobs"],
    ),
    (
        "id-token-in-changes",
        _replace(
            "      contents: read\n    outputs:",
            "      contents: read\n      id-token: write\n    outputs:",
        ),
        ["permissions", "jobs"],
    ),
    ("a-job-not-named-that-holds-id-token-write", _append(EXTRA_JOB), ["jobs"]),
    # the job that calls build.yml: a call, and no GORA identity
    (
        "an-environment-on-build",
        _replace(CALLED_LINE, f"{CALLED_LINE}    environment: gora\n"),
        ["environment", "build"],
    ),
    (
        "build-inherits-secrets",
        _replace(CALLED_LINE, f"{CALLED_LINE}    secrets: inherit\n"),
        ["build"],
    ),
    (
        "build-passes-a-secret",
        _replace(
            CALLED_LINE,
            f"{CALLED_LINE}    secrets:\n      key: ${{{{ secrets.GORA_APP_PRIVATE_KEY }}}}\n",
        ),
        ["build"],
    ),
    ("build-does-not-wait-for-changes", _replace("    needs: changes\n", ""), ["build"]),
    (
        "build-runs-on-a-dispatch-too",
        _replace("github.event_name == 'push' && ", ""),
        ["build"],
    ),
    (
        "build-builds-another-artifact",
        _replace("artifacts.*.name, 'gora')", "artifacts.*.name, 'other')"),
        ["build"],
    ),
    (
        "build-calls-another-workflow",
        _replace(CALLED_LINE, "    uses: ./.github/workflows/own-image.yml\n"),
        ["build"],
    ),
    (
        "build-passes-another-image",
        _replace(
            "      image: ghcr.io/gora-tools/gora\n", "      image: ghcr.io/gora-tools/other\n"
        ),
        ["build", "image"],
    ),
    (
        "build-has-no-group",
        _replace(
            "    concurrency:\n      group: candidate-build\n      cancel-in-progress: false\n", ""
        ),
        ["build"],
    ),
    (
        "build-cancels-a-running-build",
        _replace("      cancel-in-progress: false\n", "      cancel-in-progress: true\n"),
        ["build"],
    ),
    (
        "build-has-a-timeout",
        _replace(CALLED_LINE, f"{CALLED_LINE}    timeout-minutes: 10\n"),
        ["build"],
    ),
    (
        "build-writes-contents",
        _replace(BUILD_PERMISSIONS, BUILD_PERMISSIONS.replace("contents: read", "contents: write")),
        ["permissions"],
    ),
    (
        "build-loses-the-id-token",
        _replace(BUILD_PERMISSIONS, "      contents: read\n      packages: write\n"),
        ["permissions"],
    ),
    (
        "permissions-in-the-guard",
        _replace(
            "    timeout-minutes: 5\n",
            "    timeout-minutes: 5\n    permissions:\n      contents: read\n",
        ),
        ["permissions"],
    ),
    (
        "workflow-grants-read",
        _replace("permissions: {}\n", "permissions:\n  contents: read\n"),
        ["permissions"],
    ),
    # the token step
    (
        "permission-contents-write",
        _replace("permission-contents: read", "permission-contents: write"),
        ["inputs", "jobs"],
    ),
    (
        "another-permission",
        _replace(
            "permission-metadata: read\n",
            "permission-metadata: read\n          permission-issues: read\n",
        ),
        ["inputs"],
    ),
    (
        "a-permission-less",
        _replace("          permission-metadata: read\n", ""),
        ["inputs"],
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
            "permission-metadata: read\n",
            "permission-metadata: read\n          skip-token-revoke: true\n",
        ),
        ["inputs"],
    ),
    (
        "the-key-from-elsewhere",
        _replace("secrets.GORA_APP_PRIVATE_KEY", "secrets.OTHER_KEY"),
        ["inputs"],
    ),
    (
        "packages-permission",
        _replace(
            "permission-metadata: read\n",
            "permission-metadata: read\n          permission-packages: read\n",
        ),
        ["inputs", "builds"],
    ),
    # the token is minted by the App's client ID, and by nothing else
    (
        "app-id-back",
        _replace(CLIENT_LINE, APP_ID_LINE),
        ["inputs", "client-id"],
    ),
    (
        "both-inputs",
        _replace(CLIENT_LINE, f"{CLIENT_LINE}{APP_ID_LINE}"),
        ["inputs", "client-id"],
    ),
    (
        "another-variable-for-the-client-id",
        _replace(CLIENT_ID, "${{ vars.GORA_APP_CLIENT }}"),
        ["inputs", "client-id"],
    ),
    # one image by digest for every job: the workflow's, and no other
    ("image-by-a-tag", _replace(PIPELINE_IMAGE, TAGGED), ["image"]),
    ("image-by-another-digest", _replace(PIPELINE_IMAGE, PIPELINE_IMAGE[:-1] + "1"), ["image"]),
    (
        "image-set-in-a-job",
        _replace(
            "    outputs:\n",
            "    env:\n      IMAGE: ghcr.io/gora-tools/gora:latest\n    outputs:\n",
        ),
        ["image"],
    ),
    (
        "image-set-in-a-step",
        _replace(
            f"          GORA_PROJECT: {PROJECT}\n",
            f"          GORA_PROJECT: {PROJECT}\n          IMAGE: ghcr.io/gora-tools/gora:latest\n",
        ),
        ["image"],
    ),
    (
        "image-set-in-a-script",
        _replace(ASK_SCRIPT, f"          IMAGE=ghcr.io/gora-tools/gora:latest\n{ASK_SCRIPT}"),
        ["image", "question"],
    ),
    (
        "a-docker-run-of-a-literal-reference",
        _run_in_changes("docker run --rm ghcr.io/gora-tools/gora:latest version"),
        ["image", "builds"],
    ),
    (
        "a-docker-run-of-another-image",
        _run_in_changes("docker run --rm alpine version"),
        ["image", "builds"],
    ),
    # nothing of the checkout runs in a job that holds the App's key
    ("a-make-sync-run-step", _run_in_changes("make sync-run"), ["checkout"]),
    ("a-uv-run", _run_in_changes("uv run --no-sync gora version"), ["checkout"]),
    ("the-versions-script", _run_in_changes("scripts/gate/versions.sh"), ["checkout"]),
    ("a-script-of-the-checkout", _run_in_changes("./tools/ask.sh"), ["checkout"]),
    ("python-of-the-checkout", _run_in_changes("python3 tools/ask.py"), ["checkout"]),
    ("a-setup-uv-step", _uses_in_changes("astral-sh/setup-uv@v10"), ["checkout"]),
    ("a-local-action", _uses_in_changes("./.github/actions/ask"), ["checkout"]),
    ("a-docker-build", _run_in_changes("docker build -t x ."), ["builds"]),
    ("a-docker-login", _run_in_changes("docker login ghcr.io"), ["builds"]),
    ("a-docker-push", _run_in_changes("docker push ghcr.io/gora-tools/gora"), ["builds"]),
    ("a-docker-pull-of-another-reference", _run_in_changes("docker pull alpine"), ["builds"]),
    (
        "a-step-in-a-directory-of-the-checkout",
        _replace(
            CHANGES_END,
            f"{CHANGES_END}\n      - name: Run it\n        working-directory: tools\n"
            "        run: echo hi\n",
        ),
        ["checkout"],
    ),
    # the order
    ("a-step-between-the-token-and-the-question", _a_step_between, ["order"]),
    ("the-checkout-after-the-token", _checkout_after_the_token, ["order"]),
    # the clone
    ("fetch-depth-removed", _replace("          fetch-depth: 0\n", ""), ["clone"]),
    ("shallow-clone", _replace("fetch-depth: 0", "fetch-depth: 1"), ["clone"]),
    (
        "partial-clone",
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
    # the project and the commit
    (
        "project-from-the-repository",
        _replace(f"GORA_PROJECT: {PROJECT}", "GORA_PROJECT: ${{ github.repository }}"),
        ["ask-env"],
    ),
    (
        "commit-from-elsewhere",
        _replace(f"COMMIT: {COMMIT}", "COMMIT: ${{ github.event.after }}"),
        ["ask-env"],
    ),
    # the head
    (
        "the-pushed-commit-is-the-argument-and-not-the-head",
        _replace(ASK_SCRIPT, ASK_SCRIPT.replace("--head ", "")),
        ["ask-head", "question"],
    ),
    # the guard
    ("guard-not-needed", _replace("    needs: guard\n", ""), ["guard"]),
    ("guard-checks-out", _a_checkout_in_the_guard, ["guard"]),
    ("guard-refuses-main", _replace('!= "refs/heads/main"', '== "refs/heads/main"'), ["guard"]),
    ("guard-never-refuses", _replace("            exit 1\n", "            exit 0\n"), ["guard"]),
    # the limits
    ("changes-without-a-timeout", _replace("    timeout-minutes: 10\n", ""), ["timeout"]),
    ("guard-without-a-timeout", _replace("    timeout-minutes: 5\n", ""), ["timeout"]),
    # the scripts
    (
        "expression-in-a-script",
        _replace(ASK_SCRIPT, ASK_SCRIPT.replace('"$COMMIT"', '"${{ github.sha }}"')),
        ["script", "ask-head", "question"],
    ),
    (
        "trace",
        _replace(ASK_SCRIPT, f"          set -x\n{ASK_SCRIPT}"),
        ["script"],
    ),
    (
        "echo-of-the-token",
        _replace(ASK_SCRIPT, f'{ASK_SCRIPT}          echo "$GORA_GITHUB_TOKEN"\n'),
        ["script", "question"],
    ),
    (
        "printf-of-the-token",
        _replace(ASK_SCRIPT, f'{ASK_SCRIPT}          printf "%s" "$token"\n'),
        ["script"],
    ),
    (
        "dump-of-the-environment",
        _replace(ASK_SCRIPT, f"{ASK_SCRIPT}          printenv\n"),
        ["script", "question"],
    ),
    # the question: the container is run as the spec says, with every setting by name
    (
        "the-image-is-not-read-only",
        _replace(ASK_SCRIPT, ASK_SCRIPT.replace(" --read-only", "")),
        ["question"],
    ),
    (
        "the-mount-is-writable",
        _replace(ASK_SCRIPT, ASK_SCRIPT.replace(",readonly", "")),
        ["question"],
    ),
    (
        "the-token-is-no-setting-of-the-container",
        _replace(ASK_SCRIPT, ASK_SCRIPT.replace(" -e GORA_GITHUB_TOKEN", "")),
        ["question"],
    ),
    (
        "a-setting-by-value",
        _replace(
            ASK_SCRIPT, ASK_SCRIPT.replace("-e GORA_PROJECT ", "-e GORA_PROJECT=$GORA_PROJECT ")
        ),
        ["question"],
    ),
    (
        "the-token-by-value",
        _replace(
            ASK_SCRIPT,
            ASK_SCRIPT.replace("-e GORA_GITHUB_TOKEN", "-e GORA_GITHUB_TOKEN=$GORA_GITHUB_TOKEN"),
        ),
        ["place", "question"],
    ),
    (
        "the-answer-is-not-the-output",
        _replace('          echo "body=$body" >> "$GITHUB_OUTPUT"\n', ""),
        ["question"],
    ),
    # nothing builds or pushes
    *[
        (f"a-step-that-runs-{word}", _step_in_changes(word), ["builds"])
        for word in ("docker", "crane", "cosign", "syft")
    ],
    # `packages` in `register` but its job's `packages: write`: a step at the end of the job, which
    # the job `attest` follows
    (
        "packages-elsewhere-in-register",
        _at_the_end_of_register("\n      - name: Run it\n        run: echo packages\n"),
        ["builds"],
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


def test_the_defects_cover_every_check() -> None:
    """Every check of the file is the one a defect names, and the defects are not made twice."""
    covered = {name for _, _, found in DEFECTS for name in found}
    assert covered >= {
        "triggers",
        "permissions",
        "guard",
        "timeout",
        "environment",
        "jobs",
        "build",
        "image",
        "checkout",
        "client-id",
        "inputs",
        "place",
        "value",
        "forbidden",
        "order",
        "clone",
        "ask-env",
        "ask-head",
        "question",
        "script",
        "builds",
    }
    assert len({d[0] for d in DEFECTS}) == len(DEFECTS)


REPINNED = re.compile(r"@[0-9a-f]{40} # v[\w.]+")
OTHER_PIN = "@0123456789abcdef0123456789abcdef01234567 # v99.0.0"


def _pin(text: str, action: str) -> str:
    """The one ``<action>@<commit> # v<version>`` the text holds for the action, found by its form:
    a pin is a fact of the file, which Dependabot moves, never a value of a test."""
    found: list[str] = re.findall(rf"{re.escape(action)}@[0-9a-f]{{40}} # v[\w.]+", text)
    assert found, f"{action} is not pinned in the text"
    assert len(set(found)) == 1, f"{action} is pinned more than one way in the text"
    return found[0]


@pytest.mark.parametrize("pins", ["the-real-pins", "other-pins"])
def test_a_token_step_that_is_not_the_apps_is_found(pins: str) -> None:
    """A workflow with no step of the App's action has no token step: found, not skipped."""
    text = _real()
    if pins == "other-pins":
        text = REPINNED.sub(OTHER_PIN, text)
    pin = _pin(text, TOKEN_ACTION.rstrip("@"))
    broken = _replace(pin, pin.replace(TOKEN_ACTION.rstrip("@"), "actions/some-other-action"))(text)
    assert "token-step" in names(problems(broken))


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


# --- the statements of this change, each on the real files ---------------------------------


def _attest() -> str:
    return ATTEST_WORKFLOW.read_text(encoding="utf-8")


def test_the_pipeline_jobs_run_one_gora_image_by_digest() -> None:
    """candidate.yml, attest.yml and stage-loop.yml each name exactly the pipeline's image, by
    digest and by no tag, the jobs that hold the App's key run their commands from it with
    `docker run`, and stage-loop.yml names the version of that image beside it."""
    assert re.fullmatch(r"ghcr\.io/gora-tools/gora@sha256:[0-9a-f]{64}", PIPELINE_IMAGE)
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-rc", PIPELINE_VERSION)
    assert image_problems(_load(_real())) == []
    assert workflow_image_problems("attest.yml", _load(_attest())) == []
    stage_loop = _load(STAGE_LOOP_WORKFLOW.read_text(encoding="utf-8"))
    assert _load(_real())["env"] == _load(_attest())["env"] == {"IMAGE": PIPELINE_IMAGE}
    assert stage_loop["env"]["IMAGE"] == PIPELINE_IMAGE
    assert stage_loop["env"]["GORA_VERSION"] == PIPELINE_VERSION


def test_nothing_of_the_checkout_runs_in_a_job_that_holds_the_app_key() -> None:
    """`changes` and `register` use the checkout and the App's token action alone, run no script,
    path, `make`, `uv` or interpreter of the checkout, and use `docker` for `docker run` of the
    image alone."""
    document = _load(_real())
    assert checkout_problems(document) == []
    assert builds_problems(document) == []
    assert checkout_problems(document, ("guard", "build", "attest")) == []


def test_the_app_token_is_minted_by_client_id() -> None:
    """Both token steps of the file take the App's client ID, and nothing names `app-id`."""
    document = _load(_real())
    assert client_id_problems(document) == []
    assert token_step_problems(document) == []
    registering = [s for s in _steps(document, "register") if _uses(TOKEN_ACTION)(s)]
    assert len(registering) == 1
    assert registering[0]["with"] == {**EXPECTED_INPUTS, "permission-contents": "write"}


def test_the_question_runs_in_the_image_against_a_stand_in_for_docker() -> None:
    assert question_problems(_load(_real())) == []


# The attest.yml side of the one image: a change of that file's text, found by the same check.
ATTEST_DEFECTS: list[tuple[str, Callable[[str], str]]] = [
    ("a-tag", lambda text: text.replace(PIPELINE_IMAGE, TAGGED)),
    ("another-digest", lambda text: text.replace(PIPELINE_IMAGE, PIPELINE_IMAGE[:-1] + "1")),
    ("no-image", lambda text: text.replace("  IMAGE: " + PIPELINE_IMAGE + "\n", "")),
    (
        "set-in-the-job",
        lambda text: text.replace(
            "    timeout-minutes: 15\n",
            "    timeout-minutes: 15\n    env:\n      IMAGE: ghcr.io/gora-tools/gora:latest\n",
        ),
    ),
    (
        "set-in-a-step",
        lambda text: text.replace(
            "          DIGEST: ${{ inputs.digest }}\n          PREDICATE:",
            "          DIGEST: ${{ inputs.digest }}\n"
            "          IMAGE: ghcr.io/gora-tools/gora:latest\n"
            "          PREDICATE:",
        ),
    ),
]


@pytest.mark.parametrize(("name", "defect"), ATTEST_DEFECTS, ids=[d[0] for d in ATTEST_DEFECTS])
def test_a_defect_of_the_image_in_attest_yml_is_found(
    name: str, defect: Callable[[str], str]
) -> None:
    real = _attest()
    broken = defect(real)
    assert broken != real, f"{name}: the defect changed nothing"
    assert workflow_image_problems("attest.yml", _load(broken)) != []
