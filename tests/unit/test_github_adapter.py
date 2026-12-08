"""Unit tests for the bounded GitHub adapter (no network — httpx2.MockTransport)."""

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest

from gora.adapters.github import GitHubAdapter, GitHubError, GitHubTagExistsError
from gora.adapters.github._http import GITHUB_API, HttpCore
from gora.audit.logger import AuditLogger
from gora.domain.release import identifiers
from gora.domain.release.candidates import Candidate, Commit
from gora.domain.release.tags import Tag, rc_tag_message, recorded
from gora.domain.release.versions import Version
from gora.services.ports.promotion_host import PullRequest
from gora.services.ports.tag_writer import TagExistsError
from tests.audit_fakes import intercept_transport, mock_transport
from tests.unit.test_github_reader import DEEP, replay
from tests.unit.test_identifiers import INVALID_REPOS

REPO = "owner/repo"

# Git object names, as GitHub answers them: a written file's commit, and others.
COMMIT = "c0" * 20
OTHER_COMMIT = "d1" * 20

# The commit a pull request's branch is at, and the host's global id of a pull request.
HEAD_SHA = "e5" * 20
NODE_ID = "PR_kwDOA1b2c3"
BRANCH = "gora/promote/dev/gora"

_PULL_REQUEST = {
    "number": 7,
    "node_id": NODE_ID,
    "html_url": "u",
    "state": "open",
    "head": {"ref": "feature", "sha": HEAD_SHA},
    "base": {"ref": "main"},
    "title": "t",
}


PULL_REQUEST = PullRequest(
    number=7,
    url="u",
    state="open",
    head=BRANCH,
    head_sha=HEAD_SHA,
    base="main",
    title="t",
    node_id=NODE_ID,
)


class _CapturingAudit(AuditLogger):
    def __init__(self) -> None:
        super().__init__(actor="test")
        self.events: list[dict[str, Any]] = []

    def record(self, action: str, **details: Any) -> dict[str, Any]:
        event = super().record(action, **details)
        self.events.append(event)
        return event


def _adapter(handler: Any, audit: AuditLogger | None = None) -> GitHubAdapter:
    return GitHubAdapter(REPO, "ghs_-test-token", audit=audit, transport=mock_transport(handler))


@pytest.mark.parametrize("repo", [*INVALID_REPOS, "o/r?sentinel-7f3a"])
def test_a_repository_the_grammar_refuses_is_refused_at_construction(repo: str) -> None:
    """The repository is placed in every URL path unencoded; the adapter is where it is checked."""
    with pytest.raises(ValueError) as info:
        GitHubAdapter(repo, "ghs_-test-token")

    # One of the grammar's constant rules, so it holds no value; the sentinel is in none.
    rules = {identifiers.REPO.rule, identifiers.REPO_DOT_NAME}
    assert str(info.value) in {f"GitHub repository {rule}" for rule in rules}
    assert "sentinel-7f3a" not in str(info.value)


def _seen_by_the_transport(monkeypatch: pytest.MonkeyPatch) -> list[httpx2.Request]:
    """Every request any client sends, as the transport receives it, answered with a pull
    request."""
    seen: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=_PULL_REQUEST)

    intercept_transport(monkeypatch, answer)
    return seen


def test_the_client_the_adapter_builds_itself_sends_its_headers_and_its_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The transport is not replaced, so the request is the adapter's own, held at the
    transport: nothing leaves the process."""
    seen = _seen_by_the_transport(monkeypatch)

    assert GitHubAdapter(REPO, "ghs_-test-token").get_pull_request_status(7).number == 7

    (request,) = seen
    assert str(request.url) == f"{GITHUB_API}/repos/{REPO}/pulls/7"
    assert request.headers["authorization"] == "Bearer ghs_-test-token"
    assert request.headers["accept"] == "application/vnd.github+json"
    assert request.headers["x-github-api-version"] == "2022-11-28"
    assert request.headers["accept-encoding"] == "identity"
    assert request.extensions["timeout"] == dict.fromkeys(
        ("connect", "read", "write", "pool"), 10.0
    )


def test_the_timeout_the_adapter_is_given_is_the_one_its_client_sends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _seen_by_the_transport(monkeypatch)

    GitHubAdapter(REPO, "ghs_-test-token", timeout=2.5).get_pull_request_status(7)

    (request,) = seen
    assert request.extensions["timeout"] == dict.fromkeys(("connect", "read", "write", "pool"), 2.5)


def test_create_branch_audited() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        assert request.url.path == f"/repos/{REPO}/git/refs"
        captured.update(json.loads(request.content))
        return httpx2.Response(201, json={"ref": "refs/heads/feature"})

    audit = _CapturingAudit()
    _adapter(handler, audit).create_branch("feature", "abc123")

    assert captured == {"ref": "refs/heads/feature", "sha": "abc123"}
    assert [e["action"] for e in audit.events] == ["github.create_branch"]


def test_commit_file_audited_and_returns_sha() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "PUT"
        assert request.url.path == f"/repos/{REPO}/contents/release-manifest.yaml"
        captured.update(json.loads(request.content))
        return httpx2.Response(200, json={"commit": {"sha": COMMIT}})

    audit = _CapturingAudit()
    sha = _adapter(handler, audit).commit_file(
        "release-manifest.yaml", "hello: world\n", "feature", "update manifest", sha="old"
    )

    assert sha == COMMIT
    assert base64.b64decode(captured["content"]).decode() == "hello: world\n"
    assert captured["branch"] == "feature"
    assert captured["sha"] == "old"
    assert audit.events[0]["action"] == "github.commit_file"
    assert audit.events[0]["details"]["commit"] == COMMIT


def test_create_pull_request_audited() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        assert request.url.path == f"/repos/{REPO}/pulls"
        return httpx2.Response(
            201,
            json={
                "number": 7,
                "node_id": NODE_ID,
                "html_url": "https://github.com/owner/repo/pull/7",
                "state": "open",
                "head": {"ref": "feature", "sha": HEAD_SHA},
                "base": {"ref": "main"},
                "title": "Promote",
            },
        )

    audit = _CapturingAudit()
    pr = _adapter(handler, audit).create_pull_request("feature", "main", "Promote", "body")

    assert isinstance(pr, PullRequest)
    assert pr.number == 7
    assert (pr.node_id, pr.head_sha) == (NODE_ID, HEAD_SHA)
    assert pr.url == "https://github.com/owner/repo/pull/7"
    assert pr.state == "open"
    assert audit.events[0]["action"] == "github.create_pull_request"
    assert audit.events[0]["details"]["number"] == 7


def test_get_pull_request_status() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == f"/repos/{REPO}/pulls/7"
        return httpx2.Response(
            200,
            json={**_PULL_REQUEST, "state": "merged"},
        )

    pr = _adapter(handler).get_pull_request_status(7)
    assert pr.state == "merged"


def test_error_status_raises() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(422, json={"message": "Validation failed"})

    with pytest.raises(GitHubError, match="422"):
        _adapter(handler).create_pull_request("feature", "main", "t", "b")


def test_find_open_pull_request() -> None:
    def found(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == f"/repos/{REPO}/pulls"
        assert request.url.params["head"] == "owner:feature"
        assert request.url.params["state"] == "open"
        return httpx2.Response(
            200,
            json=[{**_PULL_REQUEST, "number": 5}],
        )

    def none(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=[])

    pr = _adapter(found).find_open_pull_request("feature")
    assert pr is not None and pr.number == 5
    assert _adapter(none).find_open_pull_request("feature") is None


# --- the boundary: nothing but GitHubError leaves the adapter -------------------------------

SENTINEL = "ghs_-fake-sentinel-writer-1"


def _sentinel_adapter(handler: Any) -> GitHubAdapter:
    """An adapter whose client carries a sentinel token, as the real one does."""
    return GitHubAdapter(REPO, SENTINEL, transport=mock_transport(handler))


def _raises(error: type[httpx2.RequestError], text: str) -> Any:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise error(text, request=request)

    return handler


# Every operation, called the way the promotion-PR workflow calls it.
OPERATIONS = {
    "create_branch": lambda a: a.create_branch("gora/promote-dev-1.2.0", "abc"),
    "commit_file": lambda a: a.commit_file("release-manifest.yaml", "x", "b", "m", sha="s"),
    "find_open_pull_request": lambda a: a.find_open_pull_request("b"),
    "create_pull_request": lambda a: a.create_pull_request("b", "main", "t", "body"),
    "get_pull_request_status": lambda a: a.get_pull_request_status(7),
    "create_tag": lambda a: a.create_tag("v1.2.0-rc", COMMIT, "gora 1.2.0-rc\n"),
    # The stage loop's writes and reads (``gora reconcile``).
    "create_tree": lambda a: a.create_tree(COMMIT, "state/dev/gora.yaml", "x"),
    "create_commit": lambda a: a.create_commit("m", COMMIT, OTHER_COMMIT),
    "write_branch": lambda a: a.write_branch(BRANCH, COMMIT),
    "post_status": lambda a: a.post_status(COMMIT, "pending", "d"),
    "enable_auto_merge": lambda a: a.enable_auto_merge(PULL_REQUEST, "h", "b"),
    "close_pull_request": lambda a: a.close_pull_request(7, "r"),
    "auto_merge": lambda a: a.auto_merge(PULL_REQUEST),
    "closed_pull_request": lambda a: a.closed_pull_request(BRANCH),
    "branch_rules": lambda a: a.branch_rules("main"),
    "commit_tree": lambda a: a.commit_tree(COMMIT),
    "compare": lambda a: a.compare("main", BRANCH),
    "file_at": lambda a: a.file_at("state/dev/gora.yaml", "main"),
    "commit_statuses": lambda a: a.commit_statuses(COMMIT),
    "commit_statuses_complete": lambda a: a.commit_statuses(COMMIT, complete=True),
}


@pytest.mark.parametrize("operation", sorted(OPERATIONS))
@pytest.mark.parametrize(
    "error",
    [httpx2.ConnectError, httpx2.ReadTimeout, httpx2.RemoteProtocolError, httpx2.TooManyRedirects],
    ids=lambda e: e.__name__,
)
def test_a_transport_error_becomes_github_error(
    operation: str, error: type[httpx2.RequestError]
) -> None:
    adapter = _sentinel_adapter(_raises(error, "[Errno 8] nodename nor servname provided"))

    with pytest.raises(GitHubError) as info:
        OPERATIONS[operation](adapter)

    message = str(info.value)
    assert f"/repos/{REPO}/" in message or " /graphql " in message  # names the operation
    assert message.endswith(f" failed: {error.__name__}")  # and nothing httpx2 wrote
    assert SENTINEL not in message
    assert "?" not in message  # no query string
    assert isinstance(info.value.__cause__, httpx2.HTTPError)


def test_nothing_httpx_writes_reaches_the_message() -> None:
    """Even an exception text that quotes the request URL and its token stays out."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        quoted = f"{request.url} {request.headers['authorization']}"
        raise httpx2.ConnectError(quoted, request=request)

    with pytest.raises(GitHubError) as info:
        _sentinel_adapter(handler).find_open_pull_request("feature")

    assert SENTINEL not in str(info.value)
    assert "state=open" not in str(info.value)
    assert SENTINEL in str(info.value.__cause__)  # calibration: the text really carried both


# A value that goes into a URL and no longer fits the 65,536 characters httpx2 takes of one. The
# host is a constant now, so a control character in it can no longer be given. A path is
# refused by the cap on a path before that (below); the query is not a path, and a head of this
# length is the input that still reaches httpx2's InvalidURL.
TOO_LONG = "a" * 70_000


def test_a_url_httpx_refuses_becomes_github_error() -> None:
    """A URL over httpx2's limit made it raise InvalidURL to the operator."""
    called: list[httpx2.Request] = []
    adapter = _sentinel_adapter(lambda request: called.append(request))

    with pytest.raises(GitHubError, match="failed: invalid URL") as info:
        adapter.find_open_pull_request(TOO_LONG)

    assert called == []
    assert SENTINEL not in str(info.value)
    assert isinstance(info.value.__cause__, httpx2.InvalidURL)


@pytest.mark.parametrize("length", [3_000, 5_000, 70_000])
def test_a_content_path_over_the_cap_is_a_value_error_before_any_request(length: int) -> None:
    """The writer's one free-form value in a path is a content path. One of 70,000 characters
    made a URL httpx2 refuses and was a ``GitHubError`` naming the operation with the whole
    path; one of 3,000 was sent. Now the cap on a path refuses both, as a caller's error, and
    the message names the cap and never the path."""
    called: list[httpx2.Request] = []
    audit = _CapturingAudit()

    def handler(request: httpx2.Request) -> httpx2.Response:
        called.append(request)
        return httpx2.Response(200, json={"commit": {"sha": COMMIT}})

    adapter = GitHubAdapter(REPO, SENTINEL, audit=audit, transport=mock_transport(handler))

    with pytest.raises(ValueError, match="over the cap of") as info:
        adapter.commit_file("a" * length, "x", "b", "m")

    assert called == []
    assert audit.events == []
    assert len(str(info.value)) < 200
    assert "aaaa" not in str(info.value)
    assert SENTINEL not in str(info.value)


MALFORMED = {
    "not-json": httpx2.Response(200, text="<html>not json</html>"),
    "wrong-object": httpx2.Response(200, json={"unexpected": "shape"}),
    "a-list": httpx2.Response(200, json=["a", "list"]),
    "list-of-wrong-objects": httpx2.Response(200, json=[{"no": "number"}]),
    # about 400 KB, under the cap: json.loads raises RecursionError on it
    "nested-too-deep": httpx2.Response(200, content=DEEP),
}
# The operations that succeed on a malformed body, each because it reads nothing from it:
# create_branch reads no field of the ref GitHub answers with, and a JSON object, any object,
# is all it needs of the body. Every other pair is a GitHubError.
READS_NOTHING_FROM = {("create_branch", "wrong-object")}


@pytest.mark.parametrize("operation", sorted(OPERATIONS))
@pytest.mark.parametrize("body", list(MALFORMED))
def test_a_response_that_is_not_the_expected_json_becomes_github_error(
    operation: str, body: str
) -> None:
    response = MALFORMED[body]
    adapter = _sentinel_adapter(lambda request: response)

    if (operation, body) in READS_NOTHING_FROM:
        assert OPERATIONS[operation](adapter) is None
        return
    with pytest.raises(GitHubError, match="unexpected response") as info:
        OPERATIONS[operation](adapter)
    assert SENTINEL not in str(info.value)


def test_an_error_status_never_shows_the_query_string() -> None:
    adapter = _sentinel_adapter(lambda request: httpx2.Response(500, text="boom"))

    with pytest.raises(GitHubError) as info:
        adapter.find_open_pull_request("secret-branch")

    assert "secret-branch" not in str(info.value)
    assert "?" not in str(info.value)


@pytest.mark.parametrize("operation", sorted(OPERATIONS))
def test_a_404_is_an_error_for_every_operation(operation: str) -> None:
    """GitHub answers 404 for a missing branch and for a repository the token cannot see, so
    no operation takes it for an answer."""
    adapter = _sentinel_adapter(lambda request: httpx2.Response(404, json={"message": "Not Found"}))

    with pytest.raises(GitHubError) as info:
        OPERATIONS[operation](adapter)

    assert str(info.value).endswith(" -> 404: Not Found")


# --- a redirect: refused, never followed ----------------------------------------------------


def test_a_redirect_is_refused_and_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real 301 of a renamed repository: the identity of a repository is its id, never a
    name a redirect leads to. The core says what it saw, a redirect, and not what it guesses
    the cause to be."""
    seen: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.url.path)
        if request.url.path == f"/repos/{REPO}/pulls/7":
            return replay("repo-renamed")
        return httpx2.Response(200, json={"followed": True})

    intercept_transport(monkeypatch, answer)

    with pytest.raises(GitHubError) as info:
        GitHubAdapter(REPO, SENTINEL).get_pull_request_status(7)

    assert str(info.value) == (
        f"GET /repos/{REPO}/pulls/7 failed: the host answered a redirect (301); "
        "no redirect is followed"
    )
    assert seen == [f"/repos/{REPO}/pulls/7"]


# --- values in URL paths --------------------------------------------------------------------


def _path_of(request: httpx2.Request) -> bytes:
    return request.url.raw_path.split(b"?")[0]


def test_a_content_path_is_percent_encoded_except_its_slashes() -> None:
    seen: list[tuple[str, bytes]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.method, _path_of(request)))
        return httpx2.Response(200, json={"commit": {"sha": COMMIT}})

    _sentinel_adapter(handler).commit_file("deploy/a b#.yaml", "x", "feat/x", "m")

    path = f"/repos/{REPO}/contents/deploy/a%20b%23.yaml".encode()
    assert seen == [("PUT", path)]


@pytest.mark.parametrize(
    "path",
    ["..", ".", "../../../user/x", "a/../b", "a/./b", "a//b", "/a", "a/", ""],
)
def test_a_content_path_that_would_leave_its_path_is_a_caller_s_error_and_sends_nothing(
    path: str,
) -> None:
    """``quote`` keeps ``.`` and httpx2 removes dot segments: ``commit_file("../../../user/x")``
    sent a PUT, with the token, to ``/repos/user/x``."""
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"sha": "blob", "commit": {"sha": COMMIT}})

    with pytest.raises(ValueError, match="a part of a path must not be empty"):
        _sentinel_adapter(handler).commit_file(path, "x", "feat/x", "m")

    assert seen == []


# --- the surface: what the adapter can do, and what a write sends ---------------------------


def test_the_adapter_has_exactly_these_public_methods() -> None:
    """L15: GORA's adapter has no merge operation. Enabling the host's auto-merge is not a merge:
    the host merges, when its rules are met (release-model section 4, ADR-022 section 7).

    The list is written out. A method added, renamed or removed is a red test and a reviewed
    edit of this list.
    """
    public = [name for name in dir(GitHubAdapter) if not name.startswith("_")]

    assert public == [
        "auto_merge",
        "branch_rules",
        "close_pull_request",
        "closed_pull_request",
        "commit_file",
        "commit_statuses",
        "commit_tree",
        "compare",
        "create_branch",
        "create_commit",
        "create_pull_request",
        "create_tag",
        "create_tree",
        "enable_auto_merge",
        "file_at",
        "find_open_pull_request",
        "get_pull_request_status",
        "post_status",
        "write_branch",
    ]
    assert not [name for name in public if "merge" in name and name not in AUTO_MERGE]


# The two methods that name auto-merge: one enables the host's request, one reads it back.
AUTO_MERGE = ("auto_merge", "enable_auto_merge")


# One body that every write can read its answer from.
_WRITE_RESPONSE = {"commit": {"sha": COMMIT}, **_PULL_REQUEST}


def _sent(call: Callable[[GitHubAdapter], object]) -> list[tuple[str, str, dict[str, Any]]]:
    """Each request ``call`` makes: its method, its path, its whole JSON body."""
    sent: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append((request.method, request.url.path, json.loads(request.content)))
        return httpx2.Response(200, json=_WRITE_RESPONSE)

    call(_adapter(handler))
    return sent


def test_create_branch_sends_a_ref_and_a_sha() -> None:
    sent = _sent(lambda adapter: adapter.create_branch("feature", "abc123"))

    assert sent == [
        ("POST", f"/repos/{REPO}/git/refs", {"ref": "refs/heads/feature", "sha": "abc123"})
    ]


@pytest.mark.parametrize(
    ("sha", "extra"),
    [(None, {}), ("old", {"sha": "old"})],
    ids=["create", "update"],
)
def test_commit_file_sends_no_author_committer_or_signature(
    sha: str | None, extra: dict[str, str]
) -> None:
    """ADR-023: GitHub signs an App's commit only when the request names none of the three."""
    sent = _sent(
        lambda adapter: adapter.commit_file("release-manifest.yaml", "x", "feature", "m", sha=sha)
    )

    body = {"message": "m", "content": base64.b64encode(b"x").decode(), "branch": "feature"}
    assert sent == [("PUT", f"/repos/{REPO}/contents/release-manifest.yaml", body | extra)]


def test_create_pull_request_sends_a_head_a_base_a_title_and_a_body() -> None:
    sent = _sent(lambda adapter: adapter.create_pull_request("feature", "main", "t", "b"))

    body = {"head": "feature", "base": "main", "title": "t", "body": "b"}
    assert sent == [("POST", f"/repos/{REPO}/pulls", body)]


# --- the writer's answers are read as the reader reads its own ------------------------------

PULL_REQUEST_READS: dict[str, Callable[[GitHubAdapter], object]] = {
    "create_pull_request": lambda a: a.create_pull_request("b", "main", "t", "body"),
    "get_pull_request_status": lambda a: a.get_pull_request_status(7),
    "find_open_pull_request": lambda a: a.find_open_pull_request("b"),
}


def _pull_request_json(**fields: str | None) -> bytes:
    """A pull request as the host sends it; a field is its raw JSON, and None leaves it out."""
    values: dict[str, str | None] = {
        "number": "7",
        "node_id": f'"{NODE_ID}"',
        "html_url": '"u"',
        "state": '"open"',
        "head": f'{{"ref": "feature", "sha": "{HEAD_SHA}"}}',
        "base": '{"ref": "main"}',
        "title": '"t"',
    }
    values.update(fields)
    members = [f'"{key}": {value}' for key, value in values.items() if value is not None]
    return ("{" + ", ".join(members) + "}").encode()


def _answering(operation: str, body: bytes) -> bytes:
    """The body an operation reads: the search for a pull request answers a list of them."""
    return b"[" + body + b"]" if operation == "find_open_pull_request" else body


def _pull_request_reader(operation: str, body: bytes, audit: AuditLogger) -> object:
    answer = _answering(operation, body)
    adapter = _adapter(lambda request: httpx2.Response(200, content=answer), audit)
    return PULL_REQUEST_READS[operation](adapter)


@pytest.mark.parametrize("operation", sorted(PULL_REQUEST_READS))
@pytest.mark.parametrize(
    "number",
    ["1e400", "-1e400", "true", "false", '"7"', "0", "-3", "7.0", "1.5", "null", "[7]", str(2**63)],
)
def test_a_pull_request_number_that_is_not_an_int_in_range_is_a_github_error(
    operation: str, number: str
) -> None:
    """``int(1e400)`` was an ``OverflowError`` that left the adapter after the pull request was
    made; ``int(True)`` was 1. The number is exactly an int from 1 to 2**63 - 1."""
    audit = _CapturingAudit()

    with pytest.raises(GitHubError, match="unexpected response"):
        _pull_request_reader(operation, _pull_request_json(number=number), audit)

    assert audit.events == []


@pytest.mark.parametrize("operation", sorted(PULL_REQUEST_READS))
@pytest.mark.parametrize("number", [1, 2**63 - 1])
def test_a_pull_request_number_at_either_end_of_the_range_is_read(
    operation: str, number: int
) -> None:
    pr = _pull_request_reader(operation, _pull_request_json(number=str(number)), AuditLogger())

    assert isinstance(pr, PullRequest)
    assert pr.number == number


@pytest.mark.parametrize("operation", sorted(PULL_REQUEST_READS))
@pytest.mark.parametrize(
    "node_id",
    ["", "PR kwDOAbc123", "PR_kwDOAbcé", "P" * 256],
    ids=["empty", "space", "non-ascii", "256-characters"],
)
def test_a_pull_request_whose_node_id_is_not_the_host_s_form_is_a_github_error(
    operation: str, node_id: str
) -> None:
    """The id names the pull request in a GraphQL call, so an id that is empty, holds a space or
    a character beyond printable ASCII, or is longer than 255 characters is refused when read,
    and the error never shows it."""
    audit = _CapturingAudit()

    with pytest.raises(GitHubError, match="unexpected response") as info:
        _pull_request_reader(
            operation, _pull_request_json(node_id=json.dumps(node_id, ensure_ascii=True)), audit
        )

    assert node_id not in str(info.value) or node_id == ""
    assert audit.events == []


@pytest.mark.parametrize("operation", sorted(PULL_REQUEST_READS))
@pytest.mark.parametrize("node_id", ["P" * 255, "PR_kwDOAbc123"])
def test_a_pull_request_node_id_of_the_host_s_form_is_read(operation: str, node_id: str) -> None:
    pr = _pull_request_reader(operation, _pull_request_json(node_id=f'"{node_id}"'), AuditLogger())

    assert isinstance(pr, PullRequest)
    assert pr.node_id == node_id


BAD_FIELDS = {
    "no-html_url": {"html_url": None},
    "html_url-a-number": {"html_url": "5"},
    "state-null": {"state": "null"},
    "no-title": {"title": None},
    "title-a-list": {"title": '["t"]'},
    "no-head": {"head": None},
    "head-a-string": {"head": '"feature"'},
    "head-without-ref": {"head": "{}"},
    "head-ref-a-number": {"head": '{"ref": 5}'},
    "head-without-sha": {"head": '{"ref": "feature"}'},
    "head-sha-not-a-commit": {"head": '{"ref": "feature", "sha": "abc"}'},
    "no-node_id": {"node_id": None},
    "node_id-a-number": {"node_id": "5"},
    "no-base": {"base": None},
    "base-null": {"base": "null"},
    "base-without-ref": {"base": '{"name": "main"}'},
    "base-ref-null": {"base": '{"ref": null}'},
}


@pytest.mark.parametrize("operation", sorted(PULL_REQUEST_READS))
@pytest.mark.parametrize("fields", list(BAD_FIELDS.values()), ids=list(BAD_FIELDS))
def test_a_pull_request_field_that_is_not_a_string_is_a_github_error_and_has_no_default(
    operation: str, fields: dict[str, str | None]
) -> None:
    audit = _CapturingAudit()

    with pytest.raises(GitHubError, match="unexpected response"):
        _pull_request_reader(operation, _pull_request_json(**fields), audit)

    assert audit.events == []


@pytest.mark.parametrize(
    "commit",
    [
        '{"sha": "c"}',
        '{"sha": "' + COMMIT.upper() + '"}',
        '{"sha": "' + COMMIT[:-1] + '"}',
        '{"sha": 7}',
        '{"sha": null}',
        "{}",
        '"' + COMMIT + '"',
        "null",
    ],
)
def test_a_commit_sha_that_is_not_a_git_object_name_is_a_github_error(commit: str) -> None:
    audit = _CapturingAudit()
    adapter = _adapter(
        lambda request: httpx2.Response(200, content=f'{{"commit": {commit}}}'.encode()), audit
    )

    with pytest.raises(GitHubError, match="unexpected response"):
        adapter.commit_file("release-manifest.yaml", "x", "feature", "m")

    assert audit.events == []


@pytest.mark.parametrize("body", ["{}", "null", "0", '""', "false", "7", '{"number": 5}'])
def test_a_search_answer_that_is_not_a_list_is_a_github_error_not_no_pull_request(
    body: str,
) -> None:
    """A falsy body, ``{}``, ``null``, ``0``, ``""`` or ``false``, was "no open pull request"."""
    adapter = _adapter(lambda request: httpx2.Response(200, content=body.encode()))

    with pytest.raises(GitHubError, match="unexpected response"):
        adapter.find_open_pull_request("feature")


@pytest.mark.parametrize("item", ["1", '"x"', "null", "[]", "[1]"])
def test_a_search_answer_whose_item_is_not_an_object_is_a_github_error(item: str) -> None:
    adapter = _adapter(lambda request: httpx2.Response(200, content=f"[{item}]".encode()))

    with pytest.raises(GitHubError, match="unexpected response"):
        adapter.find_open_pull_request("feature")


def test_an_empty_list_is_no_open_pull_request() -> None:
    adapter = _adapter(lambda request: httpx2.Response(200, content=b"[]"))

    assert adapter.find_open_pull_request("feature") is None


# --- create_tag -------------------------------------------------------------------------------

TAG = "v1.2.0-rc"
MESSAGE = "gora 1.2.0-rc\n\nGora-candidate: gora 1.2.0-rc sha256:" + "0" * 64 + "\n"
TAG_BODY = {"tag": TAG, "message": MESSAGE, "object": COMMIT, "type": "commit"}


@dataclass
class Fault:
    """What goes wrong with one kind of request of ``GitHost``."""

    status: int | None = None  # answer with this error status
    error: type[httpx2.RequestError] | None = None  # or raise this transport error
    after: bool = False  # the request takes effect first, and then fails
    on: int | None = None  # only the nth request of its kind
    before: Callable[[], None] | None = None  # something else happens first: another writer
    change: Callable[[Any], Any] | None = None  # the answer, with a defect; the status is kept
    effective: bool = True  # with ``change``: whether the request took effect


class GitHost:
    """A stateful fake of the five endpoints ``create_tag`` uses.

    It holds refs and tag objects, records each request (method, path under the repository, JSON
    body) and fails a kind of request, by method and route, as a ``Fault`` says.
    """

    def __init__(self) -> None:
        self.refs: dict[str, tuple[str, str]] = {}  # tag name -> (object type, sha)
        self.objects: dict[str, dict[str, str]] = {}  # sha -> tag, message, object, type
        self.requests: list[tuple[str, str, Any]] = []
        self.faults: dict[tuple[str, str], Fault] = {}
        self._counts: dict[tuple[str, str], int] = {}

    def add_tag(self, name: str, commit: str, message: str, *, kind: str = "commit") -> str:
        """Another writer made an annotated tag; its object is ``kind``."""
        sha = hashlib.sha1(f"{name} {commit} {message} {kind}".encode()).hexdigest()
        self.objects[sha] = {"tag": name, "message": message, "object": commit, "type": kind}
        self.refs[name] = ("tag", sha)
        return sha

    def add_lightweight(self, name: str, commit: str) -> None:
        self.refs[name] = ("commit", commit)

    def fail(self, method: str, route: str, **fault: Any) -> None:
        self.faults[(method, route)] = Fault(**fault)

    def writes(self) -> list[tuple[str, str, Any]]:
        return [request for request in self.requests if request[0] != "GET"]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        method = request.method
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        body = json.loads(request.content) if request.content else None
        self.requests.append((method, path, body))
        key = (method, self._route(path))
        self._counts[key] = self._counts.get(key, 0) + 1
        fault = self.faults.get(key)
        if fault is not None and fault.on not in (None, self._counts[key]):
            fault = None
        if fault is not None and fault.before is not None:
            fault.before()
        if fault is not None and not fault.after and fault.change is None:
            return self._failing(fault, request)
        effective = fault is None or fault.effective
        status, answer = self._serve(method, path, body, effective)
        if fault is None:
            return httpx2.Response(status, json=answer)
        if fault.change is not None:
            return httpx2.Response(status, json=fault.change(answer))
        return self._failing(fault, request)

    @staticmethod
    def _route(path: str) -> str:
        for prefix, route in (
            ("/git/matching-refs/tags/", "matching-refs"),
            ("/git/ref/tags/", "ref"),
            ("/git/tags", "tags"),
            ("/git/refs", "refs"),
        ):
            if path.startswith(prefix):
                return route
        raise AssertionError(f"a request to a path the fake does not serve: {path}")

    @staticmethod
    def _failing(fault: Fault, request: httpx2.Request) -> httpx2.Response:
        if fault.error is not None:
            raise fault.error("boom", request=request)
        assert fault.status is not None
        return httpx2.Response(fault.status, json={"message": "Validation failed"})

    def _serve(self, method: str, path: str, body: Any, effective: bool) -> tuple[int, Any]:
        if method == "GET" and path.startswith("/git/matching-refs/tags/"):
            asked = "refs/tags/" + path.removeprefix("/git/matching-refs/tags/")
            return 200, [
                {"ref": f"refs/tags/{name}", "object": {"type": kind, "sha": sha}}
                for name, (kind, sha) in self.refs.items()
                if f"refs/tags/{name}".startswith(asked)
            ]
        if method == "GET" and path.startswith("/git/ref/tags/"):
            name = path.removeprefix("/git/ref/tags/")
            if name not in self.refs:
                return 404, {"message": "Not Found"}
            kind, sha = self.refs[name]
            return 200, {"ref": f"refs/tags/{name}", "object": {"type": kind, "sha": sha}}
        if method == "GET" and path.startswith("/git/tags/"):
            sha = path.removeprefix("/git/tags/")
            held = self.objects.get(sha)
            if held is None:
                return 404, {"message": "Not Found"}
            return 200, {
                "sha": sha,
                "tag": held["tag"],
                "message": held["message"],
                "object": {"type": held["type"], "sha": held["object"]},
            }
        if method == "POST" and path == "/git/tags":
            sha = hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest()
            if effective:
                self.objects[sha] = {
                    "tag": body["tag"],
                    "message": body["message"],
                    "object": body["object"],
                    "type": body["type"],
                }
            return 201, {
                "sha": sha,
                "tag": body["tag"],
                "message": body["message"],
                "object": {"type": body["type"], "sha": body["object"]},
            }
        if method == "POST" and path == "/git/refs":
            name = body["ref"].removeprefix("refs/tags/")
            if name in self.refs:
                return 422, {"message": "Reference already exists"}
            if effective:
                self.refs[name] = ("tag", body["sha"])
            return 201, {"ref": body["ref"], "object": {"type": "tag", "sha": body["sha"]}}
        raise AssertionError(f"a request the fake does not serve: {method} {path}")


def _tagger(host: GitHost, audit: AuditLogger) -> GitHubAdapter:
    return GitHubAdapter(REPO, "ghs_-test-token", audit=audit, transport=mock_transport(host))


def _outcome(audit: _CapturingAudit) -> str:
    """The outcome of the one ``github.create_tag`` event the call ended in."""
    events = [e for e in audit.events if e["action"] == "github.create_tag"]
    assert len(events) == 1
    details = events[0]["details"]
    assert details["repo"] == REPO
    assert set(details) <= {"repo", "name", "commit", "outcome", "object"}
    return str(details["outcome"])


def _actions(audit: _CapturingAudit) -> list[str]:
    return [str(e["action"]) for e in audit.events]


@pytest.mark.parametrize("name", ["", "main", "v1", "v1.2.0 rc", "../v1.0.0", "/v1.0.0", 7])
def test_a_name_that_is_not_a_version_tag_is_a_caller_s_error_and_sends_nothing(name: Any) -> None:
    host, audit = GitHost(), _CapturingAudit()

    with pytest.raises(ValueError):
        _tagger(host, audit).create_tag(name, COMMIT, MESSAGE)

    assert host.requests == []
    assert audit.events == []


@pytest.mark.parametrize(
    "commit", ["", "abc", COMMIT.upper(), COMMIT[:-1], COMMIT + "0", "g" * 40, None, 7]
)
def test_a_commit_that_is_not_a_git_object_name_is_a_caller_s_error_and_sends_nothing(
    commit: Any,
) -> None:
    host, audit = GitHost(), _CapturingAudit()

    with pytest.raises(ValueError):
        _tagger(host, audit).create_tag(TAG, commit, MESSAGE)

    assert host.requests == []
    assert audit.events == []


@pytest.mark.parametrize("message", ["", None, 5, b"x"])
def test_a_message_that_is_not_a_non_empty_string_is_a_caller_s_error_and_sends_nothing(
    message: Any,
) -> None:
    host, audit = GitHost(), _CapturingAudit()

    with pytest.raises(ValueError):
        _tagger(host, audit).create_tag(TAG, COMMIT, message)

    assert host.requests == []
    assert audit.events == []


@pytest.mark.parametrize(("name", "asked"), [(TAG, "v"), ("api/v1.2.0-rc", "api/v")])
def test_a_missing_tag_is_made_as_an_object_and_then_a_ref(name: str, asked: str) -> None:
    host, audit = GitHost(), _CapturingAudit()

    tag = _tagger(host, audit).create_tag(name, COMMIT, MESSAGE)

    assert tag == Tag(name, COMMIT, MESSAGE)
    _, object_sha = host.refs[name]
    assert host.requests == [
        ("GET", f"/git/matching-refs/tags/{asked}", None),
        ("POST", "/git/tags", {**TAG_BODY, "tag": name}),
        ("POST", "/git/refs", {"ref": f"refs/tags/{name}", "sha": object_sha}),
    ]
    assert [(e["action"], e["details"]) for e in audit.events] == [
        (
            "github.create_tag_object",
            {"repo": REPO, "name": name, "commit": COMMIT, "object": object_sha},
        ),
        (
            "github.create_tag",
            {
                "repo": REPO,
                "name": name,
                "commit": COMMIT,
                "outcome": "created",
                "object": object_sha,
            },
        ),
    ]
    assert "Gora-candidate" not in json.dumps(audit.events)  # no message text in an event


def test_a_tag_whose_name_only_starts_with_the_name_is_not_the_tag() -> None:
    """``matching-refs`` matches a prefix: only the exact name counts, and no 404 is read."""
    host, audit = GitHost(), _CapturingAudit()
    host.add_tag("v1.2.0-rc-2", OTHER_COMMIT, "other\n")

    tag = _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert tag == Tag(TAG, COMMIT, MESSAGE)
    assert [method for method, _, _ in host.requests] == ["GET", "POST", "POST"]
    assert _outcome(audit) == "created"


@pytest.mark.parametrize("name", [TAG, "api/v1.2.0-rc"])
def test_a_tag_that_is_there_as_asked_is_returned_and_nothing_is_written(name: str) -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.add_tag(name, COMMIT, MESSAGE)

    tag = _tagger(host, audit).create_tag(name, COMMIT, MESSAGE)

    assert tag == Tag(name, COMMIT, MESSAGE)
    assert host.writes() == []
    assert _actions(audit) == ["github.create_tag"]
    assert _outcome(audit) == "present"


CONFLICTS: dict[str, Callable[[GitHost], object]] = {
    "another-commit": lambda host: host.add_tag(TAG, OTHER_COMMIT, MESSAGE),
    "another-message": lambda host: host.add_tag(TAG, COMMIT, MESSAGE + "x"),
    "message-without-its-last-newline": lambda host: host.add_tag(TAG, COMMIT, MESSAGE[:-1]),
    "message-with-a-newline-more": lambda host: host.add_tag(TAG, COMMIT, MESSAGE + "\n"),
    "a-lightweight-tag": lambda host: host.add_lightweight(TAG, COMMIT),
}


def test_the_adapters_tag_exists_error_is_the_ports_and_a_github_error() -> None:
    """A service catches the port's, and the command line's ``except GitHubError`` still does."""
    assert issubclass(GitHubTagExistsError, TagExistsError)
    assert issubclass(GitHubTagExistsError, GitHubError)


@pytest.mark.parametrize("conflict", list(CONFLICTS.values()), ids=list(CONFLICTS))
def test_a_tag_that_is_there_with_another_commit_or_message_is_refused_and_nothing_is_written(
    conflict: Callable[[GitHost], object],
) -> None:
    host, audit = GitHost(), _CapturingAudit()
    conflict(host)
    before = dict(host.refs)

    with pytest.raises(TagExistsError) as info:
        _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert isinstance(info.value, GitHubError)
    assert isinstance(info.value, GitHubTagExistsError)
    assert "never moves" in str(info.value)
    assert COMMIT not in str(info.value)
    assert "Gora-candidate" not in str(info.value)
    assert host.writes() == []
    assert host.refs == before
    assert _actions(audit) == ["github.create_tag"]
    assert _outcome(audit) == "refused"


def test_a_ref_that_fails_with_422_after_another_writer_made_the_same_tag_is_present() -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.fail("POST", "refs", status=422, before=lambda: host.add_tag(TAG, COMMIT, MESSAGE))

    tag = _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert tag == Tag(TAG, COMMIT, MESSAGE)
    assert [m + " " + p.split("/")[2] for m, p, _ in host.requests] == [
        "GET matching-refs",
        "POST tags",
        "POST refs",
        "GET matching-refs",
        "GET ref",
        "GET tags",
    ]
    assert _actions(audit) == ["github.create_tag_object", "github.create_tag"]
    assert _outcome(audit) == "present"


def test_a_ref_that_fails_with_422_after_another_writer_made_another_tag_is_refused() -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.fail("POST", "refs", status=422, before=lambda: host.add_tag(TAG, OTHER_COMMIT, MESSAGE))

    with pytest.raises(TagExistsError):
        _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert len([r for r in host.requests if r[:2] == ("POST", "/git/refs")]) == 1
    assert host.refs[TAG][0] == "tag"
    assert host.objects[host.refs[TAG][1]]["object"] == OTHER_COMMIT  # never moved
    assert _outcome(audit) == "refused"


def test_a_ref_that_fails_with_422_and_leaves_none_is_failed_with_its_own_error() -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.fail("POST", "refs", status=422)

    with pytest.raises(GitHubError) as info:
        _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert not isinstance(info.value, TagExistsError)
    assert str(info.value) == f"POST /repos/{REPO}/git/refs -> 422: Validation failed"
    assert host.refs == {}
    # The object was made and no ref names it; the write is never retried.
    assert len([r for r in host.requests if r[:2] == ("POST", "/git/refs")]) == 1
    assert _actions(audit) == ["github.create_tag_object", "github.create_tag"]
    assert _outcome(audit) == "failed"


def test_a_ref_that_times_out_after_it_was_made_is_present() -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.fail("POST", "refs", error=httpx2.ReadTimeout, after=True)

    tag = _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert tag == Tag(TAG, COMMIT, MESSAGE)
    assert len(host.writes()) == 2  # the object and the ref, once each
    assert _outcome(audit) == "present"


def test_a_ref_that_fails_to_connect_is_failed_with_its_own_error() -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.fail("POST", "refs", error=httpx2.ConnectError)

    with pytest.raises(GitHubError, match="ConnectError"):
        _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert host.refs == {}
    assert _outcome(audit) == "failed"


@pytest.mark.parametrize("made", [False, True], ids=["no-ref", "ref-made"])
def test_a_read_again_that_fails_leaves_the_error_of_the_ref_and_a_later_call_settles_it(
    made: bool,
) -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.fail("POST", "refs", error=httpx2.ReadTimeout, after=made)
    host.fail("GET", "matching-refs", status=500, on=2)

    with pytest.raises(GitHubError) as info:
        _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert str(info.value).startswith(f"POST /repos/{REPO}/git/refs failed")
    assert "ReadTimeout" in str(info.value)
    assert _outcome(audit) == "failed"
    assert (TAG in host.refs) is made  # whether it exists is unknown to the call, not to the host

    host.faults.clear()
    later = _CapturingAudit()
    assert _tagger(host, later).create_tag(TAG, COMMIT, MESSAGE) == Tag(TAG, COMMIT, MESSAGE)
    assert _outcome(later) == ("present" if made else "created")


def test_a_tag_object_that_fails_is_failed_and_no_ref_is_made() -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.fail("POST", "tags", status=500)

    with pytest.raises(GitHubError, match="500"):
        _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert host.refs == {}
    assert [(m, p) for m, p, _ in host.writes()] == [("POST", "/git/tags")]
    assert _actions(audit) == ["github.create_tag"]
    assert _outcome(audit) == "failed"


TAG_OBJECT_DEFECTS: dict[str, Callable[[Any], Any]] = {
    "sha-not-an-object-name": lambda body: {**body, "sha": "short"},
    "sha-a-number": lambda body: {**body, "sha": 7},
    "another-name": lambda body: {**body, "tag": "v9.9.9-rc"},
    "another-commit": lambda body: {**body, "object": {"type": "commit", "sha": OTHER_COMMIT}},
    "a-tag-not-a-commit": lambda body: {**body, "object": {"type": "tag", "sha": COMMIT}},
    "a-message-with-a-newline-more": lambda body: {**body, "message": body["message"] + "\n"},
    "a-message-not-a-string": lambda body: {**body, "message": 5},
    "no-message": lambda body: {k: v for k, v in body.items() if k != "message"},
    "no-object": lambda body: {k: v for k, v in body.items() if k != "object"},
}


@pytest.mark.parametrize("defect", list(TAG_OBJECT_DEFECTS.values()), ids=list(TAG_OBJECT_DEFECTS))
def test_a_tag_object_answer_that_does_not_match_what_was_sent_is_failed_and_no_ref_is_made(
    defect: Callable[[Any], Any],
) -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.fail("POST", "tags", change=defect)

    with pytest.raises(GitHubError, match="unexpected response") as info:
        _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert not isinstance(info.value, TagExistsError)
    assert host.refs == {}
    assert [(m, p) for m, p, _ in host.writes()] == [("POST", "/git/tags")]
    assert _actions(audit) == ["github.create_tag"]  # no object is recorded that was not checked
    assert _outcome(audit) == "failed"


TAG_REF_DEFECTS: dict[str, Callable[[Any], Any]] = {
    "another-ref": lambda body: {**body, "ref": "refs/tags/v9.9.9-rc"},
    "a-branch": lambda body: {**body, "ref": f"refs/heads/{TAG}"},
    "no-ref": lambda body: {k: v for k, v in body.items() if k != "ref"},
    "a-commit-object": lambda body: {**body, "object": {**body["object"], "type": "commit"}},
    "another-object": lambda body: {**body, "object": {**body["object"], "sha": OTHER_COMMIT}},
    "object-not-an-object": lambda body: {**body, "object": "tag"},
    "no-object": lambda body: {k: v for k, v in body.items() if k != "object"},
}


@pytest.mark.parametrize("defect", list(TAG_REF_DEFECTS.values()), ids=list(TAG_REF_DEFECTS))
def test_a_ref_answer_that_does_not_match_is_present_when_the_ref_was_made(
    defect: Callable[[Any], Any],
) -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.fail("POST", "refs", change=defect)

    tag = _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert tag == Tag(TAG, COMMIT, MESSAGE)
    assert len(host.writes()) == 2
    assert _outcome(audit) == "present"


@pytest.mark.parametrize("defect", list(TAG_REF_DEFECTS.values()), ids=list(TAG_REF_DEFECTS))
def test_a_ref_answer_that_does_not_match_is_failed_with_the_check_s_error_when_none_was_made(
    defect: Callable[[Any], Any],
) -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.fail("POST", "refs", change=defect, effective=False)

    with pytest.raises(GitHubError, match="unexpected response") as info:
        _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert str(info.value).startswith(f"POST /repos/{REPO}/git/refs failed: unexpected response")
    assert host.refs == {}
    assert _outcome(audit) == "failed"


def test_a_first_read_that_fails_writes_nothing() -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.fail("GET", "matching-refs", status=500)

    with pytest.raises(GitHubError, match="500"):
        _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert host.writes() == []
    assert _actions(audit) == ["github.create_tag"]
    assert _outcome(audit) == "failed"


def test_a_tag_of_a_tag_the_reader_refuses_is_failed_and_nothing_is_written() -> None:
    host, audit = GitHost(), _CapturingAudit()
    host.add_tag(TAG, COMMIT, MESSAGE, kind="tag")

    with pytest.raises(GitHubError, match="unexpected response") as info:
        _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert not isinstance(info.value, TagExistsError)
    assert host.writes() == []
    assert _outcome(audit) == "failed"


def test_a_tag_that_is_listed_and_then_gone_is_failed_not_created() -> None:
    """The ref was listed and its read is a 404: no 404 is read as "absent"."""
    host, audit = GitHost(), _CapturingAudit()
    host.add_tag(TAG, COMMIT, MESSAGE)
    host.fail("GET", "ref", status=404)

    with pytest.raises(GitHubError, match="404"):
        _tagger(host, audit).create_tag(TAG, COMMIT, MESSAGE)

    assert host.writes() == []
    assert _outcome(audit) == "failed"


# --- create_tag on the answers recorded on gora-sandbox -------------------------------------
#
# The rehearsal's first run (``Rehearsal``, run 46214006635) made ``v0.0.1-rc`` in
# ``gora-tools/gora-sandbox`` as GORA's App; its answers are ``tests/fixtures/github/sandbox-*``.

SANDBOX = "gora-tools/gora-sandbox"
SANDBOX_TAG = "v0.0.1-rc"
SANDBOX_COMMIT = "66eb2fb5b7f3b9707e5007eaf4bb6aaf47b3d382"
SANDBOX_OBJECT = "64f8732f583b97dcd472a7021461c42949c48d4a"
_SANDBOX_REPO_PATH = f"/repos/{SANDBOX}"
_MATCHING = ("GET", f"{_SANDBOX_REPO_PATH}/git/matching-refs/tags/v")
_POST_TAGS = ("POST", f"{_SANDBOX_REPO_PATH}/git/tags")
_POST_REFS = ("POST", f"{_SANDBOX_REPO_PATH}/git/refs")
_GET_REF = ("GET", f"{_SANDBOX_REPO_PATH}/git/ref/tags/{SANDBOX_TAG}")
_GET_TAG = ("GET", f"{_SANDBOX_REPO_PATH}/git/tags/{SANDBOX_OBJECT}")


def _sandbox_message(digest: str = "a") -> str:
    """The message of the rehearsal's tag, as ``rc_tag_message`` builds it for this digest."""
    commit = Commit(
        sha=SANDBOX_COMMIT, message="feat: rehearse the tag writer", changed=frozenset()
    )
    candidate = Candidate(commit=commit, version=Version.parse("0.0.1-rc"), changes=(commit,))
    return rc_tag_message(
        candidate,
        artifact="sandbox",
        image="ghcr.io/gora-tools/sandbox",
        digest="sha256:" + digest * 64,
        policy_digest="sha256:" + "b" * 64,
    )


def _recorded_message() -> str:
    """The message the host stored, read from the recorded answer and never retyped."""
    message = replay("sandbox-post-tag").json()["message"]
    assert isinstance(message, str)
    return message


class SandboxHost:
    """The recorded answers, routed by method and path; each key serves its list in order."""

    def __init__(self, routes: dict[tuple[str, str], list[str]]) -> None:
        self.routes = {key: list(names) for key, names in routes.items()}
        self.requests: list[tuple[str, str]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        key = (request.method, request.url.path)
        self.requests.append(key)
        names = self.routes.get(key)
        assert names, f"a request nothing recorded answers: {key}"
        return replay(names.pop(0))


def _sandbox_tagger(host: SandboxHost, audit: AuditLogger) -> GitHubAdapter:
    return GitHubAdapter(SANDBOX, "ghs_-test-token", audit=audit, transport=mock_transport(host))


def _sandbox_outcome(audit: _CapturingAudit) -> str:
    events = [e for e in audit.events if e["action"] == "github.create_tag"]
    assert len(events) == 1
    return str(events[0]["details"]["outcome"])


def _sandbox_created() -> dict[tuple[str, str], list[str]]:
    return {
        _MATCHING: ["sandbox-tag-refs-none"],
        _POST_TAGS: ["sandbox-post-tag"],
        _POST_REFS: ["sandbox-post-ref"],
    }


def _sandbox_present() -> dict[tuple[str, str], list[str]]:
    return {
        _MATCHING: ["sandbox-tag-refs"],
        _GET_REF: ["sandbox-ref-tag-v0.0.1-rc"],
        _GET_TAG: ["sandbox-tag-v0.0.1-rc"],
    }


def test_sandbox_message_is_what_rc_tag_message_builds_and_recorded_accepts_it() -> None:
    message = _recorded_message()

    assert message == _sandbox_message()
    assert message.endswith("\n") and not message.endswith("\n\n")
    assert recorded(SANDBOX_TAG, message, artifact="sandbox", tag_prefix="") is not None


def test_sandbox_a_missing_tag_is_created_on_the_recorded_answers() -> None:
    host, audit = SandboxHost(_sandbox_created()), _CapturingAudit()
    message = _recorded_message()

    tag = _sandbox_tagger(host, audit).create_tag(SANDBOX_TAG, SANDBOX_COMMIT, message)

    assert tag == Tag(SANDBOX_TAG, SANDBOX_COMMIT, message)
    assert host.requests == [_MATCHING, _POST_TAGS, _POST_REFS]
    assert [(e["action"], e["details"].get("outcome")) for e in audit.events] == [
        ("github.create_tag_object", None),
        ("github.create_tag", "created"),
    ]
    assert audit.events[0]["details"]["object"] == SANDBOX_OBJECT
    assert audit.events[1]["details"]["object"] == SANDBOX_OBJECT


def test_sandbox_a_tag_that_is_there_as_asked_is_present_and_nothing_is_written() -> None:
    host, audit = SandboxHost(_sandbox_present()), _CapturingAudit()
    message = _recorded_message()

    tag = _sandbox_tagger(host, audit).create_tag(SANDBOX_TAG, SANDBOX_COMMIT, message)

    assert tag == Tag(SANDBOX_TAG, SANDBOX_COMMIT, message)
    assert host.requests == [_MATCHING, _GET_REF, _GET_TAG]
    assert _actions(audit) == ["github.create_tag"]
    assert _sandbox_outcome(audit) == "present"


def test_sandbox_a_tag_that_is_there_with_another_message_is_refused() -> None:
    host, audit = SandboxHost(_sandbox_present()), _CapturingAudit()

    with pytest.raises(TagExistsError):
        _sandbox_tagger(host, audit).create_tag(
            SANDBOX_TAG, SANDBOX_COMMIT, _sandbox_message(digest="c")
        )

    assert host.requests == [_MATCHING, _GET_REF, _GET_TAG]
    assert _actions(audit) == ["github.create_tag"]
    assert _sandbox_outcome(audit) == "refused"


def test_sandbox_a_rulesets_422_on_the_ref_is_failed_with_its_cause_shown() -> None:
    """The recorded 422 of a ruleset, an update's, answers the write of the ref; the read again
    finds no ref. Its text holds line breaks, so GORA shows it on one line: the cause is shown."""
    routes = _sandbox_created()
    routes[_POST_REFS] = ["sandbox-patch-ref-refused"]
    routes[_MATCHING] = ["sandbox-tag-refs-none", "sandbox-tag-refs-none"]
    host, audit = SandboxHost(routes), _CapturingAudit()

    with pytest.raises(GitHubError) as info:
        _sandbox_tagger(host, audit).create_tag(SANDBOX_TAG, SANDBOX_COMMIT, _recorded_message())

    assert not isinstance(info.value, TagExistsError)
    assert host.requests == [_MATCHING, _POST_TAGS, _POST_REFS, _MATCHING]
    assert str(info.value) == (
        f"POST {_SANDBOX_REPO_PATH}/git/refs -> 422: "
        "Repository rule violations found Cannot update this protected ref."
    )
    assert _actions(audit) == ["github.create_tag_object", "github.create_tag"]
    assert _sandbox_outcome(audit) == "failed"


def test_sandbox_a_rulesets_422_on_a_deletion_is_a_github_error_of_the_same_form() -> None:
    path = f"{_SANDBOX_REPO_PATH}/git/refs/tags/{SANDBOX_TAG}"
    seen: list[tuple[str, str]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.method, request.url.path))
        return replay("sandbox-delete-ref-refused")

    core = HttpCore("ghs_-test-token", timeout=10.0, transport=mock_transport(handler))

    with pytest.raises(GitHubError) as info:
        core.send("DELETE", path)

    assert seen == [("DELETE", path)]
    assert str(info.value) == (
        f"DELETE {path} -> 422: Repository rule violations found Cannot delete this tag"
    )


# --- the stage loop's writes and reads (``gora reconcile``) ----------------------------------

TREE = "b3" * 20
PARENT = "ba" * 20
REFS = f"/repos/{REPO}/git/refs"
MATCHING = f"/repos/{REPO}/git/matching-refs/heads/{BRANCH}"


class _Routes:
    """GitHub as a table: ``(method, path)`` to the body it answers, or to a function of the
    request's JSON body. Every request is kept, with its parsed body."""

    def __init__(self, routes: dict[tuple[str, str], Any]) -> None:
        self.routes = routes
        self.requests: list[tuple[str, str, dict[str, Any]]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content) if request.content else {}
        key = (request.method, request.url.path)
        self.requests.append((*key, body))
        answer = self.routes.get(key)
        if answer is None:
            return httpx2.Response(404, json={"message": "Not Found"})
        if callable(answer):
            answer = answer(body)
        if isinstance(answer, httpx2.Response):
            return answer
        return httpx2.Response(200, json=answer)

    def adapter(self, audit: AuditLogger | None = None) -> GitHubAdapter:
        return _adapter(self, audit)

    @property
    def sent(self) -> list[tuple[str, str]]:
        return [(method, path) for method, path, _ in self.requests]


def _ref(sha: str, name: str = BRANCH) -> dict[str, Any]:
    return {"ref": f"refs/heads/{name}", "object": {"type": "commit", "sha": sha}}


def _commit_answer(body: dict[str, Any], **changes: Any) -> dict[str, Any]:
    made: dict[str, Any] = {
        "sha": COMMIT,
        "tree": {"sha": body["tree"]},
        "parents": [{"sha": parent} for parent in body["parents"]],
        "verification": {"verified": True, "reason": "valid"},
    }
    return made | changes


def test_create_tree_sends_a_base_and_one_file_and_is_audited() -> None:
    routes = _Routes({("POST", f"/repos/{REPO}/git/trees"): {"sha": TREE}})
    audit = _CapturingAudit()

    made = routes.adapter(audit).create_tree(PARENT, "state/dev/gora.yaml", "content: 1\n")

    assert made == TREE
    assert routes.requests == [
        (
            "POST",
            f"/repos/{REPO}/git/trees",
            {
                "base_tree": PARENT,
                "tree": [
                    {
                        "path": "state/dev/gora.yaml",
                        "mode": "100644",
                        "type": "blob",
                        "content": "content: 1\n",
                    }
                ],
            },
        )
    ]
    assert audit.events[0]["action"] == "github.create_tree"
    assert audit.events[0]["details"]["tree"] == TREE
    assert "content: 1" not in json.dumps(audit.events)


@pytest.mark.parametrize("path", ["", "..", "a/../b", "a//b", "/a"])
def test_a_tree_path_that_would_leave_its_path_is_refused_before_any_request(path: str) -> None:
    routes = _Routes({})

    with pytest.raises(ValueError, match="a part of a path must not be empty"):
        routes.adapter().create_tree(PARENT, path, "x")

    assert routes.requests == []


@pytest.mark.parametrize("sha", ["", "abc", "E5" * 20])
def test_a_tree_or_a_parent_that_is_no_object_name_is_refused_before_any_request(sha: str) -> None:
    routes = _Routes({})

    with pytest.raises(ValueError, match="git object name"):
        routes.adapter().create_tree(sha, "state/dev/gora.yaml", "x")
    with pytest.raises(ValueError, match="git object name"):
        routes.adapter().create_commit("m", TREE, sha)

    assert routes.requests == []


def test_create_commit_sends_a_message_a_tree_and_one_parent_and_nothing_else() -> None:
    """No author, no committer and no signature: GitHub then attributes the commit to the App and
    signs it (ADR-023 section 8)."""
    path = f"/repos/{REPO}/git/commits"
    routes = _Routes({("POST", path): _commit_answer})
    audit = _CapturingAudit()

    made = routes.adapter(audit).create_commit(
        "promote(dev): gora 0.1.0-rc\n\ntrailer", TREE, PARENT
    )

    assert (made.sha, made.verified, made.reason) == (COMMIT, True, "valid")
    assert routes.requests == [
        (
            "POST",
            path,
            {
                "message": "promote(dev): gora 0.1.0-rc\n\ntrailer",
                "tree": TREE,
                "parents": [PARENT],
            },
        )
    ]
    sent = routes.requests[0][2]
    assert not {"author", "committer", "signature"} & set(sent)
    event = audit.events[0]
    assert event["action"] == "github.create_commit"
    assert event["details"]["verified"] is True
    assert "trailer" not in json.dumps(audit.events)


def test_a_commit_the_host_does_not_verify_is_returned_with_its_reason() -> None:
    answer = {"verification": {"verified": False, "reason": "unsigned"}}
    routes = _Routes(
        {("POST", f"/repos/{REPO}/git/commits"): lambda b: _commit_answer(b, **answer)}
    )

    made = routes.adapter().create_commit("m", TREE, PARENT)

    assert (made.verified, made.reason) == (False, "unsigned")


def test_a_reason_that_is_not_a_word_is_shown_as_unknown() -> None:
    reason = {"verification": {"verified": False, "reason": "ghs_-sentinel in the host's words"}}
    routes = _Routes(
        {("POST", f"/repos/{REPO}/git/commits"): lambda b: _commit_answer(b, **reason)}
    )

    assert routes.adapter().create_commit("m", TREE, PARENT).reason == "unknown"


@pytest.mark.parametrize(
    "change",
    [
        {"sha": "c"},
        {"tree": {"sha": OTHER_COMMIT}},
        {"parents": []},
        {"parents": [{"sha": OTHER_COMMIT}]},
        {"parents": [{"sha": PARENT}, {"sha": OTHER_COMMIT}]},
        {"verification": None},
        {"verification": {"reason": "valid"}},
        {"verification": {"verified": "true", "reason": "valid"}},
        {"verification": {"verified": True}},
    ],
)
def test_a_commit_answer_that_is_not_the_one_asked_for_is_a_github_error(
    change: dict[str, Any],
) -> None:
    routes = _Routes(
        {("POST", f"/repos/{REPO}/git/commits"): lambda b: _commit_answer(b, **change)}
    )
    audit = _CapturingAudit()

    with pytest.raises(GitHubError, match="unexpected response"):
        routes.adapter(audit).create_commit("m", TREE, PARENT)

    assert audit.events == []


def test_write_branch_creates_an_absent_branch() -> None:
    routes = _Routes({("GET", MATCHING): [], ("POST", REFS): lambda b: _ref(b["sha"])})
    audit = _CapturingAudit()

    assert routes.adapter(audit).write_branch(BRANCH, COMMIT) == "created"

    assert routes.sent == [("GET", MATCHING), ("POST", REFS)]
    assert routes.requests[1][2] == {"ref": f"refs/heads/{BRANCH}", "sha": COMMIT}
    assert audit.events[0]["details"]["outcome"] == "created"


def test_write_branch_moves_a_branch_that_is_elsewhere_with_force() -> None:
    ref = f"/repos/{REPO}/git/refs/heads/{BRANCH}"
    routes = _Routes(
        {("GET", MATCHING): [_ref(OTHER_COMMIT)], ("PATCH", ref): lambda b: _ref(b["sha"])}
    )
    audit = _CapturingAudit()

    assert routes.adapter(audit).write_branch(BRANCH, COMMIT) == "updated"

    assert routes.sent == [("GET", MATCHING), ("PATCH", ref)]
    assert routes.requests[1][2] == {"sha": COMMIT, "force": True}
    assert audit.events[0]["details"]["outcome"] == "updated"


def test_write_branch_writes_nothing_when_the_branch_is_at_the_commit() -> None:
    routes = _Routes({("GET", MATCHING): [_ref(COMMIT), _ref(OTHER_COMMIT, BRANCH + "-x")]})
    audit = _CapturingAudit()

    assert routes.adapter(audit).write_branch(BRANCH, COMMIT) == "present"

    assert routes.sent == [("GET", MATCHING)]
    assert audit.events[0]["details"]["outcome"] == "present"


@pytest.mark.parametrize(
    "name", ["main", "feature", "gora", "release/gora/x", "refs/heads/gora/x", "", "GORA/x"]
)
def test_a_branch_outside_gora_is_refused_before_any_request_even_to_force(name: str) -> None:
    routes = _Routes({})

    with pytest.raises(ValueError, match="under gora/"):
        routes.adapter().write_branch(name, COMMIT)

    assert routes.requests == []


@pytest.mark.parametrize("name", ["gora/../main", "gora//x", "gora/./x"])
def test_a_branch_that_would_leave_its_path_is_refused_before_a_write(name: str) -> None:
    routes = _Routes({})

    with pytest.raises(ValueError, match="a part of a path must not be empty"):
        routes.adapter().write_branch(name, COMMIT)

    assert routes.requests == []


def test_a_list_of_branches_with_a_link_header_is_refused() -> None:
    paged = httpx2.Response(200, json=[], headers={"link": '<https://x>; rel="next"'})
    routes = _Routes({("GET", MATCHING): paged})

    with pytest.raises(GitHubError, match="Link header"):
        routes.adapter().write_branch(BRANCH, COMMIT)

    assert routes.sent == [("GET", MATCHING)]


@pytest.mark.parametrize(
    "answer",
    [{"ref": "refs/heads/gora/other", "object": {"type": "commit", "sha": COMMIT}}, "x"],
)
def test_a_ref_answer_that_is_not_the_one_sent_is_a_github_error(answer: Any) -> None:
    routes = _Routes({("GET", MATCHING): [], ("POST", REFS): answer})
    audit = _CapturingAudit()

    with pytest.raises(GitHubError, match="unexpected response"):
        routes.adapter(audit).write_branch(BRANCH, COMMIT)

    assert audit.events == []


def test_a_branch_list_outside_the_prefix_is_a_github_error() -> None:
    routes = _Routes({("GET", MATCHING): [_ref(COMMIT, "gora/elsewhere")]})

    with pytest.raises(GitHubError, match="unexpected response"):
        routes.adapter().write_branch(BRANCH, COMMIT)


def test_post_status_sends_the_context_gora_and_a_state() -> None:
    path = f"/repos/{REPO}/statuses/{COMMIT}"
    routes = _Routes({("POST", path): lambda b: {"state": b["state"], "context": b["context"]}})
    audit = _CapturingAudit()

    routes.adapter(audit).post_status(COMMIT, "pending", "GORA is preparing this promotion")

    assert routes.requests == [
        (
            "POST",
            path,
            {
                "state": "pending",
                "context": "gora",
                "description": "GORA is preparing this promotion",
            },
        )
    ]
    assert audit.events[0]["action"] == "github.post_status"
    assert audit.events[0]["details"]["context"] == "gora"


@pytest.mark.parametrize(
    ("state", "description"),
    [("error", "d"), ("", "d"), ("success", ""), ("success", "x" * 141), ("success", "a\nb")],
)
def test_a_status_that_is_not_one_of_gora_s_is_refused_before_any_request(
    state: Any, description: str
) -> None:
    routes = _Routes({})

    with pytest.raises(ValueError):
        routes.adapter().post_status(COMMIT, state, description)

    assert routes.requests == []


def test_a_status_the_host_made_otherwise_is_a_github_error() -> None:
    path = f"/repos/{REPO}/statuses/{COMMIT}"
    routes = _Routes({("POST", path): {"state": "success", "context": "gora"}})

    with pytest.raises(GitHubError, match="unexpected response"):
        routes.adapter().post_status(COMMIT, "pending", "d")


def _graphql(handler: Any) -> _Routes:
    return _Routes({("POST", "/graphql"): handler})


def _auto_merge_answer(**request: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "mergeMethod": "SQUASH",
        "commitHeadline": "promote(dev): gora 0.1.0-rc (#7)",
        "commitBody": "Gora-promotion: dev gora 0.1.0-rc sha256:aa",
    }
    return {"id": NODE_ID, "autoMergeRequest": found | request}


def test_enable_auto_merge_sends_the_input_the_host_takes_and_nothing_else() -> None:
    routes = _graphql(
        lambda b: {"data": {"enablePullRequestAutoMerge": {"pullRequest": _auto_merge_answer()}}}
    )
    audit = _CapturingAudit()

    routes.adapter(audit).enable_auto_merge(PULL_REQUEST, "headline (#7)", "Gora-promotion: x")

    ((method, path, body),) = routes.requests
    assert (method, path) == ("POST", "/graphql")
    assert set(body) == {"query", "variables"}
    assert body["variables"] == {
        "input": {
            "pullRequestId": NODE_ID,
            "mergeMethod": "SQUASH",
            "commitHeadline": "headline (#7)",
            "commitBody": "Gora-promotion: x",
            "expectedHeadOid": HEAD_SHA,
        }
    }
    assert "enablePullRequestAutoMerge" in body["query"]
    event = audit.events[0]
    assert event["action"] == "github.enable_auto_merge"
    assert "headline" not in json.dumps(event["details"])


@pytest.mark.parametrize(
    "answer",
    [
        {"errors": [{"message": "Pull request is in clean status"}], "data": None},
        {"data": {"enablePullRequestAutoMerge": None}, "errors": []},
        {},
        {"data": None},
        {"data": []},
        {"data": {"enablePullRequestAutoMerge": {"pullRequest": {"id": "PR_other"}}}},
        {"data": {"enablePullRequestAutoMerge": {}}},
        {"data": {"enablePullRequestAutoMerge": None}},
    ],
)
def test_an_enable_that_holds_errors_or_names_another_pull_request_is_a_github_error(
    answer: dict[str, Any],
) -> None:
    audit = _CapturingAudit()

    with pytest.raises(GitHubError) as info:
        _graphql(lambda b: answer).adapter(audit).enable_auto_merge(PULL_REQUEST, "h", "b")

    assert "Pull request is in clean status" not in str(info.value)
    assert audit.events == []


def test_auto_merge_reads_the_request_back_and_none_when_there_is_none() -> None:
    asked: list[dict[str, Any]] = []

    def answer(body: dict[str, Any]) -> dict[str, Any]:
        asked.append(body["variables"])
        return {"data": {"node": _auto_merge_answer()}}

    read = _graphql(answer).adapter().auto_merge(PULL_REQUEST)

    assert read is not None
    assert (read.merge_method, read.headline, read.body) == (
        "SQUASH",
        "promote(dev): gora 0.1.0-rc (#7)",
        "Gora-promotion: dev gora 0.1.0-rc sha256:aa",
    )
    assert asked == [{"id": NODE_ID}]
    none = {"data": {"node": {"id": NODE_ID, "autoMergeRequest": None}}}
    assert _graphql(lambda b: none).adapter().auto_merge(PULL_REQUEST) is None


@pytest.mark.parametrize(
    "answer",
    [
        {"data": {"node": None}},
        {"data": {"node": {"id": "PR_other", "autoMergeRequest": None}}},
        {"data": {"node": {"id": NODE_ID}}},
        {"data": {"node": {"id": NODE_ID, "autoMergeRequest": {"mergeMethod": 5}}}},
        {"data": {"node": {"id": NODE_ID, "autoMergeRequest": {"mergeMethod": "SQUASH"}}}},
        {"errors": [{"message": "x"}], "data": {"node": _auto_merge_answer()}},
    ],
)
def test_an_auto_merge_read_that_is_not_the_pull_request_asked_is_a_github_error(
    answer: dict[str, Any],
) -> None:
    with pytest.raises(GitHubError):
        _graphql(lambda b: answer).adapter().auto_merge(PULL_REQUEST)


def test_graphql_is_sent_to_the_one_host_and_the_one_path() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"data": {"node": _auto_merge_answer()}})

    _adapter(handler).auto_merge(PULL_REQUEST)

    (request,) = seen
    assert str(request.url) == f"{GITHUB_API}/graphql"
    assert request.method == "POST"


def test_close_pull_request_closes_an_open_one_and_records_why() -> None:
    path = f"/repos/{REPO}/pulls/7"
    closed = _PULL_REQUEST | {"state": "closed"}
    routes = _Routes({("GET", path): _PULL_REQUEST, ("PATCH", path): closed})
    audit = _CapturingAudit()

    assert routes.adapter(audit).close_pull_request(7, "the evidence no longer passes") == "closed"

    assert routes.requests == [("GET", path, {}), ("PATCH", path, {"state": "closed"})]
    assert audit.events[0]["action"] == "github.close_pull_request"
    assert audit.events[0]["details"]["reason"] == "the evidence no longer passes"


def test_close_pull_request_writes_nothing_for_one_that_is_not_open() -> None:
    path = f"/repos/{REPO}/pulls/7"
    routes = _Routes({("GET", path): _PULL_REQUEST | {"state": "closed"}})

    assert routes.adapter().close_pull_request(7, "r") == "present"

    assert routes.sent == [("GET", path)]


def test_a_pull_request_that_is_still_open_after_the_close_is_a_github_error() -> None:
    path = f"/repos/{REPO}/pulls/7"
    routes = _Routes({("GET", path): _PULL_REQUEST, ("PATCH", path): _PULL_REQUEST})
    audit = _CapturingAudit()

    with pytest.raises(GitHubError, match="not closed"):
        routes.adapter(audit).close_pull_request(7, "r")

    assert audit.events == []


@pytest.mark.parametrize("reason", ["", "a\nb", "x" * 201, "café"])
def test_a_reason_that_is_not_one_printable_line_is_refused_before_any_request(
    reason: str,
) -> None:
    routes = _Routes({})

    with pytest.raises(ValueError):
        routes.adapter().close_pull_request(7, reason)

    assert routes.requests == []


def _closed(**changes: Any) -> dict[str, Any]:
    found = _PULL_REQUEST | {
        "number": 5,
        "state": "closed",
        "body": "Promote gora\n\nGora-promotion: dev gora 0.1.0-rc sha256:aa",
        "merged_at": None,
    }
    return found | changes


def test_the_newest_closed_pull_request_of_a_branch_is_one_item_newest_first() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=[_closed()])

    found = _adapter(handler).closed_pull_request(BRANCH)

    assert found is not None
    assert (found.number, found.merged, found.head_sha) == (5, False, HEAD_SHA)
    assert found.body.endswith("sha256:aa")
    (request,) = seen
    assert dict(request.url.params) == {
        "head": f"owner:{BRANCH}",
        "state": "closed",
        "sort": "created",
        "direction": "desc",
        "per_page": "1",
    }


def test_a_closed_pull_request_that_was_merged_says_so_and_none_is_none() -> None:
    merged = _closed(merged_at="2026-12-01T00:00:00Z", body=None)
    found = _adapter(lambda r: httpx2.Response(200, json=[merged])).closed_pull_request(BRANCH)

    assert found is not None and found.merged is True and found.body == ""
    assert _adapter(lambda r: httpx2.Response(200, json=[])).closed_pull_request(BRANCH) is None


@pytest.mark.parametrize(
    "answer",
    [{}, "x", [5], [_closed(merged_at=7)], [_closed(number=True)], [_closed(body=5)]],
)
def test_a_list_of_closed_pull_requests_that_is_not_one_is_a_github_error(answer: Any) -> None:
    with pytest.raises(GitHubError, match="unexpected response"):
        _adapter(lambda r: httpx2.Response(200, json=answer)).closed_pull_request(BRANCH)


def _rules(*rules: dict[str, Any]) -> _Routes:
    return _Routes({("GET", f"/repos/{REPO}/rules/branches/main"): list(rules)})


def _checks(*checks: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "required_status_checks",
        "parameters": {"required_status_checks": list(checks)},
    }


def test_the_rules_of_a_branch_name_a_merge_queue_and_the_checks_with_their_apps() -> None:
    routes = _rules(
        {"type": "deletion"},
        _checks({"context": "gora", "integration_id": 42}, {"context": "ci"}),
        {"type": "merge_queue", "parameters": {}},
    )

    found = routes.adapter().branch_rules("main")

    assert found.merge_queue is True
    assert [(c.context, c.integration_id) for c in found.required_status_checks] == [
        ("gora", 42),
        ("ci", None),
    ]
    assert _rules({"type": "deletion"}).adapter().branch_rules("main").merge_queue is False


@pytest.mark.parametrize(
    "rules",
    [
        [{"type": "required_status_checks"}],
        [_checks({"integration_id": 1})],
        [_checks({"context": "gora", "integration_id": "42"})],
        [_checks({"context": "gora", "integration_id": 0})],
        [_checks({"context": 5})],
        [{"type": 5}],
        ["x"],
    ],
)
def test_rules_that_are_not_the_hosts_form_are_a_github_error(rules: list[Any]) -> None:
    routes = _Routes({("GET", f"/repos/{REPO}/rules/branches/main"): rules})

    with pytest.raises(GitHubError, match="unexpected response"):
        routes.adapter().branch_rules("main")


def test_rules_with_a_link_header_are_refused_as_tag_names_are() -> None:
    paged = httpx2.Response(200, json=[], headers={"link": '<https://x>; rel="next"'})
    routes = _Routes({("GET", f"/repos/{REPO}/rules/branches/main"): paged})

    with pytest.raises(GitHubError, match="Link header"):
        routes.adapter().branch_rules("main")


def _comparison_json(**changes: Any) -> dict[str, Any]:
    found = {
        "ahead_by": 1,
        "behind_by": 0,
        "files": [{"filename": "state/dev/gora.yaml"}],
        "commits": [
            {
                "sha": COMMIT,
                "commit": {"verification": {"verified": True, "reason": "valid"}},
                "committer": {"login": "gora-release[bot]"},
            }
        ],
    }
    return found | changes


def test_a_comparison_names_the_commits_ahead_and_behind_and_what_it_changes() -> None:
    path = f"/repos/{REPO}/compare/main...{BRANCH}"
    routes = _Routes({("GET", path): _comparison_json()})

    found = routes.adapter().compare("main", BRANCH)

    assert (found.ahead_by, found.behind_by, found.files) == (1, 0, ("state/dev/gora.yaml",))
    (commit,) = found.commits
    assert (commit.sha, commit.verified, commit.committer) == (COMMIT, True, "gora-release[bot]")
    no_login = _comparison_json(commits=[_comparison_json()["commits"][0] | {"committer": None}])
    routes = _Routes({("GET", path): no_login})
    assert routes.adapter().compare("main", BRANCH).commits[0].committer is None


@pytest.mark.parametrize(
    "change",
    [
        {"ahead_by": -1},
        {"ahead_by": True},
        {"behind_by": "0"},
        {"files": [{}]},
        {"files": "x"},
        {"commits": [{"sha": "c"}]},
        {"commits": [{"sha": COMMIT, "commit": {}}]},
        {"commits": [{"sha": COMMIT, "commit": {"verification": {"verified": "yes"}}}]},
    ],
)
def test_a_comparison_that_is_not_the_hosts_form_is_a_github_error(change: dict[str, Any]) -> None:
    routes = _Routes(
        {("GET", f"/repos/{REPO}/compare/main...{BRANCH}"): _comparison_json(**change)}
    )

    with pytest.raises(GitHubError, match="unexpected response"):
        routes.adapter().compare("main", BRANCH)


def test_a_file_at_a_ref_is_decoded_and_must_be_the_file_asked() -> None:
    path = f"/repos/{REPO}/contents/state/dev/gora.yaml"
    content = base64.b64encode(b"a: 1\nb: caf\xc3\xa9\n").decode()
    split = content[:8] + "\n" + content[8:]  # the host breaks its base64 into lines
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200,
            json={
                "type": "file",
                "encoding": "base64",
                "path": "state/dev/gora.yaml",
                "content": split,
            },
        )

    assert _adapter(handler).file_at("state/dev/gora.yaml", BRANCH) == "a: 1\nb: café\n"
    assert seen[0].url.path == path
    assert seen[0].url.params["ref"] == BRANCH


@pytest.mark.parametrize(
    "change",
    [
        {"type": "dir"},
        {"encoding": "none"},
        {"path": "state/dev/other.yaml"},
        {"content": 5},
        {"content": "!!!"},
        {"content": base64.b64encode(b"\xff\xfe").decode()},
    ],
)
def test_a_file_answer_that_is_not_the_file_asked_is_a_github_error(change: dict[str, Any]) -> None:
    answer = {
        "type": "file",
        "encoding": "base64",
        "path": "state/dev/gora.yaml",
        "content": base64.b64encode(b"x").decode(),
    } | change
    routes = _Routes({("GET", f"/repos/{REPO}/contents/state/dev/gora.yaml"): answer})

    with pytest.raises(GitHubError, match="unexpected response"):
        routes.adapter().file_at("state/dev/gora.yaml", BRANCH)


def test_the_statuses_of_a_commit_are_listed_as_the_host_lists_them() -> None:
    path = f"/repos/{REPO}/commits/{COMMIT}/statuses"
    routes = _Routes(
        {
            ("GET", path): [
                {"context": "gora", "state": "failure"},
                {"context": "ci", "state": "success"},
            ]
        }
    )

    found = routes.adapter().commit_statuses(COMMIT)

    assert [(s.context, s.state) for s in found] == [("gora", "failure"), ("ci", "success")]
    refused: list[Any] = [{}, [{"context": "gora"}], [{"context": 5, "state": "x"}], ["x"]]
    for bad in refused:
        routes = _Routes({("GET", path): bad})
        with pytest.raises(GitHubError, match="unexpected response"):
            routes.adapter().commit_statuses(COMMIT)


def _status(context: str, state: str, creator: Any = "gora-verify[bot]") -> dict[str, Any]:
    """A status as the host lists it, with the creator a person or an App made it as."""
    return {
        "context": context,
        "state": state,
        "creator": None if creator is None else {"login": creator, "type": "Bot"},
        "description": "gora 0.6.1-rc: smoke passed",
    }


def test_commit_statuses_read_the_creator() -> None:
    seen: list[httpx2.Request] = []
    answer = [
        _status("dev/gora/smoke", "success"),
        _status("dev/gora/smoke", "failure", "octocat"),
        _status("dev/gora/other", "pending", None),  # ``creator: null``
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=answer)

    found = _adapter(handler).commit_statuses(COMMIT, complete=True)

    assert [(s.context, s.state, s.creator) for s in found] == [
        ("dev/gora/smoke", "success", "gora-verify[bot]"),
        ("dev/gora/smoke", "failure", "octocat"),
        ("dev/gora/other", "pending", None),
    ]
    # One page of the most the host gives, so that no status is left on a second one.
    (request,) = seen
    assert request.url.path == f"/repos/{REPO}/commits/{COMMIT}/statuses"
    assert dict(request.url.params) == {"per_page": "100"}


def test_commit_statuses_refuse_a_second_page() -> None:
    """The holding read needs every status of the commit: an answer with a ``Link`` header would
    hide some, so the check cannot complete, as the tag names' does not (the value is not shown)."""
    paged = httpx2.Response(
        200,
        json=[_status("dev/gora/smoke", "success")],
        headers={"link": '<https://x>; rel="next"'},
    )

    with pytest.raises(GitHubError, match="Link header") as info:
        _adapter(lambda r: paged).commit_statuses(COMMIT, complete=True)

    assert "every status of its commit" in str(info.value)
    assert "dev/gora/smoke" not in str(info.value)


def test_the_closed_pull_request_read_answers_from_its_first_page() -> None:
    """A closed pull request's head collects GORA's status on every run, and the newest is first:
    its read keeps today's first page, with no refusal of a ``Link`` header and no creator read,
    so it cannot fail every run once a head passes 100 statuses."""
    seen: list[httpx2.Request] = []
    answer = [_status("gora", "failure", "gora-release[bot]") | {"creator": "malformed"}]

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        link = {"link": '<https://x>; rel="next"'}
        if request.url.path.endswith("/statuses"):
            return httpx2.Response(200, json=answer, headers=link)
        return httpx2.Response(200, json=[_closed()], headers=link)

    adapter = _adapter(handler)

    closed = adapter.closed_pull_request(BRANCH)
    found = adapter.commit_statuses(COMMIT)

    assert closed is not None and closed.number == 5
    assert [(s.context, s.state, s.creator) for s in found] == [("gora", "failure", None)]
    assert dict(seen[-1].url.params) == {}


@pytest.mark.parametrize(
    "creator",
    ["octocat", 5, True, [], {}, {"login": 5}, {"login": None}, {"login": ""}, {"id": 1}],
)
def test_a_malformed_creator_is_refused(creator: Any) -> None:
    sentinel = [_status("dev/gora/smoke", "success") | {"creator": creator}]

    with pytest.raises(GitHubError, match="unexpected response"):
        _adapter(lambda r: httpx2.Response(200, json=sentinel)).commit_statuses(
            COMMIT, complete=True
        )

    # A status with no creator key at all is not what the host lists either.
    missing = [{"context": "dev/gora/smoke", "state": "success"}]
    with pytest.raises(GitHubError, match="unexpected response"):
        _adapter(lambda r: httpx2.Response(200, json=missing)).commit_statuses(
            COMMIT, complete=True
        )


def test_the_tree_of_a_commit_is_read_and_the_commit_must_be_the_one_asked() -> None:
    path = f"/repos/{REPO}/git/commits/{COMMIT}"
    routes = _Routes({("GET", path): {"sha": COMMIT, "tree": {"sha": TREE}}})
    assert routes.adapter().commit_tree(COMMIT) == TREE
    other = _Routes({("GET", path): {"sha": OTHER_COMMIT, "tree": {"sha": TREE}}})
    with pytest.raises(GitHubError, match="unexpected response"):
        other.adapter().commit_tree(COMMIT)


NEW_OPERATIONS = [
    "create_tree",
    "create_commit",
    "write_branch",
    "post_status",
    "enable_auto_merge",
    "close_pull_request",
    "auto_merge",
    "closed_pull_request",
    "branch_rules",
    "commit_tree",
    "compare",
    "file_at",
    "commit_statuses",
    "commit_statuses_complete",
]


@pytest.mark.parametrize("operation", NEW_OPERATIONS)
def test_a_404_is_the_hosts_error_for_every_new_operation_and_never_an_answer(
    operation: str,
) -> None:
    """GitHub answers 404 for a missing branch as for a repository the token cannot see, so no
    404 is read as "there is nothing"."""
    audit = _CapturingAudit()
    adapter = _adapter(lambda r: httpx2.Response(404, json={"message": "Not Found"}), audit)

    with pytest.raises(GitHubError, match="404"):
        OPERATIONS[operation](adapter)

    assert audit.events == []


READS = ["auto_merge", "closed_pull_request", "branch_rules", "commit_tree", "compare"]
READS += ["file_at", "commit_statuses", "commit_statuses_complete"]


@pytest.mark.parametrize("operation", NEW_OPERATIONS)
def test_only_a_write_is_audited(operation: str) -> None:
    """A read leaves no event, a write leaves its own, whatever the host answers a read with."""
    every = _Routes(
        {
            ("GET", f"/repos/{REPO}/git/commits/{COMMIT}"): {"sha": COMMIT, "tree": {"sha": TREE}},
            ("GET", f"/repos/{REPO}/pulls/7"): _PULL_REQUEST,
            ("PATCH", f"/repos/{REPO}/pulls/7"): _PULL_REQUEST | {"state": "closed"},
            ("GET", f"/repos/{REPO}/pulls"): [],
            ("GET", f"/repos/{REPO}/rules/branches/main"): [],
            ("GET", f"/repos/{REPO}/compare/main...{BRANCH}"): _comparison_json(),
            ("GET", f"/repos/{REPO}/commits/{COMMIT}/statuses"): [],
            ("GET", MATCHING): [],
            ("POST", REFS): lambda b: _ref(b["sha"]),
            ("POST", f"/repos/{REPO}/git/trees"): {"sha": TREE},
            ("POST", f"/repos/{REPO}/git/commits"): _commit_answer,
            ("POST", f"/repos/{REPO}/statuses/{COMMIT}"): lambda b: b,
            ("POST", "/graphql"): lambda b: {
                "data": {
                    "node": _auto_merge_answer(),
                    "enablePullRequestAutoMerge": {"pullRequest": _auto_merge_answer()},
                }
            },
            ("GET", f"/repos/{REPO}/contents/state/dev/gora.yaml"): {
                "type": "file",
                "encoding": "base64",
                "path": "state/dev/gora.yaml",
                "content": "eA==",
            },
        }
    )
    audit = _CapturingAudit()

    OPERATIONS[operation](every.adapter(audit))

    assert (audit.events == []) is (operation in READS)
