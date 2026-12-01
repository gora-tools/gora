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
- ``summary_problems``: GORA's own verification summary of the evidence check (ADR-018 section
  4, ADR-027 sections 2 and 7), read back. It counts only when ``_type`` is exactly in-toto v1,
  the statements GORA writes; the predicate type is ``https://slsa.dev/verification_summary/v1``;
  exactly one subject, whose ``sha256`` is the digest; ``verifier.id`` and ``resourceUri`` are
  exactly the expected ones; ``policy.uri`` is ``git+https://<project>@`` and a source commit,
  with no fragment; ``policy.digest.sha256`` is the expected policy digest; the result is
  ``PASSED``; ``verifiedLevels`` is exactly the one level the evidence check computes for the
  digest at this reading; ``timeVerified`` is a time not more than five minutes after the
  reading; and its certificate is the attester's, bound to the release repository at ``main``
  (``certificate_problems`` with no commit). No other field is read.

A statement that is not UTF-8 JSON is a problem of the check that reads it. ``kind`` refuses with
an ``EvidenceError``, since it has no digest to compare. Each problem is a path and a value-free
reason; a caller's error, a floor outside the grammar of ``SBOM_VERSION``, is a ``ValueError``.
"""

import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from gora.domain.evidence import summary
from gora.domain.evidence.certificate import Certificate, certificate_problems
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
from gora.domain.release.identifiers import SOURCE_COMMIT
from gora.domain.release_repository.formats import SBOM_VERSION, TIMESTAMP
from gora.domain.release_repository.v1alpha1 import IdentitySigner, Problems

SIGNATURE_TYPE = "https://sigstore.dev/cosign/sign/v1"
SBOM_TYPE = "https://cyclonedx.org/bom"
BOM_FORMAT = "CycloneDX"

WRONG_SIGNATURE_TYPE = f"must be {SIGNATURE_TYPE}"
WRONG_SBOM_TYPE = f"must be {SBOM_TYPE}"
NOT_CYCLONEDX = f"must be {BOM_FORMAT}"
NOT_A_VERSION = "must be a CycloneDX version MAJOR.MINOR without leading zeros"
BELOW_FLOOR = "is below the policy's floor, evidence.sbom.minVersion, compared as numbers"

# The skew allowed between the signer's time and the reader's (ADR-027 section 7).
SKEW = timedelta(minutes=5)
WRONG_SUMMARY_STATEMENT = (
    f"must be {summary.STATEMENT_TYPE}: the statements GORA writes are v1 (ADR-027 section 7)"
)
WRONG_SUMMARY_TYPE = f"must be {summary.PREDICATE_TYPE}"
NOT_THE_VERIFIER = "is not the attester of the policy that signs GORA's summaries"
ANOTHER_RESOURCE = "is not the image and the digest this evidence check is about"
NOT_THE_POLICY_URI = (
    "must be git+https://, the release repository, @ and a source commit, with no fragment: "
    "a fragment names a stage verification (ADR-027 section 2)"
)
ANOTHER_POLICY_DIGEST = (
    "is not the policy digest of the release files this evidence check is computed with "
    "(ADR-026 section 15)"
)
NOT_PASSED = "must be PASSED: a summary of the evidence check records a check that passed"
ANOTHER_LEVEL = (
    "must be exactly the one level the evidence check computes for the digest at this reading: "
    "a summary of another level records another result"
)
NOT_A_TIME = "must be a time in UTC, YYYY-MM-DDTHH:MM:SSZ"
AFTER_THE_READING = "is more than five minutes after the time of the reading (ADR-027 section 7)"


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


def summary_problems(
    payload: bytes,
    certificate: Certificate,
    *,
    digest: str,
    expected: summary.Expected,
    attester: IdentitySigner,
    repository_id: str,
    now: datetime,
) -> Problems:
    """Every way ``payload``, signed with ``certificate``, is not a counted summary of the
    evidence check of ``digest``: the values ``expected`` names, signed by ``attester`` bound
    to the release repository, whose host identifier is ``repository_id``, at ``main``, and
    verified not more than five minutes after ``now``, the time of the reading."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError(summary.NAIVE_TIME)
    found = certificate_problems(
        certificate, signers=[attester], repository_id=repository_id, commit=None
    )
    try:
        document = _object(payload)
    except EvidenceError as error:
        return error.problems + found
    problems: Problems = []
    if document.get("_type") != summary.STATEMENT_TYPE:
        problems.append(("_type", WRONG_SUMMARY_STATEMENT))
    if document.get("predicateType") != summary.PREDICATE_TYPE:
        problems.append(("predicateType", WRONG_SUMMARY_TYPE))
    problems += _subject_problems(document, digest)
    predicate = document.get("predicate")
    if not isinstance(predicate, dict):
        problems.append(("predicate", NOT_OBJECT))
        return problems + found
    if _at(predicate, "verifier", "id") != expected.verifier_id:
        problems.append(("predicate.verifier.id", NOT_THE_VERIFIER))
    if predicate.get("resourceUri") != expected.resource_uri:
        problems.append(("predicate.resourceUri", ANOTHER_RESOURCE))
    uri = _at(predicate, "policy", "uri")
    head = f"git+https://{expected.project}@"
    if not (
        isinstance(uri, str)
        and uri.startswith(head)
        and SOURCE_COMMIT.is_valid(uri.removeprefix(head))
    ):
        problems.append(("predicate.policy.uri", NOT_THE_POLICY_URI))
    sha256 = _at(predicate, "policy", "digest", "sha256")
    if not isinstance(sha256, str) or f"sha256:{sha256}" != expected.policy_digest:
        problems.append(("predicate.policy.digest.sha256", ANOTHER_POLICY_DIGEST))
    if predicate.get("verificationResult") != summary.PASSED:
        problems.append(("predicate.verificationResult", NOT_PASSED))
    if predicate.get("verifiedLevels") != [expected.level.value]:
        problems.append(("predicate.verifiedLevels", ANOTHER_LEVEL))
    verified = predicate.get("timeVerified")
    if not isinstance(verified, str) or not TIMESTAMP.is_valid(verified):
        problems.append(("predicate.timeVerified", NOT_A_TIME))
    else:
        at = datetime.strptime(verified, summary.TIME_FORMAT).replace(tzinfo=UTC)
        if at > now + SKEW:
            problems.append(("predicate.timeVerified", AFTER_THE_READING))
    return problems + found


def _at(document: dict[str, Any], *path: str) -> Any:
    """The value at ``path`` in ``document``, or None where an object on the way is missing."""
    value: Any = document
    for name in path:
        if not isinstance(value, dict):
            return None
        value = value.get(name)
    return value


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
