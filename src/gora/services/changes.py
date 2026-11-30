"""``gora changes``: the artifacts a commit of ``main`` is a candidate of (release-model section
11; ADR-022 section 4, ADR-023 section 3, ADR-026 section 9).

The one implementation the CLI calls and the API will, with the sequencing in one place
(ADR-008). It reads and writes nothing else: the head of ``main`` the caller gives, else the
host's, and the tags from the code host, the release files and the history from a full local
clone, never fetched (ADR-006), and it opens the clone only after its first step.

Built for ``S == R``: the project, the release repository, is also the source repository of
every artifact the answer lists, so the head of its ``main`` is the head both are read at. A
source other than the project is the separate shape, decided and not built (ADR-026 section 9),
and is refused by name before anything is read.

In order:

1. A source other than the project is refused (``ChangesError``).
2. The clone is opened, and the head is the one the caller gives or, with none given, the head
   of ``main`` asked of the host; the commit asked about defaults to it.
3. L1, L5: the commit is the head or a first-parent commit of it, else ``RefusedError``. With the
   head given as the commit, as ``candidate.yml`` gives it, this check refuses nothing: L1 is
   held by the job ``guard`` of that workflow, which lets only ``refs/heads/main`` ask, and at
   registration by the builder's certificate (ADR-026 section 9).
4. The declarations at the head are loaded and checked as one tree (``InvalidReleaseTreeError``
   otherwise); the artifacts listed are those whose source is the source asked about.
5. Each artifact is judged by ``candidates.candidate``, against its newest registered candidate,
   the rc tag of the highest version the host holds under its tag prefix, or, while it has none,
   against the commit that declared it (``GitRepository.added_at``). A commit that is not its
   candidate leaves it out (L8, L10, L11 each mean "not a candidate here"); a newest rc tag that
   is not an annotated tag that records its candidate, or whose commit is off the first-parent
   chain of the head, is a refusal naming the artifact, and no older tag is used in its place.
   ``gora.services.candidacy`` reads the newest registered candidate, as ``gora register`` does.

No write, no journal: the command only reads (ADR-017). A caller's error, a value outside its
grammar, is a ``ValueError``; the CLI checks every value before it calls.
"""

import os

from pydantic import BaseModel, ConfigDict

from gora.adapters.git import GitRepository
from gora.domain.release.candidates import RefusedError
from gora.domain.release_repository import v1alpha1
from gora.domain.release_repository.tree import is_layout_path, load_tree
from gora.domain.release_repository.v1alpha1 import Name, RcVersion, SourceCommit, SourceRepository
from gora.services.candidacy import (
    LIGHTWEIGHT,
    SEPARATE_SHAPE,
    TAG_OFF_HEAD,
    CandidacyError,
    check_first_parent,
    standing,
)
from gora.services.code_host import CodeHost

# The reasons the service gives live in ``candidacy``, which ``gora register`` reads too; they
# are named here as they always were.
__all__ = ["LIGHTWEIGHT", "SEPARATE_SHAPE", "TAG_OFF_HEAD"]

BRANCH = "main"
# The paths of the release files, whose entries are read at the head: the policy, and the
# declarations, the states and the rejections.
LAYOUT = ("release-policy.yaml", "artifacts", "state", "rejections")


class ChangesError(Exception):
    """The service refuses: the separate shape, or a newest rc tag of an artifact that cannot be
    used. The reason names the condition and holds no value of the caller's."""


class _Result(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class RegisteredCandidate(_Result):
    version: RcVersion
    commit: SourceCommit


class ChangedArtifact(_Result):
    name: Name
    version: RcVersion
    registered: RegisteredCandidate | None


class Changes(_Result):
    """The artifacts a commit is a candidate of, in name order: the body of ``--output json``,
    which the API's ``GET /v1/projects/{p}/changes`` will serve (the route waits for the server's
    clones, ADR-006). Its schema is ``contracts/schemas/api/v1/changes.json``."""

    project: SourceRepository
    source: SourceRepository
    commit: SourceCommit
    artifacts: list[ChangedArtifact]


def changes(
    *,
    project: str,
    source: str,
    commit: str | None,
    head: str | None,
    host: CodeHost,
    root: str | os.PathLike[str],
    git: str,
) -> Changes:
    """The artifacts ``commit`` is a candidate of, for the project ``project`` whose artifacts
    are built from ``source``, which is the project: ``host`` is its code host, ``root`` its
    full local clone and ``git`` the absolute name of the git to run. ``commit`` is a full
    object name, or None for the head. ``head`` is the head of ``main`` to judge at: a full
    object name the caller has from the code host, with which the host is not asked for it, or
    None for the head of ``main`` as the host gives it. The tags are read from the host."""
    if source != project:
        raise ChangesError(SEPARATE_SHAPE)
    clone = GitRepository(root, git=git)
    if head is None:
        head = host.branch_head(BRANCH)
    commit = commit or head
    check_first_parent(clone, head, commit)
    entries = [
        entry
        for entry in clone.entries(head, LAYOUT)
        if is_layout_path(entry.path)  # whatever the clone's trees hold, the layout's only
    ]
    tree = load_tree(entries, release_repository=project)
    listed = []
    for name in sorted(tree.artifacts):
        model = tree.artifacts[name].model
        assert isinstance(model, v1alpha1.Artifact)  # a file of artifacts/ is a declaration
        if model.spec.source.repository != source:
            continue
        found = _changed(name, model, commit=commit, head=head, clone=clone, host=host)
        if found is not None:
            listed.append(found)
    return Changes(project=project, source=source, commit=commit, artifacts=listed)


def _changed(
    name: str,
    model: v1alpha1.Artifact,
    *,
    commit: str,
    head: str,
    clone: GitRepository,
    host: CodeHost,
) -> ChangedArtifact | None:
    """The artifact with its next version when ``commit`` is its candidate, else None."""
    try:
        state = standing(name, model, commit=commit, head=head, clone=clone, host=host)
    except CandidacyError as error:
        raise ChangesError(f"{name}: {error}") from None
    try:
        found = state.judge(commit)
    except RefusedError:
        return None
    newest = state.newest
    registered = (
        None
        if newest is None
        else RegisteredCandidate(version=str(newest.version), commit=newest.commit)
    )
    return ChangedArtifact(name=name, version=str(found.version), registered=registered)
