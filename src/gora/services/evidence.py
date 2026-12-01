"""A candidate's full evidence set, verified from the registry (ADR-018 sections 2 and 4,
ADR-027 sections 6 and 7; L5, L7 and L9 of release-model section 10).

Registration makes a tag only for a digest whose evidence is complete and verified, and
"anything missing or unverifiable is a refusal" (ADR-018 section 4). This is that check, the one
place that joins the registry port, the Sigstore adapter and the evidence rules. Its only result
is a ``VerifiedCandidate``, which nothing else makes.

**The set** (ADR-018 section 2, amended 2026-10-03): for the index, a signature and provenance;
for each platform manifest, a signature, provenance and one SBOM. Exactly one of each kind: a
missing one is a refusal, and so is a second one, since GORA would have to choose.

**The order.**

1. The caller's mistakes are ``ValueError``s, raised before any read: a builder that is a
   ``publicKey`` (decided, not built, ADR-027 section 7), no builder, an argument outside its
   grammar. The Sigstore adapter also refuses a signer of ``sigstore: github``.
2. The index is read and parsed (``index.platform_manifests``). Its revision annotation must be
   ``commit`` (L9), and is checked before any bundle is read. A ``RegistryError`` passes through
   unchanged, for registration to report.
3. For the index and each platform manifest, the registry's bundles are read and each is
   verified with the builders as the signers. One that does not verify is verified with the
   attesters as the signers: GORA's own verification summaries sit on the digests they are
   about (ADR-018 section 4). A bundle that verifies so, and whose certificate holds the
   attester's binding (``certificate_problems`` with no commit: the repository identifier
   given, at ``refs/heads/main``), is left out of the evidence set, neither required nor
   refused. The identifier given is the artifact's source repository's, and an attester binds
   to the release repository's (``certificate``): the two are one only while the separate
   shape is refused (``S == R``), and the binding holds only so. A bundle that verifies as an
   attester without that binding is a refusal of its own (``ATTESTER_ELSEWHERE``), and one
   that verifies as neither is a refusal, even when the set would be complete without it:
   whatever sits under the candidate must be the builder's or the attester's (fail-closed).
   Only the attesters the caller passes are tried: a ``publicKey`` attester, or one of
   ``sigstore: github``, is not passed, so its bundle verifies as neither and is refused; with
   no attester, the second verification is skipped. A bundle verified as the builder's is
   classified by the statement's predicate type; one of another type is no part of the set,
   and is neither required nor refused.
4. The set is required of each digest.
5. Each statement counts for its digest: provenance by ``provenance.verify``, which binds it to
   the declaration, the host and the builder's certificate; a signature and an SBOM by
   ``attestations`` and, because a CI identity counts only with its binding (ADR-027 section 7,
   ``certificate``), by ``certificate_problems``. Otherwise a signature or an SBOM that the
   builder workflow made when another repository, branch or commit called it would count.

Every refusal is an ``EvidenceError``, found in full across the candidate where it can be, whose
problems name the digest in its short form, the kind of evidence and the rule, and never a
payload's text. The time window of ADR-027 section 7 is not checked here. ``gora register``,
with or without ``--dry-run``, calls ``verify_candidate`` (``gora.services.registration``)
before it computes the rc tag's message, and writes nothing until the evidence passes;
``gora summary`` calls it before it computes a verification summary
(``gora.services.summary``).
"""

from collections.abc import Sequence
from dataclasses import replace
from typing import Protocol

from gora.adapters.sigstore import Signed, SigstoreError
from gora.domain.evidence import attestations, provenance
from gora.domain.evidence.certificate import certificate_problems
from gora.domain.evidence.index import REVISION, platform_manifests
from gora.domain.evidence.provenance import BuildLevel, EvidenceError, Expected
from gora.domain.release_repository.formats import SBOM_VERSION
from gora.domain.release_repository.v1alpha1 import (
    IdentitySigner,
    KeySigner,
    Problems,
    Signer,
)
from gora.services.registry import Registry

SIGNATURE = "signature"
PROVENANCE = "provenance"
SBOM = "sbom"
INDEX = "index"

_KINDS = {
    attestations.SIGNATURE_TYPE: SIGNATURE,
    provenance.PREDICATE_TYPE: PROVENANCE,
    attestations.SBOM_TYPE: SBOM,
}
_INDEX_SET = (SIGNATURE, PROVENANCE)
_MANIFEST_SET = (SIGNATURE, PROVENANCE, SBOM)
_LEVELS = (BuildLevel.L2, BuildLevel.L3)

DOES_NOT_VERIFY = "does not verify against the builders or the attesters the policy names"
ATTESTER_ELSEWHERE = (
    "verifies as an attester the policy names, but its certificate is not bound to the release "
    "repository at refs/heads/main: an attester's bundle made from another repository or ref "
    "(ADR-027 section 7)"
)
IS_MISSING = "is missing: the evidence set names exactly one"
IS_REPEATED = "is there more than once: the evidence set names exactly one"
ANOTHER_REVISION = (
    f"is not the source commit being registered: its {REVISION} annotation must be it (L9)"
)

NO_BUILDER = "builders names at least one builder"
KEY_BUILDER = (
    "is a publicKey signer: a builder that is a key is decided, not built (ADR-027 section 7)"
)
MADE_ELSEWHERE = "only verify_candidate makes a VerifiedCandidate"

# Held by this module alone: a test walks src/ and fails on a reference to it elsewhere.
_SENTINEL = object()


class BundleVerifier(Protocol):
    """What this check needs of the adapter that verifies a Sigstore bundle: ``SigstoreVerifier``
    keeps it. Owned here, by its consumer, as ``Registry`` is."""

    def verify(self, bundle: bytes, *, signers: Sequence[IdentitySigner]) -> Signed:
        """The payload ``bundle`` signed and its certificate's fields, once it verifies against
        one of ``signers``; a ``SigstoreError`` otherwise."""
        ...


class VerifiedCandidate:
    """A candidate whose evidence set was verified: the one value registration may consume.

    An immutable value, equal by value. It is not a dataclass, so ``dataclasses.replace`` cannot
    copy one, and ``__init__`` refuses a construction that does not hold this module's
    sentinel, so only ``verify_candidate`` makes one.
    """

    __slots__ = ("_commit", "_image", "_index", "_level", "_manifests")

    _commit: str
    _image: str
    _index: str
    _level: BuildLevel
    _manifests: tuple[str, ...]

    def __init__(
        self,
        token: object,
        *,
        image: str,
        index: str,
        commit: str,
        manifests: Sequence[str],
        level: BuildLevel,
    ) -> None:
        if token is not _SENTINEL:
            raise TypeError(MADE_ELSEWHERE)
        object.__setattr__(self, "_image", image)
        object.__setattr__(self, "_index", index)
        object.__setattr__(self, "_commit", commit)
        object.__setattr__(self, "_manifests", tuple(manifests))
        object.__setattr__(self, "_level", level)

    @property
    def image(self) -> str:
        """The declaration's image, without a tag or a digest."""
        return self._image

    @property
    def index(self) -> str:
        """The digest of the image index: the candidate."""
        return self._index

    @property
    def commit(self) -> str:
        """The source commit the index carries as its revision."""
        return self._commit

    @property
    def manifests(self) -> tuple[str, ...]:
        """The digests of the platform manifests, in the index's order."""
        return self._manifests

    @property
    def level(self) -> BuildLevel:
        """The lowest build level among the provenances of the index and of each manifest."""
        return self._level

    def _fields(self) -> tuple[str, str, str, tuple[str, ...], BuildLevel]:
        return (self._image, self._index, self._commit, self._manifests, self._level)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, VerifiedCandidate):
            return NotImplemented
        return self._fields() == other._fields()

    def __hash__(self) -> int:
        return hash(self._fields())

    def __repr__(self) -> str:
        return f"VerifiedCandidate(index={self._index}, commit={self._commit}, level={self._level})"

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("a VerifiedCandidate is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("a VerifiedCandidate is immutable")

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError(MADE_ELSEWHERE)


def verify_candidate(
    *,
    image: str,
    digest: str,
    commit: str,
    repository: str,
    repository_id: str,
    builders: Sequence[Signer],
    attesters: Sequence[IdentitySigner],
    sbom_floor: str,
    registry: Registry,
    verifier: BundleVerifier,
) -> VerifiedCandidate:
    """The candidate at ``digest``, once its full evidence set verifies; otherwise an
    ``EvidenceError`` with every problem found.

    ``image`` and ``repository`` are the declaration's ``spec.image`` and
    ``spec.source.repository``, ``repository_id`` the identifier the host gives that repository,
    ``commit`` the source commit being registered, ``builders`` the signers the policy names as
    the artifact's builders, ``attesters`` the policy's attesters that are Sigstore identities
    of the public instance, whose bundles bound to that repository at ``main`` are left out of
    the set (step 3), and ``sbom_floor`` the policy's ``evidence.sbom.minVersion``.
    """
    signers = _identities(builders)
    expected = Expected(
        image=image,
        digest=digest,
        repository=repository,
        repository_id=repository_id,
        commit=commit,
        builders=tuple(signers),
    )
    floor = SBOM_VERSION.problem(sbom_floor)
    if floor is not None:
        raise ValueError(f"sbom floor {floor}")

    try:
        index = platform_manifests(registry.manifest(digest))
    except EvidenceError as error:
        raise EvidenceError(_named(error.problems, digest, INDEX)) from None
    if index.revision != commit:
        raise EvidenceError([(f"{_short(digest)}.{INDEX}", ANOTHER_REVISION)])

    problems: Problems = []
    levels: list[BuildLevel] = []
    wanted: list[tuple[str, tuple[str, ...]]] = [(digest, _INDEX_SET)]
    wanted += [(manifest, _MANIFEST_SET) for manifest in index.manifests]
    for each, required in wanted:
        found = _classified(
            each,
            registry.bundles(each),
            verifier,
            signers,
            attesters=attesters,
            repository_id=repository_id,
            problems=problems,
        )
        for kind in required:
            statements = found.get(kind, [])
            if len(statements) != 1:
                reason = IS_MISSING if not statements else IS_REPEATED
                problems.append((f"{_short(each)}.{kind}", reason))
                continue
            level = _check(
                kind,
                statements[0],
                replace(expected, digest=each),
                sbom_floor,
                problems,
            )
            if level is not None:
                levels.append(level)
    if problems:
        raise EvidenceError(problems)
    return VerifiedCandidate(
        _SENTINEL,
        image=image,
        index=digest,
        commit=commit,
        manifests=index.manifests,
        level=min(levels, key=_LEVELS.index),
    )


def _identities(builders: Sequence[Signer]) -> list[IdentitySigner]:
    """The builders as Sigstore identities; a key, or no builder, is the caller's mistake."""
    if not builders:
        raise ValueError(NO_BUILDER)
    identities: list[IdentitySigner] = []
    for position, builder in enumerate(builders):
        if isinstance(builder, KeySigner):
            raise ValueError(f"builder {position + 1} {KEY_BUILDER}")
        identities.append(builder)
    return identities


def _classified(
    digest: str,
    bundles: Sequence[bytes],
    verifier: BundleVerifier,
    signers: Sequence[IdentitySigner],
    *,
    attesters: Sequence[IdentitySigner],
    repository_id: str,
    problems: Problems,
) -> dict[str, list[Signed]]:
    """The builders' verified bundles of ``digest`` by the kind of evidence they hold, those of
    a kind the set does not name left out, and so is an attester's bundle bound to the
    repository at ``main``; each other bundle is a problem."""
    found: dict[str, list[Signed]] = {}
    short = _short(digest)
    for position, bundle in enumerate(bundles):
        at = f"bundle[{position}]"
        signed = _verified(verifier, bundle, signers)
        if signed is None:
            attested = _verified(verifier, bundle, attesters) if attesters else None
            if attested is None:
                problems.append((f"{short}.{at}", DOES_NOT_VERIFY))
            elif certificate_problems(
                attested.certificate, signers=attesters, repository_id=repository_id, commit=None
            ):
                problems.append((f"{short}.{at}", ATTESTER_ELSEWHERE))
            continue
        try:
            predicate_type = attestations.kind(signed.payload)
        except EvidenceError as error:
            problems += _named(error.problems, digest, at)
            continue
        kind = _KINDS.get(predicate_type)
        if kind is not None:
            found.setdefault(kind, []).append(signed)
    return found


def _verified(
    verifier: BundleVerifier, bundle: bytes, signers: Sequence[IdentitySigner]
) -> Signed | None:
    """What ``bundle`` signed, once it verifies against one of ``signers``; None otherwise."""
    try:
        return verifier.verify(bundle, signers=signers)
    except SigstoreError:
        return None


def _check(
    kind: str, signed: Signed, expected: Expected, sbom_floor: str, problems: Problems
) -> BuildLevel | None:
    """Add to ``problems`` every way ``signed`` does not count for ``expected.digest``; the
    build level of a provenance that counts."""
    level: BuildLevel | None = None
    found: Problems
    if kind == PROVENANCE:
        try:
            level = provenance.verify(signed.payload, signed.certificate, expected).level
            found = []
        except EvidenceError as error:
            found = error.problems
    else:
        if kind == SIGNATURE:
            found = attestations.signature_problems(signed.payload, expected.digest)
        else:
            found = attestations.sbom_problems(signed.payload, expected.digest, sbom_floor)
        found += certificate_problems(
            signed.certificate,
            signers=expected.builders,
            repository_id=expected.repository_id,
            commit=expected.commit,
        )
    problems += _named(found, expected.digest, kind)
    return level if not found else None


def _named(problems: Problems, digest: str, kind: str) -> Problems:
    """``problems`` with the digest in its short form and the kind in front of each path."""
    head = f"{_short(digest)}.{kind}"
    return [(f"{head}.{path}" if path else head, reason) for path, reason in problems]


def _short(digest: str) -> str:
    """``sha256:`` and the first eight hex digits, enough to tell a candidate's digests apart."""
    return digest[:15]
