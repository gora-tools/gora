"""The workflow that runs the verification `smoke` of each stage holds its shape (ADR-023 section
8, ADR-024 section 3, ADR-026 section 16, ADR-022 section 14).

``.github/workflows/verify.yml`` is the reporter ``app/gora-verify`` of ``release-policy.yaml``.
On the end of each Candidate run on ``main``, twice an hour and on a person's dispatch, its job
``smoke`` reads what each stage holds of ``gora`` (the commit that set ``state/<stage>/gora.yaml``,
its one ``Gora-promotion`` trailer, the annotated rc tag of that version), pulls the digest the
stage holds, runs it read-only and offline, checks the revision it prints and posts the commit
status ``<stage>/gora/smoke`` on the setting commit with the token of the App ``gora-verify``:
``failure`` only for a check that ran to its end with a wrong result. No standard tool knows what
holds it to its purpose, so this file reads the workflow and the release files, offline (TESTING
rule 6), and holds each statement the spec makes of it, each shown red here on a defect of its
class (ADR-016 rule 1), made as a change of the real file's text, before it is trusted on the real
file.

Three steps are run, not read: ``read``, ``check`` and ``finish``, in that sequence, as GitHub
runs them (a step that fails stops the job). ``read`` runs on real temporary git repositories,
with real squash-shaped commits, real annotated and lightweight tags and the trailers a promotion
writes; ``check`` and ``finish`` run on the same repositories with stand-ins for ``docker`` and
``gh`` on the PATH, which record each call and answer as the case says. The list of stages that
``smoke`` is run for is derived from the repository's own release files with GORA's own loader.

What the test cannot hold: that the workflow runs. It runs on the default branch and nowhere
else, holds the App's key, and its first live run is the Candidate run of the merge that adds it,
which a person reads. Comments of the workflow are free: only the parsed file is read, its keys,
its values and its scripts.
"""

import atexit
import functools
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from gora.domain.release_repository import v1alpha1
from gora.domain.release_repository.tree import load_tree
from tests.integration.test_own_release_files import RELEASE_REPOSITORY, _layout_entries
from tests.unit.test_build_workflow import PINNED, _append, _found, _pin, _replace
from tests.unit.test_candidate import (
    ACTIONS_TOKEN,
    ANY_GITHUB_TOKEN,
    BUILDS,
    DOCKER,
    GHCR,
    MAIN,
    OTHER_PIN,
    OTHER_REFS,
    PIPELINE_IMAGE,
    REPINNED,
    ROOT,
    STAGE_LOOP_WORKFLOW,
    TOKEN_ACTION,
    Document,
    _guard_exit,
    _job,
    _load,
    _named,
    _normal,
    _scripts,
    _steps,
    _strings,
    _the_one,
    _uses,
    checkout_problems,
)
from tests.unit.test_candidate import script_problems as candidate_script_problems

WORKFLOW = ROOT / ".github" / "workflows" / "verify.yml"
JOBS = {"guard", "smoke"}
EXPECTED_TRIGGERS = {
    "workflow_run": {"workflows": ["Candidate"], "types": ["completed"], "branches": ["main"]},
    "schedule": [{"cron": "23,53 * * * *"}],
    "workflow_dispatch": None,
}
ARTIFACT = "gora"
VERIFICATION = "smoke"
CLIENT_ID = "${{ vars.GORA_VERIFY_CLIENT_ID }}"
# What the App's token is made with: the App's own two permissions, each used.
TOKEN_INPUTS = {
    "client-id": CLIENT_ID,
    "private-key": "${{ secrets.GORA_VERIFY_PRIVATE_KEY }}",
    "owner": "gora-tools",
    "repositories": "gora",
    "permission-statuses": "write",
    "permission-metadata": "read",
}
CHECKOUT = "actions/checkout@"
TOKEN_SOURCE = "${{ steps.token.outputs.token }}"
RUN_URL_SOURCE = "${{ github.server_url }}/gora-tools/gora/actions/runs/${{ github.run_id }}"
SECRETS_READ = frozenset({"GORA_VERIFY_PRIVATE_KEY"})
VARIABLES_READ = frozenset({"GORA_VERIFY_CLIENT_ID"})
SECRET = re.compile(r"secrets\s*\.\s*(\w+)")
VARIABLE = re.compile(r"vars\s*\.\s*(\w+)")
OTHER_SECRET_FORM = re.compile(r"secrets\s*\[|\binherit\b", re.I)
STEPS_IN_ORDER = ("checkout", "read", "token", "check", "finish")
STEP_KEYS = {
    "read": {"name", "id", "shell", "env", "run"},
    "check": {"name", "id", "shell", "env", "run"},
    "finish": {"name", "id", "shell", "run"},
}
IMAGE = "ghcr.io/gora-tools/gora"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# The only uses of docker: pull the digest the stage holds, and run it read-only and offline.
DOCKER_PULL = re.compile(r'(?<![\w./-])docker pull "\$\{image\}@\$\{digest\}"')
DOCKER_RUN = re.compile(
    r'(?<![\w./-])docker run --rm --read-only --network none "\$\{image\}@\$\{digest\}" version'
)
# What `gh api` is asked to print of the statuses of a stage's setting commit: the statuses of the
# stage's context from the reporter, selected inside jq by exact equality, and their `.state`, one
# for each line. The stand-in for `gh` answers exactly this filter, which is pinned for each stage.
HANDED_OVER = "the-verify-apps-token-as-the-test-makes-it"
RUN_URL = "https://github.com/gora-tools/gora/actions/runs/4242"
BOT = "gora-verify[bot]"


def status_jq(stage: str) -> str:
    """The filter `gh api --jq` is given for ``stage``: the context is the stage's, written into
    it, since `gh` has no `--arg`."""
    context = f"{stage}/gora/smoke"
    return f'.[] | select(.context == "{context}" and .creator.login == "{BOT}") | .state'


def selected(stage: str, found: list[tuple[str, str, str]]) -> list[str]:
    """The lines the filter of ``stage`` prints for the statuses ``found``: the stand-in runs no jq
    (the gate image has none), so this is the filter's selection, by exact equality, and the
    filter itself is pinned."""
    context = f"{stage}/gora/smoke"
    return [state for each, login, state in found if each == context and login == BOT]


# --- the stages the policy verifies with smoke ----------------------------------------------


@functools.cache
def smoke_stages() -> tuple[str, ...]:
    """The stages of ``release-policy.yaml``, in its order, whose effective ``verify`` for the
    artifact ``gora`` lists ``smoke``, as GORA's own loader reads the release files: the stages
    the reporter ``app/gora-verify`` reports for."""
    tree = load_tree(_layout_entries(), release_repository=RELEASE_REPOSITORY)
    policy = tree.policy.model
    assert isinstance(policy, v1alpha1.Policy)
    assert ARTIFACT in tree.artifacts
    return tuple(
        stage.name
        for stage in policy.spec.stages
        if VERIFICATION in tree.stage_for(stage.name, ARTIFACT).verify
    )


# --- the checks: each returns its problems, each problem starts with the name of its check --


def trigger_problems(document: Document) -> list[str]:
    """The end of a Candidate run on main, twice an hour off the hour and a person's run, and no
    other, a `status` included; YAML 1.1 reads the key `on` as true."""
    found = document.get("on", document.get(True))
    if found != EXPECTED_TRIGGERS:
        return [f"triggers: {found!r}, not the three the spec names"]
    return []


def permission_problems(document: Document) -> list[str]:
    """Nothing by default, none in the guard, `contents: read` in `smoke` alone."""
    bad = []
    if document.get("permissions") != {}:
        bad.append(f"permissions: the workflow grants {document.get('permissions')!r}, not nothing")
    if "permissions" in _job(document, "guard"):
        bad.append(f"permissions: guard holds {_job(document, 'guard')['permissions']!r}")
    if _job(document, "smoke").get("permissions") != {"contents": "read"}:
        bad.append(
            f"permissions: smoke holds {_job(document, 'smoke').get('permissions')!r},"
            " not contents read alone"
        )
    return bad


def guard_problems(document: Document) -> list[str]:
    """The guard checks out nothing, refuses any ref but main, and `smoke` waits for it."""
    guard = _job(document, "guard")
    if not guard:
        return ["guard: the workflow has no job guard"]
    bad = []
    needs = _job(document, "smoke").get("needs", [])
    if ([needs] if isinstance(needs, str) else needs) != ["guard"]:
        bad.append(f"guard: smoke needs {needs!r}, not guard")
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
    """The guard is limited to five minutes and `smoke` to fifteen (TESTING rule 8)."""
    return [
        f"timeout: {name} has timeout-minutes {_job(document, name).get('timeout-minutes')!r},"
        f" not {minutes}"
        for name, minutes in (("guard", 5), ("smoke", 15))
        if _job(document, name).get("timeout-minutes") != minutes
        or isinstance(_job(document, name).get("timeout-minutes"), bool)
    ]


def environment_problems(document: Document) -> list[str]:
    """`smoke` is the only job with an environment, and it is `gora-verify`, the reporter's: not
    `gora`, which holds GORA's own key."""
    found = {
        name: job["environment"]
        for name, job in (document.get("jobs") or {}).items()
        if isinstance(job, dict) and "environment" in job
    }
    if found != {"smoke": "gora-verify"}:
        return [f"environment: {found!r}, not gora-verify on smoke alone"]
    return []


def concurrency_problems(document: Document) -> list[str]:
    """One run at a time, none cancelled, on the job and nowhere else."""
    bad = []
    if _job(document, "smoke").get("concurrency") != {
        "group": "verify-smoke",
        "cancel-in-progress": False,
    }:
        bad.append(f"concurrency: smoke has {_job(document, 'smoke').get('concurrency')!r}")
    if "concurrency" in document or "concurrency" in _job(document, "guard"):
        bad.append("concurrency: the workflow or the guard has a group")
    return bad


def jobs_problems(document: Document) -> list[str]:
    """The file holds the guard and `smoke` and no other job, which the checks of those two
    would not see."""
    jobs = document.get("jobs") or {}
    if set(jobs) != JOBS:
        return [f"jobs: {sorted(jobs)}, not guard and smoke alone"]
    return []


def _step_at(steps: list[dict[str, Any]], name: str) -> int | None:
    if name == "checkout":
        return _the_one(steps, _uses(CHECKOUT))
    if name == "token":
        return _the_one(steps, _uses(TOKEN_ACTION))
    found = [number for number, step in enumerate(steps) if step.get("id") == name]
    return found[0] if len(found) == 1 else None


def order_problems(document: Document) -> list[str]:
    """The five steps in order and no other: the clone, the read, the token, the check and the
    finish. The token is made after the git reads and before the first call of the host."""
    steps = _steps(document, "smoke")
    at = [_step_at(steps, name) for name in STEPS_IN_ORDER]
    if at != list(range(len(STEPS_IN_ORDER))) or len(steps) != len(STEPS_IN_ORDER):
        return [f"order: the steps are not {list(STEPS_IN_ORDER)}, and no other"]
    return []


def step_problems(document: Document) -> list[str]:
    """Each of the three scripts is a bash step with its own keys: no condition, no
    `continue-on-error`, no working directory, so that a red step stops the job."""
    bad = []
    for name, keys in STEP_KEYS.items():
        found = [step for step in _steps(document, "smoke") if step.get("id") == name]
        if len(found) != 1:
            bad.append(f"steps: {len(found)} steps with the id {name}, not one")
            continue
        extra = set(found[0]) - keys
        if extra or found[0].get("shell") != "bash" or not isinstance(found[0].get("run"), str):
            bad.append(f"steps: {name} is not a bash step with its keys alone: {sorted(extra)}")
    return bad


def clone_problems(document: Document) -> list[str]:
    """The clone is the whole history and the tags, pinned, with no credential kept and nothing
    else asked of it: no ref, no path, no filter."""
    steps = _steps(document, "smoke")
    checkout = _the_one(steps, _uses(CHECKOUT))
    if checkout is None:
        return ["clone: no one checkout step"]
    step = steps[checkout]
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


def token_step_problems(document: Document) -> list[str]:
    """One step makes the token, pinned by commit, with exactly the six inputs and no other."""
    found = [step for step in _steps(document, "smoke") if _uses(TOKEN_ACTION)(step)]
    if len(found) != 1:
        return [f"token-step: {len(found)} steps of {TOKEN_ACTION}, not one"]
    bad = []
    if not PINNED.fullmatch(str(found[0]["uses"]).split(" ")[0]):
        bad.append(f"token-step: {found[0]['uses']} is not pinned by commit")
    if found[0].get("id") != "token":
        bad.append(f"token-step: the step's id is {found[0].get('id')!r}, not token")
    given = found[0].get("with") or {}
    if given != TOKEN_INPUTS:
        differ = sorted(
            key for key in {*given, *TOKEN_INPUTS} if given.get(key) != TOKEN_INPUTS.get(key)
        )
        bad.append(f"inputs: the token step differs from the six inputs in {differ}")
    return bad


def client_id_problems(document: Document) -> list[str]:
    """The token is made by the App's client ID and no `app-id`, and no text of the file names
    a numeric id."""
    bad = []
    for step in _steps(document, "smoke"):
        if _uses(TOKEN_ACTION)(step) and (step.get("with") or {}).get("client-id") != CLIENT_ID:
            bad.append(
                f"client-id: the token step takes {(step.get('with') or {}).get('client-id')!r}"
            )
    bad += [
        f"client-id: {text!r} names the App's numeric id"
        for text in _strings(document)
        if "_APP_ID" in text or re.search(r"(?<![\w-])app-id(?![\w-])", text)
    ]
    return bad


def secrets_problems(document: Document) -> list[str]:
    """The only secret read is the key of `gora-verify`, the only variable its client ID, no
    secret is read by another spelling or inherited, and nothing of GORA's own App, its settings
    or Slack appears."""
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
    bad += [
        f"secrets: {text!r} names a setting of GORA's own environment"
        for text in texts
        if re.search(r"GORA_(?:APP|GITHUB|SLACK|REGISTRY)|slack", text, re.I)
    ]
    return bad


def boundary_problems(document: Document) -> list[str]:
    """The App's token is named once, as the value of `GH_TOKEN` in the env of the step that
    checks, from the output of the step that makes it, and set nowhere else."""
    steps = _steps(document, "smoke")
    check = _step_at(steps, "check")
    named = [where for where, text in _named(document) if "steps.token.outputs" in text]
    if check is None or named != [f"/jobs/smoke/steps/{check}/env/GH_TOKEN"]:
        return [f"boundary: the output of the token step is named at {named}, not once in GH_TOKEN"]
    value = (steps[check].get("env") or {}).get("GH_TOKEN")
    if value != TOKEN_SOURCE:
        return [f"boundary: GH_TOKEN is {value!r}, not {TOKEN_SOURCE}"]
    return []


def forbidden_problems(document: Document) -> list[str]:
    """The token of Actions is named nowhere (no `github.token`, no `secrets.GITHUB_TOKEN`), and
    nor is a setting of GORA's own token: the file runs no GORA command."""
    return [
        f"forbidden: the token of Actions or GORA's is named in {text!r} at {where}"
        for where, text in _named(document)
        if ACTIONS_TOKEN.search(text) or ANY_GITHUB_TOKEN.search(text) or "GORA_GITHUB" in text
    ]


def env_problems(document: Document) -> list[str]:
    """The env of the step that checks is exactly `GH_TOKEN` and the URL of the run, and the env
    of the step that reads exactly the stages."""
    steps = _steps(document, "smoke")
    bad = []
    check, read = _step_at(steps, "check"), _step_at(steps, "read")
    if check is None or read is None:
        return ["env: no one step reads and no one checks"]
    want = {"GH_TOKEN": TOKEN_SOURCE, "TARGET_URL": RUN_URL_SOURCE}
    if (steps[check].get("env") or {}) != want:
        bad.append(f"env: the step that checks has {steps[check].get('env')!r}")
    if set(steps[read].get("env") or {}) != {"STAGES"}:
        bad.append(f"env: the step that reads has {steps[read].get('env')!r}")
    for name, job in (document.get("jobs") or {}).items():
        if isinstance(job, dict) and ("env" in job or document.get("env")):
            bad.append(f"env: the workflow or the job {name} has an env of its own")
    return bad


def stage_problems(document: Document, stages: tuple[str, ...]) -> list[str]:
    """The literal list of stages `smoke` is run for is the one the policy verifies with smoke, in
    its order, as GORA's loader reads it."""
    steps = _steps(document, "smoke")
    read = _step_at(steps, "read")
    if read is None:
        return ["stages: no one step reads"]
    given = str((steps[read].get("env") or {}).get("STAGES", "")).split()
    if given != list(stages) or not stages:
        return [f"stages: the literal is {given}, not {list(stages)}"]
    return []


def image_problems(document: Document) -> list[str]:
    """The file names no image of its own: no `IMAGE`, none of the pipeline's digest, no
    reference to GHCR but the repository, and it pulls and runs the digest a stage holds once."""
    bad = []
    if "IMAGE" in (document.get("env") or {}):
        bad.append("image: the workflow sets IMAGE")
    for name, job in (document.get("jobs") or {}).items():
        if not isinstance(job, dict):
            continue
        if "IMAGE" in (job.get("env") or {}):
            bad.append(f"image: the job {name} sets IMAGE")
        for step in _steps(document, name):
            if "IMAGE" in (step.get("env") or {}):
                bad.append(f"image: a step of {name} sets IMAGE")
            if re.search(r"(?<![\w])IMAGE\b", str(step.get("run", ""))):
                bad.append(f"image: a script of {name} names IMAGE")
    for text in _strings(document):
        bad += [
            f"image: {found[0]!r} is a reference to GHCR beside the repository"
            for found in GHCR.finditer(text)
            if found[0] != IMAGE
        ]
        bad += [
            f"image: the digest {found[0]!r} is written in the file"
            for found in DIGEST.finditer(text)
        ]
    if PIPELINE_IMAGE in "".join(_strings(document)):
        bad.append("image: the pipeline's image is named")
    scripts = [_normal(str(step.get("run", ""))) for step in _steps(document, "smoke")]
    if (
        sum(len(DOCKER_PULL.findall(script)) for script in scripts) != 1
        or sum(len(DOCKER_RUN.findall(script)) for script in scripts) != 1
    ):
        bad.append("image: smoke does not pull and run the digest the stage holds, once each")
    return bad


def builds_problems(document: Document) -> list[str]:
    """Nothing in either job builds, signs or pushes: `docker` is refused but for the pull and
    the run of the digest a stage holds, and no tool of BUILDS is named."""
    bad = []
    for name in sorted(JOBS):
        for text in _strings(_job(document, name)):
            normal = _normal(text)
            allowed = len(DOCKER_PULL.findall(normal)) + len(DOCKER_RUN.findall(normal))
            if BUILDS.search(normal) or len(DOCKER.findall(normal)) != allowed:
                bad.append(f"builds: {text!r}")
    return bad


def script_problems(document: Document) -> list[str]:
    """No expression in a script (every value reaches it through env), no trace, no echo of a
    token, and no dump of the environment."""
    return candidate_script_problems(document)


# --- the three steps that run, against real repositories and stand-ins ----------------------

OTHER_DIGEST = "sha256:" + "9" * 64
OTHER_REVISION = "f" * 40
GIT = shutil.which("git")


@dataclass(frozen=True)
class Holding:
    """What a stage holds in the repository the step reads: the squash commit that set its entry
    with the trailers of its message (the one promotion, or what the case gives), and the rc tag
    of its version, of the kind the case names. ``earlier`` adds an older promotion of the stage,
    so that the setting commit is the newest commit of the file and not the only one."""

    stage: str
    trailers: tuple[str, ...] | None = None
    tag: str = "annotated"
    earlier: bool = False

    @property
    def version(self) -> str:
        """A version of its own for each stage name, so that the rc tags of one repository
        differ."""
        return f"0.6.{zlib.crc32(self.stage.encode()) % 9000 + 100}-rc"

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.stage.encode()).hexdigest()

    def promotion(self) -> str:
        return promotion(self.stage, ARTIFACT, self.version, self.digest)


def promotion(stage: str, artifact: str, version: str, digest: str) -> str:
    return f"Gora-promotion: {stage} {artifact} {version} {digest}"


@dataclass(frozen=True)
class Repository:
    clone: Path
    setting: dict[str, str]
    revision: dict[str, str]


def _git(arguments: list[str], here: Path, env: dict[str, str]) -> str:
    assert GIT is not None, "git is not on the PATH: the step that reads cannot be run"
    done = subprocess.run(
        [GIT, *arguments], cwd=here, env=env, check=True, capture_output=True, text=True, timeout=30
    )
    return done.stdout.strip()


def _environment(root: Path) -> dict[str, str]:
    assert GIT is not None, "git is not on the PATH: the step that reads cannot be run"
    return {
        "PATH": f"{Path(GIT).parent}:/usr/bin:/bin",
        "HOME": str(root),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "a",
        "GIT_AUTHOR_EMAIL": "a@example.com",
        "GIT_COMMITTER_NAME": "a",
        "GIT_COMMITTER_EMAIL": "a@example.com",
    }


def _commit(clone: Path, scratch: Path, env: dict[str, str], message: str) -> str:
    text = scratch / "message"
    text.write_text(message, encoding="utf-8")
    _git(["add", "-A"], clone, env)
    _git(["commit", "-q", "--allow-empty", "--cleanup=verbatim", "-F", str(text)], clone, env)
    return _git(["rev-parse", "HEAD"], clone, env)


def _tag_message(version: str, digest: str, after: str = "") -> str:
    """A tag message as GORA writes one: a subject, the image, the fixes, the trailer last."""
    return (
        f"gora {version}\n\nImage: {IMAGE}@{digest}\nPolicy digest: sha256:{'0' * 64}\n\n"
        f"Fixes:\n- something (#1) 0123456789ab\n\nGora-candidate: gora {version} {digest}\n{after}"
    )


def make_repository(root: Path, holdings: Sequence[Holding]) -> Repository:
    """A repository of the shape `main` has: a commit for each version, the squash commit that set
    each state file with the trailers of its message, a later commit that changes no state, and
    the rc tags."""
    clone, scratch = root / "clone", root / "scratch"
    clone.mkdir()
    scratch.mkdir()
    env = _environment(root)
    _git(["init", "-q", "-b", "main"], clone, env)
    _commit(clone, scratch, env, "chore: the first commit\n")
    revision = {}
    for holding in holdings:
        revision[holding.stage] = _commit(
            clone, scratch, env, f"feat({holding.stage}): the change of the version\n"
        )
    setting = {}
    for holding in holdings:
        path = clone / "state" / holding.stage / "gora.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        if holding.earlier:
            path.write_text("version: 0.1.0-rc\n", encoding="utf-8")
            older = promotion(holding.stage, ARTIFACT, "0.1.0-rc", OTHER_DIGEST)
            _commit(
                clone, scratch, env, f"promote({holding.stage}): gora 0.1.0-rc (#1)\n\n{older}\n"
            )
        path.write_text(f"version: {holding.version}\n", encoding="utf-8")
        trailers = (holding.promotion(),) if holding.trailers is None else holding.trailers
        body = "".join(f"\n{line}" for line in trailers[:1]) + "".join(
            f"\n{line}" for line in trailers[1:]
        )
        subject = f"promote({holding.stage}): gora {holding.version} (#2)\n"
        setting[holding.stage] = _commit(
            clone, scratch, env, subject + (f"{body}\n" if body else "")
        )
    (clone / "README.md").write_text("a later commit\n", encoding="utf-8")
    _commit(clone, scratch, env, "docs: a later commit\n")
    for holding in holdings:
        version = holding.version.removesuffix("-rc") if holding.tag == "final" else holding.version
        name = f"v{version}"
        if holding.tag == "lightweight":
            _git(["tag", name, revision[holding.stage]], clone, env)
        elif holding.tag != "none":
            digest = {
                "other-digest": OTHER_DIGEST,
                "short-digest": holding.digest[:-1],
            }.get(holding.tag, holding.digest)
            after = "Fixes: a-line-after-the-trailer-7f3a9c" if holding.tag == "not-last" else ""
            text = scratch / "tag-message"
            text.write_text(_tag_message(version, digest, after), encoding="utf-8")
            args = ["tag", "-a", "--cleanup=verbatim", "-F", str(text), name]
            _git([*args, revision[holding.stage]], clone, env)
    return Repository(clone=clone, setting=setting, revision=revision)


# The stand-ins for `docker` and for `gh`, two small bash programs (a process each, many times a
# case): each records its call, the tool, the GH_TOKEN it was given and its arguments, one line
# separated by the unit separator, and answers from the files of its directory, which the
# scenario of the case wrote: `pull-fails` (digests), `run-<digest>.status` and `.out`,
# `token`, `jq-<commit>` (the filter `gh` must be given for that setting commit),
# `statuses-<commit>` (the lines `gh` prints for it: the `.state` of each selected status),
# `read-fails` (commits) and `post-fails` (contexts). Anything else is exit 64.
RECORD = r"""
here=$(dirname "$0")
printf '%s\037' "$TOOL" "${GH_TOKEN-}" "$@" >> "$here/calls"
printf '\n' >> "$here/calls"
"""
DOCKER_STAND_IN = (
    "#!/bin/bash\nTOOL=docker\n"
    + RECORD
    + r"""
case "$1" in
  pull)
    if grep -qxF "${2##*@}" "$here/pull-fails"; then
      echo "pull: an answer" >&2
      exit 1
    fi
    echo "pull: an answer"
    exit 0
    ;;
  run)
    penultimate=
    last=
    for argument in "$@"; do
      penultimate=$last
      last=$argument
    done
    digest=${penultimate##*@}
    read -r status < "$here/run-$digest.status"
    cat "$here/run-$digest.out"
    echo "run: an answer" >&2
    exit "$status"
    ;;
esac
echo "the stand-in does not know this call" >&2
exit 64
"""
)
GH_STAND_IN = (
    "#!/bin/bash\nTOOL=gh\n"
    + RECORD
    + r"""
read -r token < "$here/token"
if [ "${GH_TOKEN-}" != "$token" ]; then
  echo "gh: no token" >&2
  exit 4
fi
if [ "$1 $2 $3" = "api -X POST" ]; then
  context=
  for argument in "$@"; do
    case "$argument" in context=*) context=${argument#context=} ;; esac
  done
  if grep -qxF "$context" "$here/post-fails"; then
    echo "gh: refused" >&2
    exit 1
  fi
  echo "{}"
  exit 0
fi
commit=${3%/statuses}
commit=${commit##*/}
filter=
if [ -e "$here/jq-$commit" ]; then
  read -r filter < "$here/jq-$commit"
fi
if [ "$1 $2 $4" = "api --paginate --jq" ] && [ -n "$filter" ] && [ "$5" = "$filter" ]; then
  if grep -qxF "$commit" "$here/read-fails"; then
    echo "gh: refused" >&2
    exit 1
  fi
  if [ -e "$here/statuses-$commit" ]; then
    cat "$here/statuses-$commit"
  fi
  exit 0
fi
echo "the stand-in does not know this call" >&2
exit 64
"""
)


@dataclass
class Case:
    """One scenario of the three steps: what the repository holds, what the host and the image
    answer, and what must happen, as the events in order: `read` of the statuses of a stage's
    setting commit, `pull` and `run` of its digest, `post` of `<stage>:<state>`."""

    group: str
    holdings: tuple[Holding, ...]
    events: list[tuple[str, str]]
    red: bool = False
    statuses: dict[str, list[tuple[str, str, str]]] = field(default_factory=dict)
    read_fails: tuple[str, ...] = ()
    pull_fails: tuple[str, ...] = ()
    runs: dict[str, tuple[int, str]] = field(default_factory=dict)
    post_fails: tuple[str, ...] = ()
    # the stages the step that reads is given, in order: the stages of the holdings, or these
    stages: tuple[str, ...] = ()

    @property
    def listed(self) -> tuple[str, ...]:
        return self.stages or tuple(holding.stage for holding in self.holdings)


@functools.cache
def _repository(name: str) -> Repository:
    """The repository of a case, made once for the session: the steps only read it."""
    root = Path(tempfile.mkdtemp(prefix="verify-"))
    atexit.register(shutil.rmtree, root, True)
    return make_repository(root, CASES[name].holdings)


def checked(stage: str, state: str = "success") -> list[tuple[str, str]]:
    return [("read", stage), ("pull", stage), ("run", stage), ("post", f"{stage}:{state}")]


def _printed(kind: str, revision: str) -> str:
    return {
        "right": f"version: 0.6.1\nrevision: {revision}\n",
        "other": f"version: 0.6.1\nrevision: {OTHER_REVISION}\n",
        "none": "version: 0.6.1\n",
        "two": f"revision: {revision}\nrevision: {OTHER_REVISION}\n",
    }[kind]


@dataclass(frozen=True)
class Outcome:
    codes: tuple[int, ...]
    logs: str
    calls: tuple[dict[str, Any], ...]
    repository: Repository


@functools.cache
def run_case(
    scripts: tuple[str, str, str],
    check_env: tuple[tuple[str, str], ...],
    name: str,
) -> Outcome:
    """The steps `read`, `check` and `finish` in that sequence, as GitHub runs `shell: bash`
    steps in a clone, each stopping the job when it is red, with the stand-ins first on the PATH.
    The step that reads is given the stages of the case, and the step that checks the env the
    workflow gives it."""
    assert GIT is not None, "git is not on the PATH: the step that reads cannot be run"
    case = CASES[name]
    envs = (
        (("STAGES", " ".join(case.listed)),),
        check_env,
        (),
    )
    repository = _repository(name)
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw).resolve()
        stands, runner = root / "bin", root / "runner"
        stands.mkdir()
        runner.mkdir()
        for tool, text in (("docker", DOCKER_STAND_IN), ("gh", GH_STAND_IN)):
            (stands / tool).write_text(text, encoding="utf-8")
            (stands / tool).chmod(0o755)
        by_stage = {holding.stage: holding for holding in case.holdings}

        def answer(name: str, *lines: str) -> None:
            (stands / name).write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")

        answer("token", HANDED_OVER)
        for stage, commit in repository.setting.items():
            answer(f"jq-{commit}", status_jq(stage))
        answer("pull-fails", *[by_stage[stage].digest for stage in case.pull_fails])
        answer("read-fails", *[repository.setting[stage] for stage in case.read_fails])
        answer("post-fails", *[f"{stage}/{ARTIFACT}/{VERIFICATION}" for stage in case.post_fails])
        for holding in case.holdings:
            status, kind = case.runs.get(holding.stage, (0, "right"))
            answer(f"run-{holding.digest}.status", str(status))
            (stands / f"run-{holding.digest}.out").write_text(
                _printed(kind, repository.revision[holding.stage]), encoding="utf-8"
            )
        for stage, found in case.statuses.items():
            answer(f"statuses-{repository.setting[stage]}", *selected(stage, found))
        base = {
            **_environment(root),
            "PATH": f"{stands}:{Path(GIT).parent}:/usr/bin:/bin",
            "RUNNER_TEMP": str(runner),
            "GITHUB_ACTIONS": "true",
        }
        codes, logs = [], ""
        for script, env in zip(scripts, envs, strict=True):
            done = subprocess.run(
                ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                cwd=repository.clone,
                env={**base, **dict(env)},
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
            codes.append(done.returncode)
            logs += done.stdout + done.stderr
            if done.returncode != 0:
                break
        log = stands / "calls"
        lines = log.read_text("utf-8").splitlines() if log.exists() else []
        calls = tuple(
            {"tool": parts[0], "token": parts[1] or None, "argv": parts[2:]}
            for parts in (line.split("\x1f")[:-1] for line in lines)
        )
        return Outcome(codes=tuple(codes), logs=logs, calls=calls, repository=repository)


def _resolved(document: Document, step: dict[str, Any]) -> dict[str, str]:
    """The env a step runs with, each expression the test knows replaced by its value and any
    other by a placeholder: what a value is, is the business of the checks of the env."""
    known = {
        "steps.token.outputs.token": HANDED_OVER,
        "github.server_url": "https://github.com",
        "github.run_id": "4242",
    }

    def substitute(match: re.Match[str]) -> str:
        return known.get(match[1], "(an expression the test does not know)")

    given: dict[str, Any] = {
        **(document.get("env") or {}),
        **(_job(document, "smoke").get("env") or {}),
        **(step.get("env") or {}),
    }
    return {
        str(key): re.sub(r"\$\{\{\s*([^}]*?)\s*\}\}", substitute, str(value))
        for key, value in given.items()
    }


def _events(case: Case, outcome: Outcome, group: str) -> tuple[list[tuple[str, str]], list[str]]:
    """The calls of a run as events in order, and the problems of the shape of each call: the
    arguments of `docker` and of `gh`, the token only in the env of `gh`, the fields of a status."""
    repository = outcome.repository
    by_digest = {holding.digest: holding.stage for holding in case.holdings}
    digest_of = {holding.stage: holding.digest for holding in case.holdings}
    by_commit = {commit: stage for stage, commit in repository.setting.items()}
    events: list[tuple[str, str]] = []
    bad: list[str] = []
    for call in outcome.calls:
        argv: list[str] = call["argv"]
        shown = f"{call['tool']} {' '.join(argv)}"
        if HANDED_OVER in shown:
            bad.append(f"{group}: a token is on the command line of {call['tool']}")
        if call["tool"] == "docker" and argv[:1] == ["pull"] and len(argv) == 2:
            stage = by_digest.get(argv[1].split("@")[-1], "?")
            events.append(("pull", stage))
            if argv != ["pull", f"{IMAGE}@{digest_of.get(stage, '?')}"]:
                bad.append(f"{group}: docker is called with {argv!r}")
        elif call["tool"] == "docker" and argv[:1] == ["run"] and len(argv) > 2:
            stage = by_digest.get(argv[-2].split("@")[-1], "?")
            events.append(("run", stage))
            want = ["run", "--rm", "--read-only", "--network", "none"]
            if argv != [*want, f"{IMAGE}@{digest_of.get(stage, '?')}", "version"]:
                bad.append(f"{group}: docker is called with {argv!r}")
        elif call["tool"] == "gh" and argv[1:2] == ["--paginate"] and len(argv) > 2:
            sha = argv[2].split("/")[-2]
            stage = by_commit.get(sha, "?")
            events.append(("read", stage))
            want_path = f"repos/gora-tools/gora/commits/{sha}/statuses"
            if argv != ["api", "--paginate", want_path, "--jq", status_jq(stage)] or stage == "?":
                bad.append(f"{group}: gh reads the statuses with {argv!r}")
        elif call["tool"] == "gh" and argv[1:3] == ["-X", "POST"] and len(argv) > 4:
            sha = argv[3].rsplit("/", 1)[-1]
            stage = by_commit.get(sha, "?")
            pairs = argv[4:]
            fields = dict(part.split("=", 1) for part in pairs[1::2] if "=" in part)
            events.append(("post", f"{stage}:{fields.get('state', '?')}"))
            holding = next((h for h in case.holdings if h.stage == stage), None)
            description = fields.get("description", "")
            wrong = (
                argv[:4] != ["api", "-X", "POST", f"repos/gora-tools/gora/statuses/{sha}"]
                or pairs[0::2] != ["-f"] * (len(pairs) // 2)
                or len(pairs) % 2
                or set(fields) != {"state", "context", "description", "target_url"}
                or holding is None
                or fields.get("context") != f"{stage}/{ARTIFACT}/{VERIFICATION}"
                or fields.get("target_url") != RUN_URL
                or fields.get("state") not in {"success", "failure"}
                or holding.version not in description
                or ("passed" if fields.get("state") == "success" else "failed") not in description
                or len(description) > 140
            )
            if wrong:
                bad.append(f"{group}: gh posts a status with {argv!r}")
        else:
            events.append(("other", shown))
            bad.append(f"{group}: {shown!r} is no call the step makes")
        if call["tool"] == "gh" and call["token"] != HANDED_OVER:
            bad.append(f"{group}: gh is not given the App's token as GH_TOKEN")
    return events, bad


def _evaluate(name: str, case: Case, outcome: Outcome) -> list[str]:
    group = case.group
    events, bad = _events(case, outcome, "report")
    if events != case.events:
        bad.append(f"{group}: the case {name} makes the calls {events}, not {case.events}")
    if outcome.codes[0] != 0:
        bad.append(f"{group}: the case {name}: the step that reads is red ({outcome.codes[0]})")
    red = any(code != 0 for code in outcome.codes)
    if red != case.red:
        bad.append(f"{group}: the case {name} ends {'red' if red else 'green'}, not the other")
    if HANDED_OVER in outcome.logs:
        bad.append(f"{group}: the case {name} shows the token in the log")
    return bad


def _behaviour(document: Document, group: str) -> list[str]:
    found = {
        name: [step for step in _steps(document, "smoke") if step.get("id") == name]
        for name in ("read", "check", "finish")
    }
    if any(len(steps) != 1 or not isinstance(steps[0].get("run"), str) for steps in found.values()):
        return [f"{group}: the job smoke has not the three steps read, check and finish"]
    steps = [found[name][0] for name in ("read", "check", "finish")]
    scripts = (str(steps[0]["run"]), str(steps[1]["run"]), str(steps[2]["run"]))
    wanted = {"GH_TOKEN", "TARGET_URL"}
    env = tuple(sorted((k, v) for k, v in _resolved(document, steps[1]).items() if k in wanted))
    for name, case in CASES.items():
        if case.group == group:
            wrong = _evaluate(name, case, run_case(scripts, env, name))
            if wrong:
                return wrong
    return []


def _ran(name: str) -> Outcome:
    """A case run with the steps of the real file."""
    document = _load(_real())
    steps = {str(step["id"]): step for step in _steps(document, "smoke") if "id" in step}
    scripts = (str(steps["read"]["run"]), str(steps["check"]["run"]), str(steps["finish"]["run"]))
    wanted = {"GH_TOKEN", "TARGET_URL"}
    env = tuple(
        sorted((k, v) for k, v in _resolved(document, steps["check"]).items() if k in wanted)
    )
    return run_case(scripts, env, name)


def read_problems(document: Document) -> list[str]:
    """What a stage holds is read from the trailer of the commit that set it and from the
    annotated rc tag, and nothing else is a holding."""
    return _behaviour(document, "read")


def report_problems(document: Document) -> list[str]:
    """`failure` only for a check that ran to its end with a wrong result; a check that did not
    take place is a red job and no status, and the stages are handled in turn."""
    return _behaviour(document, "report")


def finished_problems(document: Document) -> list[str]:
    """A holding the reporter has finished is not checked again; any other status does not
    count."""
    return _behaviour(document, "finished")


# --- the cases ----------------------------------------------------------------------------

#
# A case is one run of the three steps over one repository. The step that reads is given the
# stages of the case, so one run holds many scenarios, each a stage of its own: the steps handle
# the stages in turn, and the events of the run say what each did. A case that is red alone is
# there for the outcome of the job.


def _trailer(held: str, **changed: str) -> tuple[str, ...]:
    """The promotion trailer of the stage a holding is of, with the fields the case changes."""
    holding = Holding(held)
    values = {
        "stage": held,
        "artifact": ARTIFACT,
        "version": holding.version,
        "digest": holding.digest,
    }
    values.update(changed)
    return (promotion(**values),)


def _final(stage: str) -> str:
    return Holding(stage).version.removesuffix("-rc")


# the holdings that are no holding, each in a stage of its own, with a good one on each side
NOT_READ = (
    Holding("no-trailer", trailers=()),
    Holding(
        "two-trailers",
        trailers=(
            *_trailer("two-trailers"),
            *_trailer("two-trailers", version="0.1.0-rc", digest=OTHER_DIGEST),
        ),
    ),
    Holding("another-stage", trailers=_trailer("another-stage", stage="staging")),
    Holding("another-artifact", trailers=_trailer("another-artifact", artifact="other")),
    Holding(
        "a-final-version",
        trailers=_trailer("a-final-version", version=_final("a-final-version")),
        tag="final",
    ),
    Holding(
        "a-short-digest",
        trailers=_trailer("a-short-digest", digest=Holding("a-short-digest").digest[:-1]),
        tag="short-digest",
    ),
    Holding("a-field-more", trailers=(f"{_trailer('a-field-more')[0]} more",)),
    Holding("a-lightweight-tag", tag="lightweight"),
    Holding("no-tag", tag="none"),
    Holding("a-tag-of-another-digest", tag="other-digest"),
    Holding("a-tag-with-a-line-after-the-trailer", tag="not-last"),
)
# the image ran and its answer was wrong: (exit code, what it prints)
WRONG_ANSWERS = {
    "another-revision": (0, "other"),
    "no-revision": (0, "none"),
    "two-revisions": (0, "two"),
    "exit-1": (1, "none"),
    "exit-1-with-the-revision": (1, "right"),
    "exit-126": (126, "none"),
    "exit-127": (127, "none"),
}
# the statuses of a stage's setting commit that are no final result of the reporter
NOT_FINAL: dict[str, Callable[[str], tuple[str, str, str]]] = {
    "pending": lambda stage: (f"{stage}/gora/smoke", BOT, "pending"),
    "from-a-person": lambda stage: (f"{stage}/gora/smoke", "octocat", "success"),
    "from-the-app-without-bot": lambda stage: (f"{stage}/gora/smoke", "gora-verify", "success"),
    "from-gora": lambda stage: (f"{stage}/gora/smoke", "gora-release[bot]", "success"),
    "of-another-name": lambda stage: (f"{stage}/gora/e2e", BOT, "success"),
    "of-another-stage": lambda stage: ("another-stage/gora/smoke", BOT, "success"),
    "of-another-artifact": lambda stage: (f"{stage}/other/smoke", BOT, "success"),
    "of-gora": lambda stage: ("gora", BOT, "success"),
}
# the final results of the reporter, one stage for each
FINISHED = {"finished-success": "success", "finished-failure": "failure", "finished-error": "error"}


def _finished(stage: str, state: str) -> tuple[str, str, str]:
    return (f"{stage}/gora/smoke", BOT, state)


# The checks that find a filter that is not the pinned one: the stand-in answers only that filter,
# so every case that reads the statuses of a setting commit finds it.
JQ_DEFECT = ["read", "report", "finished"]

CASES: dict[str, Case] = {
    # a holding is read from the commit that set it and from the rc tag
    "the-record": Case("read", (Holding("dev", earlier=True),), checked("dev")),
    "the-trailer-is-missing": Case("read", (Holding("dev", trailers=()),), [], red=True),
    "nothing-is-held": Case("read", (), [], stages=("dev", "staging", "prod")),
    "a-stage-holds-nothing": Case(
        "read", (Holding("staging"),), checked("staging"), stages=("dev", "staging")
    ),
    "the-record-of-three": Case(
        "read",
        (Holding("dev"), Holding("staging"), Holding("prod")),
        [*checked("dev"), *checked("staging"), *checked("prod")],
    ),
    "what-is-no-holding": Case(
        "read",
        (Holding("first"), *NOT_READ, Holding("last")),
        [*checked("first"), *checked("last")],
        red=True,
    ),
    # `failure` only for a check that ran to its end with a wrong result
    "docker-fails-125": Case(
        "report", (Holding("dev"),), checked("dev")[:3], red=True, runs={"dev": (125, "none")}
    ),
    "the-pull-fails": Case(
        "report", (Holding("dev"),), checked("dev")[:2], red=True, pull_fails=("dev",)
    ),
    "the-statuses-are-not-read": Case(
        "report", (Holding("dev"),), checked("dev")[:1], red=True, read_fails=("dev",)
    ),
    "the-post-fails": Case(
        "report", (Holding("dev"),), checked("dev"), red=True, post_fails=("dev",)
    ),
    "a-wrong-answer-is-a-failure": Case(
        "report",
        (Holding("passes"), *[Holding(name) for name in WRONG_ANSWERS], Holding("passes-too")),
        [
            *checked("passes"),
            *[event for name in WRONG_ANSWERS for event in checked(name, "failure")],
            *checked("passes-too"),
        ],
        runs=dict(WRONG_ANSWERS),
    ),
    "a-check-that-did-not-take-place-stops-no-other": Case(
        "report",
        tuple(
            Holding(name)
            for name in (
                "pull-fails",
                "passes-1",
                "docker-fails",
                "passes-2",
                "read-fails",
                "passes-3",
                "post-fails",
                "passes-4",
            )
        ),
        [
            *checked("pull-fails")[:2],
            *checked("passes-1"),
            *checked("docker-fails")[:3],
            *checked("passes-2"),
            *checked("read-fails")[:1],
            *checked("passes-3"),
            *checked("post-fails"),
            *checked("passes-4"),
        ],
        red=True,
        pull_fails=("pull-fails",),
        runs={"docker-fails": (125, "none")},
        read_fails=("read-fails",),
        post_fails=("post-fails",),
    ),
    # a holding the reporter has finished is not checked again, and no other status counts
    "finished-alone": Case(
        "finished",
        (Holding("dev"),),
        [("read", "dev")],
        statuses={"dev": [_finished("dev", "success")]},
    ),
    "finished-and-not-final": Case(
        "finished",
        (
            *[Holding(name) for name in FINISHED],
            Holding("among-others"),
            *[Holding(name) for name in NOT_FINAL],
        ),
        [
            *[("read", name) for name in FINISHED],
            ("read", "among-others"),
            *[event for name in NOT_FINAL for event in checked(name)],
        ],
        statuses={
            **{name: [_finished(name, state)] for name, state in FINISHED.items()},
            "among-others": [
                ("gora", "gora-release[bot]", "success"),
                _finished("among-others", "pending"),
                _finished("among-others", "success"),
            ],
            **{name: [make(name)] for name, make in NOT_FINAL.items()},
        },
    ),
}


# --- the whole file -------------------------------------------------------------------------

CHECKS = (
    trigger_problems,
    permission_problems,
    guard_problems,
    timeout_problems,
    environment_problems,
    concurrency_problems,
    jobs_problems,
    order_problems,
    step_problems,
    clone_problems,
    token_step_problems,
    client_id_problems,
    secrets_problems,
    boundary_problems,
    forbidden_problems,
    env_problems,
    image_problems,
    builds_problems,
    script_problems,
    read_problems,
    report_problems,
    finished_problems,
)


def problems(text: str) -> list[str]:
    document = _load(text)
    return [
        *[problem for check in CHECKS for problem in check(document)],
        *stage_problems(document, smoke_stages()),
        *checkout_problems(document, ("smoke",)),
    ]


def names(found: list[str]) -> list[str]:
    """The check each problem came from, in order."""
    return [problem.split(":")[0] for problem in found]


# --- the real file -------------------------------------------------------------------------


def _real() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_the_verify_workflow_holds_its_shape() -> None:
    assert problems(_real()) == []


def _filters_of(case: str) -> dict[str, str]:
    """The `--jq` filter each stage of ``case`` was read with, by the steps of the real file."""
    outcome = _ran(case)
    by_commit = {commit: stage for stage, commit in outcome.repository.setting.items()}
    found: dict[str, str] = {}
    for call in outcome.calls:
        argv: list[str] = call["argv"]
        if call["tool"] == "gh" and argv[1:2] == ["--paginate"]:
            assert argv[3] == "--jq" and len(argv) == 5, argv
            found[by_commit[argv[2].split("/")[-2]]] = argv[4]
    return found


def test_each_stage_selects_its_statuses_by_exact_fields() -> None:
    """The statuses of a stage's setting commit are selected inside jq, by the exact context of
    the stage and the exact login of the reporter, and only their state is printed, one for each
    line: a status whose context holds spaces cannot be read as other fields, and a status of
    another creator is no status of the stage. The stand-in for `gh` runs no jq (the gate image
    has none), so the filter of each stage is pinned, and the lines the stand-in prints are what
    that filter selects."""
    for case in ("the-record-of-three", "finished-and-not-final", "finished-alone"):
        filters = _filters_of(case)
        assert filters, case
        for stage, text in filters.items():
            assert text == status_jq(stage), (case, stage)
            # No field of a status is put in a line: nothing is split afterwards.
            assert "\\(" not in text and "join" not in text and "@" not in text
            assert text.count("==") == 2 and text.count("select(") == 1
    # The three stages of the policy, each with its own context in its own filter.
    assert set(_filters_of("the-record-of-three")) == {"dev", "staging", "prod"}
    assert smoke_stages() == ("dev", "staging", "prod")
    assert [status_jq(stage) for stage in smoke_stages()] == [
        '.[] | select(.context == "dev/gora/smoke" and .creator.login == "gora-verify[bot]") '
        "| .state",
        '.[] | select(.context == "staging/gora/smoke" and .creator.login == "gora-verify[bot]") '
        "| .state",
        '.[] | select(.context == "prod/gora/smoke" and .creator.login == "gora-verify[bot]") '
        "| .state",
    ]
    # What the filter selects is by exact equality: another creator, another context, a context
    # that holds spaces and the App's name without its bot are all left out.
    every = [
        ("dev/gora/smoke", BOT, "success"),
        ("dev/gora/smoke", "octocat", "success"),
        ("dev/gora/smoke", "gora-verify", "failure"),
        ("dev/gora/smoke extra", BOT, "failure"),
        ("dev/gora/smoke gora-verify[bot] failure", "octocat", "success"),
        ("staging/gora/smoke", BOT, "error"),
        ("dev/gora/smoke", BOT, "pending"),
    ]
    assert selected("dev", every) == ["success", "pending"]


def test_each_thing_the_checks_hold_is_found_at_all() -> None:
    """A check that finds nothing is a gate that cannot fail: each thing is there, and the
    reading of it reads it."""
    document = _load(_real())
    assert document["name"] == "Verify"
    assert set(document["jobs"]) == JOBS
    steps = _steps(document, "smoke")
    assert len(steps) == len(STEPS_IN_ORDER) == 5
    assert [_step_at(steps, name) for name in STEPS_IN_ORDER] == [0, 1, 2, 3, 4]
    assert len(CHECKS) == len({check.__name__ for check in CHECKS})
    # the guard and the three steps are the four scripts, and the guard runs here
    assert len(list(_scripts(document))) == 4
    assert _guard_exit(next(_scripts(document)), MAIN) == 0
    assert _guard_exit(next(_scripts(document)), "refs/heads/other") == 1
    # the file names no image: the repository, and no digest
    assert not re.search(r"@sha256:[0-9a-f]{64}", _real())
    assert DOCKER_PULL.search(_normal(steps[3]["run"])) and DOCKER_RUN.search(
        _normal(steps[3]["run"])
    )
    # the policy verifies smoke in three stages, and every set the checks compare with is non-empty
    assert smoke_stages() == ("dev", "staging", "prod")
    assert SECRETS_READ and VARIABLES_READ and TOKEN_INPUTS and CASES
    groups = {case.group for case in CASES.values()}
    assert groups == {"read", "report", "finished"}
    # each state a post can have, and each way a check does not take place, is a case
    posted = {
        event[1].split(":")[1]
        for case in CASES.values()
        for event in case.events
        if event[0] == "post"
    }
    assert posted == {"success", "failure"}
    assert sum(1 for case in CASES.values() if case.red) >= 6
    assert len(NOT_READ) >= 11 and len(WRONG_ANSWERS) >= 7 and len(NOT_FINAL) >= 8
    assert any(case.red and ("post", "passes-4:success") in case.events for case in CASES.values())


def test_the_smoke_stages_are_those_the_policy_verifies_with_smoke() -> None:
    """The literal list of the step that reads is the set GORA's loader derives from the release
    files: the stages of the policy, in its order, whose effective `verify` for `gora` lists
    `smoke`; a stage added, removed or moved is found."""
    stages = smoke_stages()
    assert stages
    document = _load(_real())
    read = _steps(document, "smoke")[1]
    assert str(read["env"]["STAGES"]).split() == list(stages)
    assert stage_problems(document, stages) == []
    # the same literal is the stage list of the verification contexts stage-loop.yml names
    stage_loop = _load(STAGE_LOOP_WORKFLOW.read_text(encoding="utf-8"))
    contexts = json.loads(re.search(r"fromJSON\('(.*)'\)", _job(stage_loop, "guard")["if"])[1])  # type: ignore[index]
    assert contexts == [f"{stage}/{ARTIFACT}/{VERIFICATION}" for stage in stages]
    for broken in (
        _replace("STAGES: dev staging prod", "STAGES: dev prod"),
        _replace("STAGES: dev staging prod", "STAGES: dev staging prod qa"),
        _replace("STAGES: dev staging prod", "STAGES: staging dev prod"),
        _replace("STAGES: dev staging prod", "STAGES: dev staging"),
    ):
        assert broken(_real()) != _real()
        assert stage_problems(_load(broken(_real())), stages) != []


def test_smoke_reads_the_holding_from_the_trailer_and_the_rc_tag() -> None:
    """The step `read`, run on real repositories: green and checked for a squash commit with the
    one trailer and an annotated rc tag whose last line is the candidate trailer, red and no call
    for anything else, the stages in turn."""
    assert read_problems(_load(_real())) == []
    ran = _ran("the-record")
    assert ran.codes == (0, 0, 0)
    digest = Holding("dev").digest
    docker = [call["argv"] for call in ran.calls if call["tool"] == "docker"]
    assert docker == [
        ["pull", f"{IMAGE}@{digest}"],
        ["run", "--rm", "--read-only", "--network", "none", f"{IMAGE}@{digest}", "version"],
    ]
    post = ran.calls[-1]["argv"]
    assert post[:3] == ["api", "-X", "POST"]
    # the commit that set the entry, not the head of main, and not the older promotion
    assert post[3] == f"repos/gora-tools/gora/statuses/{ran.repository.setting['dev']}"
    assert "context=dev/gora/smoke" in post and "state=success" in post
    nothing = _ran("nothing-is-held")
    assert nothing.codes == (0, 0, 0) and nothing.calls == ()
    # a trailer or a tag that is not exactly the record is no holding: the job is red, and it
    # says which check failed
    alone = _ran("the-trailer-is-missing")
    assert alone.codes[0] == 0 and alone.codes[-1] != 0 and alone.calls == ()
    refused = _ran("what-is-no-holding")
    assert refused.logs.count("::error::") >= len(NOT_READ) + 1
    assert "7f3a9c" not in refused.logs
    assert not any(
        Holding(held.stage).digest in " ".join(call["argv"])
        for held in NOT_READ
        for call in refused.calls
    )


def test_smoke_posts_failure_only_for_a_check_that_ran() -> None:
    """`failure` is posted when the image ran and printed another revision, none, or exited
    non-zero (1, 126 and 127 among the cases); nothing is posted and the job is red when docker
    exits 125, the pull fails or the read of the statuses fails; a failed post is a red job; and a
    stage whose check did not take place stops no other."""
    assert report_problems(_load(_real())) == []
    answers = _ran("a-wrong-answer-is-a-failure")
    posted = [call["argv"] for call in answers.calls if "POST" in call["argv"]]
    assert len(posted) == len(WRONG_ANSWERS) + 2
    assert sum("state=failure" in argv for argv in posted) == len(WRONG_ANSWERS)
    assert answers.codes == (0, 0, 0)
    # a check that did not take place is a red job, and no status says it failed
    for name in ("docker-fails-125", "the-pull-fails", "the-statuses-are-not-read"):
        ran = _ran(name)
        assert ran.codes[0] == 0 and ran.codes[-1] != 0, name
        assert not any("POST" in call["argv"] for call in ran.calls), name
    assert any("POST" in call["argv"] for call in _ran("the-post-fails").calls)
    assert _ran("the-post-fails").codes[-1] != 0
    # a stage whose check did not take place stops no other: the stages after it are posted
    turn = _ran("a-check-that-did-not-take-place-stops-no-other")
    assert turn.codes[-1] != 0
    states = [
        next(part for part in call["argv"] if part.startswith("context=")).split("/")[0]
        for call in turn.calls
        if "POST" in call["argv"]
    ]
    after = ["post-fails", "passes-4"]
    assert states == [f"context={name}" for name in ("passes-1", "passes-2", "passes-3", *after)]


def test_smoke_does_nothing_for_a_holding_the_reporter_has_finished() -> None:
    """No docker call and no post when the setting commit has a final status of the context from
    `gora-verify[bot]`; the check runs when that status is pending, from another creator, or of
    another context."""
    assert finished_problems(_load(_real())) == []
    alone = _ran("finished-alone")
    assert alone.codes == (0, 0, 0)
    assert [call["tool"] for call in alone.calls] == ["gh"]
    ran = _ran("finished-and-not-final")
    assert ran.codes == (0, 0, 0)
    held = {Holding(name).digest for name in FINISHED}
    assert not any(held & {part.split("@")[-1] for part in call["argv"]} for call in ran.calls)
    posted = [
        next(part for part in call["argv"] if part.startswith("context="))
        for call in ran.calls
        if "POST" in call["argv"]
    ]
    assert posted == [f"context={name}/gora/smoke" for name in NOT_FINAL]


# --- each statement is shown red on a defect of its class ----------------------------------

EXTRA_JOB = (
    "\n  extra:\n    runs-on: ubuntu-24.04\n    timeout-minutes: 5\n"
    "    permissions:\n      id-token: write\n    steps:\n      - run: echo hi\n"
)
READ_COMMENT = "      # What each stage holds, from the clone"
TOKEN_COMMENT = "      # GORA's verification reporter"
CHECK_COMMENT = "      # For each holding read:"
FINISH_COMMENT = "      # Red when a stage was not read"
CLIENT_LINE = f"          client-id: {CLIENT_ID}\n"
GH_TOKEN_LINE = f"          GH_TOKEN: {TOKEN_SOURCE}\n"
TARGET_LINE = f"          TARGET_URL: {RUN_URL_SOURCE}\n"
GUARD_STEPS = "    steps:\n      - name: Refuse"
GUARD_END = '          fi\n          echo "verifying'
STEP_SCRIPT = "\n      - name: Run it\n        run: {}\n"
READ_ID = "        id: read\n"
FINISH_ID = "        id: finish\n"
AFTER_SMOKE = "      cancel-in-progress: false\n    steps:\n"
IMAGE_LINE = "          image=ghcr.io/gora-tools/gora\n"
RESULTS_LINE = '          : > "$results"\n'
POST_LINE = '              -f "target_url=${TARGET_URL}" < /dev/null > /dev/null; then\n'


def _run_step(script: str) -> Callable[[str], str]:
    """A step that runs ``script`` at the end of the job `smoke`, the last of the file."""
    return _append(STEP_SCRIPT.format(script))


def _use_step(action: str) -> Callable[[str], str]:
    return _append(f"\n      - name: Use it\n        uses: {action}\n")


def _between(first: str, second: str, text: str) -> tuple[int, int]:
    assert text.count(first) == 1 and text.count(second) == 1
    return text.index(first), text.index(second)


def _token_before_the_read(text: str) -> str:
    read, token = _between(READ_COMMENT, TOKEN_COMMENT, text)
    check = text.index(CHECK_COMMENT)
    assert read < token < check
    return text[:read] + text[token:check] + text[read:token] + text[check:]


def _without_the_finish(text: str) -> str:
    assert text.count(FINISH_COMMENT) == 1
    return text[: text.index(FINISH_COMMENT)].rstrip("\n") + "\n"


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
        "a-status",
        _replace("  workflow_dispatch:\n", "  workflow_dispatch:\n  status:\n"),
        ["triggers"],
    ),
    (
        "a-push",
        _replace("  workflow_dispatch:\n", "  workflow_dispatch:\n  push:\n    branches: [main]\n"),
        ["triggers"],
    ),
    ("no-periodic-run", _replace('  schedule:\n    - cron: "23,53 * * * *"\n', ""), ["triggers"]),
    ("the-start-of-the-hour", _replace("23,53 * * * *", "0,30 * * * *"), ["triggers"]),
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
        "smoke-writes-contents",
        _replace(
            "      contents: read\n    concurrency:", "      contents: write\n    concurrency:"
        ),
        ["permissions"],
    ),
    (
        "smoke-writes-statuses",
        _replace(
            "      contents: read\n    concurrency:",
            "      contents: read\n      statuses: write\n    concurrency:",
        ),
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
    # the guard
    ("guard-not-needed", _replace("    needs: guard\n", ""), ["guard"]),
    ("guard-checks-out", _a_checkout_in_the_guard, ["guard"]),
    ("guard-refuses-main", _replace('!= "refs/heads/main"', '== "refs/heads/main"'), ["guard"]),
    (
        "guard-never-refuses",
        _replace(f"            exit 1\n{GUARD_END}", f"            exit 0\n{GUARD_END}"),
        ["guard"],
    ),
    # the limits
    ("guard-without-a-timeout", _replace("    timeout-minutes: 5\n", ""), ["timeout"]),
    ("smoke-without-a-timeout", _replace("    timeout-minutes: 15\n", ""), ["timeout"]),
    (
        "smoke-with-a-long-timeout",
        _replace("    timeout-minutes: 15\n", "    timeout-minutes: 360\n"),
        ["timeout"],
    ),
    # the environment: the reporter's, never GORA's own
    ("environment-removed", _replace("    environment: gora-verify\n", ""), ["environment"]),
    (
        "environment-of-gora",
        _replace("    environment: gora-verify\n", "    environment: gora\n"),
        ["environment"],
    ),
    (
        "environment-on-the-guard",
        _replace(
            "    timeout-minutes: 5\n", "    timeout-minutes: 5\n    environment: gora-verify\n"
        ),
        ["environment"],
    ),
    # the group
    (
        "no-group",
        _replace(
            "    concurrency:\n      group: verify-smoke\n      cancel-in-progress: false\n", ""
        ),
        ["concurrency"],
    ),
    (
        "a-running-check-is-cancelled",
        _replace("cancel-in-progress: false", "cancel-in-progress: true"),
        ["concurrency"],
    ),
    ("another-group", _replace("group: verify-smoke", "group: stage-loop"), ["concurrency"]),
    (
        "a-group-of-the-workflow",
        _replace(
            "permissions: {}\n",
            "permissions: {}\n\nconcurrency:\n  group: verify-smoke\n  cancel-in-progress: false\n",
        ),
        ["concurrency"],
    ),
    # the jobs and the order
    ("a-job-more", _append(EXTRA_JOB), ["jobs"]),
    (
        "a-step-between-the-token-and-the-check",
        _replace(CHECK_COMMENT, f"      - name: Pause\n        run: echo pause\n\n{CHECK_COMMENT}"),
        ["order"],
    ),
    ("the-token-before-the-read", _token_before_the_read, ["order"]),
    (
        "no-finish-step",
        _without_the_finish,
        ["order", "steps", "read", "report", "finished"],
    ),
    # a red step stops the job
    (
        "the-finish-continues-on-error",
        _replace(FINISH_ID, f"{FINISH_ID}        continue-on-error: true\n"),
        ["steps"],
    ),
    (
        "the-read-has-a-condition",
        _replace(READ_ID, f"{READ_ID}        if: github.event_name == 'schedule'\n"),
        ["steps"],
    ),
    (
        "the-read-runs-in-a-directory",
        _replace(READ_ID, f"{READ_ID}        working-directory: state\n"),
        ["steps", "checkout"],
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
        "contents-permission",
        _replace(
            "          permission-metadata: read\n",
            "          permission-metadata: read\n          permission-contents: read\n",
        ),
        ["inputs"],
    ),
    (
        "pull-requests-permission",
        _replace(
            "          permission-metadata: read\n",
            "          permission-metadata: read\n          permission-pull-requests: write\n",
        ),
        ["inputs"],
    ),
    ("no-statuses", _replace("          permission-statuses: write\n", ""), ["inputs"]),
    ("no-metadata", _replace("          permission-metadata: read\n", ""), ["inputs"]),
    (
        "statuses-read",
        _replace("permission-statuses: write", "permission-statuses: read"),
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
            "          permission-metadata: read\n",
            "          permission-metadata: read\n          skip-token-revoke: true\n",
        ),
        ["inputs"],
    ),
    (
        "the-key-of-gora",
        _replace("secrets.GORA_VERIFY_PRIVATE_KEY", "secrets.GORA_APP_PRIVATE_KEY"),
        ["inputs", "secrets"],
    ),
    (
        "the-key-from-elsewhere",
        _replace("secrets.GORA_VERIFY_PRIVATE_KEY", "secrets.OTHER_KEY"),
        ["inputs", "secrets"],
    ),
    # the App's client ID, and nowhere the numeric id
    (
        "app-id-back",
        _replace(CLIENT_LINE, "          app-id: ${{ vars.GORA_VERIFY_APP_ID }}\n"),
        ["inputs", "client-id", "secrets"],
    ),
    (
        "the-client-id-of-gora",
        _replace(CLIENT_ID, "${{ vars.GORA_APP_CLIENT_ID }}"),
        ["inputs", "client-id", "secrets"],
    ),
    # no secret but the key, no variable but the client ID
    (
        "a-second-secret",
        _replace(TARGET_LINE, f"{TARGET_LINE}          OTHER: ${{{{ secrets.OTHER }}}}\n"),
        ["secrets", "env"],
    ),
    (
        "the-slack-token",
        _replace(
            TARGET_LINE, f"{TARGET_LINE}          SLACK: ${{{{ secrets.GORA_SLACK_BOT_TOKEN }}}}\n"
        ),
        ["secrets", "env"],
    ),
    (
        "a-second-variable",
        _replace(TARGET_LINE, f"{TARGET_LINE}          OTHER: ${{{{ vars.OTHER }}}}\n"),
        ["secrets", "env"],
    ),
    (
        "secrets-inherit",
        _replace(TARGET_LINE, f"{TARGET_LINE}          OTHER: inherit\n"),
        ["secrets", "env"],
    ),
    # the source of the token, and the token of Actions
    (
        "token-from-github-token",
        _replace(TOKEN_SOURCE, "${{ github.token }}"),
        ["boundary", "forbidden", "env", "read", "report", "finished"],
    ),
    (
        "token-from-secrets-github-token",
        _replace(TOKEN_SOURCE, "${{ secrets.GITHUB_TOKEN }}"),
        ["boundary", "forbidden", "secrets", "env", "read", "report", "finished"],
    ),
    (
        "token-from-another-step",
        _replace(TOKEN_SOURCE, "${{ steps.read.outputs.token }}"),
        ["boundary", "env", "read", "report", "finished"],
    ),
    (
        "token-in-the-job-env",
        _replace(
            AFTER_SMOKE,
            "      cancel-in-progress: false\n"
            f"    env:\n      GH_TOKEN: {TOKEN_SOURCE}\n    steps:\n",
        ),
        ["boundary", "env"],
    ),
    (
        "gora-token-setting",
        _replace(GH_TOKEN_LINE, f"{GH_TOKEN_LINE}          GORA_GITHUB_TOKEN: {TOKEN_SOURCE}\n"),
        ["boundary", "forbidden", "secrets", "env"],
    ),
    (
        "actions-token-in-the-step-env",
        _replace(TARGET_LINE, f"{TARGET_LINE}          OTHER: ${{{{ github.token }}}}\n"),
        ["forbidden", "env"],
    ),
    # the env of the steps
    (
        "the-url-from-elsewhere",
        _replace(RUN_URL_SOURCE, "${{ github.run_id }}"),
        ["env", "report"],
    ),
    # no image of its own, and no digest
    (
        "image-set-in-the-workflow",
        _replace(
            "permissions: {}\n",
            f"permissions: {{}}\n\nenv:\n  IMAGE: {PIPELINE_IMAGE}\n",
        ),
        ["image", "env"],
    ),
    (
        "the-pipeline-image-in-a-script",
        _replace(IMAGE_LINE, f"          image={PIPELINE_IMAGE}\n"),
        ["image", "report"],
    ),
    (
        "image-by-a-tag",
        _replace(IMAGE_LINE, "          image=ghcr.io/gora-tools/gora:0.6.1-rc\n"),
        ["image", "report"],
    ),
    (
        "another-repository",
        _replace(IMAGE_LINE, "          image=ghcr.io/other/gora\n"),
        ["image", "report"],
    ),
    # the container is run read-only and offline
    (
        "the-network-is-on",
        _replace(" --network none", ""),
        ["builds", "image", "report"],
    ),
    (
        "the-image-is-not-read-only",
        _replace(" --read-only --network", " --network"),
        ["builds", "image", "report"],
    ),
    # nothing builds, signs or pushes
    ("a-docker-build", _run_step("docker build -t x ."), ["builds", "order"]),
    ("a-docker-login", _run_step("docker login ghcr.io"), ["builds", "order"]),
    (
        "a-docker-push",
        _run_step("docker push ghcr.io/gora-tools/gora"),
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
    # the scripts
    (
        "expression-in-the-script",
        _replace('-f "target_url=${TARGET_URL}"', '-f "target_url=${{ github.run_id }}"'),
        ["script", "report", "read", "finished"],
    ),
    ("trace", _replace(IMAGE_LINE, f"          set -x\n{IMAGE_LINE}"), ["script"]),
    (
        "echo-of-the-token",
        _replace(RESULTS_LINE, f'{RESULTS_LINE}          echo "$GH_TOKEN"\n'),
        ["script", "report", "read", "finished"],
    ),
    (
        "dump-of-the-environment",
        _replace(RESULTS_LINE, f"{RESULTS_LINE}          printenv\n"),
        ["script", "report", "read", "finished"],
    ),
    (
        "the-token-on-the-command-line",
        _replace(
            POST_LINE,
            '              -f "target_url=${TARGET_URL}" -f "x=${GH_TOKEN}"'
            " < /dev/null > /dev/null; then\n",
        ),
        ["report"],
    ),
    # the stages
    ("a-stage-is-left-out", _replace("STAGES: dev staging prod", "STAGES: dev prod"), ["stages"]),
    (
        "a-stage-is-added",
        _replace("STAGES: dev staging prod", "STAGES: dev staging prod qa"),
        ["stages"],
    ),
    (
        "the-stages-are-reordered",
        _replace("STAGES: dev staging prod", "STAGES: staging dev prod"),
        ["stages"],
    ),
    # the step that reads
    (
        "no-state-file-is-a-holding",
        _replace(
            'git cat-file -e "HEAD:${file}" 2>/dev/null',
            'git cat-file -e "HEAD:${file}x" 2>/dev/null',
        ),
        ["read", "report", "finished"],
    ),
    (
        "the-setting-commit-is-the-head",
        _replace('git log -1 --format=%H -- "$file"', "git rev-parse HEAD"),
        ["read", "report", "finished"],
    ),
    (
        "more-than-one-trailer-is-taken",
        _replace('[ "$count" != 1 ]', '[ "$count" -lt 1 ]'),
        ["read"],
    ),
    (
        "a-trailer-of-another-stage",
        _replace('pattern="^${stage} gora (', 'pattern="^[a-z-]+ gora ('),
        ["read", "report"],
    ),
    (
        "a-trailer-of-another-artifact",
        _replace('pattern="^${stage} gora (', 'pattern="^${stage} [a-z]+ ('),
        ["read"],
    ),
    (
        "a-final-version-is-taken",
        _replace(r"([0-9]+\.[0-9]+\.[0-9]+-rc)", r"([0-9]+\.[0-9]+\.[0-9]+[-rc]*)"),
        ["read", "report"],
    ),
    (
        "the-digest-is-any-text",
        _replace("(sha256:[0123456789abcdef]{64})$", "(sha256:[0123456789abcdef]+)$"),
        ["read", "report"],
    ),
    (
        "a-lightweight-tag-is-taken",
        _replace('[ "$kind" != "tag" ]', '[ -z "$kind" ]'),
        ["read"],
    ),
    (
        "the-trailer-need-not-be-last",
        _replace(
            "awk 'NF { line = $0 } END { print line }'",
            "awk '/^Gora-candidate: / { line = $0 } END { print line }'",
        ),
        ["read"],
    ),
    (
        "the-tag-names-any-digest",
        _replace(
            '[ "$last" != "Gora-candidate: gora ${version} ${digest}" ]',
            '[[ "$last" != "Gora-candidate: gora ${version} "* ]]',
        ),
        ["read"],
    ),
    (
        "the-revision-is-the-head",
        _replace('git rev-parse "${tag}^{commit}"', "git rev-parse HEAD"),
        ["report", "read", "finished"],
    ),
    # the step that checks
    (
        "docker-125-is-a-failure",
        _replace('if [ "$code" = 125 ]; then', "if false; then"),
        ["report"],
    ),
    (
        "a-failed-run-is-a-pass",
        _replace('if [ "$code" != 0 ]; then', "if false; then"),
        ["report"],
    ),
    (
        "the-revision-is-not-compared",
        _replace(
            """elif [ "$(printf '%s\\n' "$output" | awk '/^revision:/')" """
            """!= "revision: ${revision}" ]; then""",
            """elif ! printf '%s\\n' "$output" | grep -q '^revision:'; then""",
        ),
        ["report"],
    ),
    (
        "a-failed-pull-is-ignored",
        _replace(
            'if ! docker pull "${image}@${digest}" < /dev/null; then',
            'if ! docker pull "${image}@${digest}" < /dev/null && false; then',
        ),
        ["report"],
    ),
    (
        "a-failed-read-is-ignored",
        _replace('undone "the statuses of the setting commit could not be read"', "true"),
        ["report"],
    ),
    (
        "a-failed-post-is-ignored",
        _replace('undone "the status could not be posted"', "true"),
        ["report"],
    ),
    (
        "the-status-is-always-success",
        _replace('-f "state=${outcome}"', "-f state=success"),
        ["report"],
    ),
    (
        "the-first-failure-stops-the-others",
        _replace(
            '              undone "the image could not be pulled"\n              continue\n',
            '              undone "the image could not be pulled"\n              exit 1\n',
        ),
        ["report"],
    ),
    # the step that finishes
    (
        "the-finish-never-fails",
        _replace(
            '            exit 1\n          fi\n          echo "every',
            '            exit 0\n          fi\n          echo "every',
        ),
        ["read", "report"],
    ),
    # a holding the reporter has finished
    (
        "pending-counts-as-final",
        _replace('$1 == "error" {', '$1 == "error" || $1 == "pending" {'),
        ["finished"],
    ),
    (
        "a-failure-is-not-final",
        _replace('$1 == "success" || $1 == "failure" || $1 == "error"', '$1 == "success"'),
        ["finished"],
    ),
    (
        "finished-is-never-seen",
        _replace("END { exit !found }", "END { exit 1 }"),
        ["finished"],
    ),
    # the statuses are selected by exact fields, inside jq, and nothing is split afterwards
    (
        "any-creator-is-final",
        _replace(' and .creator.login == \\"gora-verify[bot]\\"', ""),
        JQ_DEFECT,
    ),
    (
        "another-creator-is-selected",
        _replace(
            '.creator.login == \\"gora-verify[bot]\\"', '.creator.login == \\"gora-release[bot]\\"'
        ),
        JQ_DEFECT,
    ),
    ("any-context-is-final", _replace('.context == \\"${context}\\" and ', ""), JQ_DEFECT),
    (
        "another-context-is-selected",
        _replace('.context == \\"${context}\\"', '.context == \\"${stage}/gora/e2e\\"'),
        JQ_DEFECT,
    ),
    (
        "the-fields-are-joined-again",
        _replace(
            '| .state"',
            '| \\"\\\\(.context) \\\\(.creator.login) \\\\(.state)\\""',
        ),
        JQ_DEFECT,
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
        "timeout",
        "environment",
        "concurrency",
        "jobs",
        "order",
        "steps",
        "clone",
        "token-step",
        "inputs",
        "client-id",
        "secrets",
        "boundary",
        "forbidden",
        "env",
        "image",
        "builds",
        "checkout",
        "script",
        "stages",
        "read",
        "report",
        "finished",
    }
    assert len({d[0] for d in DEFECTS}) == len(DEFECTS)


def test_the_guard_script_is_the_one_the_stage_loop_runs() -> None:
    """The guard refuses any ref but main as the guard of stage-loop.yml does: the same test of
    the same ref, so one refusal is held by two files."""
    stage_loop = _load(STAGE_LOOP_WORKFLOW.read_text(encoding="utf-8"))
    ours = _steps(_load(_real()), "guard")[0]["run"]
    theirs = _steps(stage_loop, "guard")[0]["run"]
    test = 'if [ "${GITHUB_REF:-}" != "refs/heads/main" ]; then'
    assert test in ours and test in theirs
