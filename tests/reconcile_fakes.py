"""Fakes for the stage loop's tests (``gora reconcile``): no network.

``FakePromotions`` is the host's side of ``PromotionHost`` as a small model, not a table of
answers: branches point at commits, a commit holds the one file it wrote and its parent, a
pull request follows its branch as GitHub's does, a status is listed newest first, auto-merge
is what was last enabled. It answers as the real adapter does where the loop reads the answer,
keeps every call in order, and records an audit event for a commit as the adapter does, so a
test can say what the journal held at each step. It has no merge operation, as the adapter has
none (L15). Where a test needs the host to misbehave it says so by an attribute: ``verified``
is whether the host verifies the commits it makes, ``reads_back`` what auto-merge reads back
instead of what was enabled, ``committer`` the login of the commit a comparison lists.
"""

import hashlib
from types import SimpleNamespace
from typing import Any, Literal

from gora.adapters.github import GitHubError
from gora.audit.logger import AuditLogger
from gora.domain.notification import Notification
from gora.services.ports.promotion_host import (
    AutoMerge,
    BranchRules,
    ClosedPullRequest,
    CompareCommit,
    Comparison,
    CreatedCommit,
    PullRequest,
    Status,
    StatusCheck,
)

GORA_APP = 424242
OTHER_APP = 99
# The login the host gives a status GORA's App posted, and the login of each verification's
# reporter in the test policy (``deploy: app/argocd-notifications``, ``integration:
# app/cally-ci``), the two verifications of its first stage.
GORA_LOGIN = "gora-release[bot]"
REPORTER_LOGINS = {"deploy": "argocd-notifications[bot]", "integration": "cally-ci[bot]"}


def rules(*, queue: bool = False, gora: int | None = None) -> BranchRules:
    """The rules of ``main``: a merge queue or not, and the required status ``gora`` bound to the
    App ``gora``, or no required status at all for None."""
    checks = [StatusCheck(context="ci", integration_id=None)]
    if gora is not None:
        checks.append(StatusCheck(context="gora", integration_id=gora))
    return BranchRules(merge_queue=queue, required_status_checks=tuple(checks))


def _sha(*parts: str) -> str:
    return hashlib.sha1("\0".join(parts).encode(), usedforsecurity=False).hexdigest()


WRITES = {
    "create_tree",
    "create_commit",
    "write_branch",
    "create_pull_request",
    "post_status",
    "enable_auto_merge",
    "close_pull_request",
}


class FakePromotions:
    """The host of the stage loop. ``main`` is the commit ``main`` is at, which the test moves
    with ``move_main``; ``calls`` is each call it received, in order, as a short line."""

    def __init__(
        self,
        main: str,
        *,
        branch_rules: BranchRules | None = None,
        audit: AuditLogger | None = None,
    ) -> None:
        self.main = main
        self.branch_rules_held = branch_rules if branch_rules is not None else rules()
        self.audit = audit
        self.verified = True
        self.reads_back: AutoMerge | None = None
        self.committer: str | None = "gora-release[bot]"
        self.calls: list[str] = []
        self.branches: dict[str, str] = {}
        # A commit: its parent, the one file it wrote, its message, whether the host verifies it.
        self.commits: dict[str, SimpleNamespace] = {}
        self.trees: dict[str, tuple[str, str]] = {}
        self.open: dict[str, PullRequest] = {}
        self.bodies: dict[int, str] = {}
        self.closed: dict[str, ClosedPullRequest] = {}
        self.statuses: dict[str, list[Status]] = {}
        self.auto: dict[int, AutoMerge] = {}
        self.fails: dict[str, Exception] = {}
        self._numbers = 0

    # --- what a test does to the host

    def move_main(self, commit: str) -> None:
        """``main`` moves: a merge, as far as a promotion's branch is concerned."""
        self.main = commit

    def person_closes(self, branch: str) -> ClosedPullRequest:
        """A person closes the open pull request of ``branch``: no status of GORA's is posted."""
        pull_request = self.open.pop(branch)
        closed = ClosedPullRequest(
            number=pull_request.number,
            url=pull_request.url,
            body=self.bodies[pull_request.number],
            merged=False,
            head_sha=pull_request.head_sha,
        )
        self.closed[branch] = closed
        return closed

    @property
    def writes(self) -> list[str]:
        """The calls that change the host, in order."""
        return [call for call in self.calls if call.split(" ")[0] in WRITES]

    def writes_named(self, name: str) -> list[str]:
        return [call for call in self.calls if call.split(" ")[0] == name]

    def _fail(self, name: str) -> None:
        if name in self.fails:
            raise self.fails[name]

    # --- reads

    def branch_rules(self, branch: str) -> BranchRules:
        self.calls.append(f"branch_rules {branch}")
        self._fail("branch_rules")
        return self.branch_rules_held

    def commit_tree(self, commit: str) -> str:
        self.calls.append(f"commit_tree {commit}")
        return _sha("tree-of", commit)

    def compare(self, base: str, head: str) -> Comparison:
        self.calls.append(f"compare {base} {head}")
        tip = self.branches[head]
        commit = self.commits[tip]
        behind = 0 if commit.parent == self.main else 1
        return Comparison(
            ahead_by=1,
            behind_by=behind,
            files=(commit.path,),
            commits=(CompareCommit(sha=tip, verified=commit.verified, committer=self.committer),),
        )

    def file_at(self, path: str, ref: str) -> str:
        self.calls.append(f"file_at {path} {ref}")
        commit = self.commits[self.branches[ref]]
        if commit.path != path:
            raise GitHubError(f"GET {path} failed: 404")
        content: str = commit.content
        return content

    def commit_statuses(self, commit: str, *, complete: bool = False) -> tuple[Status, ...]:
        """The default read keeps no creator, as the adapter's; the holding's read (``complete``)
        keeps it."""
        self.calls.append(f"commit_statuses {commit}{' complete' if complete else ''}")
        found = self.statuses.get(commit, ())
        if complete:
            return tuple(found)
        return tuple(Status(context=s.context, state=s.state) for s in found)

    def report(
        self,
        commit: str,
        name: str,
        state: str,
        *,
        stage: str = "dev",
        artifact: str = "api",
        creator: str | None = None,
        context: str | None = None,
    ) -> None:
        """The status of the verification ``name`` on ``commit``, from its reporter in the test
        policy unless ``creator`` says another, listed newest first as the host lists them."""
        self.statuses.setdefault(commit, []).insert(
            0,
            Status(
                context=context if context is not None else f"{stage}/{artifact}/{name}",
                state=state,
                creator=creator if creator is not None else REPORTER_LOGINS[name],
            ),
        )

    def finish(self, commit: str, *, state: str = "success") -> None:
        """Both verifications of the first stage in the test policy, reported on ``commit``."""
        for name in REPORTER_LOGINS:
            self.report(commit, name, state)

    def find_open_pull_request(self, head: str) -> PullRequest | None:
        self.calls.append(f"find_open_pull_request {head}")
        return self.open.get(head)

    def get_pull_request_status(self, number: int) -> PullRequest:
        self.calls.append(f"get_pull_request_status {number}")
        return next(pr for pr in self.open.values() if pr.number == number)

    def closed_pull_request(self, head: str) -> ClosedPullRequest | None:
        self.calls.append(f"closed_pull_request {head}")
        return self.closed.get(head)

    def auto_merge(self, pull_request: PullRequest) -> AutoMerge | None:
        self.calls.append(f"auto_merge {pull_request.number}")
        if self.reads_back is not None:
            return self.reads_back
        return self.auto.get(pull_request.number)

    # --- writes

    def create_tree(self, base_tree: str, path: str, content: str) -> str:
        self.calls.append(f"create_tree {path}")
        tree = _sha("tree", base_tree, path, content)
        self.trees[tree] = (path, content)
        return tree

    def create_commit(self, message: str, tree: str, parent: str) -> CreatedCommit:
        self.calls.append(f"create_commit {parent}")
        # A commit holds the time it was made, so the same content is a new commit each time.
        sha = _sha("commit", message, tree, parent, str(len(self.commits)))
        path, content = self.trees[tree]
        self.commits[sha] = SimpleNamespace(
            parent=parent,
            path=path,
            content=content,
            message=message,
            verified=self.verified,
        )
        reason = "valid" if self.verified else "unsigned"
        if self.audit is not None:
            self.audit.record(
                "github.create_commit",
                commit=sha,
                tree=tree,
                parent=parent,
                verified=self.verified,
                reason=reason,
            )
        return CreatedCommit(sha=sha, verified=self.verified, reason=reason)

    def write_branch(self, name: str, sha: str) -> Literal["created", "updated", "present"]:
        self.calls.append(f"write_branch {name}")
        if not name.startswith("gora/"):
            raise ValueError("a branch GORA writes is under gora/")
        found = self.branches.get(name)
        self.branches[name] = sha
        if name in self.open:  # a pull request follows its branch
            self.open[name] = self.open[name].model_copy(update={"head_sha": sha})
        if found == sha:
            return "present"
        return "created" if found is None else "updated"

    def create_pull_request(self, head: str, base: str, title: str, body: str) -> PullRequest:
        self.calls.append(f"create_pull_request {head}")
        self._numbers += 1
        number = self._numbers
        pull_request = PullRequest(
            number=number,
            url=f"https://github.com/acme/mono/pull/{number}",
            state="open",
            head=head,
            head_sha=self.branches[head],
            base=base,
            title=title,
            node_id=f"PR_{number}",
        )
        self.open[head] = pull_request
        self.bodies[number] = body
        return pull_request

    def post_status(
        self, commit: str, state: Literal["pending", "success", "failure"], description: str
    ) -> None:
        self.calls.append(f"post_status {state}")
        self.statuses.setdefault(commit, []).insert(
            0, Status(context="gora", state=state, creator=GORA_LOGIN)
        )

    def enable_auto_merge(self, pull_request: PullRequest, headline: str, body: str) -> None:
        self.calls.append(f"enable_auto_merge {pull_request.number}")
        self._fail("enable_auto_merge")
        current = self.open[pull_request.head]
        if current.head_sha != pull_request.head_sha:
            raise GitHubError("POST /graphql failed: the head is not the expected head")
        self.auto[pull_request.number] = AutoMerge(
            merge_method="SQUASH", headline=headline, body=body
        )

    def close_pull_request(self, number: int, reason: str) -> Literal["closed", "present"]:
        self.calls.append(f"close_pull_request {number} {reason}")
        branch = next(head for head, pr in self.open.items() if pr.number == number)
        pull_request = self.open.pop(branch)
        self.closed[branch] = ClosedPullRequest(
            number=number,
            url=pull_request.url,
            body=self.bodies[number],
            merged=False,
            head_sha=pull_request.head_sha,
        )
        return "closed"


class FakePoster:
    """A Slack poster that keeps the notifications it is asked to post, or raises ``error``."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.posted: list[tuple[str, Notification]] = []

    def post_message(self, channel: str, notification: Notification) -> Any:
        if self.error is not None:
            raise self.error
        self.posted.append((channel, notification))
        return SimpleNamespace(channel=channel, ts="1.1")
