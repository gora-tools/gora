"""A change of documents only inherits its base's source and behaviour checks (ADR-0028).

Two things are held here. ``scripts/gate/scope.sh``, the list of documents, runs for real, by its
own path (never through ``bash``: a mode that is not executable fails here as it fails CI), with
each input on standard input. And ``ci.yml``'s conditions are read as YAML, each inside its test:
the job ``scope``, the four jobs that need it, the matrix jobs that run and skip their steps so
that each reports under its expanded name, and the step that classifies. Each structural check
is also shown red on a defect of its own class, made on the real file.
"""

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCOPE = ROOT / "scripts" / "gate" / "scope.sh"
CI = ROOT / ".github" / "workflows" / "ci.yml"

DOCUMENTS = [
    "docs/a.md",
    "docs/adr/0001-x.md",
    "README.md",
    "TESTING.md",
    ".claude/rules/release-model.md",
    ".lint-exceptions",
    ".ls-lint.yml",
    ".markdownlint-cli2.yaml",
]
CODE = [
    "src/gora/cli.py",
    "Makefile",
    "deployments/docker/scanner-data-sources.md",
    "tests/fixtures/github/README.md",
    ".github/workflows/docs.yml",
    ".github/doc-lint.sh",
    "docs.md/x.py",
    "a/README.md",
    "docs/x.sh",
    ".claude/hooks/x.sh",
]


# --- the classifier --------------------------------------------------------------------------


def _answer(stdin: str) -> str:
    """The one line the script prints for ``stdin``, after it exited 0."""
    done = subprocess.run([str(SCOPE)], input=stdin, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    lines = done.stdout.splitlines()
    assert len(lines) == 1 and done.stdout.endswith("\n"), done.stdout
    return lines[0]


def _lines(paths: list[str]) -> str:
    return "".join(f"{path}\n" for path in paths)


@pytest.mark.parametrize("stdin", ["", "\n", "\n\n\n"], ids=["empty", "one-blank", "blanks"])
def test_no_path_at_all_is_code(stdin: str) -> None:
    assert _answer(stdin) == "code=true"


@pytest.mark.parametrize("path", DOCUMENTS)
def test_a_document_alone_is_no_code(path: str) -> None:
    assert _answer(_lines([path])) == "code=false"


def test_a_last_path_with_no_newline_is_read() -> None:
    assert _answer("docs/a.md") == "code=false"
    assert _answer("docs/a.md\nsrc/gora/cli.py") == "code=true"


def test_every_document_together_is_no_code() -> None:
    assert _answer(_lines(DOCUMENTS)) == "code=false"
    assert _answer("\n" + _lines(DOCUMENTS) + "\n") == "code=false"


@pytest.mark.parametrize("path", CODE)
def test_any_other_path_alone_is_code(path: str) -> None:
    assert _answer(_lines([path])) == "code=true"


@pytest.mark.parametrize("path", CODE)
def test_any_other_path_beside_the_documents_is_code(path: str) -> None:
    assert _answer(_lines([*DOCUMENTS, path])) == "code=true"
    assert _answer(_lines([path, *DOCUMENTS])) == "code=true"


# --- ci.yml's conditions ---------------------------------------------------------------------

GATED = ("check", "test", "image", "assemble")
MATRIX = ("test", "image")
CODE_NOT_FALSE = "needs.scope.outputs.code != 'false'"
CODE_FALSE = "needs.scope.outputs.code == 'false'"
ZERO = "0" * 40


def _ci() -> dict[str, Any]:
    document = yaml.safe_load(CI.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _job(workflow: dict[str, Any], name: str) -> dict[str, Any]:
    job = (workflow.get("jobs") or {}).get(name)
    return job if isinstance(job, dict) else {}


def _needs(job: dict[str, Any]) -> list[str]:
    needs = job.get("needs") or []
    return [needs] if isinstance(needs, str) else [str(item) for item in needs]


def _steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    return [step for step in (job.get("steps") or []) if isinstance(step, dict)]


def _label(step: dict[str, Any]) -> str:
    return str(step.get("name") or step.get("id") or step.get("uses") or "(step)")


def scope_problems(workflow: dict[str, Any]) -> list[str]:
    """The job ``scope`` and its one step: what they read, and what they do when a diff fails."""
    scope = _job(workflow, "scope")
    if not scope:
        return ["scope: no such job"]
    problems: list[str] = []
    if scope.get("runs-on") != "ubuntu-24.04" or scope.get("timeout-minutes") != 5:
        problems.append("scope: runs on ubuntu-24.04 with a timeout of 5 minutes")
    if "code" not in (scope.get("outputs") or {}):
        problems.append("scope: no output code")
    checkouts = [s for s in _steps(scope) if str(s.get("uses", "")).startswith("actions/checkout@")]
    if len(checkouts) != 1:
        problems.append("scope: one checkout")
    else:
        options = checkouts[0].get("with") or {}
        if options.get("fetch-depth") != 2:
            problems.append("scope: the checkout is not of depth 2")
        if options.get("persist-credentials") is not False:
            problems.append("scope: the checkout persists its credentials")
    found = [s for s in _steps(scope) if s.get("id") == "scope"]
    if len(found) != 1:
        return [*problems, "scope: no step with the id scope"]
    run = str(found[0].get("run", ""))
    for needle, why in [
        ("--no-renames", "the diff does not pass --no-renames"),
        ("HEAD^1", "a pull request is not diffed against HEAD^1"),
        (f'"$base" = {ZERO}', "a before of zeros (a new branch) is not handled"),
        ("scripts/gate/scope.sh < ", "the script does not read the paths on standard input"),
        ("$GITHUB_OUTPUT", "nothing is written to GITHUB_OUTPUT"),
    ]:
        if needle not in run:
            problems.append(f"scope: {why}")
    if "${{" in run:
        problems.append("scope: an event value is taken inside run, not through env")
    env = found[0].get("env") or {}
    if not {"EVENT", "BEFORE"} <= set(env):
        problems.append("scope: the event and the before are not taken through env")
    return problems


def needs_problems(workflow: dict[str, Any]) -> list[str]:
    """Each job that waits on the classifier lists ``scope`` in its ``needs``."""
    problems = [
        f"{name}: scope is not in needs"
        for name in GATED
        if "scope" not in _needs(_job(workflow, name))
    ]
    if "image" not in _needs(_job(workflow, "assemble")):
        problems.append("assemble: image is not in needs")
    return problems


def condition_problems(workflow: dict[str, Any]) -> list[str]:
    """``!cancelled()`` and never ``always()``, at the job level, with the condition each job
    holds: check and assemble are skipped; the matrix jobs are not, or they would report under
    their unexpanded name."""
    problems: list[str] = []
    for name in GATED:
        condition = str(_job(workflow, name).get("if", ""))
        if "!cancelled()" not in condition:
            problems.append(f"{name}: no !cancelled() at the job level")
        if "always()" in condition:
            problems.append(f"{name}: always() at the job level")
    for name in ("check", "assemble"):
        if CODE_NOT_FALSE not in str(_job(workflow, name).get("if", "")):
            problems.append(f"{name}: no {CODE_NOT_FALSE} at the job level")
    if "needs.image.result == 'success'" not in str(_job(workflow, "assemble").get("if", "")):
        problems.append("assemble: does not test that image succeeded")
    for name in MATRIX:
        if "needs.scope" in str(_job(workflow, name).get("if", "")):
            problems.append(f"{name}: a matrix job skipped as a job reports no expanded name")
    return problems


def step_problems(workflow: dict[str, Any]) -> list[str]:
    """In a matrix job the first step says the checks are inherited, and runs only then; every
    other step runs only when the change touches code."""
    problems: list[str] = []
    for name in MATRIX:
        steps = _steps(_job(workflow, name))
        if not steps:
            problems.append(f"{name}: no steps")
            continue
        first, rest = steps[0], steps[1:]
        if CODE_FALSE not in str(first.get("if", "")) or "ADR-0028" not in str(first.get("run")):
            problems.append(f"{name}: the first step does not say the checks are inherited")
        for step in rest:
            if CODE_NOT_FALSE not in str(step.get("if", "")):
                problems.append(f"{name}: step {_label(step)} has no {CODE_NOT_FALSE}")
    return problems


CHECKS: list[Callable[[dict[str, Any]], list[str]]] = [
    scope_problems,
    needs_problems,
    condition_problems,
    step_problems,
]


@pytest.mark.parametrize("check", CHECKS, ids=lambda check: check.__name__)
def test_ci_holds_the_scope_it_declares(check: Callable[[dict[str, Any]], list[str]]) -> None:
    assert check(_ci()) == []


def test_the_classifier_reads_the_script_the_tests_run() -> None:
    assert SCOPE.is_file()
    step = next(s for s in _steps(_job(_ci(), "scope")) if s.get("id") == "scope")
    assert "scripts/gate/scope.sh" in str(step["run"])


# --- each check, red on a defect of its own class, made on the real file ---------------------


def _without_scope_in_needs(workflow: dict[str, Any]) -> None:
    _job(workflow, "check")["needs"] = []


def _always_for_not_cancelled(workflow: dict[str, Any]) -> None:
    job = _job(workflow, "test")
    job["if"] = str(job["if"]).replace("!cancelled()", "always()")


def _check_without_the_code_condition(workflow: dict[str, Any]) -> None:
    _job(workflow, "check")["if"] = "${{ !cancelled() }}"


def _assemble_without_the_image_result(workflow: dict[str, Any]) -> None:
    job = _job(workflow, "assemble")
    job["if"] = str(job["if"]).replace("needs.image.result == 'success'", "true")


def _matrix_job_skipped_as_a_job(workflow: dict[str, Any]) -> None:
    _job(workflow, "image")["if"] = "${{ !cancelled() && " + CODE_NOT_FALSE + " }}"


def _matrix_step_without_the_condition(workflow: dict[str, Any]) -> None:
    del _steps(_job(workflow, "image"))[-1]["if"]


def _first_step_that_always_runs(workflow: dict[str, Any]) -> None:
    del _steps(_job(workflow, "test"))[0]["if"]


def _diff_without_no_renames(workflow: dict[str, Any]) -> None:
    for step in _steps(_job(workflow, "scope")):
        if "run" in step:
            step["run"] = str(step["run"]).replace("--no-renames ", "")


def _diff_against_the_event_base(workflow: dict[str, Any]) -> None:
    for step in _steps(_job(workflow, "scope")):
        if "run" in step:
            step["run"] = str(step["run"]).replace("HEAD^1", "$BASE")


def _zero_before_not_handled(workflow: dict[str, Any]) -> None:
    for step in _steps(_job(workflow, "scope")):
        if "run" in step:
            step["run"] = str(step["run"]).replace(ZERO, "x")


def _event_value_inside_run(workflow: dict[str, Any]) -> None:
    for step in _steps(_job(workflow, "scope")):
        if "run" in step:
            step["run"] = str(step["run"]).replace("$BEFORE", "${{ github.event.before }}")


def _checkout_of_depth_one(workflow: dict[str, Any]) -> None:
    for step in _steps(_job(workflow, "scope")):
        if "with" in step:
            step["with"]["fetch-depth"] = 1


def _without_the_output(workflow: dict[str, Any]) -> None:
    del _job(workflow, "scope")["outputs"]


def _without_the_job(workflow: dict[str, Any]) -> None:
    del workflow["jobs"]["scope"]


DEFECTS: list[
    tuple[Callable[[dict[str, Any]], list[str]], Callable[[dict[str, Any]], None], str]
] = [
    (needs_problems, _without_scope_in_needs, "check: scope is not in needs"),
    (condition_problems, _always_for_not_cancelled, "test: always() at the job level"),
    (condition_problems, _always_for_not_cancelled, "test: no !cancelled() at the job level"),
    (condition_problems, _check_without_the_code_condition, "check: no needs.scope"),
    (condition_problems, _assemble_without_the_image_result, "assemble: does not test"),
    (condition_problems, _matrix_job_skipped_as_a_job, "image: a matrix job skipped"),
    (step_problems, _matrix_step_without_the_condition, "image: step"),
    (step_problems, _first_step_that_always_runs, "test: the first step"),
    (scope_problems, _diff_without_no_renames, "does not pass --no-renames"),
    (scope_problems, _diff_against_the_event_base, "not diffed against HEAD^1"),
    (scope_problems, _zero_before_not_handled, "a before of zeros"),
    (scope_problems, _event_value_inside_run, "taken inside run"),
    (scope_problems, _checkout_of_depth_one, "not of depth 2"),
    (scope_problems, _without_the_output, "no output code"),
    (scope_problems, _without_the_job, "scope: no such job"),
]


@pytest.mark.parametrize(
    ("check", "defect", "found"),
    DEFECTS,
    ids=[f"{check.__name__}-{defect.__name__.strip('_')}" for check, defect, _ in DEFECTS],
)
def test_each_check_is_red_on_a_defect_of_its_class(
    check: Callable[[dict[str, Any]], list[str]],
    defect: Callable[[dict[str, Any]], None],
    found: str,
) -> None:
    workflow = _ci()
    assert check(workflow) == []
    defect(workflow)
    assert any(found in problem for problem in check(workflow)), check(workflow)
