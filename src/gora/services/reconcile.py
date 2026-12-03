"""``gora reconcile``: one run of the stage loop, for the first stage (release-model sections 4 and
11; ADR-023 sections 6 and 8, ADR-024 sections 3 and 4, ADR-026 sections 6 and 8; L12, L14, L15,
L16, L24).

The one implementation the CLI calls and the API will (ADR-008). The loop is level-triggered: each
run computes what to do from Git, the code host and the registry and keeps no state of its own. It
acts in the first stage of the policy only; for every later stage it reports ``not-built``, since
reading "verified" is not built. It writes only through ``PromotionHost``, GORA's App on the host
(L22), and with ``dry_run`` it writes nothing. It has no merge: it opens the pull request, posts its
status ``gora`` and enables the host's auto-merge, which merges (L15).

For each declared artifact and each stage of the policy, in the policy's order, a pair has one
outcome: ``opened``, ``recomputed``, ``current``, ``in-sync``, ``verifying``, ``blocked`` or
``not-built``. For the first stage and an artifact, each step only after the one before:

1. The rules of ``main`` are read once per run. A ``merge_queue`` rule blocks every pair: the
   merge-queue mode is not built (ADR-023 section 12).
2. Any rejection of the artifact blocks it: reading rejections is not built, and the loop stops
   rather than promote past one.
3. The candidate. Into an ``auto`` stage the newest eligible candidate newer than what the stage
   holds, tried newest first: one whose rc tag does not read or whose evidence does not pass (step
   7) is skipped while it is not eligible, so an older eligible one is taken, and with none
   eligible the pair is blocked; a check that cannot complete tries no older candidate. Into an
   ``approval`` stage the oldest registered candidate newer than what the stage holds (L24), and
   while it is not eligible the stage is blocked. None newer than the stage holds is ``in-sync``.
   What the stage holds is its state file at the head of ``main``.
4. The holding (ADR-024 section 4: one version at a time). With no promotion pull request open for
   the pair, the version the stage holds must have finished its verifications, read from the
   commit statuses on the setting commit alone, the commit of ``main`` that last changed the
   state file, each verification's result the union of its counted statuses
   (``gora.domain.release.holding``), under the policy at that commit. A holding that has not
   finished is ``verifying``: nothing is read of any candidate's tag or evidence and nothing is
   written. A stage that holds nothing is finished. An open pull request is kept as step 6 says,
   and its pair reads no holding. Each holding read is one event ``holding`` in the journal.
5. The approval guard. The rules of ``main`` must require the status ``gora`` bound to GORA's App
   (``app_id``), or nothing is opened into an ``approval`` stage: auto-merge would merge it on the
   other checks alone.
6. An open pull request is kept (L14): its promotion is the one its branch's state file names,
   whatever newer candidate exists. With none open, a newest closed, unmerged pull request that
   promoted the same version and digest was closed by a person, and blocks, unless its head
   carries GORA's own ``failure``.
7. Eligibility, by the code ``gora summary`` runs (``check_evidence``): the digest's evidence is
   checked again and the policy's attester's verification summary found. No summary signed for
   this policy digest and level, or evidence that fails, blocks the pair and writes no commit; an
   open pull request has GORA's status ``failure`` posted on its head and is closed, so
   auto-merge cannot merge it. A check that cannot complete (a registry, the host) is an error,
   and nothing is opened or closed.
8. The commit, through the Git Data API: a tree on the tree of the head of ``main`` with the one
   state file, a commit with the one parent that head and no author, committer or signature, then
   the branch created or force-updated. A commit the host does not verify is a problem, after its
   result is in the journal, and the branch is not moved.
9. An open pull request is current when its branch is one commit ahead of ``main`` and none behind,
   changes the state file alone, and holds GORA's verified commit with the content step 8 would
   write, ``evidence.time`` aside. Otherwise it is recomputed on the new head.
10. A new pull request is opened with the title and the body of ``gora.domain.release.promotion``;
    GORA's status is posted ``pending``, auto-merge is enabled with the squash headline and the
    trailer alone as the squash body, and read back: anything but exactly those three values is a
    problem and the status is not turned green. Then it is posted ``success``. A recomputed or
    current pull request has auto-merge enabled again and read back, and the status posted again,
    since the host deletes statuses by age.
11. Slack: ``promotion_pr`` when a pull request is opened, never on a recomputation. A failed
    post is a warning and changes no exit code (ADR-015).

A merge check, when the caller names the commit of ``main`` that was pushed: a commit whose
message carries ``Gora-promotion`` trailers must change exactly the state file of each trailer,
each naming the trailer's version and digest, have the squash subject and a body that is the
trailers alone, and then ``promoted`` is posted; a commit that changes ``state/`` or
``rejections/`` and carries no trailer is a change outside a GORA pull request (L16). Its result is
in the journal, and a problem fails the run after the pass.

A run started by a status event acts only for a context ``<stage>/<artifact>/<name>`` that the
policy names as a verification of the stage for the artifact, and never for ``gora``: GORA's own
status is posted with the token that starts workflows, so a run it started must do nothing.

The registry is a factory from an image to a ``Registry`` and the verifier a ``BundleVerifier``, so
the CLI passes the adapters and a test its fakes. A caller's error is a ``ValueError`` before any
read.
"""

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from gora.adapters.git import GitRepository
from gora.adapters.github import (
    AutoMerge,
    BranchRules,
    ClosedPullRequest,
    Comparison,
    CreatedCommit,
    PullRequest,
    Status,
)
from gora.adapters.slack import SlackError
from gora.audit.logger import AuditLogger
from gora.domain.evidence.provenance import EvidenceError
from gora.domain.release import holding, promotion
from gora.domain.release.candidates import RefusedError
from gora.domain.release.identifiers import RC_VERSION, SOURCE_COMMIT, VERSION
from gora.domain.release.promotion import Promotion, TrailerError
from gora.domain.release.tags import RecordError, recorded
from gora.domain.release.versions import Version
from gora.domain.release_repository import files, v1alpha1
from gora.domain.release_repository.files import InvalidReleaseFileError
from gora.domain.release_repository.tree import (
    InvalidReleaseTreeError,
    ReleaseTree,
    is_layout_path,
    load_tree,
)
from gora.services.candidacy import SEPARATE_SHAPE, check_first_parent
from gora.services.changes import BRANCH, LAYOUT
from gora.services.code_host import CodeHost
from gora.services.evidence import BundleVerifier
from gora.services.notifier import Notifier
from gora.services.registration import Declared, RegistrationError
from gora.services.registry import Registry
from gora.services.summary import SummaryError, check_evidence

MERGE_QUEUE = "the merge-queue mode is not built (ADR-023 section 12): the host has a merge queue"
REJECTED = "the artifact has a rejection: reading rejections is not built, so the loop stops"
NOT_BUILT = "the stage after the first is not built: reading verified is decided, not built"
NO_REQUIRED_STATUS = (
    "the host does not require GORA's status gora from GORA's App on main: an approval stage is "
    "opened only once it does (L16)"
)
NO_APP_ID = (
    "GORA_GITHUB_APP_ID is not set: GORA's App is unknown, so an approval stage is not opened"
)
NO_ELIGIBLE = "no offered version is eligible: "
SETTING_TREE_UNREADABLE = (
    "the release files at the commit that set the stage's entry do not hold: the holding is "
    "not read"
)
NOT_DECLARED_AT_SETTING = (
    "the policy at the commit that set the stage's entry names no such stage, or the artifact is "
    "not declared there: the holding is not read"
)
PERSON_CLOSED = "a person closed the pull request of this promotion, and the loop does not open it"
NO_VSA = (
    "no verification summary is signed for this policy digest and level: the evidence is not "
    "attested"
)
UNREADABLE_BRANCH = (
    "the branch of the open pull request holds no state file GORA reads: it is left as it is"
)
NOT_REGISTERED = "the promotion of the open pull request is not a registered candidate"
LIGHTWEIGHT = "the rc tag is lightweight: GORA records a candidate in an annotated tag"
NOT_FIRST_PARENT = "the commit of the rc tag is not a first-parent commit of the head of main"
NOT_THE_TAG_COMMIT = "the index's revision is not the commit of the candidate's rc tag"
UNVERIFIED = "the host does not verify the commit it made, so the branch is not moved"
OUTSIDE_GORA = "the state changed outside a GORA pull request (L16)"
IGNORED: Literal["ignored"] = "ignored"
RECONCILED: Literal["reconciled"] = "reconciled"
CLOSED_FOR_EVIDENCE = "the evidence of the promotion no longer passes"
CLOSED_FOR_ATTEST = "no verification summary is signed for this check"
STATUS_DESCRIPTION = {
    "pending": "GORA is preparing this promotion",
    "success": "this promotion is eligible",
    "failure": "this promotion is no longer eligible",
}

# What the first stage's promotion reads: a verification of a stage is a commit status
# ``<stage>/<artifact>/<name>`` (ADR-024 section 3).
_PRINTABLE = re.compile(r"[\x20-\x7e]*")
MAX_CONTEXT = 255


class PromotionHost(Protocol):
    """What the loop needs of the code host beyond ``CodeHost``: its own reads and its writes.

    The contract every adapter keeps: no merge operation (L15), writes only on ``gora/`` branches,
    pull requests, statuses and auto-merge, and each write audited. A caller's mistake is a
    ``ValueError`` before any request; everything the host answers is checked against what was
    asked.
    """

    def branch_rules(self, branch: str) -> BranchRules: ...
    def commit_tree(self, commit: str) -> str: ...
    def compare(self, base: str, head: str) -> Comparison: ...
    def file_at(self, path: str, ref: str) -> str: ...
    def commit_statuses(self, commit: str, *, complete: bool = False) -> tuple[Status, ...]: ...
    def find_open_pull_request(self, head: str) -> PullRequest | None: ...
    def get_pull_request_status(self, number: int) -> PullRequest: ...
    def closed_pull_request(self, head: str) -> ClosedPullRequest | None: ...
    def auto_merge(self, pull_request: PullRequest) -> AutoMerge | None: ...
    def create_tree(self, base_tree: str, path: str, content: str) -> str: ...
    def create_commit(self, message: str, tree: str, parent: str) -> CreatedCommit: ...
    def write_branch(self, name: str, sha: str) -> Literal["created", "updated", "present"]: ...
    def create_pull_request(self, head: str, base: str, title: str, body: str) -> PullRequest: ...
    def post_status(
        self, commit: str, state: Literal["pending", "success", "failure"], description: str
    ) -> None: ...
    def enable_auto_merge(self, pull_request: PullRequest, headline: str, body: str) -> None: ...
    def close_pull_request(self, number: int, reason: str) -> Literal["closed", "present"]: ...


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class PullRef(_Model):
    number: int
    url: str


class Pair(_Model):
    """The outcome of one artifact in one stage of the policy."""

    stage: str
    artifact: str
    outcome: Literal[
        "opened", "recomputed", "current", "in-sync", "verifying", "blocked", "not-built"
    ]
    version: str | None = None
    digest: str | None = None
    pull_request: PullRef | None = None
    reason: str | None = None
    # The commit GORA made for the promotion, and the host's verification of it: what the job
    # summary shows of step 8.
    commit: str | None = None
    signature: str | None = None


class MergedPromotion(_Model):
    stage: str
    artifact: str
    version: str
    digest: str


class Merged(_Model):
    """The result of the merge check of a commit of ``main``: ``promotion`` when its trailers and
    its change agree, ``none`` when it is no promotion and changes no state, ``refused`` when a
    problem was found."""

    commit: str
    outcome: Literal["promotion", "none", "refused"]
    promotions: tuple[MergedPromotion, ...] = ()


class Reconciliation(_Model):
    """The answer of a run: the body of ``--output json``. ``outcome`` is ``reconciled``, or
    ``ignored`` for a status event that is not a verification of a stage. ``problems``,
    ``warnings`` and ``posted`` are what the command shows on its streams, never in the body."""

    outcome: Literal["reconciled", "ignored"]
    head: str | None
    merged: Merged | None
    pairs: tuple[Pair, ...]
    problems: tuple[str, ...] = Field(default=(), exclude=True)
    warnings: tuple[str, ...] = Field(default=(), exclude=True)
    posted: tuple[str, ...] = Field(default=(), exclude=True)


class _StopError(Exception):
    """A pair that cannot go on: ``reason`` is why, and the pair is blocked."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _IneligibleError(_StopError):
    """The promotion's evidence does not pass: an open pull request of it is closed."""

    def __init__(self, reason: str, closed_for: str) -> None:
        super().__init__(reason)
        self.closed_for = closed_for


@dataclass(frozen=True)
class _Candidate:
    version: str
    commit: str
    digest: str


@dataclass
class _Run:
    project: str
    tree: ReleaseTree
    policy: v1alpha1.Policy
    clone: GitRepository
    host: CodeHost
    promotions: PromotionHost
    registry: Callable[[str], Registry]
    verifier: BundleVerifier
    clock: Callable[[], datetime]
    notifier: Notifier | None
    audit: AuditLogger
    written_by: str
    app_id: int | None
    dry_run: bool
    main_head: str
    rules: BranchRules
    problems: list[str]
    warnings: list[str]
    posted: list[str]


def ignored_context(context: str) -> bool:
    """Whether a status context is GORA's own, ``gora``: a run it started does nothing, and is
    answered before anything is read."""
    return context == promotion.STATUS_CONTEXT


def check_context(context: str) -> None:
    """``ValueError`` (value-free) unless ``context`` is printable ASCII of 1 to 255 bytes."""
    if not (context and len(context) <= MAX_CONTEXT and _PRINTABLE.fullmatch(context)):
        raise ValueError(f"a status context is printable ASCII of 1 to {MAX_CONTEXT} bytes")


def reconcile(
    *,
    project: str,
    head: str | None,
    status_context: str | None,
    dry_run: bool,
    host: CodeHost,
    promotions: PromotionHost,
    root: str | os.PathLike[str],
    git: str,
    registry: Callable[[str], Registry],
    verifier: BundleVerifier,
    clock: Callable[[], datetime],
    audit: AuditLogger,
    written_by: str,
    app_id: int | None = None,
    notifier: Notifier | None = None,
) -> Reconciliation:
    """One run of the stage loop for the project ``project``, which is also its source: ``host`` is
    its code host, ``promotions`` the adapter that reads and writes its promotions, ``root`` its
    full local clone and ``git`` the absolute name of the git to run.

    ``head`` is the commit of ``main`` whose merge is checked, a full object name the caller has
    (in CI, the pushed commit), or None; the release files are read at the host's head of ``main``
    either way. ``status_context`` is the context of the status event that started the run, or
    None. ``written_by`` is GORA's version, written into each state file. ``app_id`` is GORA's
    App's id on the host, for the approval guard. With ``dry_run`` nothing is written.
    """
    if head is not None and not SOURCE_COMMIT.is_valid(head):
        raise ValueError(f"head {SOURCE_COMMIT.rule}")
    if status_context is not None:
        check_context(status_context)
        if ignored_context(status_context):
            return _ignored()
    if not VERSION.is_valid(written_by):
        raise ValueError(f"written by {VERSION.rule}")
    clone = GitRepository(root, git=git)
    main_head = host.branch_head(BRANCH)
    tree = load_tree(
        [e for e in clone.entries(main_head, LAYOUT) if is_layout_path(e.path)],
        release_repository=project,
    )
    policy = tree.policy.model
    assert isinstance(policy, v1alpha1.Policy)
    if status_context is not None and not _is_verification(tree, policy, status_context):
        return _ignored()

    run = _Run(
        project=project,
        tree=tree,
        policy=policy,
        clone=clone,
        host=host,
        promotions=promotions,
        registry=registry,
        verifier=verifier,
        clock=clock,
        notifier=notifier,
        audit=audit,
        written_by=written_by,
        app_id=app_id,
        dry_run=dry_run,
        main_head=main_head,
        rules=BranchRules(merge_queue=False, required_status_checks=()),
        problems=[],
        warnings=[],
        posted=[],
    )
    merged = None if head is None else _merge_check(run, head)
    run.rules = promotions.branch_rules(BRANCH)

    pairs: list[Pair] = []
    for artifact in sorted(tree.artifacts):
        for index, stage in enumerate(policy.spec.stages):
            if index > 0:
                pairs.append(
                    Pair(stage=stage.name, artifact=artifact, outcome="not-built", reason=NOT_BUILT)
                )
            else:
                pairs.append(_pair(run, artifact, stage))
    return Reconciliation(
        outcome=RECONCILED,
        head=main_head,
        merged=merged,
        pairs=tuple(pairs),
        problems=tuple(run.problems),
        warnings=tuple(run.warnings),
        posted=tuple(run.posted),
    )


def _ignored() -> Reconciliation:
    return Reconciliation(outcome=IGNORED, head=None, merged=None, pairs=())


def _is_verification(tree: ReleaseTree, policy: v1alpha1.Policy, context: str) -> bool:
    """Whether ``context`` is ``<stage>/<artifact>/<name>``, for a stage of the policy, a declared
    artifact and a verification in that stage's effective ``verify`` (ADR-024 section 3)."""
    parts = context.split("/")
    if len(parts) != 3:
        return False
    stage, artifact, name = parts
    if artifact not in tree.artifacts or stage not in {s.name for s in policy.spec.stages}:
        return False
    return name in tree.stage_for(stage, artifact).verify


# --- one pair ----------------------------------------------------------------------------------


def _pair(run: _Run, artifact: str, stage: v1alpha1.Stage) -> Pair:
    try:
        return _promote(run, artifact, stage)
    except _StopError as stop:
        return Pair(stage=stage.name, artifact=artifact, outcome="blocked", reason=stop.reason)


def _promote(run: _Run, artifact: str, stage: v1alpha1.Stage) -> Pair:
    name = stage.name
    declared = run.tree.artifacts[artifact]
    model = declared.model
    assert isinstance(model, v1alpha1.Artifact)
    if model.spec.source.repository != run.project:
        raise _StopError(SEPARATE_SHAPE)
    if run.rules.merge_queue:
        raise _StopError(MERGE_QUEUE)
    if any(rejected == artifact for rejected, _ in run.tree.rejections):
        raise _StopError(REJECTED)

    held = _held(run.tree, name, artifact)
    candidates = _candidates(run, model)
    offered = sorted(v for v in candidates if held is None or v > held)
    if not offered:
        return Pair(stage=name, artifact=artifact, outcome="in-sync")

    branch = promotion.branch(name, artifact)
    found = run.promotions.find_open_pull_request(branch)
    if found is None and held is not None:
        # One version at a time (step 4): before any candidate's tag or evidence is read.
        unfinished = _unfinished_holding(run, name, artifact, held)
        if unfinished is not None:
            return Pair(stage=name, artifact=artifact, outcome="verifying", reason=unfinished)

    approval = stage.gate == "approval"
    chosen: _Candidate | None = None
    if approval:
        # The oldest offered version, whether or not it is eligible (L24).
        chosen = _read_tag(run, artifact, model, candidates[offered[0]])
        _approval_guard(run)

    if found is not None:
        # An open pull request is kept (L14): its promotion is the one its branch names, and no
        # other candidate's tag or evidence is read.
        state = _branch_state(run, name, artifact, branch)
        try:
            chosen = _registered(run, artifact, model, state.spec.version, state.spec.digest)
            wanted = Promotion(name, artifact, chosen.version, chosen.digest)
            content = _eligible(run, artifact, model, declared, wanted, chosen)
        except _IneligibleError as stop:
            _close(run, found, stop.closed_for)
            raise
    elif approval:
        assert chosen is not None
        _not_closed_by_a_person(run, branch, name, artifact, chosen)
        wanted = Promotion(name, artifact, chosen.version, chosen.digest)
        content = _eligible(run, artifact, model, declared, wanted, chosen)
    else:
        chosen, content = _newest_eligible(
            run, name, artifact, model, declared, [candidates[v] for v in reversed(offered)]
        )
        _not_closed_by_a_person(run, branch, name, artifact, chosen)
        wanted = Promotion(name, artifact, chosen.version, chosen.digest)

    if found is not None and _current(run, wanted, found, branch, content):
        return _finish(run, model, wanted, "current", found, found.head_sha, "verified")
    return _write(run, model, wanted, content, branch, found)


def _held(tree: ReleaseTree, stage: str, artifact: str) -> Version | None:
    """The version the stage holds for the artifact, from its state file at the head of ``main``."""
    state = tree.states.get((stage, artifact))
    if state is None:
        return None
    model = state.model
    assert isinstance(model, v1alpha1.StageState)
    return Version.parse(model.spec.version)


def _setting_commit(run: _Run, stage: str, artifact: str) -> str:
    """The commit of ``main`` that set the entry the stage holds: the newest first-parent commit of
    the head at which the state file differs from its first parent's, or is added. On ``main``,
    which is linear, it is the commit ``git log -1 -- <file>`` names, as ``verify.yml`` reads it;
    nothing of its message is checked here (``merge_check`` reads that, L16)."""
    path = promotion.state_path(stage, artifact)
    added = run.clone.added_at(run.main_head, path)
    wanted = path.encode("utf-8")
    for commit in reversed(run.clone.first_parent(run.main_head, after=added)):
        if wanted in commit.changed:
            return commit.sha
    return added


def _unfinished_holding(run: _Run, stage: str, artifact: str, held: Version) -> str | None:
    """Step 4: None when the version ``stage`` holds has finished its verifications, else the
    reason it has not. The statuses of the setting commit are read once, under the policy at that
    commit (its verifications and its reporters); the answer is in the journal either way."""
    commit = _setting_commit(run, stage, artifact)
    try:
        tree = load_tree(
            [e for e in run.clone.entries(commit, LAYOUT) if is_layout_path(e.path)],
            release_repository=run.project,
        )
    except InvalidReleaseTreeError:
        raise _StopError(SETTING_TREE_UNREADABLE) from None
    policy = tree.policy.model
    assert isinstance(policy, v1alpha1.Policy)
    try:
        verify = tree.stage_for(stage, artifact).verify
    except KeyError:
        raise _StopError(NOT_DECLARED_AT_SETTING) from None
    counted = [
        holding.CommitStatus(context=s.context, state=s.state, creator=s.creator)
        for s in run.promotions.commit_statuses(commit, complete=True)
    ]
    read = holding.read(
        stage=stage,
        artifact=artifact,
        verify=verify,
        reporters=policy.spec.reporters,
        statuses=counted,
    )
    # Whatever ``dry_run`` is, as the merge check's event: a read of the host, kept in the journal.
    record_holding(
        run.audit, stage=stage, artifact=artifact, version=str(held), commit=commit, read=read
    )
    if read.finished:
        return None
    return (
        f"the version {stage} holds, {held}, has not finished its verifications: {read.describe()}"
    )


def record_holding(
    audit: AuditLogger,
    *,
    stage: str,
    artifact: str,
    version: str,
    commit: str,
    read: holding.Holding,
) -> None:
    """The journal's event for one holding read: the stage, the artifact, the version it holds,
    the setting commit whose statuses were read, each verification's result, and whether the
    holding is finished and verified."""
    audit.record(
        "holding",
        stage=stage,
        artifact=artifact,
        version=version,
        commit=commit,
        results=[{"verification": name, "result": result} for name, result in read.results],
        finished=read.finished,
        verified=read.verified,
    )


def _candidates(run: _Run, model: v1alpha1.Artifact) -> dict[Version, str]:
    """The rc tags the host holds for the artifact, by version."""
    prefix = model.spec.source.tag_prefix
    found: dict[Version, str] = {}
    for tag in run.host.tag_names(prefix):
        text = tag.removeprefix(f"{prefix}v")
        if text != tag and RC_VERSION.is_valid(text):
            found[Version.parse(text)] = tag
    return found


def _newest_eligible(
    run: _Run,
    stage: str,
    artifact: str,
    model: v1alpha1.Artifact,
    declared: files.ReleaseFile,
    tags: list[str],
) -> tuple[_Candidate, str]:
    """Into an ``auto`` stage, the newest eligible candidate and the content of its state file:
    ``tags`` are the offered rc tags, newest first, each read and checked at most once, and the
    first that reads and passes is taken. One that does not is skipped while it is not eligible;
    with none eligible the pair is blocked for the reason of the newest. An error that is not the
    candidate's own propagates, so no older candidate is tried (§4: a check that cannot complete
    is not a failure)."""
    first: _StopError | None = None
    for tag in tags:
        try:
            chosen = _read_tag(run, artifact, model, tag)
            wanted = Promotion(stage, artifact, chosen.version, chosen.digest)
            content = _eligible(run, artifact, model, declared, wanted, chosen)
        except _StopError as stop:
            if first is None:
                first = stop
            continue
        return chosen, content
    assert first is not None
    raise _StopError(f"{NO_ELIGIBLE}{first.reason}")


def _registered(
    run: _Run, artifact: str, model: v1alpha1.Artifact, version: str, digest: str
) -> _Candidate:
    """The registered candidate of ``version`` whose rc tag records ``digest``, or a stop."""
    prefix = model.spec.source.tag_prefix
    if not RC_VERSION.is_valid(version):
        raise _IneligibleError(NOT_REGISTERED, CLOSED_FOR_EVIDENCE)
    name = f"{prefix}v{version}"
    if name not in run.host.tag_names(prefix):
        raise _IneligibleError(NOT_REGISTERED, CLOSED_FOR_EVIDENCE)
    candidate = _read_tag(run, artifact, model, name)
    if candidate.digest != digest:
        raise _IneligibleError(NOT_REGISTERED, CLOSED_FOR_EVIDENCE)
    return candidate


def _read_tag(run: _Run, artifact: str, model: v1alpha1.Artifact, name: str) -> _Candidate:
    prefix = model.spec.source.tag_prefix
    tag = run.host.tag(name)
    if tag.message is None:
        raise _StopError(LIGHTWEIGHT)
    try:
        record = recorded(name, tag.message, artifact=artifact, tag_prefix=prefix)
    except RecordError as error:
        raise _StopError(f"the rc tag {error.reason}") from None
    try:
        check_first_parent(run.clone, run.main_head, tag.commit)
    except RefusedError:
        raise _StopError(NOT_FIRST_PARENT) from None
    return _Candidate(str(record.version), tag.commit, record.digest)


def _approval_guard(run: _Run) -> None:
    """An approval stage is opened only while the host requires GORA's status, from GORA's App."""
    if run.app_id is None:
        raise _StopError(NO_APP_ID)
    bound = any(
        check.context == promotion.STATUS_CONTEXT and check.integration_id == run.app_id
        for check in run.rules.required_status_checks
    )
    if not bound:
        raise _StopError(NO_REQUIRED_STATUS)


def _branch_state(run: _Run, stage: str, artifact: str, branch: str) -> v1alpha1.StageState:
    """The state file the open pull request's branch holds, which names its promotion."""
    path = promotion.state_path(stage, artifact)
    text = run.promotions.file_at(path, branch)
    try:
        found = files.parse(path, text.encode("utf-8"))
    except InvalidReleaseFileError:
        raise _StopError(UNREADABLE_BRANCH) from None
    model = found.model
    if not isinstance(model, v1alpha1.StageState):
        raise _StopError(UNREADABLE_BRANCH)
    return model


def _not_closed_by_a_person(
    run: _Run, branch: str, stage: str, artifact: str, chosen: _Candidate
) -> None:
    """With no pull request open, the newest closed one that promoted the same version and digest
    was closed by a person, unless GORA closed it (its head carries GORA's ``failure``)."""
    closed = run.promotions.closed_pull_request(branch)
    if closed is None or closed.merged:
        return
    try:
        named = promotion.read(closed.body)
    except TrailerError:
        return
    same = Promotion(stage, artifact, chosen.version, chosen.digest)
    if same not in named:
        return
    for status in run.promotions.commit_statuses(closed.head_sha):
        if status.context == promotion.STATUS_CONTEXT:
            if status.state == "failure":
                return
            break
    raise _StopError(PERSON_CLOSED)


def _eligible(
    run: _Run,
    artifact: str,
    model: v1alpha1.Artifact,
    declared: files.ReleaseFile,
    wanted: Promotion,
    chosen: _Candidate,
) -> str:
    """Step 7: the evidence of the digest checked again by the code ``gora summary`` runs, and the
    content of the state file the promotion writes. ``_IneligibleError`` when the check refuses, or
    finds no verification summary of the policy's attester for this check; an error that is not
    the evidence's, the registry's or the host's own, propagates and nothing is opened or closed."""
    found_at = Declared(tree=run.tree, declared=declared, model=model, policy=run.policy)
    try:
        checked = check_evidence(
            project=run.project,
            artifact=artifact,
            digest=wanted.digest,
            head=run.main_head,
            found_at=found_at,
            host=run.host,
            registry=run.registry,
            verifier=run.verifier,
            clock=run.clock,
        )
    except EvidenceError as error:
        reason = "; ".join(f"{path}: {why}" for path, why in error.problems)
        raise _IneligibleError(f"the evidence is refused: {reason}", CLOSED_FOR_EVIDENCE) from None
    except (RefusedError, SummaryError, RegistrationError) as error:
        raise _IneligibleError(f"the evidence is refused: {error}", CLOSED_FOR_EVIDENCE) from None
    if checked.summary.outcome != "present" or checked.vsa is None:
        raise _IneligibleError(NO_VSA, CLOSED_FOR_ATTEST)
    if checked.summary.commit != chosen.commit:
        raise _IneligibleError(NOT_THE_TAG_COMMIT, CLOSED_FOR_EVIDENCE)
    return promotion.state_file(
        wanted,
        image=checked.image,
        source_commit=checked.summary.commit,
        vsa=checked.vsa,
        policy=checked.policy_digest,
        time=run.clock(),
        written_by=run.written_by,
    )


def _close(run: _Run, pull_request: PullRequest, reason: str) -> None:
    """GORA's status ``failure`` on the head, then the pull request closed, so auto-merge cannot
    merge a promotion that is no longer eligible. The close is an audit event with its reason."""
    if run.dry_run:
        return
    run.promotions.post_status(pull_request.head_sha, "failure", STATUS_DESCRIPTION["failure"])
    run.promotions.close_pull_request(pull_request.number, reason)


def _content(path: str, text: str) -> dict[str, object] | None:
    """A state file's content as the loop compares it: what it holds but the time of its check."""
    try:
        found = files.parse(path, text.encode("utf-8"))
    except InvalidReleaseFileError:
        return None
    model = found.model
    if not isinstance(model, v1alpha1.StageState):
        return None
    document: dict[str, object] = model.model_dump(mode="json", by_alias=True)
    spec = document["spec"]
    assert isinstance(spec, dict)
    spec["evidence"].pop("time")
    return document


def _current(run: _Run, wanted: Promotion, found: PullRequest, branch: str, content: str) -> bool:
    """Step 9: the open pull request is exactly the promotion the loop would write now."""
    compared = run.promotions.compare(BRANCH, branch)
    if not (
        compared.ahead_by == 1
        and compared.behind_by == 0
        and compared.files == (wanted.path,)
        and len(compared.commits) == 1
    ):
        return False
    only = compared.commits[0]
    # GORA's commit: the host verifies it, and an App made it. A commit anyone else pushes to the
    # branch is not it, and is replaced.
    if not (only.verified and only.committer is not None and only.committer.endswith("[bot]")):
        return False
    if only.sha != found.head_sha:
        return False
    held = _content(wanted.path, run.promotions.file_at(wanted.path, branch))
    return held is not None and held == _content(wanted.path, content)


def _write(
    run: _Run,
    model: v1alpha1.Artifact,
    wanted: Promotion,
    content: str,
    branch: str,
    found: PullRequest | None,
) -> Pair:
    """Steps 8 to 11 for a pull request that is to be opened, or recomputed on the new head."""
    outcome: Literal["opened", "recomputed"] = "recomputed" if found is not None else "opened"
    if run.dry_run:
        return Pair(
            stage=wanted.stage,
            artifact=wanted.artifact,
            outcome=outcome,
            version=wanted.version,
            digest=wanted.digest,
            pull_request=None if found is None else PullRef(number=found.number, url=found.url),
        )
    title = promotion.title(wanted.stage, wanted.artifact, wanted.version)
    base = run.promotions.commit_tree(run.main_head)
    tree = run.promotions.create_tree(base, wanted.path, content)
    made = run.promotions.create_commit(
        f"{title}\n\n{promotion.trailer(wanted)}", tree, run.main_head
    )
    signature = "verified" if made.verified else made.reason
    if not made.verified:
        # The result is in the journal (the adapter recorded it); the branch is not moved, since an
        # approval counts only on a commit the host verifies (ADR-023 section 8).
        run.problems.append(
            f"{wanted.stage}/{wanted.artifact}: the commit {made.sha} is not verified ({signature})"
        )
        return Pair(
            stage=wanted.stage,
            artifact=wanted.artifact,
            outcome="blocked",
            version=wanted.version,
            digest=wanted.digest,
            reason=UNVERIFIED,
            commit=made.sha,
            signature=signature,
        )
    run.promotions.write_branch(branch, made.sha)
    if found is None:
        pull_request = run.promotions.create_pull_request(
            branch, BRANCH, title, promotion.body(wanted)
        )
    else:
        pull_request = run.promotions.get_pull_request_status(found.number)
    # The host may still show the old head for a moment after the branch moved: the commit is
    # the one just written.
    pull_request = pull_request.model_copy(update={"head_sha": made.sha})
    return _finish(run, model, wanted, outcome, pull_request, made.sha, signature)


def _finish(
    run: _Run,
    model: v1alpha1.Artifact,
    wanted: Promotion,
    outcome: Literal["opened", "recomputed", "current"],
    pull_request: PullRequest,
    commit: str,
    signature: str,
) -> Pair:
    """Steps 10 and 11: GORA's status, auto-merge enabled and read back, the status again."""
    pair = Pair(
        stage=wanted.stage,
        artifact=wanted.artifact,
        outcome=outcome,
        version=wanted.version,
        digest=wanted.digest,
        pull_request=PullRef(number=pull_request.number, url=pull_request.url),
        commit=commit,
        signature=signature,
    )
    if run.dry_run:
        return pair
    host = run.promotions
    if outcome != "current":
        host.post_status(pull_request.head_sha, "pending", STATUS_DESCRIPTION["pending"])
    headline = promotion.squash_headline(
        wanted.stage, wanted.artifact, wanted.version, pull_request.number
    )
    squash = promotion.squash_body(wanted)
    host.enable_auto_merge(pull_request, headline, squash)
    read = host.auto_merge(pull_request)
    if read != AutoMerge(merge_method="SQUASH", headline=headline, body=squash):
        run.problems.append(
            f"{wanted.stage}/{wanted.artifact}: auto-merge reads back otherwise than it was "
            "enabled, and the status stays pending"
        )
        return pair
    host.post_status(pull_request.head_sha, "success", STATUS_DESCRIPTION["success"])
    if outcome == "opened":
        notifier = run.notifier
        if notifier is not None:
            _notify(
                run,
                lambda: notifier.promotion_pr(
                    wanted.stage,
                    wanted.version,
                    wanted.digest,
                    pull_request.url,
                    model.spec.image,
                ),
            )
    return pair


def _notify(run: _Run, post: Callable[[], object]) -> None:
    """A Slack post, best effort (ADR-015): a failure is a warning, never an exit code."""
    notifier = run.notifier
    assert notifier is not None
    try:
        message = post()
    except SlackError as error:
        run.warnings.append(f"(slack notify failed: {error})")
        return
    if message is not None:
        run.posted.append(notifier.channel)


# --- the merge check ---------------------------------------------------------------------------


def record_merge(
    audit: AuditLogger,
    *,
    commit: str,
    outcome: str,
    problems: int = 0,
    stage: str | None = None,
    artifact: str | None = None,
    version: str | None = None,
    digest: str | None = None,
) -> None:
    """The journal's event for one result of the merge check: the commit, the outcome
    (``promotion``, ``refused``) and, for a promotion, what its trailer names."""
    audit.record(
        "merge_check",
        commit=commit,
        outcome=outcome,
        problems=problems,
        stage=stage,
        artifact=artifact,
        version=version,
        digest=digest,
    )


def _merge_check(run: _Run, commit: str) -> Merged:
    """The commit of ``main`` the pipeline pushed: a promotion GORA's trailers and its change
    agree on, a change of ``state/`` or ``rejections/`` with no trailer (L16), or neither."""
    found = run.clone.commit(commit)
    changed = {path.decode("utf-8", "surrogateescape") for path in found.changed}
    try:
        named = promotion.read(found.message)
    except TrailerError:
        run.problems.append(f"{commit}: a Gora-promotion trailer is malformed")
        record_merge(run.audit, commit=commit, outcome="refused", problems=1)
        return Merged(commit=commit, outcome="refused")
    if not named:
        outside = sorted(p for p in changed if p.startswith(("state/", "rejections/")))
        if not outside:
            return Merged(commit=commit, outcome="none")
        run.problems.append(f"{commit}: {OUTSIDE_GORA}")
        record_merge(run.audit, commit=commit, outcome="refused", problems=1)
        return Merged(commit=commit, outcome="refused")

    problems = promotion.squash_problems(found.message, named)
    if changed != {p.path for p in named}:
        problems.append("the commit does not change exactly the state files of its trailers")
    images: dict[str, str] = {}
    for each in named:
        image = _merged_entry(run, commit, each, problems)
        if image is not None:
            images[each.path] = image
    for reason in problems:
        run.problems.append(f"{commit}: {reason}")
    if problems:
        record_merge(run.audit, commit=commit, outcome="refused", problems=len(problems))
        return Merged(commit=commit, outcome="refused")
    for each in named:
        record_merge(
            run.audit,
            commit=commit,
            outcome="promotion",
            stage=each.stage,
            artifact=each.artifact,
            version=each.version,
            digest=each.digest,
        )
        if not run.dry_run and run.notifier is not None:
            _post_promoted(run, run.notifier, each, images[each.path])
    return Merged(
        commit=commit,
        outcome="promotion",
        promotions=tuple(
            MergedPromotion(stage=p.stage, artifact=p.artifact, version=p.version, digest=p.digest)
            for p in named
        ),
    )


def _post_promoted(run: _Run, notifier: Notifier, each: Promotion, image: str) -> None:
    _notify(run, lambda: notifier.promoted(each.stage, each.version, each.digest, image))


def _merged_entry(run: _Run, commit: str, each: Promotion, problems: list[str]) -> str | None:
    """The image of the state file ``each`` names at ``commit``, once it names the trailer's
    version and digest; a reason appended to ``problems`` otherwise."""
    entries = run.clone.entries(commit, [each.path])
    if len(entries) != 1:
        problems.append(f"{each.path} is not a file at the commit")
        return None
    try:
        parsed = files.parse(each.path, entries[0].data)
    except InvalidReleaseFileError:
        problems.append(f"{each.path} is not a valid state file")
        return None
    model = parsed.model
    assert isinstance(model, v1alpha1.StageState)
    if model.spec.version != each.version or model.spec.digest != each.digest:
        problems.append(f"{each.path} does not name the version and digest of its trailer")
        return None
    return model.spec.image
