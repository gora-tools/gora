"""``gora register ARTIFACT --digest DIGEST [--dry-run]``: the registration of a build, computed,
and written unless it is a dry run (release-model section 11; ADR-018 sections 4 and 7, ADR-023
section 2, ADR-024 section 1, ADR-026 section 9, ADR-027 sections 1, 4, 6 and 7).

The one implementation the CLI calls and the API will, with the sequencing in one place
(ADR-008). Registration's write is permanent, since an rc tag never moves (L10). The dry run, a
call with no writer and no tagger, computes the whole registration, the version, the tag and
its message, and writes nothing. With a writer, a registration of outcome ``create`` writes the
rc tag on the commit, with that message, through the port ``TagWriter`` this module owns (as
``CodeHost`` and ``Registry`` are their consumers'), then the registry tag ``X.Y.Z-rc``, the
version with no prefix, on the digest, through the port ``RegistryTagger``
(``gora.services.registry``), and answers ``registered``. The git tag and the digest are the
source of truth, and a registry tag is a pointer that GORA writes check-then-act and never
moves (ADR-024 section 2). GORA's verification summary of the evidence check is computed by
``gora summary`` (``gora.services.summary``), not here; decided, not built: its signature by
``attest.yml`` (ADR-018 section 7, ADR-027 sections 2 and 7), and the Slack post (ADR-015). The
evidence check is given the policy's attesters that are Sigstore identities of the public
instance, so a summary of theirs on the digest is left out of the set. The journal is the
caller's: the CLI attaches it before anything is read (ADR-017, failure policy rule 1).

Built for ``S == R`` as ``gora changes`` is: an artifact whose source is not the project is the
separate shape (ADR-026 section 9), decided and not built, and is refused by name.

In order, each step only after the one before:

1. The clone is opened (never fetched), and the head is the one the caller gives or the host's
   head of ``main``.
2. The release files at the head are loaded as one tree (``InvalidReleaseTreeError`` otherwise).
   The artifact must be declared there, and its source must be the project.
3. The artifact's builders are checked: a builder that is a ``publicKey``, or a Sigstore identity
   of ``sigstore: github``, is refused by name as decided and not built (ADR-005, ADR-027
   section 7), before any registry read.
4. The registry of the declaration's image, and with a tagger the writer of its registry tag,
   are made for that image. The index at ``digest`` is read through the registry. Its revision
   annotation is the commit being registered; one that is missing or is not a source commit is
   refused by L9.
5. L1, L5: the commit is the head or a first-parent commit of it.
6. The newest registered candidate is found as ``gora changes`` finds it (``candidacy``).
7. ADR-024 section 1: when the commit is that candidate's own commit, the digest its tag records
   is the one asked about and the answer is that registration, outcome ``present``, with no
   evidence check (ADR-018 section 7: the step is a no-op), or it is another digest, which L10
   refuses. With a tagger, the registry tag of that version is made first, as step 14 makes
   it, and the git tag is not touched: a registration asked again completes a write that
   stopped between the two tags.
8. Otherwise ``candidates.candidate`` judges the commit, and its ``RefusedError`` (L8, L10, L11)
   is the answer: so is a commit older than the newest registered candidate (L10), and so is a
   computed version whose tag the host already holds (L10, ADR-024 section 1).
9. ``verify_candidate`` checks the full evidence set; its ``EvidenceError`` is the answer.
10. The rc tag's message is computed, with the policy digest of the two documents as loaded
    (ADR-026 section 15). A dry run's answer is outcome ``create``.

With a writer, and for outcome ``create`` alone (``present`` writes no git tag: the same
registration asked again neither makes a second tag nor fails on the first, ADR-024 section 1;
it makes only a registry tag that is missing, step 7):

11. The self-check: the message about to be written must record, read back as every later
    registration and ``gora changes`` read it (``tags.recorded``), the computed version and the
    digest asked about; otherwise the registration is refused and nothing is written, since a
    newest rc tag that records no candidate makes ``candidacy`` refuse the artifact.
12. The write: ``TagWriter.create_tag`` with the tag, the commit and the message. A tag found
    with another commit or message is ``TagExistsError``, which is refused by L10: a
    registration that finds the tag of its computed version already created fails and changes
    nothing (ADR-024 section 1). The writer records its own events.
13. The event ``registration``, recorded once the tag holds this commit and this message:
    artifact, version, tag, commit, digest, build level and outcome. The git tag is the record,
    so the event comes before the registry tag.
14. The registry tag: ``RegistryTagger.tag`` with the digest and the version. It writes the tag
    absent, finds it on the digest, or refuses a tag on another digest; the tagger records its
    own event. Every failure of this step, a moved tag or a failed write, is
    ``RegistryTagError``, which says that the rc tag is made and the registry tag is not, and
    why; for every failure but a moved tag, that the registration asked again completes it. A
    moved tag is for a person, and GORA never moves it. The git tag stays. The answer is
    outcome ``registered``, whether this call made the rc tag or found it made identically (the
    writer's ``github.create_tag`` event says which).

The registry is a factory from an image to a ``Registry``, the tagger a factory from an image to
a ``RegistryTagger``, the verifier a ``BundleVerifier`` and the writer a ``TagWriter``, so the
CLI passes the adapters and a test its fakes. A caller's error, a value outside its grammar, or
a writer given without a tagger or a tagger without a writer, is a ``ValueError``; the CLI
checks every value before it calls.
"""

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal, Protocol

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from gora.adapters.ghcr import RegistryError
from gora.adapters.git import GitRepository
from gora.adapters.github import TagExistsError
from gora.audit.logger import AuditLogger
from gora.domain.evidence.index import REVISION, platform_manifests
from gora.domain.evidence.provenance import BuildLevel, EvidenceError
from gora.domain.release.candidates import L10_OLDER, RefusedError
from gora.domain.release.identifiers import DIGEST, NAME, SOURCE_COMMIT
from gora.domain.release.tags import (
    MAX_TAG_NAME,
    NOT_A_VERSION_TAG,
    RecordError,
    Tag,
    is_version_tag,
    rc_tag,
    rc_tag_message,
    recorded,
)
from gora.domain.release_repository import v1alpha1
from gora.domain.release_repository.canonical import policy_digest
from gora.domain.release_repository.files import ReleaseFile
from gora.domain.release_repository.tree import ReleaseTree, is_layout_path, load_tree
from gora.domain.release_repository.v1alpha1 import (
    Digest,
    IdentitySigner,
    KeySigner,
    Name,
    RcVersion,
    SourceCommit,
    SourceRepository,
)
from gora.services.candidacy import (
    SEPARATE_SHAPE,
    CandidacyError,
    Newest,
    check_first_parent,
    precedes_newest,
    standing,
)
from gora.services.changes import BRANCH, LAYOUT, RegisteredCandidate
from gora.services.code_host import CodeHost
from gora.services.evidence import BundleVerifier, verify_candidate
from gora.services.registry import Registry, RegistryTagger, RegistryTagMovedError

NOT_DECLARED = "the artifact is not declared in the release files at the head"
KEY_BUILDER = (
    "is a publicKey signer: a builder that is a key is decided, not built "
    "(ADR-005, ADR-027 section 7)"
)
GITHUB_BUILDER = (
    "is a signer of GitHub's Sigstore instance (sigstore: github): a builder of that instance "
    "is decided, not built (ADR-005, ADR-027 section 7)"
)
L9_REVISION = (
    f"the image index's {REVISION} annotation is missing, or is not the source commit "
    "the build was made from"
)
L10_OTHER_DIGEST = (
    "the commit is the artifact's newest registered candidate, registered with another digest"
)
L10_TAG_EXISTS = "the rc tag of the computed version already exists: a tag never moves"
L10_TAG_FOUND = (
    "the rc tag of the computed version exists with another commit or message: a tag never "
    "moves, and nothing is written"
)
NOT_SELF_RECORDED = (
    "the message the rc tag would be written with does not record the version and the digest "
    "of its candidate, and nothing is written"
)
WRITER_AND_TAGGER = (
    "a registration that writes makes both tags: a writer and a tagger are given, or neither"
)
ASKED_AGAIN = "the registration asked again completes it"
FOR_A_PERSON = "a person decides it, and GORA never moves it"

CREATE: Literal["create"] = "create"
PRESENT: Literal["present"] = "present"
REGISTERED: Literal["registered"] = "registered"


class RegistrationError(Exception):
    """The service refuses: the separate shape, an artifact that is not declared, a builder that
    is decided and not built, a newest rc tag that cannot be used, an image no adapter reads, or
    a message that would not record its candidate. The reason names the condition and holds no
    value of the caller's."""


class RegistryTagError(RegistrationError):
    """The rc tag is made and the registry tag is not (step 14): the reason says why and, for
    every failure but a moved tag, that the registration asked again completes it."""


class TagWriter(Protocol):
    """The one write of registration: an annotated version tag on a commit (ADR-006).

    The contract every adapter keeps:

    - **Exactly what it is given.** The name, the commit and the message are the caller's, and
      the adapter writes them as they are; the order of tags and the version are never its own.
    - **Check-then-act, never a move.** It reads the tag first: found with this commit and this
      message, it writes nothing and returns it; found with another, it raises
      ``TagExistsError`` (L10); absent, it writes it. A write is never retried.
    - **Audited.** Every call that passes the caller's checks records its own events, with no
      message and no token in them.
    - **A caller's mistake is a ``ValueError``,** raised before any request.
    """

    def create_tag(self, name: str, commit: str, message: str) -> Tag:
        """The tag ``name`` on ``commit`` with ``message``, made by this call or found made so."""
        ...


def _version_tag(value: str) -> str:
    if not is_version_tag(value):
        raise ValueError(NOT_A_VERSION_TAG)
    return value


TagName = Annotated[
    str,
    AfterValidator(_version_tag),
    Field(
        max_length=MAX_TAG_NAME,
        description=(
            "must be a version tag: the artifact's tag prefix, v and an rc version, at most "
            f"{MAX_TAG_NAME} characters"
        ),
    ),
]


class Registration(BaseModel):
    """The registration of a build: the body of ``--output json``, which the API's
    ``POST /v1/projects/{p}/artifacts/{a}/candidates`` will serve, with ``validate_only`` for a
    dry run (ADR-023 section 4). Its schema is ``contracts/schemas/api/v1/register.json``.
    ``outcome`` is ``create`` for a dry run that would write the tag, ``registered`` once it is
    written, and ``present`` for the commit of the newest registered candidate."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    project: SourceRepository
    artifact: Name
    digest: Digest
    commit: SourceCommit
    version: RcVersion
    tag: TagName
    outcome: Literal["create", "registered", "present"]
    level: BuildLevel | None
    message: str
    registered: RegisteredCandidate | None


def register(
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
    writer: TagWriter | None = None,
    audit: AuditLogger | None = None,
    tagger: Callable[[str], RegistryTagger] | None = None,
) -> Registration:
    """The registration of the build of ``artifact`` at ``digest``, for the project ``project``,
    which is also its source: ``host`` is its code host, ``root`` its full local clone and
    ``git`` the absolute name of the git to run. ``head`` is the head of ``main`` to judge at,
    a full object name the caller has, or None for the host's.

    With no ``writer`` and no ``tagger`` it is the dry run, and nothing is written. With both,
    a registration of outcome ``create`` is written through the writer, recorded through
    ``audit``, which a writer needs, and given its registry tag through the tagger; one of
    outcome ``present`` is given its registry tag alone. A writer without ``audit``, and one of
    the two without the other, is a ``ValueError`` before anything is read."""
    if writer is not None and audit is None:
        raise ValueError("a registration that writes records its event: audit is required")
    if (writer is None) != (tagger is None):
        raise ValueError(WRITER_AND_TAGGER)
    for grammar, what, value in ((NAME, "artifact", artifact), (DIGEST, "digest", digest)):
        if not grammar.is_valid(value):
            raise ValueError(f"{what} {grammar.rule}")
    if head is not None and not SOURCE_COMMIT.is_valid(head):
        raise ValueError(f"head {SOURCE_COMMIT.rule}")
    clone = GitRepository(root, git=git)
    if head is None:
        head = host.branch_head(BRANCH)

    found_at = declared_at(clone, head, project=project, artifact=artifact)
    declared, model, policy = found_at.declared, found_at.model, found_at.policy
    spec = model.spec

    builders = checked_builders(policy, spec.builders)

    try:
        source = registry(spec.image)
        target = None if tagger is None else tagger(spec.image)
    except ValueError as error:  # the declaration's image is on a registry GORA does not read
        raise RegistrationError(f"{artifact}: {error}") from None
    commit = index_commit(source, digest)

    check_first_parent(clone, head, commit)

    try:
        state = standing(artifact, model, commit=commit, head=head, clone=clone, host=host)
    except CandidacyError as error:
        raise RegistrationError(f"{artifact}: {error}") from None
    newest = state.newest
    registered = None if newest is None else _registered(newest)
    prefix = spec.source.tag_prefix

    if newest is not None and newest.commit == commit:
        if newest.digest != digest:
            raise RefusedError("L10", L10_OTHER_DIGEST)
        if target is not None:  # a write that stopped between the two tags is completed
            version = str(newest.version)
            _registry_tag(target, digest=digest, artifact=artifact, tag=newest.tag, version=version)
        return Registration(
            project=project,
            artifact=artifact,
            digest=digest,
            commit=commit,
            version=str(newest.version),
            tag=newest.tag,
            outcome=PRESENT,
            level=None,
            message=newest.message,
            registered=registered,
        )

    if newest is not None and precedes_newest(clone, newest, commit):
        raise RefusedError("L10", L10_OLDER)
    found = state.judge(commit)
    tag = rc_tag(prefix, found.version)
    if tag in host.tag_names(prefix):
        raise RefusedError("L10", L10_TAG_EXISTS)

    verified = verify_candidate(
        image=spec.image,
        digest=digest,
        commit=commit,
        repository=spec.source.repository,
        repository_id=host.repository_id(),
        builders=builders,
        attesters=public_attesters(policy),
        sbom_floor=policy.spec.evidence.sbom.min_version,
        registry=source,
        verifier=verifier,
    )

    message = rc_tag_message(
        found,
        artifact=artifact,
        image=spec.image,
        digest=digest,
        policy_digest=policy_digest(found_at.tree.policy.document, declared.document),
    )
    planned = Registration(
        project=project,
        artifact=artifact,
        digest=digest,
        commit=commit,
        version=str(found.version),
        tag=tag,
        outcome=CREATE,
        level=verified.level,
        message=message,
        registered=registered,
    )
    if writer is None:
        return planned
    assert audit is not None and target is not None  # checked first
    written = _write(planned, prefix=prefix, writer=writer, audit=audit)
    _registry_tag(
        target, digest=digest, artifact=artifact, tag=written.tag, version=written.version
    )
    return written


def _write(
    planned: Registration, *, prefix: str, writer: TagWriter, audit: AuditLogger
) -> Registration:
    """Steps 11 to 13: the self-check, the write of the tag, and the event ``registration``."""
    try:
        record = recorded(
            planned.tag, planned.message, artifact=planned.artifact, tag_prefix=prefix
        )
    except RecordError:
        raise RegistrationError(f"{planned.artifact}: {NOT_SELF_RECORDED}") from None
    if str(record.version) != planned.version or record.digest != planned.digest:
        raise RegistrationError(f"{planned.artifact}: {NOT_SELF_RECORDED}")
    try:
        writer.create_tag(planned.tag, planned.commit, planned.message)
    except TagExistsError:
        raise RefusedError("L10", L10_TAG_FOUND) from None
    written = planned.model_copy(update={"outcome": REGISTERED})
    # The one event of the service, its action a literal, as the audit guard reads the source
    # for every action (tests/integration/test_audit_secrets.py).
    audit.record(
        "registration",
        artifact=written.artifact,
        version=written.version,
        tag=written.tag,
        commit=written.commit,
        digest=written.digest,
        level=None if written.level is None else written.level.value,
        outcome=written.outcome,
    )
    return written


def _registry_tag(
    tagger: RegistryTagger, *, digest: str, artifact: str, tag: str, version: str
) -> None:
    """Step 14: the registry tag ``version`` on ``digest``. Every failure is
    ``RegistryTagError``: the rc tag ``tag`` is made, and the registry tag is not."""
    made = f"{artifact}: the rc tag {tag} is made, and the registry tag {version} is not"
    try:
        tagger.tag(digest, version)
    except RegistryTagMovedError as error:
        raise RegistryTagError(f"{made}: {error}; {FOR_A_PERSON}") from None
    except RegistryError as error:
        raise RegistryTagError(f"{made}: {error}; {ASKED_AGAIN}") from None


def _registered(newest: Newest) -> RegisteredCandidate:
    return RegisteredCandidate(version=str(newest.version), commit=newest.commit)


@dataclass(frozen=True)
class Declared:
    """The release files at a head, loaded as one tree, and the artifact's declaration in it:
    its file, its model, and the policy's model."""

    tree: ReleaseTree
    declared: ReleaseFile
    model: v1alpha1.Artifact
    policy: v1alpha1.Policy


def declared_at(clone: GitRepository, head: str, *, project: str, artifact: str) -> Declared:
    """Step 2: the release files at ``head`` loaded as one tree (``InvalidReleaseTreeError``
    otherwise), the artifact declared there and its source the project: an artifact that is not
    declared, and the separate shape, are refused by name. ``gora summary`` takes the same step
    (``gora.services.summary``)."""
    tree = load_tree(
        [e for e in clone.entries(head, LAYOUT) if is_layout_path(e.path)],
        release_repository=project,
    )
    declared = tree.artifacts.get(artifact)
    if declared is None:
        raise RegistrationError(f"{artifact}: {NOT_DECLARED}")
    model = declared.model
    assert isinstance(model, v1alpha1.Artifact)  # a file of artifacts/ is a declaration
    policy = tree.policy.model
    assert isinstance(policy, v1alpha1.Policy)
    if model.spec.source.repository != project:
        raise RegistrationError(f"{artifact}: {SEPARATE_SHAPE}")
    return Declared(tree=tree, declared=declared, model=model, policy=policy)


def public_attesters(policy: v1alpha1.Policy) -> list[IdentitySigner]:
    """The policy's attesters that are Sigstore identities of the public instance: the ones the
    evidence check leaves out of the set (``verify_candidate``). A ``publicKey`` attester, or
    one of GitHub's instance, is decided, not built (ADR-027 section 7): its bundle is refused
    as one that verifies as neither a builder's nor an attester's."""
    return [
        signer
        for signer in policy.spec.attesters.values()
        if isinstance(signer, IdentitySigner) and signer.sigstore == "public"
    ]


def checked_builders(policy: v1alpha1.Policy, names: list[str]) -> list[IdentitySigner]:
    """Step 3: the signers the policy names as the artifact's builders; a key, or an identity of
    GitHub's instance, is refused by name: decided, not built."""
    found: list[IdentitySigner] = []
    for name in names:
        builder = policy.spec.builders[name]
        if isinstance(builder, KeySigner):
            raise RegistrationError(f"builder {name} {KEY_BUILDER}")
        if builder.sigstore != "public":
            raise RegistrationError(f"builder {name} {GITHUB_BUILDER}")
        found.append(builder)
    return found


def index_commit(source: Registry, digest: str) -> str:
    """Step 4: the source commit the index at ``digest`` carries as its revision (L9)."""
    try:
        index = platform_manifests(source.manifest(digest))
    except EvidenceError as error:
        short = digest[:15]
        raise EvidenceError(
            [(f"{short}.index.{at}" if at else f"{short}.index", why) for at, why in error.problems]
        ) from None
    if not SOURCE_COMMIT.is_valid(index.revision):
        raise RefusedError("L9", L9_REVISION)
    return index.revision
