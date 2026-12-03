"""GitHub adapter — bounded operations for promotion PRs and version tags.

Exposes only the narrow set needed to open a deterministic promotion PR, keep it current and
check it, and to create a version tag: create a branch, commit a file, open a PR, find a PR, read
PR status, create a tag; and for the stage loop (``gora reconcile``) create a tree and a commit
through the Git Data API, write a branch under ``gora/``, post GORA's commit status, enable the
host's auto-merge and read it back, close a pull request, and read the rules of a branch, a
comparison of two refs, the newest closed pull request of a head, a file at a ref and the
statuses of a commit. It does NOT merge, and it does not proxy arbitrary API calls (ADR-002,
ADR-006): enabling the host's auto-merge is not a merge (L15). Every mutating operation is
audited (ADR-006, ADR-013), each with an action that is a literal; a read is not. It is the writer,
GORA's App (L22); the repository's state, the head of a branch and its tags, is read by
``GitHubReader``, which has no write. It reads no file, so it has no answer to "no such file": a
404 is GitHub's answer for a missing branch as for a repository the token cannot see, and every
status of 400 or more is a ``GitHubError``. The one GraphQL call it makes is ``POST /graphql``
through the same bounded request, whose answer is an error when it holds ``errors``, lacks
``data``, or names anything but what was asked (``HttpCore.graphql``).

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
import re
from typing import Any, Literal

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
    OUTSIDE_THE_PREFIX,
    GitHubReader,
    _object_name,
)
from gora.audit.logger import AuditLogger
from gora.domain.release.identifiers import SOURCE_COMMIT
from gora.domain.release.promotion import STATUS_CONTEXT
from gora.domain.release.tags import NOT_A_VERSION_TAG, Tag, is_version_tag

NOT_A_NUMBER = "number is not a positive 64-bit integer"
NOT_A_STRING = "a field is not a string"
NOT_A_NODE_ID = "node_id is not 1 to 255 printable ASCII characters"
NOT_A_BOOLEAN = "a field is not a boolean"
NOT_AN_INTEGER = "a field is not a non-negative 64-bit integer"
NOT_THE_PULL_REQUEST = "the answer names another pull request than the one asked"
NOT_THE_COMMIT = "the answer names another commit than the one asked"
NOT_THE_TREE = "the answer names another tree than the one asked"
NOT_THE_PARENT = "the commit's parents are not the one sent"
NOT_THE_BRANCH = "the answer names another branch than the one asked"
NOT_THE_FILE = "the answer names another file than the one asked"
NOT_A_FILE = "the content is not a file the host encodes in base64"
NOT_THE_STATUS = "the status the host made is not the one sent"
NOT_CLOSED = "the pull request is not closed"
NOT_A_STATE = "the status's state is none of pending, success and failure"
# The branches the ruleset ``gora-branches`` holds for GORA's App alone (L22): the only refs this
# adapter moves, whatever its caller asks.
GORA_BRANCHES = "gora/"
NO_BRANCH_OUTSIDE = f"a branch GORA writes is under {GORA_BRANCHES}"
NO_CONTEXT = "a status holds a context and a state"
NO_REASON = "a reason is one line of printable ASCII, at most 200 characters"
NO_DESCRIPTION = "a status description is one line of printable ASCII, at most 140 characters"
NOT_A_MERGE_METHOD = "the auto-merge request's merge method is not a string"
MERGE_METHOD = "SQUASH"
PAGED_ANSWER = "the answer has a Link header, and the endpoint returns every match in one response"
PAGED_STATUSES = (
    "the answer has a Link header, and a holding is read from every status of its commit, which "
    "one page of the most the host gives does not hold"
)
STATUS_PAGE = "100"
NO_CREATOR = "a status's creator is an object with a login, or none"
# The words a verification's reason is one of (GitHub's), kept as they are; anything else is shown
# as "unknown", since the host's text is not trusted to hold no token.
_VERIFICATION_REASON = re.compile(r"[a-z_]{1,64}")
_PRINTABLE_LINE = re.compile(r"[ -~]*")
_NODE_ID = re.compile(r"[\x21-\x7e]{1,255}")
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

    def closed_pull_request(self, head: str) -> ClosedPullRequest | None:
        """The newest closed pull request whose head is the branch ``head``, merged or not, or
        None: one item of the host's list, newest first."""
        owner = self._repo.split("/", 1)[0]
        path = f"/repos/{self._repo}/pulls"
        params = {
            "head": f"{owner}:{head}",
            "state": "closed",
            "sort": "created",
            "direction": "desc",
            "per_page": "1",
        }
        answer = self._core.send("GET", path, params=params)
        return read_field(f"GET {path}", lambda: self._first_closed(answer.json()))

    def branch_rules(self, branch: str) -> BranchRules:
        """The rules that apply to ``branch``: whether one is a merge queue, and the required
        status checks with the App each is bound to. An answer with a ``Link`` header, which is
        paged, is refused: it would hide rules."""
        path = f"/repos/{self._repo}/rules/branches/{segment(branch)}"
        operation = f"GET {path}"
        answer = self._core.send("GET", path)
        if "link" in answer.headers:
            raise GitHubError(f"{operation} failed: unexpected response ({PAGED_ANSWER})")
        return read_field(operation, lambda: _rules(answer.json()))

    def commit_tree(self, commit: str) -> str:
        """The object name of the tree of ``commit``."""
        _check_commit(commit)
        path = f"/repos/{self._repo}/git/commits/{commit}"
        data = self._core.json_object("GET", path)
        return read_field(f"GET {path}", lambda: _commit_tree(data, commit))

    def compare(self, base: str, head: str) -> Comparison:
        """``head`` compared to ``base``, both branch names: the commits ``head`` is ahead and
        behind, the paths it changes and its commits."""
        path = f"/repos/{self._repo}/compare/{segment(base)}...{segment(head)}"
        data = self._core.json_object("GET", path)
        return read_field(f"GET {path}", lambda: _comparison(data))

    def file_at(self, path: str, ref: str) -> str:
        """The text of the file ``path`` at ``ref``, a branch name or a commit."""
        url = f"/repos/{self._repo}/contents/{segment(path)}"
        data = self._core.json_object("GET", url, params={"ref": ref})
        return read_field(f"GET {url}", lambda: _file(data, path))

    def commit_statuses(self, commit: str, *, complete: bool = False) -> tuple[Status, ...]:
        """The statuses of ``commit``, newest first, as the host lists them.

        By default the first page the host gives, with the context and the state of each: the
        newest of a context is first, which is all the read of a closed pull request's head needs,
        and a head that collects GORA's status on every run may pass any page. With ``complete``,
        the read of a holding (the stage loop's): one page of 100, each with its creator, which
        must be an object with a login or none; an answer with a ``Link`` header is refused, so a
        status is never left unread, and the check cannot complete (an error, never a guess).
        """
        _check_commit(commit)
        path = f"/repos/{self._repo}/commits/{commit}/statuses"
        operation = f"GET {path}"
        if not complete:
            answer = self._core.send("GET", path)
            return read_field(operation, lambda: _statuses(answer.json(), creator=False))
        answer = self._core.send("GET", path, params={"per_page": STATUS_PAGE})
        if "link" in answer.headers:
            raise GitHubError(f"{operation} failed: unexpected response ({PAGED_STATUSES})")
        return read_field(operation, lambda: _statuses(answer.json(), creator=True))

    def auto_merge(self, pull_request: PullRequest) -> AutoMerge | None:
        """The auto-merge request of ``pull_request`` as the host holds it, or None when it has
        none (GraphQL)."""
        data = self._core.graphql(
            _AUTO_MERGE_QUERY,
            {"id": pull_request.node_id},
        )
        return read_field(
            "POST /graphql", lambda: _auto_merge(data.get("node"), pull_request.node_id)
        )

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

    def create_tree(self, base_tree: str, path: str, content: str) -> str:
        """Create a tree on ``base_tree`` with one file, ``path`` holding ``content``; returns the
        tree's object name. The Git Data API writes a tree whatever branch it will be on, which
        the Contents API cannot (it writes on top of a branch)."""
        _check_commit(base_tree)
        body = {
            "base_tree": base_tree,
            "tree": [{"path": path, "mode": "100644", "type": "blob", "content": content}],
        }
        url = f"/repos/{self._repo}/git/trees"
        segment(path)  # the path is a release path: a part that is empty, . or .. is refused
        data = self._core.json_object("POST", url, json=body)
        tree = read_field(f"POST {url}", lambda: _object_name(data))
        self._audit.record("github.create_tree", repo=self._repo, path=path, tree=tree)
        return tree

    def create_commit(self, message: str, tree: str, parent: str) -> CreatedCommit:
        """Create a commit with the one parent ``parent`` on ``tree``. The request names no
        author, no committer and no signature: GitHub then attributes the commit to the App and
        signs it (ADR-023 section 8), and the answer says whether it did. The event holds no
        message."""
        _check_commit(tree)
        _check_commit(parent)
        if not (isinstance(message, str) and message):
            raise ValueError(NO_MESSAGE)
        url = f"/repos/{self._repo}/git/commits"
        data = self._core.json_object(
            "POST", url, json={"message": message, "tree": tree, "parents": [parent]}
        )
        made = read_field(f"POST {url}", lambda: _created_commit(data, tree, parent))
        self._audit.record(
            "github.create_commit",
            repo=self._repo,
            commit=made.sha,
            tree=tree,
            parent=parent,
            verified=made.verified,
            reason=made.reason,
        )
        return made

    def write_branch(self, name: str, sha: str) -> Literal["created", "updated", "present"]:
        """Make the branch ``name``, under ``gora/``, point at ``sha``: created when it is absent,
        moved with ``force`` when it points elsewhere, and left alone, ``present``, when it points
        at ``sha`` already. Any other name is a ``ValueError`` before any request. A force is
        GORA's own: only its App may write ``gora/**`` (L22), and the branch is recomputed from
        ``main`` (ADR-013)."""
        if not (isinstance(name, str) and name.startswith(GORA_BRANCHES)):
            raise ValueError(NO_BRANCH_OUTSIDE)
        _check_commit(sha)
        ref = f"refs/heads/{name}"
        found = self._branch_head(name)
        outcome: Literal["created", "updated", "present"]
        if found == sha:
            outcome = "present"
        elif found is None:
            url = f"/repos/{self._repo}/git/refs"
            data = self._core.json_object("POST", url, json={"ref": ref, "sha": sha})
            read_field(f"POST {url}", lambda: _check_ref(data, ref, sha))
            outcome = "created"
        else:
            url = f"/repos/{self._repo}/git/{segment(ref)}"
            data = self._core.json_object("PATCH", url, json={"sha": sha, "force": True})
            read_field(f"PATCH {url}", lambda: _check_ref(data, ref, sha))
            outcome = "updated"
        self._audit.record(
            "github.write_branch", repo=self._repo, branch=name, sha=sha, outcome=outcome
        )
        return outcome

    def post_status(
        self,
        commit: str,
        state: Literal["pending", "success", "failure"],
        description: str,
    ) -> None:
        """Post GORA's commit status, the context ``gora``, on ``commit``."""
        _check_commit(commit)
        if state not in ("pending", "success", "failure"):
            raise ValueError(NOT_A_STATE)
        if not (_PRINTABLE_LINE.fullmatch(description) and 0 < len(description) <= 140):
            raise ValueError(NO_DESCRIPTION)
        url = f"/repos/{self._repo}/statuses/{commit}"
        data = self._core.json_object(
            "POST",
            url,
            json={"state": state, "context": STATUS_CONTEXT, "description": description},
        )
        read_field(f"POST {url}", lambda: _check_status(data, state))
        self._audit.record(
            "github.post_status",
            repo=self._repo,
            commit=commit,
            context=STATUS_CONTEXT,
            state=state,
        )

    def enable_auto_merge(self, pull_request: PullRequest, headline: str, body: str) -> None:
        """Enable the host's auto-merge on ``pull_request``, squash, with the commit message it
        will merge with, bound to the commit the pull request is at (``expectedHeadOid``). It is
        the host that merges, once the rules are met: GORA has no merge operation (L15). The
        event holds neither the headline nor the body."""
        for what, text in (("headline", headline), ("body", body)):
            if not (isinstance(text, str) and text):
                raise ValueError(f"the squash {what} is a non-empty string")
        data = self._core.graphql(
            _ENABLE_AUTO_MERGE,
            {
                "input": {
                    "pullRequestId": pull_request.node_id,
                    "mergeMethod": MERGE_METHOD,
                    "commitHeadline": headline,
                    "commitBody": body,
                    "expectedHeadOid": pull_request.head_sha,
                }
            },
        )
        read_field(
            "POST /graphql",
            lambda: _enabled(data.get("enablePullRequestAutoMerge"), pull_request.node_id),
        )
        self._audit.record(
            "github.enable_auto_merge",
            repo=self._repo,
            number=pull_request.number,
            head=pull_request.head_sha,
            method=MERGE_METHOD,
        )

    def close_pull_request(self, number: int, reason: str) -> Literal["closed", "present"]:
        """Close the pull request ``number``, with ``reason`` for the journal; ``present`` when it
        is not open. It deletes no branch."""
        if not (_PRINTABLE_LINE.fullmatch(reason) and 0 < len(reason) <= 200):
            raise ValueError(NO_REASON)
        found = self.get_pull_request_status(number)
        outcome: Literal["closed", "present"] = "present"
        if found.state == "open":
            url = f"/repos/{self._repo}/pulls/{int(number)}"
            data = self._core.json_object("PATCH", url, json={"state": "closed"})
            closed = read_field(f"PATCH {url}", lambda: self._to_pr(data))
            if closed.state != "closed" or closed.number != number:
                raise GitHubError(f"PATCH {url} failed: unexpected response ({NOT_CLOSED})")
            outcome = "closed"
        self._audit.record(
            "github.close_pull_request",
            repo=self._repo,
            number=number,
            reason=reason,
            outcome=outcome,
        )
        return outcome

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

    def _branch_head(self, name: str) -> str | None:
        """The commit the branch ``name`` is at, or None when the host lists no such branch: the
        host's list of the refs that begin with the name, read for the one that is it."""
        path = f"/repos/{self._repo}/git/matching-refs/heads/{segment(name)}"
        operation = f"GET {path}"
        answer = self._core.send("GET", path)
        if "link" in answer.headers:
            raise GitHubError(f"{operation} failed: unexpected response ({PAGED_ANSWER})")
        items = read_field(operation, answer.json)
        return read_field(operation, lambda: _head_of(items, f"refs/heads/{name}"))

    @staticmethod
    def _first_pr(items: Any) -> PullRequest | None:
        if not isinstance(items, list):
            raise UnexpectedError(NOT_A_LIST)
        if not items:
            return None
        return GitHubAdapter._to_pr(items[0])

    @staticmethod
    def _first_closed(items: Any) -> ClosedPullRequest | None:
        if not isinstance(items, list):
            raise UnexpectedError(NOT_A_LIST)
        if not items:
            return None
        data = _object(items[0])
        merged_at = data["merged_at"]
        if merged_at is not None and not isinstance(merged_at, str):
            raise UnexpectedError(NOT_A_STRING)
        body = data["body"]
        return ClosedPullRequest(
            number=_number(data["number"]),
            url=_text(data["html_url"]),
            body="" if body is None else _text(body),
            merged=merged_at is not None,
            head_sha=_object_name(_object(data["head"])),
        )

    @staticmethod
    def _to_pr(data: Any) -> PullRequest:
        data = _object(data)
        return PullRequest(
            number=_number(data["number"]),
            url=_text(data["html_url"]),
            state=_text(data["state"]),
            head=_text(_object(data["head"])["ref"]),
            head_sha=_object_name(_object(data["head"])),
            base=_text(_object(data["base"])["ref"]),
            title=_text(data["title"]),
            node_id=_node_id(data["node_id"]),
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


_AUTO_MERGE_FIELDS = "autoMergeRequest { mergeMethod commitHeadline commitBody }"
_AUTO_MERGE_QUERY = (
    f"query($id: ID!) {{ node(id: $id) {{ ... on PullRequest {{ id {_AUTO_MERGE_FIELDS} }} }} }}"
)
_ENABLE_AUTO_MERGE = (
    "mutation($input: EnablePullRequestAutoMergeInput!) { "
    "enablePullRequestAutoMerge(input: $input) { "
    f"pullRequest {{ id {_AUTO_MERGE_FIELDS} }} }} }}"
)


def _check_commit(value: str) -> None:
    """``ValueError`` unless ``value`` is a git object name, before any request."""
    if not (isinstance(value, str) and SOURCE_COMMIT.is_valid(value)):
        raise ValueError(f"commit {SOURCE_COMMIT.rule}")


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise UnexpectedError(NOT_AN_OBJECT)
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise UnexpectedError(NOT_A_STRING)
    return value


def _node_id(value: Any) -> str:
    """A pull request's global id, which a GraphQL call names: 1 to 255 printable ASCII
    characters other than space. The value is never echoed."""
    if not (isinstance(value, str) and _NODE_ID.fullmatch(value)):
        raise UnexpectedError(NOT_A_NODE_ID)
    return value


def _number(value: Any) -> int:
    """A pull request's number: exactly an ``int`` from 1 to 2**63 - 1, never a bool or a float."""
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise UnexpectedError(NOT_A_NUMBER)
    return value


def _count(value: Any) -> int:
    if type(value) is not int or not 0 <= value <= MAX_ID:
        raise UnexpectedError(NOT_AN_INTEGER)
    return value


def _flag(value: Any) -> bool:
    if type(value) is not bool:
        raise UnexpectedError(NOT_A_BOOLEAN)
    return value


def _list(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise UnexpectedError(NOT_A_LIST)
    return value


def _head_of(items: Any, asked: str) -> str | None:
    """The commit of the ref ``asked`` among the refs that begin with it, or None."""
    found: str | None = None
    for item in _list(items):
        ref = _object(item)["ref"]
        if not (isinstance(ref, str) and ref.startswith(asked)):
            raise UnexpectedError(OUTSIDE_THE_PREFIX)
        if ref == asked:
            found = _object_name(item["object"])
    return found


def _check_ref(data: dict[str, Any], ref: str, sha: str) -> None:
    """The ref GitHub made or moved is the one asked, at the commit sent."""
    if data["ref"] != ref:
        raise UnexpectedError(NOT_THE_REF)
    if _object_name(data["object"]) != sha:
        raise UnexpectedError(NOT_THE_COMMIT)


def _check_status(data: dict[str, Any], state: str) -> None:
    if data["context"] != STATUS_CONTEXT or data["state"] != state:
        raise UnexpectedError(NOT_THE_STATUS)


def _commit_tree(data: dict[str, Any], commit: str) -> str:
    if data["sha"] != commit:
        raise UnexpectedError(NOT_THE_COMMIT)
    return _object_name(_object(data["tree"]))


def _created_commit(data: dict[str, Any], tree: str, parent: str) -> CreatedCommit:
    """The commit GitHub made, once its tree and its one parent are the ones sent."""
    sha = _object_name(data)
    if _object_name(_object(data["tree"])) != tree:
        raise UnexpectedError(NOT_THE_TREE)
    if [_object_name(_object(p)) for p in _list(data["parents"])] != [parent]:
        raise UnexpectedError(NOT_THE_PARENT)
    verification = _object(data["verification"])
    reason = _text(verification["reason"])
    return CreatedCommit(
        sha=sha,
        verified=_flag(verification["verified"]),
        reason=reason if _VERIFICATION_REASON.fullmatch(reason) else "unknown",
    )


def _rules(items: Any) -> BranchRules:
    merge_queue = False
    checks: list[StatusCheck] = []
    for item in _list(items):
        rule = _object(item)
        kind = _text(rule["type"])
        if kind == "merge_queue":
            merge_queue = True
        elif kind == "required_status_checks":
            for check in _list(_object(rule["parameters"])["required_status_checks"]):
                found = _object(check)
                bound = found.get("integration_id")
                if bound is not None:
                    bound = _number(bound)
                checks.append(StatusCheck(context=_text(found["context"]), integration_id=bound))
    return BranchRules(merge_queue=merge_queue, required_status_checks=tuple(checks))


def _comparison(data: dict[str, Any]) -> Comparison:
    commits: list[CompareCommit] = []
    for item in _list(data["commits"]):
        found = _object(item)
        sha = _object_name(found)
        verification = _object(_object(found["commit"])["verification"])
        committer = found.get("committer")
        commits.append(
            CompareCommit(
                sha=sha,
                verified=_flag(verification["verified"]),
                committer=None if committer is None else _text(_object(committer)["login"]),
            )
        )
    return Comparison(
        ahead_by=_count(data["ahead_by"]),
        behind_by=_count(data["behind_by"]),
        files=tuple(_text(_object(item)["filename"]) for item in _list(data["files"])),
        commits=tuple(commits),
    )


def _file(data: dict[str, Any], path: str) -> str:
    if data["type"] != "file" or data["encoding"] != "base64":
        raise UnexpectedError(NOT_A_FILE)
    if data["path"] != path:
        raise UnexpectedError(NOT_THE_FILE)
    encoded = "".join(_text(data["content"]).split())
    return base64.b64decode(encoded, validate=True).decode("utf-8")


def _statuses(items: Any, *, creator: bool) -> tuple[Status, ...]:
    return tuple(
        Status(
            context=_text(_object(item)["context"]),
            state=_text(_object(item)["state"]),
            creator=_creator(_object(item)["creator"]) if creator else None,
        )
        for item in _list(items)
    )


def _creator(value: Any) -> str | None:
    """The login of a status's creator, or None for ``creator: null``; anything else is refused,
    and the value is never echoed."""
    if value is None:
        return None
    login = _object(value)["login"]
    if not isinstance(login, str) or not login:
        raise UnexpectedError(NO_CREATOR)
    return login


def _auto_merge(node: Any, asked: str) -> AutoMerge | None:
    """The auto-merge request of the pull request ``asked``, or None; the node must be it."""
    found = _object(node)
    if found["id"] != asked:
        raise UnexpectedError(NOT_THE_PULL_REQUEST)
    request = found["autoMergeRequest"]
    if request is None:
        return None
    request = _object(request)
    method = request["mergeMethod"]
    if not isinstance(method, str):
        raise UnexpectedError(NOT_A_MERGE_METHOD)
    headline, body = request["commitHeadline"], request["commitBody"]
    return AutoMerge(
        merge_method=method,
        headline="" if headline is None else _text(headline),
        body="" if body is None else _text(body),
    )


def _enabled(payload: Any, asked: str) -> None:
    """The answer to the mutation names the pull request asked."""
    found = _object(_object(payload)["pullRequest"])
    if found["id"] != asked:
        raise UnexpectedError(NOT_THE_PULL_REQUEST)
