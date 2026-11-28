"""GitHub adapter — bounded operations for promotion PRs and version tags.

Exposes only the narrow set needed to open a deterministic promotion PR and to create a version
tag: create a branch, commit a file, open a PR, find a PR, read PR status, create a tag. It does
NOT merge, and it does not proxy arbitrary API calls (ADR-002, ADR-006). Every mutating operation
is audited (ADR-006, ADR-013). It is the writer, GORA's App (L22); the repository's state, the
head of a branch and its tags, is read by ``GitHubReader``, which has no write. It reads no file,
so it has no answer to "no such file": a 404 is GitHub's answer for a missing branch as for a
repository the token cannot see, and every status of 400 or more is a ``GitHubError``.

Both ride on the bounded request every adapter shares (``gora.adapters.egress``), which holds
the bounds of every request: a deadline, a cap on the body, a cap on a path, no redirect
followed, no retry; ``_http`` configures it for GitHub, with the one host and the one client
``gora.adapters.egress`` builds. The adapter takes no URL and no client, only, for a test, a
transport. The boundary is the adapter's: whatever goes wrong in a call, a transport error, a
URL httpx2 refuses or a response that is not the expected JSON, leaves it as ``GitHubError``,
whose message names the operation and holds no token and no query string. A value placed in a
URL path is percent-encoded, except ``/`` in a ref name and in a content path, which GitHub
reads literally. Construction refuses a caller's error with ``ValueError``: a repository the
repository grammar refuses (ADR-003), a token that is not a Bearer token's ``b64token``, or one
that is not an installation token (``ghs_``), as ``HttpCore`` refuses them (L22). A call raises
``GitHubError``, or ``ValueError`` for a path with a part that is empty, ``.`` or ``..``, or over
``egress.MAX_PATH``, before any request.

What a write reads of an answer is read as the reader reads its own, field by field: a pull
request's number is exactly an ``int`` from 1 to 2**63 - 1 and its other fields are strings that
are present, a commit's sha is a git object name, and the body of a search is a JSON list. Any
other answer is a ``GitHubError``, never a default and never a coercion.

``create_tag`` writes a tag object and then its ref, so it is check-then-act: it reads the tag
first, writes only what is missing, and reads it again when the ref's write fails. Every call
that passed its caller's checks ends in exactly one outcome: ``created``, ``present`` (the tag
is there with this commit and this message, compared byte for byte), ``refused`` (it is there
with another, ``TagExistsError``: a tag never moves, L10) or ``failed`` (a ``GitHubError``).
"""

import base64
from typing import Any

import httpx2
from pydantic import BaseModel

from gora.adapters.egress import UnexpectedError
from gora.adapters.github._http import (
    GitHubError,
    HttpCore,
    checked_repository,
    read_field,
    segment,
)
from gora.adapters.github.reader import (
    MAX_ID,
    NOT_A_LIST,
    NOT_AN_OBJECT,
    NOT_AN_OBJECT_NAME,
    NOT_THE_REF,
    GitHubReader,
    _object_name,
)
from gora.audit.logger import AuditLogger
from gora.domain.release.identifiers import SOURCE_COMMIT
from gora.domain.release.tags import NOT_A_VERSION_TAG, Tag, is_version_tag

NOT_A_NUMBER = "number is not a positive 64-bit integer"
NOT_A_STRING = "a field is not a string"
NOT_THE_TAG_NAME = "the tag object's name is not the one sent"
NOT_THE_TAG_COMMIT = "the tag object's commit is not the one sent"
NOT_THE_TAG_MESSAGE = "the tag object's message is not the one sent"
NOT_A_TAG_OBJECT = "the ref's object is not a tag"
NOT_THE_TAG_OBJECT = "the ref's object is not the tag object sent"

NO_MESSAGE = "message must be a non-empty string"
TAG_EXISTS = "a version tag exists with another commit or message, and a tag never moves (L10)"

CREATED = "created"
PRESENT = "present"
REFUSED = "refused"
FAILED = "failed"


class TagExistsError(GitHubError):
    """The tag exists with another commit or message, and a tag never moves (L10)."""


class PullRequest(BaseModel):
    """Minimal, typed view of a GitHub pull request."""

    number: int
    url: str
    state: str
    head: str
    base: str
    title: str


class GitHubAdapter:
    """Narrow, audited GitHub operations for the promotion-PR workflow and version tags."""

    def __init__(
        self,
        repo: str,
        token: str,
        *,
        timeout: float = 10.0,
        audit: AuditLogger | None = None,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._repo = checked_repository(repo)
        self._core = HttpCore(token, timeout=timeout, transport=transport)
        self._reader = GitHubReader(repo, token, timeout=timeout, transport=transport)
        self._audit = audit or AuditLogger()

    # --- read-only ---

    def get_pull_request_status(self, number: int) -> PullRequest:
        """Read the current state of a pull request."""
        path = f"/repos/{self._repo}/pulls/{int(number)}"
        data = self._core.json_object("GET", path)
        return read_field(f"GET {path}", lambda: self._to_pr(data))

    def find_open_pull_request(self, head: str) -> PullRequest | None:
        """Return the open PR whose head is ``head``, or None (for idempotency)."""
        owner = self._repo.split("/", 1)[0]
        path = f"/repos/{self._repo}/pulls"
        answer = self._core.send("GET", path, params={"head": f"{owner}:{head}", "state": "open"})
        return read_field(f"GET {path}", lambda: self._first_pr(answer.json()))

    # --- mutations (audited) ---

    def create_branch(self, name: str, from_sha: str) -> None:
        """Create a branch at a commit sha."""
        self._core.json_object(
            "POST",
            f"/repos/{self._repo}/git/refs",
            json={"ref": f"refs/heads/{name}", "sha": from_sha},
        )
        self._audit.record("github.create_branch", repo=self._repo, branch=name, sha=from_sha)

    def commit_file(
        self,
        path: str,
        content: str,
        branch: str,
        message: str,
        *,
        sha: str | None = None,
    ) -> str:
        """Create or update a file on a branch; returns the commit sha."""
        body: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(content.encode()).decode(),
            "branch": branch,
        }
        if sha:
            body["sha"] = sha
        url = f"/repos/{self._repo}/contents/{segment(path)}"
        data = self._core.json_object("PUT", url, json=body)
        commit_sha = read_field(f"PUT {url}", lambda: _object_name(data["commit"]))
        self._audit.record(
            "github.commit_file",
            repo=self._repo,
            path=path,
            branch=branch,
            commit=commit_sha,
        )
        return commit_sha

    def create_pull_request(self, head: str, base: str, title: str, body: str) -> PullRequest:
        """Open a pull request. GORA opens; it never merges (ADR-013)."""
        path = f"/repos/{self._repo}/pulls"
        data = self._core.json_object(
            "POST", path, json={"head": head, "base": base, "title": title, "body": body}
        )
        pr = read_field(f"POST {path}", lambda: self._to_pr(data))
        self._audit.record(
            "github.create_pull_request",
            repo=self._repo,
            number=pr.number,
            head=head,
            base=base,
        )
        return pr

    def create_tag(self, name: str, commit: str, message: str) -> Tag:
        """Create the annotated version tag ``name`` on ``commit``, with ``message``; or find it.

        Writes exactly what it is given: the order of tags, the version and the message are the
        caller's. A tag is two writes, a tag object and then its ref, so the call reads first and
        writes what is missing. The tag is there with this commit and this message: no write,
        ``present``. It is there with another: ``TagExistsError``, ``refused``. It is not: the
        object, then the ref, ``created``. When the ref's write fails in any way the tag is read
        again, since the ref may or may not exist: found as asked, ``present``; found another,
        ``refused``; absent or unreadable, ``failed`` with the write's error. A write is never
        retried. A tag object whose ref was not made is harmless: the rulesets hold refs, nothing
        reads an object no ref names, and the next call makes another.

        Every call that passes the caller's checks (a ``ValueError`` before any request) ends in
        one ``github.create_tag`` event with its outcome, and the object's sha when this call
        made one; ``github.create_tag_object`` is recorded once its object exists. No event holds
        the message.
        """
        if not (isinstance(name, str) and is_version_tag(name)):
            raise ValueError(NOT_A_VERSION_TAG)
        if not (isinstance(commit, str) and SOURCE_COMMIT.is_valid(commit)):
            raise ValueError(f"commit {SOURCE_COMMIT.rule}")
        if not (isinstance(message, str) and message):
            raise ValueError(NO_MESSAGE)
        outcome = FAILED
        object_sha: str | None = None
        try:
            found = self._find_tag(name)
            if found is not None:
                _same_tag(found, commit, message)
                outcome = PRESENT
                return found
            object_sha = self._create_tag_object(name, commit, message)
            self._audit.record(
                "github.create_tag_object",
                repo=self._repo,
                name=name,
                commit=commit,
                object=object_sha,
            )
            tag, made = self._create_tag_ref(name, commit, message, object_sha)
            outcome = CREATED if made else PRESENT
            return tag
        except TagExistsError:
            outcome = REFUSED
            raise
        finally:
            details: dict[str, str] = {
                "repo": self._repo,
                "name": name,
                "commit": commit,
                "outcome": outcome,
            }
            if object_sha is not None:
                details["object"] = object_sha
            self._audit.record("github.create_tag", **details)

    # --- helpers ---

    def _find_tag(self, name: str) -> Tag | None:
        """The tag ``name`` as the host holds it, or None: no 404 is read as "absent"."""
        prefix = name[: name.rfind("/") + 1]
        if name not in self._reader.tag_names(prefix):
            return None
        return self._reader.tag(name)

    def _create_tag_object(self, name: str, commit: str, message: str) -> str:
        path = f"/repos/{self._repo}/git/tags"
        data = self._core.json_object(
            "POST",
            path,
            json={"tag": name, "message": message, "object": commit, "type": "commit"},
        )
        return read_field(f"POST {path}", lambda: _checked_tag_object(data, name, commit, message))

    def _create_tag_ref(
        self, name: str, commit: str, message: str, object_sha: str
    ) -> tuple[Tag, bool]:
        """The tag with its ref made, and whether this call made it."""
        path = f"/repos/{self._repo}/git/refs"
        try:
            data = self._core.json_object(
                "POST", path, json={"ref": f"refs/tags/{name}", "sha": object_sha}
            )
            read_field(f"POST {path}", lambda: _check_tag_ref(data, name, object_sha))
        except GitHubError as error:
            failure = error
        else:
            return Tag(name, commit, message), True
        found = self._find_again(name)
        if found is None:
            raise failure
        _same_tag(found, commit, message)
        return found, False

    def _find_again(self, name: str) -> Tag | None:
        """The tag after a failed write, or None when it is absent or cannot be read."""
        try:
            return self._find_tag(name)
        except GitHubError:
            return None

    @staticmethod
    def _first_pr(items: Any) -> PullRequest | None:
        if not isinstance(items, list):
            raise UnexpectedError(NOT_A_LIST)
        if not items:
            return None
        return GitHubAdapter._to_pr(items[0])

    @staticmethod
    def _to_pr(data: Any) -> PullRequest:
        data = _object(data)
        number = data["number"]
        # ``isinstance`` admits a bool, and a float is no number: the type is exactly int.
        if type(number) is not int or not 0 < number <= MAX_ID:
            raise UnexpectedError(NOT_A_NUMBER)
        return PullRequest(
            number=number,
            url=_text(data["html_url"]),
            state=_text(data["state"]),
            head=_text(_object(data["head"])["ref"]),
            base=_text(_object(data["base"])["ref"]),
            title=_text(data["title"]),
        )


def _same_tag(found: Tag, commit: str, message: str) -> None:
    """``TagExistsError`` unless the tag found is on ``commit`` with ``message``, byte for byte.

    A lightweight tag has no message, so it differs.
    """
    if found.commit != commit or found.message != message:
        raise TagExistsError(TAG_EXISTS)


def _checked_tag_object(data: dict[str, Any], name: str, commit: str, message: str) -> str:
    """The sha of the tag object GitHub made, once its fields are the ones sent."""
    sha = data["sha"]
    if not (isinstance(sha, str) and SOURCE_COMMIT.is_valid(sha)):
        raise UnexpectedError(NOT_AN_OBJECT_NAME)
    if data["tag"] != name:
        raise UnexpectedError(NOT_THE_TAG_NAME)
    if _object_name(data["object"], must_be="commit") != commit:
        raise UnexpectedError(NOT_THE_TAG_COMMIT)
    if data["message"] != message:
        raise UnexpectedError(NOT_THE_TAG_MESSAGE)
    return sha


def _check_tag_ref(data: dict[str, Any], name: str, object_sha: str) -> None:
    """The ref GitHub made is ``refs/tags/<name>``, and its object is the tag object sent."""
    if data["ref"] != f"refs/tags/{name}":
        raise UnexpectedError(NOT_THE_REF)
    target = data["object"]
    if not isinstance(target, dict):
        raise UnexpectedError(NOT_AN_OBJECT)
    if target["type"] != "tag":
        raise UnexpectedError(NOT_A_TAG_OBJECT)
    if _object_name(target) != object_sha:
        raise UnexpectedError(NOT_THE_TAG_OBJECT)


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise UnexpectedError(NOT_AN_OBJECT)
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise UnexpectedError(NOT_A_STRING)
    return value
