"""``gora summary ARTIFACT --digest DIGEST``: the verification summary of a digest's evidence
check, computed again (release-model section 11; ADR-018 section 4, ADR-023 section 2, ADR-026
section 15, ADR-027 sections 1, 2 and 7).

The one implementation the CLI calls and the API will (ADR-008). It writes nothing: it computes
the predicate GORA's attester signs, from nothing its caller hands it but the artifact and the
digest, and answers either outcome ``attest`` with that predicate, or ``present`` when a summary
the policy's attester signed already records this result. Signing and pushing the summary is the
attester's, the reusable workflow ``attest.yml`` (ADR-027 sections 7 and 8), which runs a GORA
image by digest, signs only what GORA computes itself, pushes it to the digest, and asks this
command again, which must answer ``present``.

Built for ``S == R`` as ``gora register`` is, and sequenced as it is, through its own steps
(``gora.services.registration``), never a copy of them:

1. The caller's values are checked (``ValueError``), before any read.
2. The clone is opened (never fetched), the head is the caller's or the host's head of ``main``,
   and the release files at the head are loaded as one tree; the artifact must be declared and
   its source must be the project (``declared_at``).
3. The policy names exactly one attester, a Sigstore identity of the public instance; otherwise a
   refusal that names the condition: a key or GitHub's instance is decided, not built (ADR-027
   section 7), and so is choosing among several attesters.
4. The builders are checked as registration checks them (``checked_builders``); the registry of
   the declaration's image is made through the factory, and the commit is the index's revision
   (L9, ``index_commit``).
5. The evidence is checked: ``verify_candidate`` with the builders and the attester. Its
   ``EvidenceError`` is the answer, and no predicate is computed.
6. The index digest's bundles are read through the port again, and each is verified with the
   attester as the signer: one whose statement and certificate ``summary_problems`` finds
   nothing wrong with, for this policy digest and the values of step 7, makes the answer
   ``present``, with no predicate.
7. Otherwise the predicate is built (``gora.domain.evidence.summary``), at the time the clock
   gives, and the answer is outcome ``attest`` with it.
"""

import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from gora.adapters.git import GitRepository
from gora.adapters.sigstore import SigstoreError
from gora.domain.evidence import summary
from gora.domain.evidence.attestations import summary_problems
from gora.domain.evidence.provenance import BuildLevel
from gora.domain.evidence.summary import PREDICATE_TYPE, Predicate
from gora.domain.release.identifiers import DIGEST, NAME, SOURCE_COMMIT
from gora.domain.release_repository.canonical import policy_digest
from gora.domain.release_repository.v1alpha1 import (
    Digest,
    IdentitySigner,
    KeySigner,
    Name,
    SourceCommit,
    SourceRepository,
)
from gora.services.changes import BRANCH
from gora.services.code_host import CodeHost
from gora.services.evidence import BundleVerifier, verify_candidate
from gora.services.registration import (
    Declared,
    RegistrationError,
    checked_builders,
    declared_at,
    index_commit,
)
from gora.services.registry import Registry

ONE_ATTESTER = (
    "the policy names more than one attester: choosing among attesters is decided, not built "
    "(ADR-027 section 7)"
)
KEY_ATTESTER = (
    "is a publicKey signer: an attester that is a key is decided, not built (ADR-027 section 7)"
)
GITHUB_ATTESTER = (
    "is a signer of GitHub's Sigstore instance (sigstore: github): an attester of that instance "
    "is decided, not built (ADR-027 section 7)"
)

ATTEST: Literal["attest"] = "attest"
PRESENT: Literal["present"] = "present"

PREDICATE_FOR_ATTEST = "a summary of outcome attest holds its predicate, and present holds none"
# The same rule, as the published schema states it.
_PREDICATE_FOR_ATTEST: dict[str, Any] = {
    "if": {"properties": {"outcome": {"const": ATTEST}}, "required": ["outcome"]},
    "then": {"properties": {"predicate": {"type": "object"}}},
    "else": {"properties": {"predicate": {"type": "null"}}},
}


class SummaryError(Exception):
    """The service refuses the policy's attesters: not exactly one, or one that is decided and
    not built. The reason names the condition and holds no value of the caller's."""


class Summary(BaseModel):
    """The verification summary of a digest's evidence check: the body of ``--output json``,
    which the API's ``GET /v1/projects/{p}/artifacts/{a}/summary`` will serve (ADR-023 section
    4). Its schema is ``contracts/schemas/api/v1/summary.json``. ``outcome`` is ``attest`` with
    the predicate to sign, or ``present`` with none, when the policy's attester already signed a
    summary that records this result."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        validate_by_alias=True,
        validate_by_name=True,
        json_schema_extra=_PREDICATE_FOR_ATTEST,
    )

    project: SourceRepository
    artifact: Name
    digest: Digest
    commit: SourceCommit
    level: BuildLevel
    outcome: Literal["attest", "present"]
    predicate_type: Literal["https://slsa.dev/verification_summary/v1"] = Field(
        alias="predicateType"
    )
    predicate: Predicate | None

    @model_validator(mode="after")
    def _predicate_for_attest(self) -> Self:
        if (self.predicate is not None) != (self.outcome == ATTEST):
            raise ValueError(PREDICATE_FOR_ATTEST)
        return self


def summarize(
    *,
    project: str,
    artifact: str,
    digest: str,
    head: str | None,
    host: CodeHost,
    root: str | os.PathLike[str],
    git: str,
    registry: Callable[[str], Registry],
    verifier: BundleVerifier,
    clock: Callable[[], datetime],
) -> Summary:
    """The verification summary of the evidence check of ``artifact`` at ``digest``, for the
    project ``project``, which is also its source: ``host`` is its code host, ``root`` its full
    local clone and ``git`` the absolute name of the git to run. ``head`` is the head of ``main``
    whose release files are read, a full object name the caller has, or None for the host's.
    ``clock`` gives the time of the computation, aware of its zone."""
    for grammar, what, value in ((NAME, "artifact", artifact), (DIGEST, "digest", digest)):
        if not grammar.is_valid(value):
            raise ValueError(f"{what} {grammar.rule}")
    if head is not None and not SOURCE_COMMIT.is_valid(head):
        raise ValueError(f"head {SOURCE_COMMIT.rule}")
    clone = GitRepository(root, git=git)
    if head is None:
        head = host.branch_head(BRANCH)

    found_at = declared_at(clone, head, project=project, artifact=artifact)
    return check_evidence(
        project=project,
        artifact=artifact,
        digest=digest,
        head=head,
        found_at=found_at,
        host=host,
        registry=registry,
        verifier=verifier,
        clock=clock,
    ).summary


@dataclass(frozen=True)
class Checked:
    """The answer of the evidence check and what a promotion records of it: the summary, the
    declaration's image, the policy digest of the check (ADR-026 section 15) and, when the
    answer is ``present``, the digest of the verification summary that records it (``vsa``)."""

    summary: Summary
    image: str
    policy_digest: str
    vsa: str | None


def vsa_digest(payload: bytes) -> str:
    """The digest ``evidence.vsa`` of a StageState holds (ADR-026 section 6): the SHA-256 of the
    verification summary's DSSE payload, the in-toto statement, as ``sha256:`` and 64 lower-case
    hex digits. It is taken over the payload's decoded bytes, never over their base64 text, so it
    is the same whether the summary is read from the registry, from GitHub's attestation store or
    from the transparency log, which each serialise a whole bundle their own way."""
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def check_evidence(
    *,
    project: str,
    artifact: str,
    digest: str,
    head: str,
    found_at: Declared,
    host: CodeHost,
    registry: Callable[[str], Registry],
    verifier: BundleVerifier,
    clock: Callable[[], datetime],
) -> Checked:
    """Steps 3 to 7 of the module's docstring, for the release files already loaded at ``head``
    (``declared_at``): the one check ``gora summary`` answers with and the stage loop promotes
    by, so that a promotion is eligible by the same code that signs the evidence."""
    spec, policy = found_at.model.spec, found_at.policy

    name, attester = _attester(policy.spec.attesters)
    builders = checked_builders(policy, spec.builders)
    try:
        source = registry(spec.image)
    except ValueError as error:  # the declaration's image is on a registry GORA does not read
        raise RegistrationError(f"{artifact}: {error}") from None
    commit = index_commit(source, digest)

    repository_id = host.repository_id()
    verified = verify_candidate(
        image=spec.image,
        digest=digest,
        commit=commit,
        repository=spec.source.repository,
        repository_id=repository_id,
        builders=builders,
        attesters=[attester],
        sbom_floor=policy.spec.evidence.sbom.min_version,
        registry=source,
        verifier=verifier,
    )

    digest_of_policy = policy_digest(found_at.tree.policy.document, found_at.declared.document)
    now = clock()
    expected = summary.expected(
        project=project,
        attester=name,
        image=spec.image,
        digest=digest,
        policy_digest=digest_of_policy,
        level=verified.level,
    )
    answer = {
        "project": project,
        "artifact": artifact,
        "digest": digest,
        "commit": commit,
        "level": verified.level,
        "predicate_type": PREDICATE_TYPE,
    }
    for bundle in source.bundles(digest):
        try:
            signed = verifier.verify(bundle, signers=[attester])
        except SigstoreError:
            continue
        problems = summary_problems(
            signed.payload,
            signed.certificate,
            digest=digest,
            expected=expected,
            attester=attester,
            repository_id=repository_id,
            now=now,
        )
        if not problems:
            present = Summary.model_validate({**answer, "outcome": PRESENT, "predicate": None})
            return Checked(present, spec.image, digest_of_policy, vsa_digest(signed.payload))

    predicate = summary.predicate(
        project=project,
        attester=name,
        image=spec.image,
        digest=digest,
        head=head,
        policy_digest=digest_of_policy,
        level=verified.level,
        now=now,
    )
    attest = Summary.model_validate({**answer, "outcome": ATTEST, "predicate": predicate})
    return Checked(attest, spec.image, digest_of_policy, None)


def _attester(attesters: dict[str, IdentitySigner | KeySigner]) -> tuple[str, IdentitySigner]:
    """The policy's one attester, by its name, once it is a Sigstore identity of the public
    instance; otherwise a ``SummaryError`` that names the condition."""
    if len(attesters) != 1:
        raise SummaryError(ONE_ATTESTER)
    ((name, attester),) = attesters.items()
    if isinstance(attester, KeySigner):
        raise SummaryError(f"attester {name} {KEY_ATTESTER}")
    if attester.sigstore != "public":
        raise SummaryError(f"attester {name} {GITHUB_ATTESTER}")
    return name, attester
