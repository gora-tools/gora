"""Fakes for the audit tests: GitHub and Slack over ``httpx2.MockTransport``, no network.

The real adapters run, so every event they audit is the real one, and each builds its own
client. Only the transport is replaced, so the token an adapter sends as a bearer header is
the one the fake receives.
"""

import errno
import hashlib
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import httpx2
import pytest

import gora.audit.sink as sink
from gora.adapters.github import (
    AutoMerge,
    BranchRules,
    ClosedPullRequest,
    CompareCommit,
    Comparison,
    CreatedCommit,
    GitHubAdapter,
    GitHubError,
    PullRequest,
    Status,
    StatusCheck,
)
from gora.adapters.slack import SlackAdapter
from gora.audit.logger import AuditLogger
from gora.domain.notification import Notification

# Git object names, as GitHub answers them: the commit of a written file, and a tag object.
COMMIT_SHA = "c0" * 20
TAG_OBJECT = "7a" * 20
# What GitHub answers for the stage loop's writes: the tree and the commit of a promotion, the
# head of its pull request, and the host's global id of that pull request.
TREE_SHA = "b3" * 20
BASE_SHA = "ba" * 20
HEAD_SHA = "e5" * 20
NODE_ID = "PR_kwDOA1b2c3"


def _pull_request(state: str) -> dict[str, Any]:
    """The pull request GitHub answers for #7 in the given state."""
    return {
        "number": 7,
        "node_id": NODE_ID,
        "html_url": "https://github.com/o/r/pull/7",
        "state": state,
        "head": {"ref": "gora/promote-dev", "sha": HEAD_SHA},
        "base": {"ref": "main"},
        "title": "Promote",
    }


def journal_events(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def fail_writes(monkeypatch: pytest.MonkeyPatch, *, after: int = 0) -> None:
    """A test double: every journal write after the first ``after`` fails, as a full disk would.

    Not ``/dev/full``: the failure is injected at the one function the sink writes through,
    so it happens exactly when the test says.
    """
    real = sink._write
    count = 0

    def write(fd: int, data: bytes | memoryview) -> int:
        nonlocal count
        count += 1
        if count > after:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(fd, data)

    monkeypatch.setattr(sink, "_write", write)


def tear_first_write(monkeypatch: pytest.MonkeyPatch, *, nbytes: int = 10) -> None:
    """A test double: the first journal write lands ``nbytes`` and then fails (ENOSPC).

    Every later write is real, so a journal that kept writing after the tear would put the
    next event straight after the torn bytes.
    """
    real = sink._write
    calls = 0

    def write(fd: int, data: bytes | memoryview) -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            real(fd, bytes(data[:nbytes]))
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(fd, data)

    monkeypatch.setattr(sink, "_write", write)


def complete_lines(raw: bytes) -> list[bytes]:
    """The newline-terminated lines of a journal; a tail without a newline is not one."""
    return raw.split(b"\n")[:-1]


# --- the answers of a transport: an unread stream ---------------------------------------------
#
# A transport returns a response whose body has not been read. ``httpx2.Response(content=...)``
# and ``json=...`` read it when they build it, so a double built so would hand the bounded
# request of ``gora.adapters.egress``, which every adapter sends through, a response with no
# stream left, and it reads the stream of a response, nothing else. Every double of an adapter's
# transport goes through ``streaming``; no module under ``src/`` knows these.


class Chunks(httpx2.SyncByteStream):
    """A body that arrives in chunks, ``each`` called before every one of them."""

    def __init__(self, chunks: list[bytes], each: Callable[[], None] = lambda: None) -> None:
        self._chunks = chunks
        self._each = each

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self._chunks:
            self._each()
            yield chunk


def streaming(response: httpx2.Response) -> httpx2.Response:
    """``response`` as a transport returns it: the same answer, its body an unread stream.

    A response that is a stream already, a ``Chunks`` body for one, is returned as it is.
    """
    if not response.is_stream_consumed:
        return response
    return httpx2.Response(
        response.status_code, headers=response.headers, stream=Chunks([response.content])
    )


def mock_transport(handler: Callable[[httpx2.Request], httpx2.Response]) -> httpx2.MockTransport:
    """``httpx2.MockTransport`` whose answers are streams, as a real transport's are."""
    return httpx2.MockTransport(lambda request: streaming(handler(request)))


def intercept_transport(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[httpx2.Request], httpx2.Response]
) -> None:
    """A test double: every request any ``httpx2.Client`` in the process sends is answered by
    ``answer`` at the transport, the last step before the network, and goes no further.

    Not a ``MockTransport`` handed to the adapter: a client an adapter builds itself keeps its
    own timeout and headers, and ``answer`` sees the request as the real transport would. The
    answer reaches the client as an unread stream, as a real transport's does (``streaming``).
    """

    def handle_request(transport: httpx2.HTTPTransport, request: httpx2.Request) -> httpx2.Response:
        return streaming(answer(request))

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", handle_request)


class Remote:
    """A fake GitHub and a fake Slack that record every request they receive.

    Installed at the transport (``intercept_transport``): the adapters build their own clients,
    so what they send, ``Authorization`` included, is what the fakes receive.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.requests: list[httpx2.Request] = []
        intercept_transport(monkeypatch, self._answer)

    def authorization_headers(self) -> set[str]:
        return {r.headers.get("authorization", "") for r in self.requests}

    def github(self, repo: str, token: str) -> GitHubAdapter:
        return GitHubAdapter(repo, token)

    def slack(self, token: str) -> SlackAdapter:
        return SlackAdapter(token)

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if request.url.host == "api.github.com":
            return self._github(request)
        if request.url.host == "slack.com":
            return self._slack(request)
        return httpx2.Response(500, json={"message": f"unexpected host {request.url.host}"})

    def _github(self, request: httpx2.Request) -> httpx2.Response:
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        if method == "GET" and "/git/matching-refs/tags/" in path:
            return httpx2.Response(200, json=[])
        if method == "POST" and path.endswith("/git/tags"):
            # What a created tag object answers: the name, commit and message it was sent.
            return httpx2.Response(
                201,
                json={
                    "sha": TAG_OBJECT,
                    "tag": body["tag"],
                    "message": body["message"],
                    "object": {"type": "commit", "sha": body["object"]},
                },
            )
        if method == "POST" and path.endswith("/git/refs") and body["ref"].startswith("refs/tags/"):
            return httpx2.Response(
                201, json={"ref": body["ref"], "object": {"type": "tag", "sha": body["sha"]}}
            )
        if method == "GET" and "/git/matching-refs/heads/" in path:
            return httpx2.Response(200, json=[])
        if method == "POST" and path.endswith("/git/refs"):
            # What a created ref answers: the ref and the object it was sent.
            return httpx2.Response(
                201,
                json={"ref": body["ref"], "object": {"type": "commit", "sha": body["sha"]}},
            )
        if method == "POST" and path.endswith("/git/trees"):
            return httpx2.Response(201, json={"sha": TREE_SHA})
        if method == "POST" and path.endswith("/git/commits"):
            return httpx2.Response(
                201,
                json={
                    "sha": COMMIT_SHA,
                    "tree": {"sha": body["tree"]},
                    "parents": [{"sha": parent} for parent in body["parents"]],
                    "verification": {"verified": True, "reason": "valid"},
                },
            )
        if method == "PUT" and "/contents/" in path:
            return httpx2.Response(200, json={"commit": {"sha": COMMIT_SHA}})
        if method == "POST" and path.endswith("/pulls"):
            return httpx2.Response(201, json=_pull_request("open"))
        if method == "GET" and path.endswith("/pulls/7"):
            return httpx2.Response(200, json=_pull_request("open"))
        if method == "PATCH" and path.endswith("/pulls/7"):
            return httpx2.Response(200, json=_pull_request(body["state"]))
        if method == "POST" and "/statuses/" in path:
            return httpx2.Response(201, json={"state": body["state"], "context": body["context"]})
        if method == "POST" and path == "/graphql":
            return httpx2.Response(200, json=self._graphql(body))
        return httpx2.Response(500, json={"message": f"unexpected {method} {path}"})

    @staticmethod
    def _graphql(body: dict[str, Any]) -> dict[str, Any]:
        """The one mutation GORA sends: the pull request, with the auto-merge request it holds."""
        asked = body["variables"]["input"]
        request = {
            "mergeMethod": asked["mergeMethod"],
            "commitHeadline": asked["commitHeadline"],
            "commitBody": asked["commitBody"],
        }
        pull_request = {"id": asked["pullRequestId"], "autoMergeRequest": request}
        return {"data": {"enablePullRequestAutoMerge": {"pullRequest": pull_request}}}

    def _slack(self, request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"ok": True, "channel": "C1", "ts": "1.1"})


# --- the stage loop's tests (``gora reconcile``) ----------------------------------------------
#
# ``FakePromotions`` is the host's side of ``PromotionHost`` as a small model, not a table of
# answers: branches point at commits, a commit holds the one file it wrote and its parent, a
# pull request follows its branch as GitHub's does, a status is listed newest first, auto-merge
# is what was last enabled. It answers as the real adapter does where the loop reads the answer,
# keeps every call in order, and records an audit event for a commit as the adapter does, so a
# test can say what the journal held at each step. It has no merge operation, as the adapter has
# none (L15). Where a test needs the host to misbehave it says so by an attribute: ``verified``
# is whether the host verifies the commits it makes, ``reads_back`` what auto-merge reads back
# instead of what was enabled, ``committer`` the login of the commit a comparison lists.

GORA_APP = 424242
OTHER_APP = 99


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

    def commit_statuses(self, commit: str) -> tuple[Status, ...]:
        self.calls.append(f"commit_statuses {commit}")
        return tuple(self.statuses.get(commit, ()))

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
        self.statuses.setdefault(commit, []).insert(0, Status(context="gora", state=state))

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
