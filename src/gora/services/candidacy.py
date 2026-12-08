"""An artifact's newest registered candidate, and the history a commit is judged against
(ADR-024 section 1, ADR-026 section 9; L1, L8, L10, L11 of release-model section 10).

The one place that joins the code host's tags, the clone's history and ``candidates.candidate``,
which ``gora changes`` and ``gora register`` both call (ADR-008), so that both read the newest
registered candidate in one way:

- the newest registered candidate is the rc tag of the highest version the host holds under the
  artifact's tag prefix (``tags.newest_rc_tag``), which must be an annotated tag that records its
  candidate (``tags.recorded``) and whose commit is a first-parent commit of the head; no older
  tag is used in its place;
- with no rc tag, the first candidate is judged against the commit that declared the artifact
  (``GitHistory.added_at``).

Reads only: the host's tags and the clone. A newest rc tag that cannot be used is a
``CandidacyError`` whose reason names the condition and holds no value.
"""

from dataclasses import dataclass

from gora.domain.release.candidates import (
    Candidate,
    Commit,
    Declaration,
    RefusedError,
    Registered,
    candidate,
)
from gora.domain.release.tags import RecordError, newest_rc_tag, recorded
from gora.domain.release.versions import Version
from gora.domain.release_repository import v1alpha1
from gora.services.ports.code_host import CodeHost
from gora.services.ports.git_history import GitHistory, NotFirstParentError

SEPARATE_SHAPE = (
    "the source repository is not the release repository: a source other than the project "
    "is decided and not built (ADR-026 section 9)"
)
L1_NOT_FIRST_PARENT = "the commit is not a first-parent commit of the head"
LIGHTWEIGHT = (
    "the newest rc tag is lightweight: GORA records a candidate in an annotated tag, and "
    "uses no older tag in its place"
)
TAG_OFF_HEAD = (
    "the commit of the newest rc tag is not a first-parent commit of the head, and no older tag "
    "is used in its place"
)


class CandidacyError(Exception):
    """The newest rc tag of an artifact cannot be used. The reason names the condition."""


@dataclass(frozen=True)
class Newest:
    """The newest registered candidate of an artifact, as its rc tag records it."""

    tag: str  # the name of the tag
    commit: str  # the commit it names
    version: Version
    digest: str  # the digest its trailer records
    message: str  # the text of its annotation


@dataclass(frozen=True)
class Standing:
    """What a commit of the head's history is judged against: the declaration, the newest
    registered candidate (None while there is none), the history after it and, once there is
    one, the paths in which the commit differs from it."""

    declaration: Declaration
    newest: Newest | None
    history: tuple[Commit, ...]
    differ: frozenset[bytes] | None

    def judge(self, commit: str) -> Candidate:
        """The candidate ``commit`` is, or the ``RefusedError`` of the law that refuses it."""
        registered = (
            None if self.newest is None else Registered(self.newest.commit, self.newest.version)
        )
        return candidate(
            self.declaration, self.history, commit, registered=registered, differ=self.differ
        )


def check_first_parent(clone: GitHistory, head: str, commit: str) -> None:
    """L1, L5: ``commit`` is the head or a first-parent commit of it, else ``RefusedError``."""
    try:
        clone.first_parent(head, after=commit)
    except NotFirstParentError:
        raise RefusedError("L1", L1_NOT_FIRST_PARENT) from None


def precedes_newest(clone: GitHistory, newest: Newest, commit: str) -> bool:
    """Whether ``commit`` comes before the newest registered candidate's commit on the chain.

    Both are first-parent commits of the head, so a commit that is not a first-parent commit of
    the candidate's comes after it; the candidate's own commit does not come before itself."""
    try:
        clone.first_parent(newest.commit, after=commit)
    except NotFirstParentError:
        return False
    return newest.commit != commit


def standing(
    name: str,
    model: v1alpha1.Artifact,
    *,
    commit: str,
    head: str,
    clone: GitHistory,
    host: CodeHost,
) -> Standing:
    """What ``commit`` is judged against for the artifact ``name``, whose declaration is
    ``model``, at ``head``: the host's tags under its prefix and the clone's history."""
    spec = model.spec
    prefix = spec.source.tag_prefix
    declaration = Declaration(
        tuple(spec.source.inputs),
        Version.parse(spec.initial_version),
        spec.stable,
        in_release_repository=True,
    )
    tag_name = newest_rc_tag(host.tag_names(prefix), artifact=name, tag_prefix=prefix)
    if tag_name is None:
        # The first candidate: judged against the commit that declared the artifact.
        boundary = clone.added_at(head, f"artifacts/{name}/artifact.yaml")
        history = clone.first_parent(head, after=boundary)
        return Standing(declaration, None, history, None)
    tag = host.tag(tag_name)
    if tag.message is None:
        raise CandidacyError(LIGHTWEIGHT)
    try:
        record = recorded(tag_name, tag.message, artifact=name, tag_prefix=prefix)
    except RecordError as error:
        raise CandidacyError(error.reason) from None
    try:
        since = clone.first_parent(head, after=tag.commit)
    except NotFirstParentError:
        raise CandidacyError(TAG_OFF_HEAD) from None
    newest = Newest(tag_name, tag.commit, record.version, record.digest, tag.message)
    history = (clone.commit(tag.commit), *since)
    return Standing(declaration, newest, history, clone.differ(tag.commit, commit))
