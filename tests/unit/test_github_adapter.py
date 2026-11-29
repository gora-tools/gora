"""Unit tests for the bounded GitHub adapter (no network — httpx2.MockTransport)."""

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest

from gora.adapters.github import GitHubAdapter, GitHubError, PullRequest, TagExistsError
from gora.adapters.github._http import GITHUB_API, HttpCore
from gora.audit.logger import AuditLogger
from gora.domain.release import identifiers
from gora.domain.release.candidates import Candidate, Commit
from gora.domain.release.tags import Tag, rc_tag_message, recorded
from gora.domain.release.versions import Version
from tests.audit_fakes import intercept_transport, mock_transport
from tests.unit.test_github_reader import DEEP, replay
from tests.unit.test_identifiers import INVALID_REPOS

REPO = "owner/repo"

# Git object names, as GitHub answers them: a written file's commit, and others.
COMMIT = "c0" * 20
OTHER_COMMIT = "d1" * 20

_PULL_REQUEST = {
    "number": 7,
    "html_url": "u",
    "state": "open",
    "head": {"ref": "feature"},
    "base": {"ref": "main"},
    "title": "t",
}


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
                "html_url": "https://github.com/owner/repo/pull/7",
                "state": "open",
                "head": {"ref": "feature"},
                "base": {"ref": "main"},
                "title": "Promote",
            },
        )

    audit = _CapturingAudit()
    pr = _adapter(handler, audit).create_pull_request("feature", "main", "Promote", "body")

    assert isinstance(pr, PullRequest)
    assert pr.number == 7
    assert pr.url == "https://github.com/owner/repo/pull/7"
    assert pr.state == "open"
    assert audit.events[0]["action"] == "github.create_pull_request"
    assert audit.events[0]["details"]["number"] == 7


def test_get_pull_request_status() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == f"/repos/{REPO}/pulls/7"
        return httpx2.Response(
            200,
            json={
                "number": 7,
                "html_url": "u",
                "state": "merged",
                "head": {"ref": "feature"},
                "base": {"ref": "main"},
                "title": "t",
            },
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
            json=[
                {
                    "number": 5,
                    "html_url": "u",
                    "state": "open",
                    "head": {"ref": "feature"},
                    "base": {"ref": "main"},
                    "title": "t",
                }
            ],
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
    assert f"/repos/{REPO}/" in message  # names the operation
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
    """L15: GORA's adapter has no merge operation, and none enables auto-merge.

    The list is written out. A method added, renamed or removed is a red test and a reviewed
    edit of this list.
    """
    public = [name for name in dir(GitHubAdapter) if not name.startswith("_")]

    assert public == [
        "commit_file",
        "create_branch",
        "create_pull_request",
        "create_tag",
        "find_open_pull_request",
        "get_pull_request_status",
    ]


# One body that every write can read its answer from.
_WRITE_RESPONSE = {
    "commit": {"sha": COMMIT},
    "number": 7,
    "html_url": "u",
    "state": "open",
    "head": {"ref": "feature"},
    "base": {"ref": "main"},
    "title": "t",
}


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
        "html_url": '"u"',
        "state": '"open"',
        "head": '{"ref": "feature"}',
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
