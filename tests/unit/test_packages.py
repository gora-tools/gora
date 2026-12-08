"""A package exists when it holds code (ADR-008).

A directory with an ``__init__.py`` holds code when it has a ``.py`` file other than
``__init__.py``, or an ``__init__.py`` with a statement other than a module docstring, or a
sub-package that holds code. The rule is shown red and green on packages built here, and then
applied to the tree under ``src/gora/``.
"""

import ast
from pathlib import Path

import gora

SRC = Path(gora.__file__).parent


def _statements(init: Path) -> list[ast.stmt]:
    body = ast.parse(init.read_text()).body
    first = body[0] if body else None
    if (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    ):
        return body[1:]
    return body


def holds_code(package: Path) -> bool:
    if any(path.name != "__init__.py" for path in package.glob("*.py")):
        return True
    if _statements(package / "__init__.py"):
        return True
    return any(
        holds_code(child)
        for child in package.iterdir()
        if child.is_dir() and (child / "__init__.py").is_file()
    )


def packages_without_code(root: Path) -> list[str]:
    return sorted(
        str(init.parent.relative_to(root))
        for init in root.rglob("__init__.py")
        if init.parent != root and not holds_code(init.parent)
    )


def test_every_package_under_src_holds_code() -> None:
    assert packages_without_code(SRC) == []


def test_the_rule_is_red_on_an_empty_package_and_on_one_of_empty_packages(
    tmp_path: Path,
) -> None:
    (tmp_path / "__init__.py").write_text("")
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "__init__.py").write_text("")
    (tmp_path / "docstring").mkdir()
    (tmp_path / "docstring" / "__init__.py").write_text('"""Only words."""\n')
    (tmp_path / "outer" / "inner").mkdir(parents=True)
    (tmp_path / "outer" / "__init__.py").write_text("")
    (tmp_path / "outer" / "inner" / "__init__.py").write_text("")

    assert packages_without_code(tmp_path) == [
        "docstring",
        "empty",
        "outer",
        str(Path("outer") / "inner"),
    ]


def test_the_rule_is_green_on_a_package_that_holds_code(tmp_path: Path) -> None:
    (tmp_path / "__init__.py").write_text("")
    (tmp_path / "function").mkdir()
    (tmp_path / "function" / "__init__.py").write_text("def f() -> None: ...\n")
    (tmp_path / "module").mkdir()
    (tmp_path / "module" / "__init__.py").write_text("")
    (tmp_path / "module" / "thing.py").write_text("X = 1\n")
    (tmp_path / "parent" / "child").mkdir(parents=True)
    (tmp_path / "parent" / "__init__.py").write_text("")
    (tmp_path / "parent" / "child" / "__init__.py").write_text("X = 1\n")

    assert packages_without_code(tmp_path) == []
