"""The import contracts are the decided ones, and complete (ADR-008, ADR-0030).

import-linter checks the imports against the contracts of ``pyproject.toml``, in ``make lint``.
It cannot say that a contract is missing a module, so this reads the configuration and the tree
under ``src/gora/``, without import-linter: the contracts are exactly the ones below, and each
names every module it is about. A new top-level module, or a new module of ``services/`` or of
``services/ports/``, is red here until the contracts name it. It also holds what import-linter
cannot see of itself: every directory of code under ``src/gora/`` is a package, and ``lint`` has
it read its contracts from ``pyproject.toml``.
"""

import tomllib
from pathlib import Path
from typing import Any

import gora

SRC = Path(gora.__file__).parent
PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
MAKEFILE = PYPROJECT.parent / "Makefile"

SCENARIOS = [
    "candidacy",
    "changes",
    "evidence",
    "notifier",
    "reconcile",
    "registration",
    "summary",
]

PORTS = [
    "bundle_verifier",
    "code_host",
    "git_history",
    "promotion_host",
    "registry",
    "slack_poster",
    "tag_writer",
]

EXPECTED: dict[str, Any] = {
    "root_package": "gora",
    "exclude_type_checking_imports": False,
    "contracts": [
        {
            "name": "domain is independent",
            "type": "forbidden",
            "source_modules": ["gora.domain"],
            "forbidden_modules": [
                "gora.adapters",
                "gora.api",
                "gora.audit",
                "gora.build_info",
                "gora.config",
                "gora.main",
                "gora.services",
                "gora.text",
                "gora.transport",
            ],
        },
        {
            "name": "services import no adapter",
            "type": "forbidden",
            "source_modules": ["gora.services"],
            "forbidden_modules": ["gora.adapters", "gora.transport", "gora.api"],
        },
        {
            "name": "scenarios above ports",
            "type": "layers",
            "containers": ["gora.services"],
            "layers": [" : ".join(SCENARIOS), "ports"],
            "exhaustive": True,
        },
        {
            "name": "ports import only the domain",
            "type": "forbidden",
            "source_modules": ["gora.services.ports"],
            "forbidden_modules": [
                "gora.adapters",
                "gora.api",
                "gora.audit",
                "gora.build_info",
                "gora.config",
                "gora.main",
                "gora.text",
                "gora.transport",
            ],
        },
        {
            "name": "adapters import no scenario",
            "type": "forbidden",
            "source_modules": ["gora.adapters"],
            "forbidden_modules": [f"gora.services.{name}" for name in SCENARIOS],
        },
        {
            "name": "ports are independent",
            "type": "layers",
            "containers": ["gora.services.ports"],
            "layers": [" | ".join(PORTS)],
            "exhaustive": True,
        },
        {
            "name": "only the driving side wires adapters",
            "type": "forbidden",
            "source_modules": [
                "gora.audit",
                "gora.build_info",
                "gora.config",
                "gora.domain",
                "gora.services",
                "gora.text",
            ],
            "forbidden_modules": ["gora.adapters"],
        },
    ],
}


def _configuration() -> dict[str, Any]:
    found: dict[str, Any] = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["tool"][
        "importlinter"
    ]
    return found


def _contract(name: str) -> dict[str, Any]:
    contracts: list[dict[str, Any]] = _configuration()["contracts"]
    (found,) = [each for each in contracts if each["name"] == name]
    return found


def _modules(package: Path) -> set[str]:
    """The names of the modules and packages directly under ``package``, ``__init__`` aside."""
    modules = {path.stem for path in package.glob("*.py") if path.stem != "__init__"}
    packages = {path.parent.name for path in package.glob("*/__init__.py")}
    return modules | packages


def test_the_configuration_is_exactly_the_decided_one() -> None:
    assert _configuration() == EXPECTED


def test_the_domain_is_forbidden_every_other_top_level_module() -> None:
    wanted = {f"gora.{name}" for name in _modules(SRC) - {"domain"}}
    assert set(_contract("domain is independent")["forbidden_modules"]) == wanted


def test_the_ports_are_forbidden_every_top_level_module_but_domain_and_services() -> None:
    wanted = {f"gora.{name}" for name in _modules(SRC) - {"domain", "services"}}
    assert set(_contract("ports import only the domain")["forbidden_modules"]) == wanted


def test_every_module_of_services_but_ports_is_a_named_scenario() -> None:
    first = _contract("scenarios above ports")["layers"][0]
    named = {name.strip() for name in first.split(":")}
    assert named == _modules(SRC / "services") - {"ports"}


def test_adapters_are_forbidden_exactly_the_scenarios() -> None:
    wanted = {f"gora.services.{name}" for name in _modules(SRC / "services") - {"ports"}}
    assert set(_contract("adapters import no scenario")["forbidden_modules"]) == wanted


def test_the_ports_are_exactly_the_modules_of_ports() -> None:
    (only,) = _contract("ports are independent")["layers"]
    named = {name.strip() for name in only.split("|")}
    assert named == _modules(SRC / "services" / "ports")


def test_every_module_but_the_driving_side_is_kept_off_the_adapters() -> None:
    driving = {"adapters", "api", "main", "transport"}
    wanted = {f"gora.{name}" for name in _modules(SRC) - driving}
    assert set(_contract("only the driving side wires adapters")["source_modules"]) == wanted


def test_every_directory_of_code_is_a_package() -> None:
    directories = {
        directory
        for path in SRC.rglob("*.py")
        for directory in path.parents
        if directory.is_relative_to(SRC)
    }
    assert SRC in directories
    plain = sorted(
        str(directory.relative_to(SRC))
        for directory in directories
        if not (directory / "__init__.py").is_file()
    )
    assert plain == []


def test_lint_reads_the_contracts_from_pyproject() -> None:
    lines = MAKEFILE.read_text(encoding="utf-8").splitlines()
    (start,) = [number for number, line in enumerate(lines) if line.startswith("lint:")]
    recipe: list[str] = []
    for line in lines[start + 1 :]:
        if not line.startswith("\t"):
            break
        recipe.append(line.strip())
    runs = [line for line in recipe if "lint-imports" in line]
    assert runs == [f"$(UV_RUN) lint-imports {PYPROJECT.name} --no-cache"]
