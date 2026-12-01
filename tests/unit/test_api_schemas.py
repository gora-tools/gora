"""The published JSON Schemas of the API's bodies, ``/v1`` (release-model section 11).

The committed schemas of ``changes``, ``register`` and ``summary`` are the ones generated from
their models, byte for byte, written the way the release files' schemas are, and each says what
its model says: the same fields, all required, the grammars' patterns and lengths. The bodies
``gora changes --output json``, ``gora register --output json``, with and without
``--dry-run``, and ``gora summary --output json`` produce validate against them in
``tests/integration/test_changes.py``, ``tests/integration/test_register.py`` and
``tests/integration/test_summary.py``.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

import gora
from gora.api.schemas import DESCRIPTIONS, FILES, SCHEMAS, schema, schema_json, write
from gora.domain.release.identifiers import GRAMMARS
from gora.domain.release_repository.formats import TIMESTAMP
from gora.domain.release_repository.schema import DIALECT

REPO_ROOT = Path(__file__).resolve().parents[2]
COMMITTED = REPO_ROOT / "contracts" / "schemas" / "api" / "v1"
REGENERATE = "uv run python -m gora.api.schemas contracts/schemas/api/v1"
KINDS = sorted(FILES)


def committed(kind: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((COMMITTED / FILES[kind][0]).read_text(encoding="utf-8"))
    return loaded


def test_the_committed_files_are_exactly_the_published_schemas() -> None:
    assert sorted(p.name for p in COMMITTED.iterdir()) == sorted(f for f, _, _ in FILES.values())
    assert KINDS == ["Changes", "Registration", "Summary"]


@pytest.mark.parametrize("kind", KINDS)
def test_the_committed_schema_is_the_generated_one(kind: str) -> None:
    assert (COMMITTED / FILES[kind][0]).read_text(encoding="utf-8") == schema_json(kind), (
        f"the committed schema is stale; regenerate it: {REGENERATE}"
    )


@pytest.mark.parametrize("kind", KINDS)
def test_the_committed_schema_is_written_deterministically(kind: str) -> None:
    text = (COMMITTED / FILES[kind][0]).read_text(encoding="utf-8")
    assert text == json.dumps(json.loads(text), indent=2, sort_keys=True) + "\n"
    assert text.isascii()


@pytest.mark.parametrize("kind", KINDS)
def test_it_is_a_valid_draft_2020_12_schema_with_its_id(kind: str) -> None:
    published = committed(kind)
    assert published["$schema"] == DIALECT == "https://json-schema.org/draft/2020-12/schema"
    assert published["$id"] == f"{SCHEMAS}/{FILES[kind][0]}"
    assert SCHEMAS == "https://gora.tools/schemas/api/v1"
    assert published["title"] and published["description"]
    assert all(d.get("description") for d in published.get("$defs", {}).values())
    Draft202012Validator.check_schema(published)


@pytest.mark.parametrize("kind", KINDS)
def test_the_generated_schema_is_the_same_every_time(kind: str) -> None:
    assert schema(kind) == schema(kind)
    assert schema_json(kind) == schema_json(kind)


def test_every_definition_and_the_schema_itself_has_a_description_of_its_own() -> None:
    named = {name for kind in KINDS for name in (*committed(kind)["$defs"], kind)}
    assert named == set(DESCRIPTIONS)
    assert len(set(DESCRIPTIONS.values())) == len(DESCRIPTIONS)


def test_it_states_what_the_model_states() -> None:
    """Every field is required and none is added: ``registered`` is null, never absent."""
    published = committed("Changes")
    assert published["additionalProperties"] is False
    assert list(published["properties"]) == ["artifacts", "commit", "project", "source"]
    assert sorted(published["required"]) == sorted(published["properties"])
    defs = published["$defs"]
    changed = defs["ChangedArtifact"]
    assert sorted(changed["properties"]) == ["name", "registered", "version"]
    assert sorted(changed["required"]) == ["name", "registered", "version"]
    assert changed["properties"]["registered"]["anyOf"] == [
        {"$ref": "#/$defs/RegisteredCandidate"},
        {"type": "null"},
    ]
    registered = defs["RegisteredCandidate"]
    assert sorted(registered["properties"]) == ["commit", "version"]
    assert sorted(registered["required"]) == ["commit", "version"]
    assert all(d["additionalProperties"] is False for d in defs.values())


def test_it_states_what_the_registration_model_states() -> None:
    """Every field is present: ``level`` and ``registered`` are null, never absent."""
    published = committed("Registration")
    assert published["additionalProperties"] is False
    assert list(published["properties"]) == [
        "artifact",
        "commit",
        "digest",
        "level",
        "message",
        "outcome",
        "project",
        "registered",
        "tag",
        "version",
    ]
    assert sorted(published["required"]) == sorted(published["properties"])
    properties = published["properties"]
    assert properties["outcome"]["enum"] == ["create", "registered", "present"]
    assert properties["level"]["anyOf"] == [{"$ref": "#/$defs/BuildLevel"}, {"type": "null"}]
    assert properties["registered"]["anyOf"] == [
        {"$ref": "#/$defs/RegisteredCandidate"},
        {"type": "null"},
    ]
    assert published["$defs"]["BuildLevel"]["enum"] == ["SLSA_BUILD_LEVEL_2", "SLSA_BUILD_LEVEL_3"]


def test_it_states_what_the_summary_model_states() -> None:
    """Every field is present, the predicate's names are the specification's, and the
    predicate is an object for attest and null for present."""
    published = committed("Summary")
    assert published["additionalProperties"] is False
    assert list(published["properties"]) == [
        "artifact",
        "commit",
        "digest",
        "level",
        "outcome",
        "predicate",
        "predicateType",
        "project",
    ]
    assert sorted(published["required"]) == sorted(published["properties"])
    properties = published["properties"]
    assert properties["outcome"]["enum"] == ["attest", "present"]
    assert properties["predicateType"]["const"] == "https://slsa.dev/verification_summary/v1"
    assert properties["predicate"]["anyOf"] == [{"$ref": "#/$defs/Predicate"}, {"type": "null"}]
    predicate = published["$defs"]["Predicate"]
    assert (
        sorted(predicate["properties"])
        == sorted(predicate["required"])
        == [
            "policy",
            "resourceUri",
            "timeVerified",
            "verificationResult",
            "verifiedLevels",
            "verifier",
        ]
    )
    assert predicate["properties"]["verificationResult"]["const"] == "PASSED"
    assert all(d.get("additionalProperties", False) is False for d in published["$defs"].values())
    validator = Draft202012Validator(published)
    body: dict[str, Any] = {
        "project": "github.com/acme/mono",
        "artifact": "api",
        "digest": "sha256:" + "ab" * 32,
        "commit": "c" * 40,
        "level": "SLSA_BUILD_LEVEL_3",
        "outcome": "present",
        "predicateType": "https://slsa.dev/verification_summary/v1",
        "predicate": None,
    }
    assert list(validator.iter_errors(body)) == []
    assert list(validator.iter_errors({**body, "outcome": "attest"}))
    assert list(validator.iter_errors({**body, "level": None}))


def _patterns(node: Any) -> list[dict[str, Any]]:
    found = []
    if isinstance(node, dict):
        if "pattern" in node:
            found.append(node)
        for value in node.values():
            found += _patterns(value)
    elif isinstance(node, list):
        for value in node:
            found += _patterns(value)
    return found


@pytest.mark.parametrize(("kind", "count"), [("Changes", 4), ("Registration", 5)])
def test_every_published_pattern_and_length_is_a_grammar_s(kind: str, count: int) -> None:
    published = {(s["pattern"], s["maxLength"]) for s in _patterns(committed(kind))}
    # Calibration: Changes holds a repository, a commit, a name and a version; Registration those
    # and a digest.
    assert len(published) == count
    assert published <= {(g.pattern, g.max_length) for g in GRAMMARS}


def test_every_pattern_of_the_summary_is_a_grammar_s_or_the_policy_digest_s() -> None:
    patterns = _patterns(committed("Summary"))
    with_length = {(s["pattern"], s["maxLength"]) for s in patterns if "maxLength" in s}
    # Calibration: a repository, a commit, a name, a digest and the time of the computation.
    assert len(with_length) == 5
    assert with_length <= {(g.pattern, g.max_length) for g in (*GRAMMARS, TIMESTAMP)}
    assert [s["pattern"] for s in patterns if "maxLength" not in s] == ["^[0-9a-f]{64}$"]


def test_the_schemas_are_written_to_the_directory_given(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    write(out)
    assert sorted(p.name for p in out.iterdir()) == [
        "changes.json",
        "register.json",
        "summary.json",
    ]
    for kind in KINDS:
        file = FILES[kind][0]
        assert (out / file).read_text(encoding="utf-8") == schema_json(kind)


def test_the_command_that_regenerates_them_writes_what_is_committed(tmp_path: Path) -> None:
    """The command the test names, and the pull request's review, runs as documented."""
    src = Path(gora.__file__).parent.parent
    out = tmp_path / "out"
    out.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PYTHONPATH": str(src)}
    subprocess.run(
        [sys.executable, "-m", "gora.api.schemas", str(out)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        check=True,
    )
    for file, _, _ in FILES.values():
        assert (out / file).read_bytes() == (COMMITTED / file).read_bytes()
