"""The split of the local gates, held by the Makefile's own rules.

``make verify`` is the Run gate before a commit: the source checks of ``make check``, never
the tests, which are the Test gate's (``make test``). ``make full`` is the whole local gate,
and ``make verify-export``, the pre-push gate, runs it. The checks read the rules of the
Makefile (a target line at column 0, ``name: prerequisites``, and its recipe) and follow two
kinds of edge from a target: each prerequisite, and each recipe line that runs
``$(MAKE) ... <target>``.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# A rule line: a name, then a colon that is not the start of ``:=``. A variable assignment
# (``=``, ``:=``, ``?=``, ``+=``) never matches, nor does a special target (``.PHONY``).
RULE = re.compile(
    r"^(?P<names>[A-Za-z0-9_][A-Za-z0-9_-]*(?: [A-Za-z0-9_][A-Za-z0-9_-]*)*)"
    r"[ \t]*:(?!=)(?P<rest>.*)$"
)
SUB_MAKE = re.compile(r"\$\(MAKE\)(?P<args>[^;\n&|]*(?:\\\n[^;\n&|]*)*)")


def parse(text: str) -> tuple[dict[str, list[str]], dict[str, str]]:
    """The prerequisites and the recipe text of every target of ``text``."""
    prerequisites: dict[str, list[str]] = {}
    recipes: dict[str, str] = {}
    current: list[str] = []
    for line in text.splitlines():
        if line.startswith("\t"):
            for name in current:
                recipes[name] = recipes.get(name, "") + line + "\n"
            continue
        if not line.strip() or line.startswith("#"):
            continue
        current = []
        match = RULE.match(line)
        if match is None:
            continue
        # `rest` may carry `prerequisites ## help` or `prerequisites # comment`.
        rest = match["rest"].split("#", 1)[0]
        for name in match["names"].split():
            current.append(name)
            prerequisites.setdefault(name, []).extend(rest.split())
            recipes.setdefault(name, "")
    return prerequisites, recipes


def reached(text: str, target: str) -> set[str]:
    """Every target ``target`` reaches through its prerequisites and its ``$(MAKE)`` lines."""
    prerequisites, recipes = parse(text)
    seen: set[str] = set()
    todo = [target]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        todo.extend(prerequisites.get(name, []))
        for call in SUB_MAKE.finditer(recipes.get(name, "")):
            todo.extend(word for word in call["args"].split() if word in prerequisites)
    return seen


def problems(text: str) -> list[str]:
    """What is wrong with the split of ``verify``, ``full`` and ``verify-export`` in ``text``."""
    rules, _ = parse(text)
    found: list[str] = []
    for target in ("verify", "full", "verify-export"):
        if target not in rules:
            found.append(f"no rule for {target}")
    if found:
        return found
    from_verify = reached(text, "verify")
    for step in ("lint", "format-check", "typecheck"):
        if step not in from_verify:
            found.append(f"verify does not reach {step}")
    for step in ("test", "sync-test"):
        if step in from_verify:
            found.append(f"verify reaches {step}")
    from_full = reached(text, "full")
    for step in ("lint", "format-check", "typecheck", "test"):
        if step not in from_full:
            found.append(f"full does not reach {step}")
    from_export = reached(text, "verify-export")
    if "full" not in from_export:
        found.append("verify-export does not run full")
    if "verify" in from_export:
        found.append("verify-export runs verify")
    return found


GOOD = """\
.PHONY: verify full
sync:
\tuv sync
sync-test:
\tuv sync --group test
lint:
\truff check
format-check:
\truff format --check
typecheck:
\tmypy
test:
\tpytest
check: ## source checks
\t@exec $(BOUNDED) $(MAKE) --no-print-directory check-steps
check-steps: sync lint format-check typecheck
verify: check ## the source checks
full: ## both
\t@exec $(BOUNDED) $(MAKE) --no-print-directory full-steps
full-steps: sync lint format-check typecheck test
verify-export:
\t@exec $(BOUNDED) $(MAKE) --no-print-directory verify-export-steps
verify-export-steps:
\t@set -e; \\
\t$(MAKE) -C "$$dir" full; \\
\techo done
"""

DEFECTS = {
    "a verify that reaches test": GOOD.replace("verify: check ##", "verify: check test ##"),
    "a verify that reaches test through its steps": GOOD.replace(
        "verify: check ## the source checks",
        "verify:\n\t@$(MAKE) full-steps",
    ),
    "a verify that reaches sync-test": GOOD.replace(
        "verify: check ##", "verify: check sync-test ##"
    ),
    "a verify that misses typecheck": GOOD.replace(
        "verify: check ##", "verify: lint format-check ##"
    ),
    "a full that misses test": GOOD.replace(
        "full-steps: sync lint format-check typecheck test",
        "full-steps: sync lint format-check typecheck",
    ),
    "a verify-export that runs verify": GOOD.replace('"$$dir" full;', '"$$dir" verify;'),
}


def test_the_real_makefile_keeps_verify_to_the_source_checks() -> None:
    assert problems((ROOT / "Makefile").read_text()) == []


def test_the_model_makefile_passes() -> None:
    assert problems(GOOD) == []


@pytest.mark.parametrize("defect", sorted(DEFECTS))
def test_a_defect_of_each_class_is_refused(defect: str) -> None:
    assert DEFECTS[defect] != GOOD
    assert problems(DEFECTS[defect]) != []


def test_a_variable_assignment_is_no_rule() -> None:
    text = "A := b c\nB ?= d\nC += e\nD = f: g\n.PHONY: h\nverify: check\n"
    rules, _ = parse(text)
    assert rules == {"verify": ["check"]}
