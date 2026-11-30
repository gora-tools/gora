"""``gora register ARTIFACT --digest DIGEST --dry-run``: the registration of a build, computed
and not written (release-model section 11; ADR-018 sections 4 and 7, ADR-023 section 2, ADR-024
section 1, ADR-026 section 9, ADR-027 sections 1, 4, 6 and 7).

The one implementation the CLI calls and the API will, with the sequencing in one place
(ADR-008). Registration's write is permanent, since an rc tag never moves (L10), so it is built
in two: this is the dry run, which computes the whole registration, the version, the tag and its
message, and writes nothing: no tag, no registry write, no journal, no Slack post. The write is
decided, not built.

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
4. The index at ``digest`` is read through the registry of the declaration's image. Its revision
   annotation is the commit being registered; one that is missing or is not a source commit is
   refused by L9.
5. L1, L5: the commit is the head or a first-parent commit of it.
6. The newest registered candidate is found as ``gora changes`` finds it (``candidacy``).
7. ADR-024 section 1: when the commit is that candidate's own commit, the digest its tag records
   is the one asked about and the answer is that registration, outcome ``present``, with no
   evidence check (ADR-018 section 7: the step is a no-op), or it is another digest, which L10
   refuses.
8. Otherwise ``candidates.candidate`` judges the commit, and its ``RefusedError`` (L8, L10, L11)
   is the answer: so is a commit older than the newest registered candidate (L10), and so is a
   computed version whose tag the host already holds (L10, ADR-024 section 1).
9. ``verify_candidate`` checks the full evidence set; its ``EvidenceError`` is the answer.
10. The rc tag's message is computed, with the policy digest of the two documents as loaded
    (ADR-026 section 15). The answer is outcome ``create``.

The registry is a factory from an image to a ``Registry`` and the verifier a ``BundleVerifier``,
so the CLI passes the adapters and a test its fakes. A caller's error, a value outside its
grammar, is a ``ValueError``; the CLI checks every value before it calls.
"""

import os
from collections.abc import Callable
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from gora.adapters.git import GitRepository
from gora.domain.evidence.index import REVISION, platform_manifests
from gora.domain.evidence.provenance import BuildLevel, EvidenceError
from gora.domain.release.candidates import L10_OLDER, RefusedError
from gora.domain.release.identifiers import DIGEST, NAME, SOURCE_COMMIT
from gora.domain.release.tags import (
    MAX_TAG_NAME,
    NOT_A_VERSION_TAG,
    is_version_tag,
    rc_tag,
    rc_tag_message,
)
from gora.domain.release_repository import v1alpha1
from gora.domain.release_repository.canonical import policy_digest
from gora.domain.release_repository.tree import is_layout_path, load_tree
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
from gora.services.registry import Registry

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

CREATE: Literal["create"] = "create"
PRESENT: Literal["present"] = "present"


class RegistrationError(Exception):
    """The service refuses: the separate shape, an artifact that is not declared, a builder that
    is decided and not built, a newest rc tag that cannot be used, or an image no adapter reads.
    The reason names the condition and holds no value of the caller's."""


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
    """The registration of a build, computed and not written: the body of ``--output json``,
    which the API's ``POST /v1/projects/{p}/artifacts/{a}/candidates`` with ``validate_only``
    will serve (ADR-023 section 4). Its schema is ``contracts/schemas/api/v1/register.json``."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    project: SourceRepository
    artifact: Name
    digest: Digest
    commit: SourceCommit
    version: RcVersion
    tag: TagName
    outcome: Literal["create", "present"]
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
) -> Registration:
    """The registration of the build of ``artifact`` at ``digest``, for the project ``project``,
    which is also its source: ``host`` is its code host, ``root`` its full local clone and
    ``git`` the absolute name of the git to run. ``head`` is the head of ``main`` to judge at,
    a full object name the caller has, or None for the host's. Nothing is written."""
    for grammar, what, value in ((NAME, "artifact", artifact), (DIGEST, "digest", digest)):
        if not grammar.is_valid(value):
            raise ValueError(f"{what} {grammar.rule}")
    if head is not None and not SOURCE_COMMIT.is_valid(head):
        raise ValueError(f"head {SOURCE_COMMIT.rule}")
    clone = GitRepository(root, git=git)
    if head is None:
        head = host.branch_head(BRANCH)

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
    spec = model.spec
    if spec.source.repository != project:
        raise RegistrationError(f"{artifact}: {SEPARATE_SHAPE}")

    builders = _builders(policy, spec.builders)

    try:
        source = registry(spec.image)
    except ValueError as error:  # the declaration's image is on a registry GORA does not read
        raise RegistrationError(f"{artifact}: {error}") from None
    commit = _commit(source, digest)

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
        sbom_floor=policy.spec.evidence.sbom.min_version,
        registry=source,
        verifier=verifier,
    )

    message = rc_tag_message(
        found,
        artifact=artifact,
        image=spec.image,
        digest=digest,
        policy_digest=policy_digest(tree.policy.document, declared.document),
    )
    return Registration(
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


def _registered(newest: Newest) -> RegisteredCandidate:
    return RegisteredCandidate(version=str(newest.version), commit=newest.commit)


def _builders(policy: v1alpha1.Policy, names: list[str]) -> list[IdentitySigner]:
    """The signers the policy names as the artifact's builders; a key, or an identity of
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


def _commit(source: Registry, digest: str) -> str:
    """The source commit the index at ``digest`` carries as its revision (L9)."""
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
