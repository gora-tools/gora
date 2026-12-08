"""The import contracts are the decided ones, and complete (ADR-008, ADR-0030).

import-linter checks the imports against the contracts of ``pyproject.toml``, in ``make lint``.
It cannot say that a contract is missing a module, so this reads the configuration and the tree
under ``src/gora/``, without import-linter: the contracts are exactly the ones below, and each
names every module it is about. A new top-level module, or a new module of ``services/``, is red
here until the contracts name it.
"""

import tomllib
from pathlib import Path
from typing import Any

import gora

SRC = Path(gora.__file__).parent
PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"

SCENARIOS = [
    "candidacy",
    "changes",
    "evidence",
    "notifier",
    "reconcile",
    "registration",
    "summary",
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
