"""Fakes for the audit tests: GitHub and Slack over ``httpx2.MockTransport``, no network.

The real adapters run, so every event they audit is the real one, and each builds its own
client. Only the transport is replaced, so the token an adapter sends as a bearer header is
the one the fake receives.
"""

import errno
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest

import gora.audit.sink as sink
from gora.adapters.github import (
    GitHubAdapter,
)
from gora.adapters.slack import SlackAdapter

# Git object names, as GitHub answers them: the commit of a written file, and a tag object.
COMMIT_SHA = "c0" * 20
TAG_OBJECT = "7a" * 20
# What GitHub answers for the stage loop's writes: the tree and the commit of a promotion, the
# head of its pull request, and the host's global id of that pull request.
TREE_SHA = "b3" * 20
BASE_SHA = "ba" * 20
HEAD_SHA = "e5" * 20
NODE_ID = "PR_kwDOA1b2c3"
# What GitHub lists for the statuses of a stage's setting commit (the holding read): the
# verification ``smoke`` from its reporter ``app/gora-verify``, newest first, and a status of GORA's
# own with no creator the loop counts.
STATUSES = [
    {"context": "dev/api/smoke", "state": "success", "creator": {"login": "gora-verify[bot]"}},
    {"context": "gora", "state": "success", "creator": None},
]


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
        if method == "GET" and path.endswith("/statuses"):
            # The statuses of a setting commit: its verification's, from its reporter, and a
            # status GORA's App posted.
            return httpx2.Response(200, json=STATUSES)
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
