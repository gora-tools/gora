"""What GORA reads of a verified attestation that is not provenance (ADR-018 section 2,
ADR-027 sections 6 and 7).

Pure: the adapter that verifies a signature passes the statement it signed, the payload of its
envelope; this module reads it. Provenance has its own form and binding (``provenance``) and is
not read here.

- ``kind`` is the statement's ``predicateType``, once its ``_type`` is an in-toto statement
  GORA reads (``provenance.STATEMENT_TYPES``): how a verified bundle is classified.
- ``signature_problems``: a cosign signature statement, predicate type
  ``https://sigstore.dev/cosign/sign/v1``, exactly one subject whose ``sha256`` is the digest.
  Nothing else is read: cosign writes no name and an empty predicate.
- ``sbom_problems``: ADR-027 section 6 and nothing more. Predicate type
  ``https://cyclonedx.org/bom``, exactly one subject whose ``sha256`` is the digest, ``bomFormat``
  exactly ``CycloneDX``, and ``specVersion`` a ``MAJOR.MINOR`` at least the policy's floor,
  compared as integers (``1.10`` is above ``1.6``). A CycloneDX version newer than GORA knows
  passes: no other field of the document is read, and its content is the project's.

A statement that is not UTF-8 JSON is a problem of the check that reads it. ``kind`` refuses with
an ``EvidenceError``, since it has no digest to compare. Each problem is a path and a value-free
reason; a caller's error, a floor outside the grammar of ``SBOM_VERSION``, is a ``ValueError``.
"""

import json
import re
from collections.abc import Sequence
from typing import Any

from gora.domain.evidence.provenance import (
    ANOTHER_DIGEST,
    NOT_JSON,
    NOT_OBJECT,
    NOT_STRING,
    ONE_ENTRY,
    STATEMENT_TYPES,
    WRONG_STATEMENT_TYPE,
    EvidenceError,
)
from gora.domain.release_repository.formats import SBOM_VERSION
from gora.domain.release_repository.v1alpha1 import Problems

SIGNATURE_TYPE = "https://sigstore.dev/cosign/sign/v1"
SBOM_TYPE = "https://cyclonedx.org/bom"
BOM_FORMAT = "CycloneDX"

WRONG_SIGNATURE_TYPE = f"must be {SIGNATURE_TYPE}"
WRONG_SBOM_TYPE = f"must be {SBOM_TYPE}"
NOT_CYCLONEDX = f"must be {BOM_FORMAT}"
NOT_A_VERSION = "must be a CycloneDX version MAJOR.MINOR without leading zeros"
BELOW_FLOOR = "is below the policy's floor, evidence.sbom.minVersion, compared as numbers"


def kind(payload: bytes) -> str:
    """The ``predicateType`` of the in-toto statement ``payload`` holds, or an
    ``EvidenceError`` when it is not a statement GORA reads."""
    document = _object(payload)
    problems: Problems = []
    if document.get("_type") not in STATEMENT_TYPES:
        problems.append(("_type", WRONG_STATEMENT_TYPE))
    predicate_type = document.get("predicateType")
    if not isinstance(predicate_type, str):
        problems.append(("predicateType", NOT_STRING))
    if problems or not isinstance(predicate_type, str):
        raise EvidenceError(problems)
    return predicate_type


def signature_problems(payload: bytes, digest: str) -> Problems:
    """Every way ``payload`` is not a signature statement whose one subject is ``digest``."""
    try:
        document = _object(payload)
    except EvidenceError as error:
        return error.problems
    problems: Problems = []
    if document.get("predicateType") != SIGNATURE_TYPE:
        problems.append(("predicateType", WRONG_SIGNATURE_TYPE))
    problems += _subject_problems(document, digest)
    return problems


def sbom_problems(payload: bytes, digest: str, floor: str) -> Problems:
    """Every way ``payload`` is not a CycloneDX statement of ``digest`` at ``floor`` or newer."""
    problem = SBOM_VERSION.problem(floor)
    if problem is not None:
        raise ValueError(f"floor {problem}")
    try:
        document = _object(payload)
    except EvidenceError as error:
        return error.problems
    problems: Problems = []
    if document.get("predicateType") != SBOM_TYPE:
        problems.append(("predicateType", WRONG_SBOM_TYPE))
    problems += _subject_problems(document, digest)
    predicate = document.get("predicate")
    if not isinstance(predicate, dict):
        problems.append(("predicate", NOT_OBJECT))
        return problems
    if predicate.get("bomFormat") != BOM_FORMAT:
        problems.append(("predicate.bomFormat", NOT_CYCLONEDX))
    version = predicate.get("specVersion")
    if not isinstance(version, str) or not _is_version(version):
        problems.append(("predicate.specVersion", NOT_A_VERSION))
    elif _numbers(version) < _numbers(floor):
        problems.append(("predicate.specVersion", BELOW_FLOOR))
    return problems


def _subject_problems(document: dict[str, Any], digest: str) -> Problems:
    subject = document.get("subject")
    if not isinstance(subject, list) or len(subject) != 1:
        return [("subject", ONE_ENTRY)]
    digests = subject[0].get("digest") if isinstance(subject[0], dict) else None
    sha256 = digests.get("sha256") if isinstance(digests, dict) else None
    if not isinstance(sha256, str) or f"sha256:{sha256}" != digest:
        return [("subject[0].digest.sha256", ANOTHER_DIGEST)]
    return []


def _is_version(value: str) -> bool:
    """The grammar of ``SBOM_VERSION`` without its floor, which is the caller's comparison."""
    if len(value) > SBOM_VERSION.max_length:
        return False
    return re.fullmatch(SBOM_VERSION.pattern, value) is not None


def _numbers(version: str) -> tuple[int, int]:
    major, _, minor = version.partition(".")
    return int(major), int(minor)


def _object(payload: bytes) -> dict[str, Any]:
    try:
        document = json.loads(
            payload.decode("utf-8"), object_pairs_hook=_unique_keys, parse_constant=_no_constant
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise EvidenceError([("", NOT_JSON)]) from None
    if not isinstance(document, dict):
        raise EvidenceError([("", NOT_OBJECT)])
    return document


def _unique_keys(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError(NOT_JSON)
    return dict(pairs)


def _no_constant(_: str) -> Any:
    raise ValueError(NOT_JSON)
