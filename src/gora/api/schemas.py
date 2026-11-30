"""The published JSON Schemas of the API's bodies, ``/v1`` (release-model section 11).

Generated from the models of the services that answer, with the generator of the release files'
schemas, so a schema and its model cannot disagree on a field, a pattern or a length. Pure:
``schema_json`` returns the text; the committed copies under ``contracts/schemas/api/v1/`` are
held to it by a test. To write them after a model change:

    uv run python -m gora.api.schemas contracts/schemas/api/v1

Two bodies are published. ``changes``: the body of ``gora changes --output json``, which the
API's ``GET /v1/projects/{p}/changes`` will serve (the route waits for the server's clones,
ADR-006). ``register``: the body of ``gora register --output json``, with or without
``--dry-run``, which the API's ``POST /v1/projects/{p}/artifacts/{a}/candidates`` will serve,
with ``validate_only`` for a dry run (ADR-023 section 4), under the same wait for clones.
"""

import json
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from gora.domain.release_repository.schema import DIALECT, Generator
from gora.services.changes import Changes
from gora.services.registration import Registration

SCHEMAS = "https://gora.tools/schemas/api/v1"

# The file each body's schema is published as, its model and its title.
FILES: dict[str, tuple[str, type[BaseModel], str]] = {
    "Changes": ("changes.json", Changes, "GORA changes, API v1"),
    "Registration": ("register.json", Registration, "GORA register, API v1"),
}

# Descriptions for readers of the contract, one per schema and per definition.
DESCRIPTIONS = {
    "Changes": (
        "The artifacts a commit of main is a candidate of, in name order: the body of `gora "
        "changes --output json`. project is the release repository and source the repository "
        "the artifacts are built from; commit is the commit asked about, by its full object "
        "name. Every field is present: registered is null while the artifact has no registered "
        "candidate."
    ),
    "ChangedArtifact": (
        "An artifact the commit is a candidate of: its name, the rc version the candidate "
        "takes, and its newest registered candidate, or null."
    ),
    "RegisteredCandidate": (
        "The newest registered candidate of an artifact: its rc version and the commit its rc "
        "tag names."
    ),
    "Registration": (
        "The registration of a build: the body of `gora register --output json`, with or "
        "without --dry-run. outcome is create, for a dry run, when the rc tag would be made with "
        "this message at this commit; registered, when the rc tag now holds this commit and this "
        "message; or present, when the commit's tag exists and records this digest: then tag, "
        "version and message are the existing tag's and level is null, since no evidence is "
        "checked again, and nothing is written. level is the lowest build level among the "
        "provenances of "
        "the build. registered is the newest registered candidate of the artifact, the one this "
        "follows, or the candidate itself for present, and null while there is none. Every "
        "field is present."
    ),
    "BuildLevel": (
        "The SLSA build level a provenance gives: SLSA_BUILD_LEVEL_2 or SLSA_BUILD_LEVEL_3."
    ),
}


def schema(kind: str) -> dict[str, Any]:
    """The JSON Schema of one body, as a mapping."""
    file, model, title = FILES[kind]
    generated = model.model_json_schema(by_alias=True, schema_generator=Generator)
    for name, definition in generated.get("$defs", {}).items():
        definition["description"] = DESCRIPTIONS[name]
    generated["description"] = DESCRIPTIONS[kind]
    generated["title"] = title
    return {"$schema": DIALECT, "$id": f"{SCHEMAS}/{file}", **generated}


def schema_json(kind: str) -> str:
    """A schema as committed: sorted keys, two-space indent, ASCII, one trailing newline."""
    return json.dumps(schema(kind), indent=2, sort_keys=True) + "\n"


def write(directory: Path) -> None:
    """Write every schema into ``directory``."""
    for kind, (file, _, _) in FILES.items():
        (directory / file).write_text(schema_json(kind), encoding="utf-8")


if __name__ == "__main__":
    write(Path(sys.argv[1]))
