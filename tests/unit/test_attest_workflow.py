"""The workflow that signs GORA's verification summary holds its shape (ADR-018 section 4,
ADR-022 section 14, ADR-024 section 9, ADR-027 sections 7 and 8).

``.github/workflows/attest.yml`` is the reusable workflow whose identity, ``attest.yml@refs/heads/
main``, ``release-policy.yaml`` names as the attester ``gora-attest``; the job ``attest`` of
``candidate.yml`` calls it for the digest ``build`` made and ``register`` registered. Its one job
runs ``gora summary`` from a GORA image by digest, signs the predicate that prints with
``actions/attest``, pushes it to the digest, and asks again until the answer is ``present``. No
standard tool knows what holds it to its purpose, so this file reads the two workflows and the
policy, offline (TESTING rule 6), and holds each statement the spec makes of them: what triggers
it, the permissions of its one job and of the call, its environment, its limit and its group; the
guard that runs first, which it is run with; the order of its steps; the clone, which is data;
the image, by that digest and by no tag; the token, which reaches the container by name and
nothing else; that nothing of the checkout runs; the action that signs, by that commit with
exactly its inputs and only for a result no summary records; the two steps that run `gora
summary`, run here against a stand-in for ``docker`` and for the two filters of ``jq`` they use;
the read back, which is red unless the answer is ``present``, reads at most three times and
never retries a failure; and that no secret but the login's password is read.

Each statement is shown red here on a defect of its class (ADR-016 rule 1), made as a change of
the real file's text. What the test cannot hold: that the workflow runs. It runs on a push to
``main`` and nowhere else, and holds an OIDC identity a pull request does not, so its first live
run is the first candidate registered after the push that merges it, and a person reads it.
Comments of the files are free: only the parsed files are read, their keys, their values and
their scripts.
"""

import functools
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.unit.test_build_workflow import (
    ISSUER,
    LOGIN,
    MAIN,
    PINNED,
    ROOT,
    SECRET_READ,
    WORKFLOWS,
    Document,
    Job,
    Step,
    _append,
    _cut,
    _env,
    _found,
    _jobs,
    _keys,
    _nth,
    _one,
    _pin,
    _replace,
    _runs,
    _steps,
    _strings,
    _uses,
    _walk,
)
from tests.unit.test_candidate import (
    ACTIONS_TOKEN,
    ANY_GITHUB_TOKEN,
    DUMPS_ENV,
    ECHOES_TOKEN,
    IMAGE_DIGEST,
    OTHER_PIN,
    PIPELINE_IMAGE,
    TRACE,
)

ATTEST_PATH = WORKFLOWS / "attest.yml"
IDENTITY = "https://github.com/gora-tools/gora/.github/workflows/attest.yml@refs/heads/main"
# The pipeline's one image, by digest and by no tag, is tests/unit/test_candidate.py's
# PIPELINE_IMAGE: the image of v0.7.0-rc, which candidate.yml and this workflow both name.
SUBJECT = "ghcr.io/gora-tools/gora"
CHECKOUT = "actions/checkout@"
PROJECT = "github.com/gora-tools/gora"
ENVIRONMENT = "gora-attest"
PERMISSIONS = {
    "contents": "read",
    "packages": "write",
    "id-token": "write",
    "attestations": "write",
}
GROUP = {"group": "attest-gora-${{ inputs.digest }}", "cancel-in-progress": False}
TOKEN = "${{ github.token }}"
PASSWORD = "${{ secrets.GITHUB_TOKEN }}"
DIGEST_INPUT = "${{ inputs.digest }}"
PREDICATE_FILE = "${{ runner.temp }}/predicate.json"
ATTEST_IF = "steps.compute.outputs.outcome == 'attest'"
SHOW_IF = "always() && steps.compute.outcome != 'skipped'"
ATTEST_INPUTS = {
    "subject-name": SUBJECT,
    "subject-digest": DIGEST_INPUT,
    "predicate-type": "https://slsa.dev/verification_summary/v1",
    "predicate-path": PREDICATE_FILE,
    "push-to-registry": True,
    "create-storage-record": False,
}
# The steps in order, each found by what it is.
STEPS = ("guard", "checkout", "login", "compute", "attest", "readback", "show")
JOB_KEYS = {
    "name",
    "runs-on",
    "timeout-minutes",
    "environment",
    "permissions",
    "concurrency",
    "steps",
}
WORKFLOW_KEYS = {"name", "on", "permissions", "env", "jobs"}
CALL_KEYS = {"name", "needs", "if", "uses", "with", "permissions"}
CALL_IF = "github.event_name == 'push'"
CALL_WITH = {"digest": "${{ needs.build.outputs.index }}"}
CALLED = "./.github/workflows/attest.yml"
COMPUTE_ENV = {
    "GORA_PROJECT": PROJECT,
    "GORA_GITHUB_TOKEN": TOKEN,
    "DIGEST": DIGEST_INPUT,
    "PREDICATE": PREDICATE_FILE,
}
READBACK_ENV = {key: value for key, value in COMPUTE_ENV.items() if key != "PREDICATE"}
SHOW_ENV = {
    "DIGEST": DIGEST_INPUT,
    "OUTCOME": "${{ steps.compute.outputs.outcome }}",
    "ATTESTATION_URL": "${{ steps.attest.outputs.attestation-url }}",
}
GUARD_ENV = {"DIGEST": DIGEST_INPUT}

GOOD_DIGEST = "sha256:" + "0123456789abcdef" * 4
COMMIT = "0123456789abcdef0123456789abcdef01234567"
# What the stand-in container is handed as the run's own credential: a marker, no real shape.
HANDED_OVER = "the-credential-of-the-run-as-the-test-makes-it"
ATTESTATION_URL = "https://github.com/gora-tools/gora/attestations/1"
# What GORA's predicate is, for the stand-in to answer with: the step copies it, and reads none.
PREDICATE = {"verificationResult": "PASSED", "verifiedLevels": ["SLSA_BUILD_LEVEL_3"]}
ATTEST_BODY = json.dumps({"outcome": "attest", "predicate": PREDICATE})
PRESENT_BODY = json.dumps({"outcome": "present", "predicate": None})
BOGUS_BODY = json.dumps({"outcome": "bogus", "predicate": None})

# The pairs the guard is run with, as (ref, event, digest, exit code): only a push to main of a
# digest passes.
GUARD_CASES = [
    (MAIN, "push", GOOD_DIGEST, 0),
    (MAIN, "push", "sha256:" + "0" * 64, 0),
    (MAIN, "workflow_dispatch", GOOD_DIGEST, 1),
    (MAIN, "pull_request", GOOD_DIGEST, 1),
    (MAIN, "schedule", GOOD_DIGEST, 1),
    (MAIN, "", GOOD_DIGEST, 1),
    ("refs/heads/feature", "push", GOOD_DIGEST, 1),
    ("refs/heads/main2", "push", GOOD_DIGEST, 1),
    ("refs/tags/v0.4.0-rc", "push", GOOD_DIGEST, 1),
    ("refs/pull/1/merge", "pull_request", GOOD_DIGEST, 1),
    ("", "push", GOOD_DIGEST, 1),
    ("", "", GOOD_DIGEST, 1),
    (MAIN, "push", "", 1),
    (MAIN, "push", "sha256:", 1),
    (MAIN, "push", "sha256:" + "0" * 63, 1),
    (MAIN, "push", "sha256:" + "0" * 65, 1),
    (MAIN, "push", "sha256:" + "A" * 64, 1),
    (MAIN, "push", "sha256:" + "g" * 64, 1),
    (MAIN, "push", "sha512:" + "0" * 64, 1),
    (MAIN, "push", "0" * 64, 1),
    (MAIN, "push", GOOD_DIGEST + "\n", 1),
    (MAIN, "push", GOOD_DIGEST + "0", 1),
    (MAIN, "push", " " + GOOD_DIGEST, 1),
    (MAIN, "push", "x" + GOOD_DIGEST, 1),
]

# A reference to GHCR with a path: the pinned image and the subject's repository alone.
GHCR = re.compile(r"ghcr\.io/[^\s\"']*")
ALLOWED_REFERENCES = frozenset({PIPELINE_IMAGE, SUBJECT})
DOCKER_RUN = re.compile(r"(?<![\w-])docker\s+run\b")
DOCKER_OTHER = re.compile(r"(?<![\w-])docker\s+(?!run\b)\w+")
BY_NAME = re.compile(r"-e GORA_GITHUB_TOKEN(?=\s|$)")
# What runs a file of the checkout, or a tool that would: a path, a script, a build tool, an
# interpreter, a sourced file.
RUNS_THE_CHECKOUT = re.compile(
    r"(?<![\w$/.-])\.{1,2}/|(?<![\w/])scripts/|\.sh\b"
    r"|(?<![\w-])(?:make|uv|uvx|pip3?|python3?|node|npm|npx|source|bash|sh|eval|exec)(?![\w-])"
)
MOUNT = '--mount "type=bind,source=${GITHUB_WORKSPACE},target=/work,readonly"'
EXPRESSION = re.compile(r"\$\{\{\s*([^}]*?)\s*\}\}")
KNOWN_EXPRESSIONS = {
    "inputs.digest": GOOD_DIGEST,
    "github.token": HANDED_OVER,
    "secrets.GITHUB_TOKEN": HANDED_OVER,
    "runner.temp": "@RUNNER@",
}


# --- reading the files ---------------------------------------------------------------------


@dataclass(frozen=True)
class Files:
    """The text of every file the statements read."""

    attest: str
    candidate: str
    policy: str


@dataclass(frozen=True)
class Parsed:
    attest: Document
    candidate: Document
    policy: Document


def _load(text: str) -> Document:
    document: Document = yaml.safe_load(text)
    return document


def parse(files: Files) -> Parsed:
    return Parsed(_load(files.attest), _load(files.candidate), _load(files.policy))


def _real() -> Files:
    return Files(
        attest=ATTEST_PATH.read_text(encoding="utf-8"),
        candidate=(WORKFLOWS / "candidate.yml").read_text(encoding="utf-8"),
        policy=(ROOT / "release-policy.yaml").read_text(encoding="utf-8"),
    )


def _job(p: Parsed) -> Job:
    return _jobs(p.attest).get("attest", {})


def _attest_steps(p: Parsed) -> list[Step]:
    return _steps(_job(p))


def _by_id(p: Parsed, name: str) -> tuple[int, Step] | None:
    found = [
        (number, step) for number, step in enumerate(_attest_steps(p)) if step.get("id") == name
    ]
    return found[0] if len(found) == 1 else None


def _normal(script: str) -> str:
    """A script as one line: continued lines joined, every run of white space one space."""
    return " ".join(script.replace("\\\n", " ").split())


def _script(step: Step) -> str:
    return step["run"] if isinstance(step.get("run"), str) else ""


def _call(p: Parsed) -> Job:
    return _jobs(p.candidate).get("attest", {})


def _resolved_env(
    p: Parsed, step: Step, extra: dict[str, str] | None = None
) -> dict[str, str] | None:
    """The env a step runs with, the workflow's under the step's, each expression the test
    knows replaced by its value, or None when one is not known."""
    given: dict[str, Any] = {**(p.attest.get("env") or {}), **_env(step)}
    found: dict[str, str] = {}
    for key, value in given.items():
        known = {**KNOWN_EXPRESSIONS, **(extra or {})}
        unknown = False

        def substitute(match: re.Match[str], known: dict[str, str] = known) -> str:
            nonlocal unknown
            if match[1] not in known:
                unknown = True
                return ""
            return known[match[1]]

        text = EXPRESSION.sub(substitute, str(value))
        if unknown:
            return None
        found[str(key)] = text
    return found


# --- the stand-ins and the runs --------------------------------------------------------------


@dataclass(frozen=True)
class Run:
    """What a script did: its exit code, its standard error, the files it wrote, and what the
    stand-ins saw of it. The temporary paths are the names @WORK@ and @RUNNER@."""

    code: int
    stderr: str
    outputs: str
    summary: str
    predicate: str | None
    argv: tuple[tuple[str, ...], ...]
    variables: tuple[tuple[str, ...], ...]
    sleeps: tuple[str, ...]


FAKE_DOCKER = """#!/bin/bash
here=$(dirname "$0")
n=$(cat "$here/count" 2>/dev/null || echo 0)
n=$((n + 1))
echo "$n" > "$here/count"
printf '%s\\n' "$@" > "$here/argv.$n"
printf '%s\\n%s\\n' "${GORA_PROJECT-unset}" "${GORA_GITHUB_TOKEN-unset}" > "$here/vars.$n"
if [ ! -f "$here/status.$n" ]; then
  echo "unexpected docker call $n" >&2
  exit 99
fi
cat "$here/stdout.$n"
cat "$here/stderr.$n" >&2
exit "$(cat "$here/status.$n")"
"""
FAKE_SLEEP = """#!/bin/bash
echo "$*" >> "$(dirname "$0")/sleeps"
"""
# The two filters the steps give jq, `-r .outcome` and `-c .predicate`: the job runs the real jq.
FAKE_JQ_PY = """import json
import sys

flags = [a for a in sys.argv[1:] if a.startswith("-")]
filters = [a for a in sys.argv[1:] if not a.startswith("-")]
assert filters in ([".outcome"], [".predicate"], ["."]), filters
body = json.load(sys.stdin)
value = body if filters == ["."] else body[filters[0][1:]]
if "-r" in flags and isinstance(value, str):
    print(value)
else:
    print(json.dumps(value, separators=(",", ":")))
"""


def _write(path: Path, text: str, executable: bool = False) -> None:
    path.write_text(text, encoding="utf-8")
    if executable:
        path.chmod(0o755)


@functools.cache
def _run(
    script: str,
    env: tuple[tuple[str, str], ...],
    answers: tuple[tuple[int, str, str], ...],
) -> Run:
    """The script of a step as GitHub runs a `shell: bash` step, with the stand-ins first on the
    PATH, one answer of `docker` for each call it is expected to make, and the env of the step."""
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw).resolve()
        stands, work, runner = root / "bin", root / "work", root / "runner"
        for directory in (stands, work, runner):
            directory.mkdir()
        _write(stands / "docker", FAKE_DOCKER, executable=True)
        _write(stands / "sleep", FAKE_SLEEP, executable=True)
        _write(stands / "jq.py", FAKE_JQ_PY)
        _write(
            stands / "jq", f'#!/bin/bash\nexec "{sys.executable}" -I "{stands}/jq.py" "$@"\n', True
        )
        for number, (status, stdout, stderr) in enumerate(answers, start=1):
            _write(stands / f"status.{number}", f"{status}\n")
            _write(stands / f"stdout.{number}", stdout)
            _write(stands / f"stderr.{number}", stderr)
        outputs, summary = root / "output", root / "summary"
        _write(outputs, "")
        _write(summary, "")
        environment = {
            "PATH": f"{stands}:/usr/bin:/bin",
            "GITHUB_WORKSPACE": str(work),
            "GITHUB_SHA": COMMIT,
            "GITHUB_OUTPUT": str(outputs),
            "GITHUB_STEP_SUMMARY": str(summary),
            "RUNNER_TEMP": str(runner),
            **{key: value.replace("@RUNNER@", str(runner)) for key, value in env},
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
        calls = int((stands / "count").read_text()) if (stands / "count").exists() else 0

        def seen(name: str, number: int) -> tuple[str, ...]:
            text = (stands / f"{name}.{number}").read_text(encoding="utf-8")
            return tuple(
                line.replace(str(work), "@WORK@").replace(str(runner), "@RUNNER@")
                for line in text.splitlines()
            )

        predicate = runner / "predicate.json"
        sleeps = stands / "sleeps"
        return Run(
            code=done.returncode,
            stderr=done.stderr.replace(str(runner), "@RUNNER@"),
            outputs=outputs.read_text(encoding="utf-8"),
            summary=summary.read_text(encoding="utf-8"),
            predicate=predicate.read_text(encoding="utf-8") if predicate.exists() else None,
            argv=tuple(seen("argv", number) for number in range(1, calls + 1)),
            variables=tuple(seen("vars", number) for number in range(1, calls + 1)),
            sleeps=tuple(sleeps.read_text(encoding="utf-8").split()) if sleeps.exists() else (),
        )


@functools.cache
def _guard_exit(script: str, ref: str, event: str, digest: str) -> int:
    """The guard's script as GitHub runs a `shell: bash` step, with nothing set but the ref, the
    event and the digest the step's env gives it."""
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        env={
            "PATH": "/usr/bin:/bin",
            "GITHUB_REF": ref,
            "GITHUB_EVENT_NAME": event,
            "DIGEST": digest,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return done.returncode


def _expected_argv(image: str) -> tuple[str, ...]:
    """What `docker` is called with by the two steps that run `gora summary`: the image by
    digest, read-only, the checkout mounted read-only as the working directory, the two settings
    by name, and the command with the pushed commit as the head."""
    return (
        "run",
        "--rm",
        "--read-only",
        "--mount",
        "type=bind,source=@WORK@,target=/work,readonly",
        "--workdir",
        "/work",
        "-e",
        "GORA_PROJECT",
        "-e",
        "GORA_GITHUB_TOKEN",
        image,
        "summary",
        "gora",
        "--digest",
        GOOD_DIGEST,
        "--head",
        COMMIT,
        "--output",
        "json",
    )


def _summary_calls(label: str, run: Run, image: str, calls: int) -> list[str]:
    """The calls of `docker` a run made: as many as expected, each as it must be, with the token
    in the environment of the container and in no argument."""
    bad = []
    if len(run.argv) != calls:
        bad.append(f"{label}: the step calls docker {len(run.argv)} times, not {calls}")
    for argv in run.argv:
        if argv != _expected_argv(image):
            bad.append(f"{label}: docker is called with {list(argv)!r}")
        if any(HANDED_OVER in argument for argument in argv):
            bad.append(f"{label}: the token is on the command line")
    bad += [
        f"{label}: the container's settings are {list(seen)!r}"
        for seen in run.variables
        if seen != (PROJECT, HANDED_OVER)
    ]
    return bad


# --- the checks: each returns its problems, each problem starts with the name of its check -


def trigger_problems(p: Parsed) -> list[str]:
    """`workflow_call` alone, one input `digest`, a required string; no output, no secret."""
    on = p.attest.get("on", p.attest.get(True))  # YAML 1.1 reads the key `on` as true
    if not isinstance(on, dict) or set(on) != {"workflow_call"}:
        return [f"trigger: {sorted(on) if isinstance(on, dict) else on!r}, not workflow_call alone"]
    call = on["workflow_call"] or {}
    bad = []
    inputs = call.get("inputs") or {}
    if set(inputs) != {"digest"}:
        bad.append(f"trigger: the inputs are {sorted(inputs)}, not digest alone")
    else:
        digest = inputs["digest"] or {}
        if digest.get("type") != "string" or digest.get("required") is not True:
            bad.append("trigger: the input digest is not a required string")
    if set(call) - {"inputs"}:
        bad.append(f"trigger: workflow_call also holds {sorted(set(call) - {'inputs'})}")
    return bad


def permission_problems(p: Parsed) -> list[str]:
    """Nothing by default, and the job exactly the four it asks for."""
    bad = []
    if p.attest.get("permissions") != {}:
        bad.append(f"permissions: the workflow grants {p.attest.get('permissions')!r}")
    if _job(p).get("permissions") != PERMISSIONS:
        bad.append(f"permissions: the job holds {_job(p).get('permissions')!r}")
    return bad


def job_problems(p: Parsed) -> list[str]:
    """One job, with its environment, its limit and its group, and no other key: no `needs`, no
    container, no env of its own."""
    bad = []
    keys = {"on" if key is True else str(key) for key in p.attest}  # YAML 1.1 reads `on` as true
    if keys != WORKFLOW_KEYS:
        bad.append(f"job: the workflow holds {sorted(keys)}, not {sorted(WORKFLOW_KEYS)}")
    jobs = _jobs(p.attest)
    if set(jobs) != {"attest"}:
        return [*bad, f"job: the jobs are {sorted(jobs)}, not attest alone"]
    job = jobs["attest"]
    if set(job) != JOB_KEYS:
        bad.append(f"job: the job holds {sorted(job)}, not {sorted(JOB_KEYS)}")
    if job.get("runs-on") != "ubuntu-24.04":
        bad.append(f"job: it runs on {job.get('runs-on')!r}, not ubuntu-24.04")
    if job.get("environment") != ENVIRONMENT:
        bad.append(f"job: the environment is {job.get('environment')!r}, not {ENVIRONMENT}")
    minutes = job.get("timeout-minutes")
    if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes <= 0:
        bad.append(f"job: timeout-minutes is {minutes!r}, not a limit")
    if job.get("concurrency") != GROUP:
        bad.append(f"job: concurrency is {job.get('concurrency')!r}, not {GROUP!r}")
    return bad


def guard_problems(p: Parsed) -> list[str]:
    """The guard is the first step, checks out nothing, and is run with the refs, the events
    and the digests of GUARD_CASES: only a push to main of a digest passes. The digest reaches
    the script through env."""
    steps = _attest_steps(p)
    found = _by_id(p, "guard")
    if found is None:
        return ["guard: no one step with the id guard"]
    number, step = found
    bad = []
    if number != 0:
        bad.append(f"guard: the guard is step {number}, not the first")
    if "uses" in step:
        bad.append("guard: the guard uses an action: it reads three values alone")
    if step.get("env") != GUARD_ENV:
        bad.append(f"guard: the env is {step.get('env')!r}, not the digest input alone")
    if step.get("shell") != "bash" or not isinstance(step.get("run"), str):
        return [*bad, "guard: the guard is not a bash script"]
    if any("if" in other for other in steps[:1] if other is step):
        bad.append("guard: the guard has a condition")
    wrong = [
        (ref, event, digest[:20])
        for ref, event, digest, code in GUARD_CASES
        if _guard_exit(step["run"], ref, event, digest) != code
    ]
    if wrong:
        bad.append(f"guard: the script answers wrongly for {wrong}")
    return bad


def order_problems(p: Parsed) -> list[str]:
    """The seven steps and no other, in order: the guard, the checkout, the login, the
    computation, the signature, the read back, and the summary of the job."""
    steps = _attest_steps(p)
    wanted = {
        "guard": _one(steps, lambda step: step.get("id") == "guard"),
        "checkout": _one(steps, _uses(CHECKOUT)),
        "login": _one(steps, _uses(LOGIN)),
        "compute": _one(steps, lambda step: step.get("id") == "compute"),
        "attest": _one(steps, _uses("actions/attest@")),
        "readback": _one(steps, lambda step: step.get("id") == "readback"),
        "show": _one(steps, _runs("GITHUB_STEP_SUMMARY")),
    }
    missing = [name for name, found in wanted.items() if found is None]
    if missing:
        return [f"order: no one step for {missing}"]
    order = list(wanted.values())
    if order != list(range(len(STEPS))) or len(steps) != len(STEPS):
        return [f"order: the steps are not {list(STEPS)}, and no other"]
    return []


def clone_problems(p: Parsed) -> list[str]:
    """The clone is the release files and the whole history, pinned, with no credential kept and
    nothing else asked of it: no ref, no path, no filter."""
    checkouts = [step for step in _attest_steps(p) if _uses(CHECKOUT)(step)]
    if len(checkouts) != 1:
        return [f"clone: {len(checkouts)} checkouts, not one"]
    step = checkouts[0]
    bad = []
    if not PINNED.fullmatch(str(step["uses"]).split(" ")[0]):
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


def image_problems(p: Parsed) -> list[str]:
    """The one image is the literal of the workflow's env, the image of v0.7.0-rc by digest and
    by no tag, the same as candidate.yml's; nothing else sets it, no other reference to GHCR but
    its repository (the subject),
    and `docker` runs in the two steps that run `gora summary` and nowhere else."""
    bad = []
    if p.attest.get("env") != {"IMAGE": PIPELINE_IMAGE}:
        bad.append(f"image: the workflow's env is {p.attest.get('env')!r}, not the pinned image")
    for name, job in _jobs(p.attest).items():
        if "IMAGE" in (job.get("env") or {}):
            bad.append(f"image: the job {name} sets IMAGE")
        bad += [f"image: a step of {name} sets IMAGE" for s in _steps(job) if "IMAGE" in _env(s)]
    for text in _strings(p.attest):
        bad += [
            f"image: {found[0]!r} is a reference to GHCR beside the pinned image"
            for found in GHCR.finditer(text)
            if found[0] not in ALLOWED_REFERENCES
        ]
    for step in _attest_steps(p):
        script = _normal(_script(step))
        runs = len(DOCKER_RUN.findall(script))
        want = 1 if step.get("id") in ("compute", "readback") else 0
        if runs != want:
            bad.append(f"image: {step.get('id') or step.get('name')} runs docker {runs} times")
        if DOCKER_OTHER.search(script):
            bad.append(f"image: {step.get('id') or step.get('name')} runs a docker command")
    return bad


def token_problems(p: Parsed) -> list[str]:
    """The token of Actions is named in three places and no other: `${{ github.token }}` as
    GORA_GITHUB_TOKEN in the env of the two steps that run `gora summary`, and the login's
    password; it reaches the container by name, `-e GORA_GITHUB_TOKEN`, never on a command line."""
    bad = []
    steps = _attest_steps(p)
    allowed: set[tuple[tuple[str, ...], str]] = set()
    for name in ("compute", "readback"):
        found = _by_id(p, name)
        if found is not None:
            where = ("jobs", "attest", "steps", str(found[0]), "env", "GORA_GITHUB_TOKEN")
            allowed.add((where, TOKEN))
    login = _one(steps, _uses(LOGIN))
    if login is not None:
        allowed.add((("jobs", "attest", "steps", str(login), "with", "password"), PASSWORD))
    named = {
        (path, value)
        for path, value in _walk(p.attest)
        if isinstance(value, str)
        and (ACTIONS_TOKEN.search(value) or ANY_GITHUB_TOKEN.search(value))
    }
    bad += [
        f"token: the token of Actions is named at {'/'.join(path)}: {value!r}"
        for path, value in sorted(named - allowed)
    ]
    if len(allowed) != 3 or not allowed <= named:
        bad.append("token: the token is not the env of the two steps that ask and the login's")
    for name in ("compute", "readback"):
        found = _by_id(p, name)
        script = _normal(_script(found[1])) if found else ""
        if "-e GORA_GITHUB_TOKEN" not in script:
            bad.append(f"token: {name} does not pass the token to the container by name")
        if "GORA_GITHUB_TOKEN" in BY_NAME.sub("", script):
            bad.append(f"token: {name} names the token other than by name to the container")
    return bad


def checkout_problems(p: Parsed) -> list[str]:
    """Nothing of the checkout runs: no local action, no step in its directory, no script, no
    build tool or interpreter, and the workspace is named in one place, the container's
    read-only mount."""
    bad = []
    steps = _attest_steps(p)
    bad += [
        f"checkout: the step {step.get('name') or step['uses']} uses a local action"
        for step in steps
        if str(step.get("uses", "")).startswith("./")
    ]
    if "working-directory" in set(_keys(p.attest)):
        bad.append("checkout: a step runs in a directory of the checkout")
    for step in steps:
        script = _normal(_script(step)).replace(MOUNT, "")
        if RUNS_THE_CHECKOUT.search(script):
            bad.append(f"checkout: the step {step.get('id') or step.get('name')} may run a file")
        if "GITHUB_WORKSPACE" in script:
            bad.append(f"checkout: the step {step.get('id')} names the workspace beside its mount")
    bad += [
        f"checkout: {text!r} names the workspace"
        for text in _strings(p.attest)
        if "github.workspace" in text
    ]
    return bad


def attest_problems_of(p: Parsed) -> list[str]:
    """actions/attest by that commit, with exactly its six inputs, once, for an outcome `attest`
    alone, and no token given to it."""
    found = [step for step in _attest_steps(p) if _uses("actions/attest@")(step)]
    if len(found) != 1:
        return [f"attest: {len(found)} steps of actions/attest, not one"]
    step = found[0]
    bad = []
    if not PINNED.fullmatch(str(step["uses"])):
        bad.append(f"attest: the action is {step['uses']}, not pinned by commit")
    if json.dumps(step.get("with"), sort_keys=True) != json.dumps(ATTEST_INPUTS, sort_keys=True):
        bad.append(f"attest: the inputs are {step.get('with')!r}, not {ATTEST_INPUTS!r}")
    if step.get("if") != ATTEST_IF:
        bad.append(f"attest: it runs when {step.get('if')!r}, not for the outcome attest alone")
    if step.get("id") != "attest":
        bad.append(f"attest: the step's id is {step.get('id')!r}")
    extra = set(step) - {"id", "name", "if", "uses", "with"}
    if extra:
        bad.append(f"attest: the step also holds {sorted(extra)}")
    return bad


def compute_problems(p: Parsed) -> list[str]:
    """The step that computes: its env; run against a stand-in of `docker`, it calls it as the
    spec says, writes the outcome, writes the predicate for `attest` and none for `present`,
    fails with the command's own status and its standard error, and refuses any other answer."""
    found = _by_id(p, "compute")
    if found is None:
        return ["compute: no one step with the id compute"]
    step = found[1]
    if step.get("env") != COMPUTE_ENV or step.get("shell") != "bash" or "if" in step:
        return ["compute: the step is not a bash step with its env and no condition"]
    if "continue-on-error" in step:
        return ["compute: the step continues on error"]
    env = _resolved_env(p, step)
    if env is None:
        return ["compute: the env holds an expression the test does not know"]
    image = env["IMAGE"]
    items = tuple(sorted(env.items()))
    script = _script(step)
    bad = []
    attest = _run(script, items, ((0, ATTEST_BODY, ""),))
    bad += _summary_calls("compute", attest, image, 1)
    if attest.code != 0 or attest.outputs != "outcome=attest\n":
        bad.append(
            f"compute: for `attest` it exits {attest.code} with the outputs {attest.outputs!r}"
        )
    try:
        written = json.loads(attest.predicate) if attest.predicate is not None else None
    except ValueError:
        written = None
    if written != PREDICATE:
        bad.append(f"compute: for `attest` the predicate file holds {attest.predicate!r}")
    present = _run(script, items, ((0, PRESENT_BODY, ""),))
    if present.code != 0 or present.outputs != "outcome=present\n" or present.predicate:
        bad.append(f"compute: for `present` it exits {present.code}, outputs {present.outputs!r}")
    failed = _run(script, items, ((3, "", "refused: the evidence does not pass\n"),))
    if failed.code != 3 or failed.outputs or failed.predicate is not None:
        bad.append(f"compute: after exit 3 it exits {failed.code} with {failed.outputs!r}")
    if "refused: the evidence does not pass" not in failed.stderr:
        bad.append("compute: the standard error of the command is not in the log")
    other = _run(script, items, ((0, BOGUS_BODY, ""),))
    if other.code == 0 or other.outputs or other.predicate is not None:
        bad.append(f"compute: an answer that is neither attest nor present exits {other.code}")
    return bad


def readback_problems(p: Parsed) -> list[str]:
    """The step that reads back: it asks the same, is red unless the answer is `present`, reads at
    most three times, about 10 seconds apart, and a failure of the command is red at once."""
    found = _by_id(p, "readback")
    if found is None:
        return ["readback: no one step with the id readback"]
    step = found[1]
    if step.get("env") != READBACK_ENV or step.get("shell") != "bash" or "if" in step:
        return ["readback: the step is not a bash step with its env and no condition"]
    if "continue-on-error" in step:
        return ["readback: the step continues on error"]
    env = _resolved_env(p, step)
    if env is None:
        return ["readback: the env holds an expression the test does not know"]
    image = env["IMAGE"]
    items = tuple(sorted(env.items()))
    script = _script(step)
    stale = (0, ATTEST_BODY, "")
    present = (0, PRESENT_BODY, "")
    cases: list[tuple[str, tuple[tuple[int, str, str], ...], int, int, int]] = [
        # the answers, the exit code, the calls of docker, the sleeps
        ("present at once", (present,), 0, 1, 0),
        ("present at the second reading", (stale, present), 0, 2, 1),
        ("present at the third reading", (stale, stale, present), 0, 3, 2),
        ("never present", (stale, stale, stale), 1, 3, 2),
        ("a failure", ((7, "", "boom\n"),), 7, 1, 0),
        ("a failure after a stale answer", (stale, (4, "", "boom\n")), 4, 2, 1),
    ]
    bad = []
    for label, answers, code, calls, sleeps in cases:
        run = _run(script, items, answers)
        bad += _summary_calls(f"readback ({label})", run, image, calls)
        if run.code != code:
            bad.append(f"readback ({label}): it exits {run.code}, not {code}")
        if run.sleeps != ("10",) * sleeps:
            bad.append(f"readback ({label}): it sleeps {list(run.sleeps)!r}, not {sleeps} times 10")
        if code in (4, 7) and "boom" not in run.stderr:
            bad.append(f"readback ({label}): the standard error of the command is not in the log")
    return bad


def show_problems(p: Parsed) -> list[str]:
    """The last step shows the digest, the outcome and, when the action ran, where the attestation
    is: after a failed read back too, and after a failed computation, which has no answer."""
    steps = _attest_steps(p)
    if not steps or "GITHUB_STEP_SUMMARY" not in _script(steps[-1]):
        return ["show: the last step does not write the job summary"]
    step = steps[-1]
    bad = []
    if step.get("if") != SHOW_IF:
        bad.append(f"show: it runs when {step.get('if')!r}, not {SHOW_IF!r}")
    if step.get("env") != SHOW_ENV or step.get("shell") != "bash":
        return [*bad, "show: the step is not a bash step with its env"]
    extra = {"OUTCOME": "attest", "ATTESTATION_URL": ATTESTATION_URL}
    for label, given, wanted in (
        ("after an attestation", extra, ["attest", ATTESTATION_URL]),
        ("with no attestation", {"OUTCOME": "present", "ATTESTATION_URL": ""}, ["present"]),
        ("after a failed computation", {"OUTCOME": "", "ATTESTATION_URL": ""}, ["none"]),
    ):
        env = {"DIGEST": GOOD_DIGEST, **given}
        run = _run(_script(step), tuple(sorted(env.items())), ())
        shown = [GOOD_DIGEST, *wanted]
        if run.code != 0 or any(text not in run.summary for text in shown):
            bad.append(f"show: {label} the summary of the job is {run.summary!r}")
        if not given["ATTESTATION_URL"] and "Attestation" in run.summary:
            bad.append(f"show: {label} the summary of the job shows an attestation")
    return bad


def secrets_problems(p: Parsed) -> list[str]:
    """No `secrets:` key and no `inherit` in the workflow, and the one expression that reads
    secrets is `secrets.GITHUB_TOKEN`, the `password` of the GHCR login."""
    bad = []
    if "secrets" in set(_keys(p.attest)):
        bad.append("secrets: the workflow has a `secrets:` key")
    if any(re.search(r"\binherit\b", text) for text in _strings(p.attest)):
        bad.append("secrets: the workflow holds `inherit`")
    steps = _attest_steps(p)
    for path, value in _walk(p.attest):
        if isinstance(value, str) and SECRET_READ.search(value):
            at = int(path[3]) if len(path) > 3 and path[3].isdigit() else -1
            step = steps[at] if 0 <= at < len(steps) else {}
            if not (
                path[-2:] == ("with", "password")
                and value == PASSWORD
                and str(step.get("uses", "")).startswith(LOGIN)
            ):
                bad.append(
                    f"secrets: {'/'.join(path)} reads secrets, and is no GHCR login's password"
                )
    return bad


def script_problems(p: Parsed) -> list[str]:
    """Every script runs in bash, which fails on the first command of a pipe, holds no
    expression (every value reaches it through env), no trace and no print of the token."""
    bad = []
    for name, job in _jobs(p.attest).items():
        for step in _steps(job):
            if "run" not in step:
                continue
            script = _script(step)
            first = script.splitlines()[0] if script.strip() else "(empty)"
            if step.get("shell") != "bash":
                bad.append(f"script: the step that begins {first!r} of {name} is not bash")
            if EXPRESSION.search(script):
                bad.append(f"script: an expression in the script that begins {first!r}")
            if TRACE.search(script):
                bad.append(f"script: a trace in the script that begins {first!r}")
            if ECHOES_TOKEN.search(script) or DUMPS_ENV.search(script):
                bad.append(f"script: the token may be printed by the script that begins {first!r}")
    return bad


def identity_problems(p: Parsed) -> list[str]:
    """The policy names this workflow, exactly, as the attester `gora-attest`."""
    found = ((p.policy.get("spec") or {}).get("attesters")) or {}
    if found != {"gora-attest": {"issuer": ISSUER, "identity": IDENTITY}}:
        return [f"identity: the policy's attesters are {found!r}, not this workflow on main"]
    if ATTEST_PATH.name != "attest.yml":
        return ["identity: the file is not attest.yml"]
    return []


def caller_problems(p: Parsed) -> list[str]:
    """candidate.yml's job `attest`, the last of the file: a call of attest.yml after `build` and
    `register`, on a push, with the digest `build` made and nothing else, the four permissions of
    the called job, no secret, no environment and no limit of its own."""
    jobs = _jobs(p.candidate)
    job = jobs.get("attest")
    if job is None:
        return ["caller: candidate.yml has no job attest"]
    bad = []
    if list(jobs)[-1] != "attest":
        bad.append("caller: the job attest is not the last job of the file")
    needs = job.get("needs", [])
    if sorted([needs] if isinstance(needs, str) else needs) != ["build", "register"]:
        bad.append(f"caller: attest needs {needs!r}, not build and register")
    if job.get("if") != CALL_IF:
        bad.append(f"caller: attest runs when {job.get('if')!r}, not {CALL_IF!r}")
    if job.get("uses") != CALLED:
        bad.append(f"caller: attest uses {job.get('uses')!r}, not {CALLED}")
    if job.get("with") != CALL_WITH:
        bad.append(f"caller: attest passes {job.get('with')!r}, not the digest build made alone")
    if job.get("permissions") != PERMISSIONS:
        bad.append(f"caller: attest holds {job.get('permissions')!r}, not the four")
    if set(job) != CALL_KEYS:
        bad.append(f"caller: attest holds {sorted(job)}, not {sorted(CALL_KEYS)}")
    if any(SECRET_READ.search(text) or re.search(r"\binherit\b", text) for text in _strings(job)):
        bad.append("caller: attest reads a secret")
    return bad


ATTEST_CHECKS = (
    trigger_problems,
    permission_problems,
    job_problems,
    guard_problems,
    order_problems,
    clone_problems,
    image_problems,
    token_problems,
    checkout_problems,
    attest_problems_of,
    compute_problems,
    readback_problems,
    show_problems,
    secrets_problems,
    script_problems,
    identity_problems,
)
CALLER_CHECKS = (caller_problems,)
CHECKS = (*ATTEST_CHECKS, *CALLER_CHECKS)


def problems(files: Files, checks: tuple[Callable[[Parsed], list[str]], ...] = CHECKS) -> list[str]:
    parsed = parse(files)
    return [problem for check in checks for problem in check(parsed)]


def names(found: list[str]) -> list[str]:
    """The check each problem came from, in order."""
    return [problem.split(":")[0].split(" (")[0] for problem in found]


# --- the real files ------------------------------------------------------------------------


def test_the_attest_workflow_holds_its_shape() -> None:
    assert problems(_real(), ATTEST_CHECKS) == []


def test_the_caller_s_attest_job_holds_its_shape() -> None:
    assert problems(_real(), CALLER_CHECKS) == []


def test_each_thing_the_checks_hold_is_found_at_all() -> None:
    """A check that finds nothing is a gate that cannot fail: each thing is there, and the
    reading of it reads it, the stand-ins are called, and the guard is run."""
    parsed = parse(_real())
    assert parsed.attest["name"] == "Attest"
    assert set(_jobs(parsed.attest)) == {"attest"}
    steps = _attest_steps(parsed)
    assert len(steps) == len(STEPS) == 7
    assert [step.get("id") for step in steps if step.get("id")] == [
        "guard",
        "compute",
        "attest",
        "readback",
    ]
    assert len([step for step in steps if _uses(LOGIN)(step)]) == 1
    assert len([step for step in steps if _uses(CHECKOUT)(step)]) == 1
    scripts = [_script(step) for step in steps if "run" in step]
    assert len(scripts) == 4  # the guard, the computation, the read back, the summary
    assert len(list(_strings(parsed.attest))) > 40
    assert _guard_exit(scripts[0], MAIN, "push", GOOD_DIGEST) == 0
    assert _guard_exit(scripts[0], MAIN, "pull_request", GOOD_DIGEST) == 1
    assert _guard_exit(scripts[0], MAIN, "push", "sha256:" + "A" * 64) == 1
    # The two steps that run `gora summary` call the stand-in, and the real answers are read.
    for name, calls in (("compute", 1), ("readback", 1)):
        found = _by_id(parsed, name)
        assert found is not None
        env = _resolved_env(parsed, found[1])
        assert env is not None
        assert env["IMAGE"] == PIPELINE_IMAGE
        answer = (0, PRESENT_BODY if name == "readback" else ATTEST_BODY, "")
        run = _run(_script(found[1]), tuple(sorted(env.items())), (answer,))
        assert len(run.argv) == calls
        assert run.argv[0] == _expected_argv(PIPELINE_IMAGE)
        assert run.variables[0] == (PROJECT, HANDED_OVER)
        assert run.code == 0
    # The policy names the attester this workflow is, and the call is the last job of the file.
    assert parsed.policy["spec"]["attesters"]["gora-attest"] == {
        "issuer": ISSUER,
        "identity": IDENTITY,
    }
    assert list(_jobs(parsed.candidate))[-1] == "attest"
    assert _call(parsed)["uses"] == CALLED
    assert len(ATTEST_CHECKS) + len(CALLER_CHECKS) == len({c.__name__ for c in CHECKS})


# --- each statement is shown red on a defect of its class ----------------------------------

ATTEST_JOB = "\n  attest:\n"


def _in_call(old: str, new: str) -> Callable[[str], str]:
    """A change of the text of the job `attest` of candidate.yml alone, where the anchor is there
    once: the job repeats the anchors of the jobs before it."""

    def defect(text: str) -> str:
        before, opens, job = text.partition(ATTEST_JOB)
        assert opens, "the workflow has no job attest"
        assert job.count(old) == 1, f"{old!r} is not in the job attest exactly once"
        return before + opens + job.replace(old, new)

    return defect


def _checkout_line(text: str) -> str:
    return (
        f"      - uses: {_pin(text, 'actions/checkout')}\n"
        "        with:\n          persist-credentials: false\n"
    )


def _the_action_at_a_short_commit(text: str) -> str:
    """The pin of `actions/attest` found by its form, with its commit cut to seven characters."""
    commit = _pin(text, "actions/attest").split(" ")[0]
    return _replace(commit, commit[:-33])(text)


CALL_PERMISSIONS = (
    "      contents: read\n      packages: write\n      attestations: write\n"
    "      id-token: write\n"
)
JOB_PERMISSIONS = (
    "      contents: read\n      packages: write\n      id-token: write\n"
    "      attestations: write\n"
)
CALL_USES = "    uses: ./.github/workflows/attest.yml\n"
COMPUTE_RUN = '          errors="$RUNNER_TEMP/summary.err"\n'
SHOW_RUN = '            echo "- Digest: \\`${DIGEST}\\`"\n'
THE_EXTRA_JOB = (
    "\n  extra:\n    runs-on: ubuntu-24.04\n    timeout-minutes: 5\n"
    "    steps:\n      - run: echo hi\n        shell: bash\n"
)
STEP_BEFORE_COMPUTE = (
    "      # GORA computes the summary: the image by digest, read-only, with the checkout"
)


def _a_step_before_the_computation(step: str) -> Callable[[str], str]:
    return _replace(STEP_BEFORE_COMPUTE, f"{step}\n{STEP_BEFORE_COMPUTE}")


GUARD_FIRST = "    steps:\n      # Before anything else, from the three values"

# (id, the file it changes, the defect as a change of the real text, the checks that find it)
Defect = tuple[str, str, Callable[[str], str], list[str]]
DEFECTS: list[Defect] = [
    # the trigger and its input
    (
        "also-a-dispatch",
        "attest",
        _replace("on:\n  workflow_call:\n", "on:\n  workflow_dispatch:\n  workflow_call:\n"),
        ["trigger"],
    ),
    (
        "also-a-pull-request",
        "attest",
        _replace("on:\n  workflow_call:\n", "on:\n  pull_request:\n  workflow_call:\n"),
        ["trigger"],
    ),
    (
        "a-second-input",
        "attest",
        _replace(
            "    inputs:\n      digest:\n",
            "    inputs:\n      ref:\n        type: string\n        required: false\n"
            "      digest:\n",
        ),
        ["trigger"],
    ),
    (
        "the-digest-is-optional",
        "attest",
        _replace("        required: true\n", "        required: false\n"),
        ["trigger"],
    ),
    (
        "a-secret-of-the-workflow",
        "attest",
        _replace(
            "        required: true\n",
            "        required: true\n    secrets:\n      token:\n        required: true\n",
        ),
        ["trigger", "secrets"],
    ),
    # the permissions
    (
        "the-workflow-grants-read",
        "attest",
        _replace("permissions: {}\n", "permissions:\n  contents: read\n"),
        ["permissions"],
    ),
    (
        "contents-write",
        "attest",
        _replace(JOB_PERMISSIONS, JOB_PERMISSIONS.replace("contents: read", "contents: write")),
        ["permissions"],
    ),
    (
        "no-id-token",
        "attest",
        _replace(JOB_PERMISSIONS, JOB_PERMISSIONS.replace("      id-token: write\n", "")),
        ["permissions"],
    ),
    (
        "no-attestations-write",
        "attest",
        _replace(JOB_PERMISSIONS, JOB_PERMISSIONS.replace("      attestations: write\n", "")),
        ["permissions"],
    ),
    (
        "packages-read",
        "attest",
        _replace(JOB_PERMISSIONS, JOB_PERMISSIONS.replace("packages: write", "packages: read")),
        ["permissions"],
    ),
    (
        "another-permission",
        "attest",
        _replace(JOB_PERMISSIONS, JOB_PERMISSIONS + "      actions: read\n"),
        ["permissions"],
    ),
    # the job
    ("a-second-job", "attest", _append(THE_EXTRA_JOB), ["job"]),
    ("no-environment", "attest", _replace("    environment: gora-attest\n", ""), ["job"]),
    (
        "the-environment-is-gora",
        "attest",
        _replace("    environment: gora-attest\n", "    environment: gora\n"),
        ["job"],
    ),
    ("no-limit", "attest", _replace("    timeout-minutes: 15\n", ""), ["job"]),
    (
        "another-runner",
        "attest",
        _replace("    runs-on: ubuntu-24.04\n", "    runs-on: ubuntu-latest\n"),
        ["job"],
    ),
    (
        "no-group",
        "attest",
        _replace(
            "    concurrency:\n      group: attest-gora-${{ inputs.digest }}\n"
            "      cancel-in-progress: false\n",
            "",
        ),
        ["job"],
    ),
    (
        "the-group-is-not-of-the-digest",
        "attest",
        _replace("      group: attest-gora-${{ inputs.digest }}\n", "      group: attest-gora\n"),
        ["job"],
    ),
    (
        "the-group-cancels-a-pending-job",
        "attest",
        _replace("      cancel-in-progress: false\n", "      cancel-in-progress: true\n"),
        ["job"],
    ),
    (
        "the-job-has-a-container",
        "attest",
        _replace(
            "    environment: gora-attest\n",
            "    environment: gora-attest\n    container: ghcr.io/gora-tools/gora\n",
        ),
        ["job"],
    ),
    # the guard
    (
        "the-guard-lets-a-dispatch-through",
        "attest",
        _replace('[ "${GITHUB_EVENT_NAME:-}" != "push" ]', "false"),
        ["guard"],
    ),
    (
        "the-guard-lets-a-branch-through",
        "attest",
        _replace('[ "${GITHUB_REF:-}" != "refs/heads/main" ]', "false"),
        ["guard"],
    ),
    (
        "the-guard-lets-any-digest-through",
        "attest",
        _replace('! [[ "${DIGEST:-}" =~ ^sha256:[0123456789abcdef]{64}$ ]]', "false"),
        ["guard"],
    ),
    (
        "the-guard-takes-uppercase-hex",
        "attest",
        _replace("[0123456789abcdef]{64}", "[0123456789abcdefABCDEF]{64}"),
        ["guard"],
    ),
    (
        "the-guard-takes-a-short-digest",
        "attest",
        _replace("{64}$ ]]", "{60,64}$ ]]"),
        ["guard"],
    ),
    (
        "the-guard-reads-the-digest-from-the-expression",
        "attest",
        _replace('"${DIGEST:-}" =~', '"${{ inputs.digest }}" =~'),
        ["guard", "script"],
    ),
    (
        "a-checkout-before-the-guard",
        "attest",
        _found(
            lambda t: _replace(GUARD_FIRST, "    steps:\n" + _checkout_line(t) + GUARD_FIRST[10:])
        ),
        ["guard", "order", "clone"],
    ),
    (
        "the-guard-has-no-digest",
        "attest",
        _nth(
            "        env:\n          DIGEST: ${{ inputs.digest }}\n        run: |\n",
            "        run: |\n",
            0,
            1,
        ),
        ["guard"],
    ),
    # the order
    (
        "a-step-more",
        "attest",
        _a_step_before_the_computation(
            "      - name: Pause\n        shell: bash\n        run: echo pause\n"
        ),
        ["order"],
    ),
    # the clone
    ("a-shallow-clone", "attest", _replace("fetch-depth: 0", "fetch-depth: 1"), ["clone"]),
    ("no-fetch-depth", "attest", _replace("          fetch-depth: 0\n", ""), ["clone"]),
    (
        "credentials-persist",
        "attest",
        _replace("persist-credentials: false", "persist-credentials: true"),
        ["clone"],
    ),
    (
        "a-partial-clone",
        "attest",
        _replace(
            "          fetch-depth: 0\n", "          fetch-depth: 0\n          filter: blob:none\n"
        ),
        ["clone"],
    ),
    (
        "a-checkout-of-a-ref",
        "attest",
        _replace(
            "          persist-credentials: false\n",
            "          persist-credentials: false\n          ref: refs/heads/main\n",
        ),
        ["clone"],
    ),
    (
        "the-checkout-by-a-tag",
        "attest",
        _found(lambda t: _replace(_pin(t, "actions/checkout"), "actions/checkout@v7 # v7.0.1")),
        ["clone"],
    ),
    # the image
    (
        "the-image-by-a-tag",
        "attest",
        _replace(PIPELINE_IMAGE, "ghcr.io/gora-tools/gora:0.4.0-rc"),
        ["image"],
    ),
    (
        "the-image-by-another-digest",
        "attest",
        _replace(PIPELINE_IMAGE, PIPELINE_IMAGE[:-1] + "1"),
        ["image"],
    ),
    (
        "the-image-from-an-input",
        "attest",
        _replace(PIPELINE_IMAGE, "ghcr.io/gora-tools/gora@${{ inputs.digest }}"),
        ["image"],
    ),
    (
        "the-image-of-a-step",
        "attest",
        _nth(
            "          GORA_PROJECT: github.com/gora-tools/gora\n",
            "          GORA_PROJECT: github.com/gora-tools/gora\n"
            "          IMAGE: ghcr.io/gora-tools/gora:latest\n",
            0,
            2,
        ),
        ["image", "compute"],
    ),
    (
        "another-image-in-a-run",
        "attest",
        _nth('"$IMAGE" summary', "ghcr.io/gora-tools/gora:latest summary", 0, 2),
        ["image", "compute"],
    ),
    (
        "the-checkout-is-mounted-read-write",
        "attest",
        _nth(',readonly"', '"', 0, 2),
        ["compute", "checkout"],
    ),
    (
        "the-container-is-writable",
        "attest",
        _nth("docker run --rm --read-only \\\n", "docker run --rm \\\n", 1, 2),
        ["readback"],
    ),
    (
        "docker-is-pulled-by-a-tag",
        "attest",
        _nth(
            '          errors="$RUNNER_TEMP/summary.err"\n',
            "          docker pull ghcr.io/gora-tools/gora:latest\n"
            '          errors="$RUNNER_TEMP/summary.err"\n',
            0,
            1,
        ),
        ["image", "compute"],
    ),
    # the token
    (
        "the-token-on-the-command-line",
        "attest",
        _nth(
            "-e GORA_PROJECT -e GORA_GITHUB_TOKEN \\\n",
            '-e GORA_PROJECT -e GORA_GITHUB_TOKEN="$GORA_GITHUB_TOKEN" \\\n',
            0,
            2,
        ),
        ["token", "compute"],
    ),
    (
        "the-token-from-secrets",
        "attest",
        _nth(
            "          GORA_GITHUB_TOKEN: ${{ github.token }}\n",
            "          GORA_GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}\n",
            0,
            2,
        ),
        ["token", "secrets", "compute"],
    ),
    (
        "no-token-for-the-computation",
        "attest",
        _nth("          GORA_GITHUB_TOKEN: ${{ github.token }}\n", "", 0, 2),
        ["token", "compute"],
    ),
    (
        "the-token-in-the-job-env",
        "attest",
        _replace(
            "    environment: gora-attest\n",
            "    environment: gora-attest\n    env:\n"
            "      GORA_GITHUB_TOKEN: ${{ github.token }}\n",
        ),
        ["job", "token"],
    ),
    (
        "the-login-reads-another-secret",
        "attest",
        _replace(
            "          password: ${{ secrets.GITHUB_TOKEN }}\n",
            "          password: ${{ secrets.OTHER_TOKEN }}\n",
        ),
        ["token", "secrets"],
    ),
    (
        "the-app-key-in-the-guard",
        "attest",
        _replace(
            "          DIGEST: ${{ inputs.digest }}\n        run: |\n          if [",
            "          DIGEST: ${{ inputs.digest }}\n"
            "          KEY: ${{ secrets.GORA_APP_PRIVATE_KEY }}\n"
            "        run: |\n          if [",
        ),
        ["guard", "secrets"],
    ),
    (
        "inherit-in-the-login",
        "attest",
        _replace("          username: ${{ github.actor }}\n", "          username: inherit\n"),
        ["secrets"],
    ),
    # nothing of the checkout runs
    (
        "a-script-of-the-checkout",
        "attest",
        _a_step_before_the_computation(
            "      - name: Run it\n        shell: bash\n        run: scripts/gate/versions.sh\n"
        ),
        ["order", "checkout"],
    ),
    (
        "a-local-action",
        "attest",
        _a_step_before_the_computation(
            "      - name: Run it\n        uses: ./.github/actions/provenance-predicate\n"
        ),
        ["order", "checkout"],
    ),
    (
        "make-in-the-computation",
        "attest",
        _replace('          echo "$body"\n', '          echo "$body"\n          make sync-run\n'),
        ["checkout", "compute"],
    ),
    (
        "a-step-in-the-checkout",
        "attest",
        _replace(
            "        id: compute\n        shell: bash\n",
            "        id: compute\n        shell: bash\n"
            "        working-directory: ${{ github.workspace }}\n",
        ),
        ["checkout"],
    ),
    (
        "the-workspace-beside-the-mount",
        "attest",
        _replace(
            '          echo "$body"\n',
            '          echo "$body"\n          ls "${GITHUB_WORKSPACE}"\n',
        ),
        ["checkout"],
    ),
    # the signature
    (
        "no-create-storage-record-false",
        "attest",
        _replace("          create-storage-record: false\n", ""),
        ["attest"],
    ),
    (
        "a-storage-record",
        "attest",
        _replace("create-storage-record: false", "create-storage-record: true"),
        ["attest"],
    ),
    (
        "no-push-to-registry",
        "attest",
        _replace("          push-to-registry: true\n", ""),
        ["attest"],
    ),
    (
        "the-action-by-a-tag",
        "attest",
        _found(lambda t: _replace(_pin(t, "actions/attest"), "actions/attest@v4 # v4.2.2")),
        ["attest"],
    ),
    (
        "the-action-at-a-short-commit",
        "attest",
        _the_action_at_a_short_commit,
        ["attest"],
    ),
    (
        "the-signature-is-always-made",
        "attest",
        _replace(f"        if: {ATTEST_IF}\n", ""),
        ["attest"],
    ),
    (
        "the-signature-is-made-for-present",
        "attest",
        _replace(ATTEST_IF, "steps.compute.outputs.outcome != 'bogus'"),
        ["attest"],
    ),
    (
        "a-github-token-input",
        "attest",
        _replace(
            "          create-storage-record: false\n",
            "          create-storage-record: false\n          github-token: ${{ github.token }}\n",
        ),
        ["attest", "token"],
    ),
    (
        "another-predicate-type",
        "attest",
        _replace(
            "predicate-type: https://slsa.dev/verification_summary/v1",
            "predicate-type: https://slsa.dev/provenance/v1",
        ),
        ["attest"],
    ),
    (
        "the-subject-is-another-image",
        "attest",
        _replace(
            "subject-name: ghcr.io/gora-tools/gora\n", "subject-name: ghcr.io/gora-tools/other\n"
        ),
        ["attest", "image"],
    ),
    (
        "the-subject-is-a-literal-digest",
        "attest",
        _replace(f"subject-digest: {DIGEST_INPUT}\n", f"subject-digest: {IMAGE_DIGEST}\n"),
        ["attest"],
    ),
    (
        "the-predicate-is-another-file",
        "attest",
        _replace(
            "          predicate-path: ${{ runner.temp }}/predicate.json\n",
            "          predicate-path: ${{ runner.temp }}/other.json\n",
        ),
        ["attest"],
    ),
    (
        "the-signature-continues-on-error",
        "attest",
        _replace(
            f"        if: {ATTEST_IF}\n",
            f"        if: {ATTEST_IF}\n        continue-on-error: true\n",
        ),
        ["attest"],
    ),
    # the computation
    (
        "the-computation-ignores-the-exit",
        "attest",
        _nth('            exit "$status"\n', "            :\n", 0, 2),
        ["compute"],
    ),
    (
        "the-computation-is-given-the-exit-of-another-command",
        "attest",
        _nth('exit "$status"', "exit 1", 0, 2),
        ["compute"],
    ),
    (
        "the-predicate-is-not-written",
        "attest",
        _replace('              jq -c .predicate <<<"$body" > "$PREDICATE"\n', "              :\n"),
        ["compute"],
    ),
    (
        "the-predicate-is-the-whole-body",
        "attest",
        _replace('jq -c .predicate <<<"$body"', 'jq -c . <<<"$body"'),
        ["compute"],
    ),
    (
        "the-computation-takes-any-answer",
        "attest",
        _replace(
            "            *)\n"
            '              echo "::error::gora summary answered ${outcome}, '
            'not attest or present."\n'
            "              exit 1\n"
            "              ;;\n",
            "",
        ),
        ["compute"],
    ),
    (
        "the-computation-writes-no-outcome",
        "attest",
        _replace('          echo "outcome=${outcome}" >> "$GITHUB_OUTPUT"\n', ""),
        ["compute"],
    ),
    (
        "the-head-is-not-the-commit",
        "attest",
        _nth('--head "$GITHUB_SHA"', "--head main", 0, 2),
        ["compute"],
    ),
    (
        "another-artifact",
        "attest",
        _nth("summary gora --digest", "summary other --digest", 0, 2),
        ["compute"],
    ),
    (
        "the-digest-is-a-literal",
        "attest",
        _nth('--digest "$DIGEST"', "--digest sha256:" + "0" * 64, 0, 2),
        ["compute"],
    ),
    (
        "another-project",
        "attest",
        _nth(
            "GORA_PROJECT: github.com/gora-tools/gora\n",
            "GORA_PROJECT: github.com/gora-tools/other\n",
            0,
            2,
        ),
        ["compute"],
    ),
    (
        "the-predicate-file-of-the-env-is-another",
        "attest",
        _nth(
            "          PREDICATE: ${{ runner.temp }}/predicate.json\n",
            "          PREDICATE: ${{ runner.temp }}/other.json\n",
            0,
            1,
        ),
        ["compute"],
    ),
    # the read back
    (
        "no-read-back",
        "attest",
        _cut(
            "      # Asks again, as the step above did",
            "      # The digest, what the computation answered",
        ),
        ["order", "readback", "token"],
    ),
    (
        "four-readings",
        "attest",
        _replace("for attempt in 1 2 3; do", "for attempt in 1 2 3 4; do"),
        ["readback"],
    ),
    (
        "five-readings-a-sleep-each",
        "attest",
        _replace("for attempt in 1 2 3; do", "for attempt in 1 2 3 4 5; do"),
        ["readback"],
    ),
    (
        "a-single-reading",
        "attest",
        _replace("for attempt in 1 2 3; do", "for attempt in 1; do"),
        ["readback"],
    ),
    (
        "the-read-back-accepts-attest",
        "attest",
        _replace('if [ "$outcome" = "present" ]; then', 'if [ -n "$outcome" ]; then'),
        ["readback"],
    ),
    (
        "the-read-back-retries-a-failure",
        "attest",
        _nth('              exit "$status"\n', "              :\n", 0, 1),
        ["readback"],
    ),
    (
        "the-read-back-swallows-the-exit",
        "attest",
        _nth("|| status=$?", "|| true", 1, 2),
        ["readback"],
    ),
    (
        "no-pause-between-readings",
        "attest",
        _replace("              sleep 10\n", "              :\n"),
        ["readback"],
    ),
    (
        "a-short-pause",
        "attest",
        _replace("              sleep 10\n", "              sleep 1\n"),
        ["readback"],
    ),
    (
        "the-read-back-never-fails",
        "attest",
        _replace(
            'after 3 attempts."\n          exit 1\n', 'after 3 attempts."\n          exit 0\n'
        ),
        ["readback"],
    ),
    (
        "the-read-back-continues-on-error",
        "attest",
        _replace(
            "        id: readback\n        shell: bash\n",
            "        id: readback\n        continue-on-error: true\n        shell: bash\n",
        ),
        ["readback"],
    ),
    (
        "the-read-back-only-after-a-signature",
        "attest",
        _replace(
            "        id: readback\n        shell: bash\n",
            f"        id: readback\n        if: {ATTEST_IF}\n        shell: bash\n",
        ),
        ["readback"],
    ),
    # the summary of the job
    (
        "no-summary-after-a-failure",
        "attest",
        _replace(f"        if: {SHOW_IF}\n", ""),
        ["show"],
    ),
    (
        "the-summary-hides-the-digest",
        "attest",
        _replace(SHOW_RUN, ""),
        ["show"],
    ),
    (
        "the-summary-shows-the-url-of-no-attestation",
        "attest",
        _replace(
            '            if [ -n "${ATTESTATION_URL:-}" ]; then\n', "            if true; then\n"
        ),
        ["show"],
    ),
    # the scripts
    (
        "a-step-without-bash",
        "attest",
        _replace(
            "        shell: bash\n        env:\n          DIGEST: ${{ inputs.digest }}\n"
            "          OUTCOME:",
            "        env:\n          DIGEST: ${{ inputs.digest }}\n          OUTCOME:",
        ),
        ["script", "show"],
    ),
    (
        "an-expression-in-a-script",
        "attest",
        _replace(SHOW_RUN, '            echo "- Digest: \\`${{ inputs.digest }}\\`"\n'),
        ["script", "show"],
    ),
    (
        "a-trace",
        "attest",
        _replace(COMPUTE_RUN, f"          set -x\n{COMPUTE_RUN}"),
        ["script"],
    ),
    (
        "an-echo-of-the-token",
        "attest",
        _replace(
            '          echo "$body"\n',
            '          echo "$body"\n          echo "$GORA_GITHUB_TOKEN"\n',
        ),
        ["script", "token"],
    ),
    (
        "a-dump-of-the-environment",
        "attest",
        _replace('          echo "$body"\n', '          echo "$body"\n          printenv\n'),
        ["script"],
    ),
    # the identity the policy names
    (
        "the-policy-names-another-attester",
        "policy",
        _replace(
            "identity: https://github.com/gora-tools/gora/.github/workflows/attest.yml@refs/heads/main",
            "identity: https://github.com/gora-tools/gora/.github/workflows/build.yml@refs/heads/main",
        ),
        ["identity"],
    ),
    (
        "the-policy-names-a-branch",
        "policy",
        _replace(
            "attest.yml@refs/heads/main",
            "attest.yml@refs/heads/dev",
        ),
        ["identity"],
    ),
    # the call
    (
        "the-call-writes-contents",
        "candidate",
        _in_call(CALL_PERMISSIONS, CALL_PERMISSIONS.replace("contents: read", "contents: write")),
        ["caller"],
    ),
    (
        "the-call-loses-attestations",
        "candidate",
        _in_call(CALL_PERMISSIONS, CALL_PERMISSIONS.replace("      attestations: write\n", "")),
        ["caller"],
    ),
    (
        "the-call-loses-the-id-token",
        "candidate",
        _in_call(CALL_PERMISSIONS, CALL_PERMISSIONS.replace("      id-token: write\n", "")),
        ["caller"],
    ),
    (
        "the-call-grants-more",
        "candidate",
        _in_call(CALL_PERMISSIONS, CALL_PERMISSIONS + "      actions: read\n"),
        ["caller"],
    ),
    (
        "an-environment-on-the-call",
        "candidate",
        _in_call(CALL_USES, CALL_USES + "    environment: gora\n"),
        ["caller"],
    ),
    (
        "the-call-inherits-secrets",
        "candidate",
        _in_call(CALL_USES, CALL_USES + "    secrets: inherit\n"),
        ["caller"],
    ),
    (
        "the-call-passes-a-secret",
        "candidate",
        _in_call(
            CALL_USES,
            CALL_USES + "    secrets:\n      token: ${{ secrets.GORA_APP_PRIVATE_KEY }}\n",
        ),
        ["caller"],
    ),
    (
        "the-call-has-a-limit",
        "candidate",
        _in_call(CALL_USES, CALL_USES + "    timeout-minutes: 10\n"),
        ["caller"],
    ),
    (
        "the-call-does-not-wait-for-register",
        "candidate",
        _in_call("    needs: [build, register]\n", "    needs: build\n"),
        ["caller"],
    ),
    (
        "the-call-does-not-wait-for-build",
        "candidate",
        _in_call("    needs: [build, register]\n", "    needs: register\n"),
        ["caller"],
    ),
    (
        "the-call-runs-on-a-dispatch-too",
        "candidate",
        _in_call("    if: github.event_name == 'push'\n", ""),
        ["caller"],
    ),
    (
        "the-call-passes-another-digest",
        "candidate",
        _in_call(
            "      digest: ${{ needs.build.outputs.index }}\n",
            "      digest: ${{ needs.changes.outputs.body }}\n",
        ),
        ["caller"],
    ),
    (
        "the-call-passes-a-second-value",
        "candidate",
        _in_call(
            "      digest: ${{ needs.build.outputs.index }}\n",
            "      digest: ${{ needs.build.outputs.index }}\n"
            "      image: ghcr.io/gora-tools/other\n",
        ),
        ["caller"],
    ),
    (
        "the-call-is-of-another-workflow",
        "candidate",
        _in_call(CALL_USES, "    uses: ./.github/workflows/build.yml\n"),
        ["caller"],
    ),
    (
        "the-call-has-a-group-of-its-own",
        "candidate",
        _in_call(
            CALL_USES,
            CALL_USES + "    concurrency:\n      group: candidate-attest\n"
            "      cancel-in-progress: false\n",
        ),
        ["caller"],
    ),
    (
        "a-job-after-the-call",
        "candidate",
        _append(THE_EXTRA_JOB),
        ["caller"],
    ),
]


@pytest.mark.parametrize(
    ("target", "text", "found"),
    [pytest.param(d[1], d[2], d[3], id=d[0]) for d in DEFECTS],
)
def test_a_defect_is_found_by_the_check_it_is_for(
    target: str, text: Callable[[str], str], found: list[str]
) -> None:
    """Each defect is a change of the real text of the file it names, made around the values it
    holds, and it is found by its own check and, but for the ones named, by no other: with that
    check deleted the case would pass."""
    real = _real()
    broken = replace(real, **{target: text(getattr(real, target))})
    assert broken != real
    assert set(names(problems(broken))) == set(found)


# Every pin, the attester's own included: a pin is a fact of the file, which Dependabot moves,
# and no statement of the test holds its commit.
REPINNED = re.compile(r"@[0-9a-f]{40} # v[\w.]+")


@pytest.mark.parametrize(
    ("target", "text", "found"),
    [pytest.param(d[1], d[2], d[3], id=d[0]) for d in DEFECTS],
)
def test_every_defect_is_found_whatever_the_pins(
    target: str, text: Callable[[str], str], found: list[str]
) -> None:
    """A defect finds the pins in the text it changes and copies none: with every action pin of
    every file, `actions/attest` included, another commit and another version, it applies and is
    found by its own checks."""
    real = _real()
    other = Files(**{f.name: REPINNED.sub(OTHER_PIN, getattr(real, f.name)) for f in fields(Files)})
    assert other.candidate != real.candidate
    assert other.attest != real.attest
    broken = replace(other, **{target: text(getattr(other, target))})
    assert broken != other
    assert set(names(problems(broken))) == set(found)


def test_the_defects_cover_every_check() -> None:
    """Every check of the file is the one a defect names, and no defect is made twice."""
    covered = {name for d in DEFECTS for name in d[3]}
    assert covered == {
        "trigger",
        "permissions",
        "job",
        "guard",
        "order",
        "clone",
        "image",
        "token",
        "checkout",
        "attest",
        "compute",
        "readback",
        "show",
        "secrets",
        "script",
        "identity",
        "caller",
    }
    assert len({d[0] for d in DEFECTS}) == len(DEFECTS)
    assert len(CHECKS) == len({check.__name__ for check in CHECKS})
