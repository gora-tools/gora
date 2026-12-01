"""GORA's verification summary of the evidence check (ADR-018 section 4, ADR-026 section 15,
ADR-027 sections 1 and 2).

Pure: values in, a predicate out. When the evidence check lets a digest in, GORA records it as a
SLSA Verification Summary Attestation, predicate type ``https://slsa.dev/verification_summary/v1``,
on the digest; this module holds the predicate in the one form GORA writes for the evidence
check, and builds it. Signing it is the attester's (``attest.yml``, ADR-027 section 7), and
reading one back is ``attestations.summary_problems``.

The predicate, field by field, the names as the specification writes them:

- ``verifier.id``: ``git+https://<project>#attester/<attester>``, the attester of the policy
  that signs it;
- ``timeVerified``: the time of the computation, UTC, ``YYYY-MM-DDTHH:MM:SSZ``;
- ``resourceUri``: ``oci://<image>@<digest>``;
- ``policy.uri``: ``git+https://<project>@<commit>``, the commit of the release repository the
  documents were read at, with no fragment: a fragment names a stage verification (ADR-027
  section 2); ``policy.digest.sha256``: the hex of the policy digest of ADR-026 section 15;
- ``verificationResult``: ``PASSED``, the one value: a summary records a passed evidence check
  (ADR-027 section 1), and a check that fails produces no predicate;
- ``verifiedLevels``: one entry, the candidate's build level.

No other field: no extension field, no ``inputAttestations``, no ``slsaVersion``. A caller's
value outside its grammar is a ``ValueError``.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel

from gora.domain.evidence.provenance import BuildLevel
from gora.domain.release.identifiers import DIGEST, IMAGE, NAME, SOURCE_COMMIT, SOURCE_REPOSITORY
from gora.domain.release_repository.v1alpha1 import Timestamp

PREDICATE_TYPE = "https://slsa.dev/verification_summary/v1"
STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PASSED = "PASSED"
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

NAIVE_TIME = "the time of the computation must be aware of its zone"

Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class _Model(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        frozen=True,
        alias_generator=to_camel,
        validate_by_alias=True,
        validate_by_name=True,
    )


class Verifier(_Model):
    id: str


class PolicyDigest(_Model):
    sha256: Hex


class PolicyReference(_Model):
    uri: str
    digest: PolicyDigest


class Predicate(_Model):
    """The predicate of a verification summary of the evidence check, as GORA writes it."""

    verifier: Verifier
    time_verified: Timestamp
    resource_uri: str
    policy: PolicyReference
    verification_result: Literal["PASSED"]
    verified_levels: list[BuildLevel] = Field(min_length=1, max_length=1)


@dataclass(frozen=True)
class Expected:
    """What a summary of this evidence check names, for its reading
    (``attestations.summary_problems``): its ``verifier.id`` and ``resourceUri`` exactly, the
    project its ``policy.uri`` names, the policy digest, ``sha256:`` and its hex, and the level
    the evidence check computes for the digest at this reading, its one ``verifiedLevels``."""

    verifier_id: str
    resource_uri: str
    project: str
    policy_digest: str
    level: BuildLevel


def expected(
    *,
    project: str,
    attester: str,
    image: str,
    digest: str,
    policy_digest: str,
    level: BuildLevel,
) -> Expected:
    """The values a summary of ``digest`` signed by ``attester`` of ``project`` names, for the
    evidence check that computes ``level``."""
    return Expected(
        verifier_id=verifier_id(project, attester),
        resource_uri=resource_uri(image, digest),
        project=project,
        policy_digest=policy_digest,
        level=level,
    )


def verifier_id(project: str, attester: str) -> str:
    """The ``verifier.id`` of a summary the attester ``attester`` of ``project`` signs."""
    return f"git+https://{project}#attester/{attester}"


def resource_uri(image: str, digest: str) -> str:
    """The ``resourceUri`` of a summary of ``digest`` of ``image``."""
    return f"oci://{image}@{digest}"


def policy_uri(project: str, commit: str) -> str:
    """The ``policy.uri`` of a summary of the evidence check at ``commit``: no fragment."""
    return f"git+https://{project}@{commit}"


def predicate(
    *,
    project: str,
    attester: str,
    image: str,
    digest: str,
    head: str,
    policy_digest: str,
    level: BuildLevel,
    now: datetime,
) -> Predicate:
    """The predicate of the summary of the evidence check of ``digest``, at ``now``.

    ``project`` is the release repository, also the artifact's source, ``attester`` the name the
    policy gives the attester, ``image`` the declaration's image, ``head`` the commit the
    release files were read at, ``policy_digest`` their policy digest (``sha256:`` and its hex)
    and ``level`` the candidate's build level.
    """
    for grammar, what, value in (
        (SOURCE_REPOSITORY, "project", project),
        (NAME, "attester", attester),
        (IMAGE, "image", image),
        (DIGEST, "digest", digest),
        (SOURCE_COMMIT, "head", head),
        (DIGEST, "policy digest", policy_digest),
    ):
        if not grammar.is_valid(value):
            raise ValueError(f"{what} {grammar.rule}")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError(NAIVE_TIME)
    return Predicate(
        verifier=Verifier(id=verifier_id(project, attester)),
        time_verified=now.astimezone(UTC).strftime(TIME_FORMAT),
        resource_uri=resource_uri(image, digest),
        policy=PolicyReference(
            uri=policy_uri(project, head),
            digest=PolicyDigest(sha256=policy_digest.removeprefix("sha256:")),
        ),
        verification_result="PASSED",
        verified_levels=[level],
    )
