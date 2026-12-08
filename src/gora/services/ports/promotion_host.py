"""The stage loop's reads and writes on the code host, through one port (ADR-006).

``PromotionHost`` is what ``gora reconcile`` needs of the adapter beyond ``CodeHost``, with every
type its signatures name.
"""

from typing import Literal, Protocol

from pydantic import BaseModel


class PullRequest(BaseModel):
    """Minimal, typed view of a GitHub pull request: ``head`` is the name of its branch and
    ``head_sha`` the commit the branch is at; ``node_id`` is the host's global id, which a
    GraphQL call names it by."""

    number: int
    url: str
    state: str
    head: str
    head_sha: str
    base: str
    title: str
    node_id: str


class ClosedPullRequest(BaseModel):
    """The newest closed pull request of a branch: whether it was merged, the text of its body
    (the trailer of its promotion) and the commit its branch was at when it closed."""

    number: int
    url: str
    body: str
    merged: bool
    head_sha: str


class CreatedCommit(BaseModel):
    """A commit the host made: its object name and the host's verification of it
    (``verified``, and its ``reason`` in the host's words, ``unknown`` when they are not a word)."""

    sha: str
    verified: bool
    reason: str


class AutoMerge(BaseModel):
    """The auto-merge request of a pull request, as the host holds it."""

    merge_method: str
    headline: str
    body: str


class StatusCheck(BaseModel):
    """A required status check of a branch's rules: its context and the id of the App it is bound
    to, or none when it is bound to any source."""

    context: str
    integration_id: int | None


class BranchRules(BaseModel):
    """What GORA reads of the rules that apply to a branch: whether one is a merge queue, and the
    required status checks."""

    merge_queue: bool
    required_status_checks: tuple[StatusCheck, ...]


class CompareCommit(BaseModel):
    """A commit of a comparison: its object name, whether the host verified it, and the login that
    committed it (none when the host names none)."""

    sha: str
    verified: bool
    committer: str | None


class Comparison(BaseModel):
    """``head`` compared to ``base``: how many commits ahead and behind, the paths it changes, and
    its commits."""

    ahead_by: int
    behind_by: int
    files: tuple[str, ...]
    commits: tuple[CompareCommit, ...]


class Status(BaseModel):
    """A commit status as the host lists it: its context and its state, and, when the read asks
    for it (``commit_statuses(..., complete=True)``), the login that created it, or None when the
    host sends no creator or the read did not ask."""

    context: str
    state: str
    creator: str | None = None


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
