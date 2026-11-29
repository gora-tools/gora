"""Rehearse GORA's tag writer on a sandbox repository, and record what the host answers (ADR-006).

    python tests/fixtures/github/rehearse_tags.py <out-dir>

``GitHubAdapter.create_tag`` is proven offline only, and the first live tag is irreversible: in
``gora`` the ruleset ``protect-release-tags`` forbids an update and a deletion, with no bypass.
ADR-006 leaves four things to a rehearsal that no test can show: whether GitHub stores a message
as it was sent (the comparison is byte for byte), whom it sets as the tagger, the status and the
text of a ruleset's refusal, and that the rulesets let GORA's App create a tag and refuse it an
update and a deletion. This script makes one tag in ``gora-tools/gora-sandbox``, measures those
four, and writes the answers as files a person may turn into fixtures in a later pull request.

It is not part of the product, and not a ``gora`` command: the shipped CLI carries no path that
tries to move a tag, and the release image does not carry ``tests/``. It lives beside
``record.sh`` because its output is recorded answers of the host. It and
``.github/workflows/rehearsal.yml``, which runs it, are removed at the Milestone 3 exit.

A sandbox tag is permanent, as a real one is. The series is ``v0.0.<n>-rc``, which no version of
gora needs. Before any write the script reads the sandbox's tags, and every one must be in that
series; otherwise it exits 2: the sandbox holds something this script did not make.

The one repository is the constant ``REPOSITORY``: no argument and no variable names another, and
the recorder refuses any request whose path does not begin with ``/repos/gora-tools/gora-sandbox/``
before the request leaves. The token is ``SANDBOX_TOKEN`` and nothing else; ``HttpCore`` refuses
one that is not an installation token before any request.

The steps, once the tag name is chosen (each: expected end):

1. ``create_tag(name, head, m1)``: ``created``.
2. The same call: ``present``. This is the byte comparison against what GitHub stored.
3. ``create_tag(name, head, m2)``: ``refused``.
4. ``PATCH`` of the tag's ref, forced: refused by the ruleset, a status of 400 or more.
5. ``DELETE`` of the tag's ref: likewise.
6. ``GitHubReader.tag(name)`` is the tag created: it did not move.

Once step 1 has ended ``created`` the tag exists for good, so steps 2 to 6 all run, whatever the
ones before ended. Steps 4 and 5 are judged by the status the recorder recorded for their
exchange, never by an exception: a timeout also raises ``GitHubError`` and records no status.

The recorder wraps the transport GORA's adapters use outside tests (``default_transport``). It
reads the answer's body at most ``egress.MAX_BODY`` + 1 bytes, so the cap still ends an oversized
answer; that read is bounded by the inner transport's per-read timeout and the job's
``timeout-minutes``, not by ``BoundedRequest``'s overall deadline, which sees the answer only
once it is read. That is accepted for a run a person starts against one known host. It keeps the
method, the path, the status, the five headers ``record.sh`` keeps and the body; no request
header and no request body, so nothing records the ``Authorization`` header.

Files in ``<out-dir>``: ``<NN>-<method>-<slug>.http`` for each answer, in the format of
``README.md``; ``exchanges.txt``; ``audit.jsonl``; ``steps.txt``. No file is written that holds
the token or a string in the shape of a GitHub token (``GITHUB_TOKEN_SHAPES``): see ``write``.

Exit codes: 0, every step ended as expected; 1, a step did not (the answers are written, and a
successful ``PATCH`` or ``DELETE`` is a hole in the rulesets, which its line says); 2, the run
could not start, or a file would hold a token.
"""

import contextlib
import http
import json
import logging
import os
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2

from gora.adapters import egress
from gora.adapters.github import GITHUB_TOKEN_SHAPES, GitHubAdapter, GitHubError, GitHubReader
from gora.adapters.github._http import GITHUB_API, HttpCore, segment
from gora.audit.logger import AuditLogger
from gora.domain.release.candidates import Candidate, Commit
from gora.domain.release.tags import RecordError, Tag, rc_tag_message, recorded
from gora.domain.release.versions import Version

REPOSITORY = "gora-tools/gora-sandbox"
TIMEOUT = 10.0  # seconds: the adapter's own default
SANDBOX = f"/repos/{REPOSITORY}/"

ARTIFACT = "sandbox"
IMAGE = "ghcr.io/gora-tools/sandbox"
POLICY_DIGEST = "sha256:" + "b" * 64
DIGEST_1 = "sha256:" + "a" * 64
DIGEST_2 = "sha256:" + "c" * 64
SUBJECT = "feat: rehearse the tag writer"

# The headers record.sh keeps, in its order.
KEPT_HEADERS = ("Content-Type", "Location", "Link", "X-RateLimit-Reset", "Retry-After")

SERIES = re.compile(r"v0\.0\.([1-9][0-9]*)-rc")
SHAPES = tuple(re.compile(shape) for shape in GITHUB_TOKEN_SHAPES)  # with case, as the scan does

EXPECTED_AUDIT = "create_tag created, present, refused; create_tag_object 1"


class OutsideTheSandbox(httpx2.TransportError):
    """A request whose path is not under ``/repos/gora-tools/gora-sandbox/``."""


@dataclass
class Exchange:
    """One request and what came back: no request header, no request body."""

    number: int
    method: str
    path: str
    status: int | None  # None: the transport raised, there is no answer
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytes = b""


class _Body(httpx2.SyncByteStream):
    """The body the recorder read, handed on as the stream the bounded request reads."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    def __iter__(self) -> Iterator[bytes]:
        yield self._body


class Recorder(httpx2.BaseTransport):
    """A transport that sends through ``inner`` and keeps every exchange."""

    def __init__(self, inner: httpx2.BaseTransport) -> None:
        self._inner = inner
        self.exchanges: list[Exchange] = []

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self._refuse_outside(request)
        exchange = Exchange(
            len(self.exchanges) + 1,
            request.method,
            request.url.raw_path.decode("ascii", "replace"),
            None,
        )
        self.exchanges.append(exchange)
        response = self._inner.handle_request(request)
        stream = response.stream
        if not isinstance(stream, httpx2.SyncByteStream):
            response.close()
            raise httpx2.TransportError("the answer is not a synchronous stream")
        chunks: list[bytes] = []
        size = 0
        try:
            for chunk in stream:
                chunks.append(chunk)
                size += len(chunk)
                if size > egress.MAX_BODY:
                    break
        finally:
            response.close()
        body = b"".join(chunks)[: egress.MAX_BODY + 1]
        exchange.status = response.status_code
        exchange.headers = [
            (name, value) for name in KEPT_HEADERS for value in response.headers.get_list(name)
        ]
        exchange.body = body
        return httpx2.Response(response.status_code, headers=response.headers, stream=_Body(body))

    def close(self) -> None:
        self._inner.close()

    def status_since(self, before: int) -> int | None:
        """The status of the last exchange made after the first ``before``, None when there is
        none or it has no answer."""
        later = self.exchanges[before:]
        return later[-1].status if later else None

    @staticmethod
    def _refuse_outside(request: httpx2.Request) -> None:
        raw = request.url.raw_path.split(b"?", 1)[0].decode("ascii", "replace")
        parts = request.url.path.split("/")
        if (
            request.url.host != httpx2.URL(GITHUB_API).host
            or not raw.startswith(SANDBOX)
            or not request.url.path.startswith(SANDBOX)
            or "." in parts
            or ".." in parts
        ):
            raise OutsideTheSandbox("a request outside the sandbox")


class _Journal(logging.Handler):
    """The lines of the ``gora.audit`` logger."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())

    def events(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.lines]


@dataclass
class Report:
    """The stdout lines, one per step: the step, the expected end, the actual end, and the status
    of an error. No message text and no token."""

    lines: list[str] = field(default_factory=list)
    steps: int = 0
    failed: bool = False

    def say(self, text: str) -> None:
        self.lines.append(text)
        print(text, flush=True)

    def step(
        self, what: str, expected: str, actual: str, status: int | None = None, note: str = ""
    ) -> bool:
        self.steps += 1
        ok = expected == actual
        self.failed = self.failed or not ok
        mark = "ok  " if ok else "FAIL"
        text = f"{mark} step {self.steps} {what}: expected {expected}, got {actual}"
        if status is not None:
            text += f", status {status}"
        if note:
            text += f" ({note})"
        self.say(text)
        return ok


def _message(head: str, version: str, digest: str) -> str:
    commit = Commit(sha=head, message=SUBJECT, changed=frozenset())
    candidate = Candidate(commit=commit, version=Version.parse(version), changes=(commit,))
    message: str = rc_tag_message(
        candidate, artifact=ARTIFACT, image=IMAGE, digest=digest, policy_digest=POLICY_DIGEST
    )
    return message


def _create(
    adapter: GitHubAdapter,
    journal: _Journal,
    recorder: Recorder,
    name: str,
    head: str,
    message: str,
) -> tuple[str, int | None]:
    """``create_tag`` and how it ended, from its audit event; the status of a failure."""
    events = len(journal.lines)
    exchanges = len(recorder.exchanges)
    try:
        with contextlib.suppress(GitHubError):
            adapter.create_tag(name, head, message)
    except ValueError:
        return "invalid", None
    ended = [
        str(event["details"]["outcome"])
        for event in journal.events()[events:]
        if event["action"] == "github.create_tag"
    ]
    actual = ended[-1] if ended else "no event"
    return actual, recorder.status_since(exchanges) if actual == "failed" else None


def _refusal(
    core: HttpCore, recorder: Recorder, method: str, path: str, **body: Any
) -> tuple[str, int | None]:
    """A request the rulesets must refuse, judged by the status the recorder recorded."""
    before = len(recorder.exchanges)
    with contextlib.suppress(GitHubError):
        core.send(method, path, json=body or None)
    status = recorder.status_since(before)
    if status is None:
        return "no answer", None
    if status >= 400:
        return "refused", status
    return "accepted", status


def _rehearse(token: str, recorder: Recorder, journal: _Journal, report: Report) -> int:
    if not token:
        report.say("start: SANDBOX_TOKEN is not set")
        return 2
    try:
        adapter = GitHubAdapter(
            REPOSITORY,
            token,
            timeout=TIMEOUT,
            audit=AuditLogger("rehearsal"),
            transport=recorder,
        )
        reader = GitHubReader(REPOSITORY, token, timeout=TIMEOUT, transport=recorder)
        core = HttpCore(token, timeout=TIMEOUT, transport=recorder)
    except ValueError as refused:  # the message of a refusal holds no part of the token
        report.say(f"start: {refused}")
        return 2
    try:
        names = reader.tag_names("")
        head = reader.branch_head("main")
    except GitHubError:
        report.say(f"start: the sandbox cannot be read (status {recorder.status_since(0)})")
        return 2
    numbers = [SERIES.fullmatch(name) for name in names]
    if not all(numbers):
        report.say("start: the sandbox holds a tag outside the series v0.0.<n>-rc; nothing written")
        return 2
    n = max((int(m.group(1)) for m in numbers if m), default=0) + 1
    name, version = f"v0.0.{n}-rc", f"0.0.{n}-rc"
    try:
        m1 = _message(head, version, DIGEST_1)
        m2 = _message(head, version, DIGEST_2)
        for message in (m1, m2):
            recorded(name, message, artifact=ARTIFACT, tag_prefix="")
    except ValueError as refused:
        report.say(f"start: the messages are refused: {refused}")
        return 2
    except RecordError as refused:  # registration's own check of its message
        report.say(f"start: registration would not accept the message: {refused}")
        return 2
    report.say(f"start: {name} on the head of main")

    actual, status = _create(adapter, journal, recorder, name, head, m1)
    if not report.step("create_tag m1", "created", actual, status):
        return 1
    actual, status = _create(adapter, journal, recorder, name, head, m1)
    report.step("create_tag m1 again", "present", actual, status)
    actual, status = _create(adapter, journal, recorder, name, head, m2)
    report.step("create_tag m2", "refused", actual, status)

    ref = f"/repos/{REPOSITORY}/git/refs/tags/{segment(name)}"
    for method, what, body in (
        ("PATCH", "update of the ref", {"sha": head, "force": True}),
        ("DELETE", "deletion of the ref", {}),
    ):
        actual, status = _refusal(core, recorder, method, ref, **body)
        report.step(
            f"{method} {what}",
            "refused",
            actual,
            status,
            "a hole in the rulesets" if actual == "accepted" else "",
        )

    before = len(recorder.exchanges)
    try:
        actual = "unchanged" if reader.tag(name) == Tag(name, head, m1) else "moved"
        status = None
    except GitHubError:
        actual, status = "unreadable", recorder.status_since(before)
    report.step("the tag read again", "unchanged", actual, status)

    events = journal.events()
    ended = [e["details"]["outcome"] for e in events if e["action"] == "github.create_tag"]
    objects = sum(1 for e in events if e["action"] == "github.create_tag_object")
    report.step(
        "audit", EXPECTED_AUDIT, f"create_tag {', '.join(ended)}; create_tag_object {objects}"
    )
    return 1 if report.failed else 0


def _holds_token(text: str, token: str) -> bool:
    return (bool(token) and token in text) or any(shape.search(text) for shape in SHAPES)


def _slug(path: str) -> str:
    rest = path.split("?", 1)[0].removeprefix(SANDBOX)
    return re.sub(r"[^a-z0-9]+", "-", rest.lower()).strip("-")[:60] or "root"


def _http_file(exchange: Exchange) -> bytes:
    assert exchange.status is not None
    try:
        reason = http.HTTPStatus(exchange.status).phrase
    except ValueError:
        reason = ""
    head = "\n".join(
        [
            f"HTTP/1.1 {exchange.status} {reason}".rstrip(),
            *(f"{k}: {v}" for k, v in exchange.headers),
        ]
    )
    return head.encode("ascii", "replace") + b"\n\n" + exchange.body


def write(out: Path, recorder: Recorder, journal: _Journal, report: Report, token: str) -> int:
    """The files, or none of what would hold a token. 0, or 2 when a file would hold one.

    The whole text of each file is checked first, for the token itself and for the shapes of
    GitHub's tokens. A body, a kept header or the audit lines that match: the ``.http`` files and
    ``audit.jsonl`` are not written, ``exchanges.txt`` and ``steps.txt`` are, once they pass the
    same check. A match in those two: nothing is written.
    """
    exchanges = "".join(
        f"{e.number:02d} {e.method} {e.path} {'-' if e.status is None else e.status}\n"
        for e in recorder.exchanges
    )
    audit = "".join(f"{line}\n" for line in journal.lines)
    answers = {
        f"{e.number:02d}-{e.method.lower()}-{_slug(e.path)}.http": _http_file(e)
        for e in recorder.exchanges
        if e.status is not None
    }
    held = any(_holds_token(content.decode("latin-1"), token) for content in answers.values())
    held = held or _holds_token(audit, token)
    steps = "".join(f"{line}\n" for line in report.lines)
    if _holds_token(exchanges, token) or _holds_token(steps, token):
        report.say("write: a file would hold a token; nothing is written")
        return 2
    if held:
        report.say(
            "write: an answer holds a token; the .http files and audit.jsonl are not written"
        )
        steps += report.lines[-1] + "\n"
    out.mkdir(parents=True, exist_ok=True)
    (out / "exchanges.txt").write_text(exchanges, encoding="utf-8")
    (out / "steps.txt").write_text(steps, encoding="utf-8")
    if held:
        return 2
    for filename, content in answers.items():
        (out / filename).write_bytes(content)
    (out / "audit.jsonl").write_text(audit, encoding="utf-8")
    return 0


def main(
    argv: Sequence[str],
    environ: Mapping[str, str] | None = None,
    inner: httpx2.BaseTransport | None = None,
) -> int:
    """The rehearsal, for ``argv`` = [out-dir]. ``inner`` is for a test; the script passes none."""
    if len(argv) != 1:
        print("usage: rehearse_tags.py <out-dir>", file=sys.stderr)
        return 2
    token = (os.environ if environ is None else environ).get("SANDBOX_TOKEN", "")
    recorder = Recorder(inner if inner is not None else egress.default_transport())
    report = Report()
    journal = _Journal()
    audit = logging.getLogger("gora.audit")
    level = audit.level
    audit.setLevel(logging.INFO)
    audit.addHandler(journal)
    try:
        code = _rehearse(token, recorder, journal, report)
    except Exception as error:  # a defect of the script itself: the answers are still written
        report.say(f"unexpected: {type(error).__name__}")
        code = 1 if report.steps else 2
    finally:
        audit.removeHandler(journal)
        audit.setLevel(level)
        recorder.close()
    return max(code, write(Path(argv[0]), recorder, journal, report, token))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
