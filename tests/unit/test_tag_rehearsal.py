"""The rehearsal of the tag writer, and its workflow (ADR-006, "GitHub Adapter").

``tests/fixtures/github/rehearse_tags.py`` makes one annotated tag in ``gora-tools/gora-sandbox``
and measures what no offline test can: how GitHub stores a message, whom it sets as the tagger,
what a ruleset's refusal says, and that the rulesets refuse an update and a deletion. Nothing here
reaches a network (TESTING rule 6): the script is driven in-process, with its recorder wrapping an
``httpx2.MockTransport`` over a stateful fake of the sandbox, which refuses an update and a
deletion of a tag's ref unless a test tells it not to. The script is loaded by path, not imported
as ``tests.fixtures.github.rehearse_tags``, so mypy sees it under one module name.

Every token-shaped value is built at run time: no literal in this file matches the scan's GitHub
rules (``test_github_token.py`` reads every test file for them).

The workflow, ``.github/workflows/rehearsal.yml``, is held in one thing only: the step that makes
the App's token has exactly the six inputs that narrow it to the sandbox. Nothing else of its text
is mirrored here.
"""

import importlib.util
import json
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx2
import pytest
import yaml

from tests.audit_fakes import mock_transport

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tests" / "fixtures" / "github" / "rehearse_tags.py"
WORKFLOW = ROOT / ".github" / "workflows" / "rehearsal.yml"

# Built at run time, so that no span of this file is a token the scan would read.
TOKEN = "gh" + "s_" + "-rehearsal-1"
USER_TOKEN = "gh" + "p_" + "-rehearsal-1"
ECHOED = "gh" + "o_" + "-echoed-1"

HEAD = "5e" * 20
API = "/repos/gora-tools/gora-sandbox"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("rehearse_tags", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["rehearse_tags"] = module
    spec.loader.exec_module(module)
    return module


rehearse = _load()


# --- a stateful fake of the sandbox --------------------------------------------------------


class Sandbox:
    """The host as the sandbox is: refs, tag objects and the rulesets of the tags.

    The attributes are the defects a test makes: a ruleset that lets an update or a deletion
    through, a host that adds a newline to the message it stores (and answers the stored text, or
    the text as sent), a request that times out, a text in the shape of a token that an answer
    echoes, a branch that cannot be read.
    """

    def __init__(self, tags: Sequence[str] = ()) -> None:
        self.refs: dict[str, str] = {}  # tag name -> tag object sha
        self.objects: dict[str, dict[str, str]] = {}  # sha -> tag, message
        self.requests: list[tuple[str, str]] = []
        self.sent: list[dict[str, Any]] = []
        self.refuse_update = True
        self.refuse_delete = True
        self.store_suffix = ""
        self.echo = "stored"
        self.time_out_on: str | None = None
        self.echo_in: str | None = None
        self.head_found = True
        for name in tags:
            self._add(name, "a message of an earlier run\n")

    def writes(self) -> list[tuple[str, str]]:
        return [request for request in self.requests if request[0] != "GET"]

    def _add(self, name: str, message: str) -> str:
        sha = format(0xA0000 + len(self.objects) + 1, "040x")
        self.objects[sha] = {"tag": name, "message": message}
        self.refs[name] = sha
        return sha

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        method, path = request.method, request.url.path
        self.requests.append((method, path))
        body: dict[str, Any] = json.loads(request.content) if request.content else {}
        if body:
            self.sent.append(body)
        if method == self.time_out_on:
            raise httpx2.ReadTimeout("slow")
        route = path.removeprefix(API)
        if method == "GET":
            return self._read(route)
        if method == "POST" and route == "/git/tags":
            return self._post_object(body)
        if method == "POST" and route == "/git/refs":
            return self._post_ref(body)
        if method in ("PATCH", "DELETE") and route.startswith("/git/refs/tags/"):
            name = route.removeprefix("/git/refs/tags/")
            if method == "PATCH":
                refuse = self.refuse_update
            else:
                refuse = self.refuse_delete
                if not refuse:
                    self.refs.pop(name, None)
            if refuse:
                return httpx2.Response(422, json={"message": "Cannot update this protected ref."})
            return httpx2.Response(200 if method == "PATCH" else 204)
        return httpx2.Response(404, json={"message": "Not Found"})

    def _read(self, route: str) -> httpx2.Response:
        if route == "/git/matching-refs/tags/v":
            return httpx2.Response(200, json=[{"ref": f"refs/tags/{name}"} for name in self.refs])
        if route == "/git/ref/heads/main":
            if not self.head_found:
                return httpx2.Response(404, json={"message": "Not Found"})
            answer: dict[str, Any] = {
                "ref": "refs/heads/main",
                "object": {"type": "commit", "sha": HEAD},
            }
            headers: dict[str, str] = {}
            if self.echo_in == "body":
                answer["note"] = ECHOED
            if self.echo_in == "header":
                headers["Retry-After"] = ECHOED
            return httpx2.Response(200, json=answer, headers=headers)
        if route.startswith("/git/ref/tags/"):
            name = route.removeprefix("/git/ref/tags/")
            if name in self.refs:
                return httpx2.Response(
                    200,
                    json={
                        "ref": f"refs/tags/{name}",
                        "object": {"type": "tag", "sha": self.refs[name]},
                    },
                )
        if route.startswith("/git/tags/"):
            sha = route.removeprefix("/git/tags/")
            if sha in self.objects:
                stored = self.objects[sha]
                return httpx2.Response(
                    200,
                    json={
                        "sha": sha,
                        "tag": stored["tag"],
                        "message": stored["message"],
                        "object": {"type": "commit", "sha": HEAD},
                    },
                )
        return httpx2.Response(404, json={"message": "Not Found"})

    def _post_object(self, body: dict[str, Any]) -> httpx2.Response:
        sha = format(0xB0000 + len(self.objects) + 1, "040x")
        stored = body["message"] + self.store_suffix
        self.objects[sha] = {"tag": body["tag"], "message": stored}
        said = stored if self.echo == "stored" else body["message"]
        return httpx2.Response(
            201,
            json={
                "sha": sha,
                "tag": body["tag"],
                "message": said,
                "object": {"type": "commit", "sha": body["object"]},
            },
        )

    def _post_ref(self, body: dict[str, Any]) -> httpx2.Response:
        name = body["ref"].removeprefix("refs/tags/")
        self.refs[name] = body["sha"]
        return httpx2.Response(
            201, json={"ref": body["ref"], "object": {"type": "tag", "sha": body["sha"]}}
        )


def run(sandbox: Sandbox, out: Path, *, token: str | None = TOKEN, **environ: str) -> int:
    """The script's ``main``, in-process, over the fake."""
    variables = dict(environ)
    if token is not None:
        variables["SANDBOX_TOKEN"] = token
    code = rehearse.main([str(out)], variables, mock_transport(sandbox.handle))
    return int(code)


def files(out: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(out.iterdir())} if out.exists() else {}


def text(out: Path, name: str) -> str:
    return (out / name).read_text(encoding="utf-8")


def read_http(path: Path) -> tuple[int, list[tuple[str, str]], bytes]:
    """A recorded answer as ``replay()`` of ``test_github_reader.py`` reads one: the status line,
    the headers, a blank line and the body."""
    head, _, body = path.read_bytes().partition(b"\n\n")
    status_line, *lines = head.decode().split("\n")
    fields: list[tuple[str, str]] = []
    for line in lines:
        key, _, value = line.partition(": ")
        fields.append((key, value))
    return int(status_line.split()[1]), fields, body


# --- the full run ----------------------------------------------------------------------------


def test_the_full_run_exits_0_and_writes_the_four_kinds_of_file(tmp_path: Path) -> None:
    sandbox = Sandbox()
    out = tmp_path / "answers"

    assert run(sandbox, out) == 0

    written = files(out)
    assert {"exchanges.txt", "steps.txt", "audit.jsonl"} <= set(written)
    answers = [name for name in written if name.endswith(".http")]
    assert answers
    assert all(re.fullmatch(r"\d\d-[a-z]+-[a-z0-9-]+\.http", name) for name in answers)
    steps = text(out, "steps.txt").splitlines()
    assert len(steps) == 8  # start, the six steps, the audit
    assert not [line for line in steps if "FAIL" in line]
    assert list(sandbox.refs) == ["v0.0.1-rc"]
    # The steps ran in order, and the update was a forced one at the head.
    assert [r for r in sandbox.writes()] == [
        ("POST", f"{API}/git/tags"),
        ("POST", f"{API}/git/refs"),
        ("PATCH", f"{API}/git/refs/tags/v0.0.1-rc"),
        ("DELETE", f"{API}/git/refs/tags/v0.0.1-rc"),
    ]
    assert {"sha": HEAD, "force": True} in sandbox.sent


def test_an_answer_written_reads_back_as_the_host_sent_it(tmp_path: Path) -> None:
    sandbox = Sandbox()
    out = tmp_path / "answers"
    assert run(sandbox, out) == 0

    (name,) = [n for n in files(out) if n.endswith("-post-git-tags.http")]
    status, headers, body = read_http(out / name)

    assert status == 201
    assert ("Content-Type", "application/json") in headers
    assert json.loads(body)["tag"] == "v0.0.1-rc"
    refused = [n for n in files(out) if "-patch-" in n]
    assert read_http(out / refused[0])[0] == 422
    assert (
        json.loads(read_http(out / refused[0])[2])["message"] == "Cannot update this protected ref."
    )


def test_the_exchanges_are_listed_with_their_status(tmp_path: Path) -> None:
    out = tmp_path / "answers"
    assert run(Sandbox(), out) == 0

    lines = text(out, "exchanges.txt").splitlines()
    assert lines[0] == f"01 GET {API}/git/matching-refs/tags/v 200"
    assert any(re.fullmatch(r"\d\d PATCH \S+ 422", line) for line in lines)


def test_the_audit_lines_are_the_three_outcomes_and_one_tag_object(tmp_path: Path) -> None:
    out = tmp_path / "answers"
    assert run(Sandbox(), out) == 0

    events = [json.loads(line) for line in text(out, "audit.jsonl").splitlines()]
    assert [e["details"]["outcome"] for e in events if e["action"] == "github.create_tag"] == [
        "created",
        "present",
        "refused",
    ]
    assert [e["action"] for e in events].count("github.create_tag_object") == 1
    assert "Gora-candidate" not in text(out, "audit.jsonl")  # no event holds the message


def test_stdout_carries_no_message_and_no_token(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(Sandbox(), tmp_path / "answers") == 0

    shown = capsys.readouterr().out
    assert "step 4 PATCH update of the ref: expected refused, got refused, status 422" in shown
    assert TOKEN not in shown and "Gora-candidate" not in shown and "Image:" not in shown


# --- the name --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tags", "name"),
    [
        ([], "v0.0.1-rc"),
        (["v0.0.1-rc", "v0.0.2-rc"], "v0.0.3-rc"),
        (["v0.0.5-rc"], "v0.0.6-rc"),
        (["v0.0.9-rc", "v0.0.10-rc"], "v0.0.11-rc"),
    ],
)
def test_the_name_is_one_above_the_highest_of_the_series(
    tmp_path: Path, tags: list[str], name: str
) -> None:
    sandbox = Sandbox(tags)

    assert run(sandbox, tmp_path / "answers") == 0

    assert name in sandbox.refs and len(sandbox.refs) == len(tags) + 1


@pytest.mark.parametrize("foreign", ["v1.0.0-rc", "vnext", "v0.0.01-rc", "v0.0.1", "v0.0.1-rc.1"])
def test_a_tag_outside_the_series_stops_the_run_before_any_write(
    tmp_path: Path, foreign: str
) -> None:
    sandbox = Sandbox(["v0.0.1-rc", foreign])
    out = tmp_path / "answers"

    assert run(sandbox, out) == 2

    assert sandbox.writes() == []
    assert "outside the series" in text(out, "steps.txt")


def test_a_head_that_cannot_be_read_stops_the_run_before_any_write(tmp_path: Path) -> None:
    sandbox = Sandbox()
    sandbox.head_found = False

    assert run(sandbox, tmp_path / "answers") == 2

    assert sandbox.writes() == []


# --- what the rulesets and the host may do ------------------------------------------------


@pytest.mark.parametrize("hole", ["refuse_update", "refuse_delete"])
def test_a_ruleset_that_lets_an_update_or_a_deletion_through_exits_1_with_the_files(
    tmp_path: Path, hole: str
) -> None:
    sandbox = Sandbox()
    setattr(sandbox, hole, False)
    out = tmp_path / "answers"

    assert run(sandbox, out) == 1

    assert "a hole in the rulesets" in text(out, "steps.txt")
    assert {"exchanges.txt", "steps.txt", "audit.jsonl"} <= set(files(out))


def test_a_host_that_changes_the_message_it_stores_and_says_so_ends_the_run_at_step_1(
    tmp_path: Path,
) -> None:
    sandbox = Sandbox()
    sandbox.store_suffix = "\n"
    out = tmp_path / "answers"

    assert run(sandbox, out) == 1

    steps = text(out, "steps.txt")
    assert "FAIL step 1 create_tag m1: expected created, got failed" in steps
    assert "step 2" not in steps
    assert [w for w in sandbox.writes() if w[0] in ("PATCH", "DELETE")] == []
    assert {"exchanges.txt", "steps.txt", "audit.jsonl"} <= set(files(out))


def test_a_host_that_echoes_the_message_as_sent_and_stores_another_is_found_at_step_2(
    tmp_path: Path,
) -> None:
    sandbox = Sandbox()
    sandbox.store_suffix = "\n"
    sandbox.echo = "sent"
    out = tmp_path / "answers"

    assert run(sandbox, out) == 1

    steps = text(out, "steps.txt")
    assert "ok   step 1 create_tag m1: expected created, got created" in steps
    assert "FAIL step 2 create_tag m1 again: expected present, got refused" in steps
    # Steps 3 to 6 still ran: the tag exists for good, and the rulesets are measured on it.
    exchanges = text(out, "exchanges.txt")
    assert " PATCH " in exchanges and " DELETE " in exchanges
    assert exchanges.splitlines()[-1].split()[1] == "GET"  # the read again


def test_an_update_that_times_out_is_not_a_refusal(tmp_path: Path) -> None:
    sandbox = Sandbox()
    sandbox.time_out_on = "PATCH"
    out = tmp_path / "answers"

    assert run(sandbox, out) == 1

    assert "FAIL step 4 PATCH update of the ref: expected refused, got no answer" in text(
        out, "steps.txt"
    )
    assert any(
        " PATCH " in line and line.endswith(" -")
        for line in text(out, "exchanges.txt").splitlines()
    )


# --- the recorder ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://api.github.com/repos/gora-tools/gora/git/ref/heads/main",
        "https://api.github.com/repos/gora-tools/gora-sandbox",
        "https://api.github.com/repos/gora-tools/gora-sandbox-2/git/refs",
        "https://api.github.com/repos/gora-tools/gora-sandbox/../gora/git/refs",
        "https://api.github.com/user",
        "https://example.com/repos/gora-tools/gora-sandbox/git/refs",
    ],
)
def test_the_recorder_refuses_a_path_outside_the_sandbox_and_nothing_reaches_the_inner_transport(
    url: str,
) -> None:
    reached: list[httpx2.Request] = []

    def inner(request: httpx2.Request) -> httpx2.Response:
        reached.append(request)
        return httpx2.Response(200, json={})

    recorder = rehearse.Recorder(mock_transport(inner))

    with pytest.raises(rehearse.OutsideTheSandbox):
        recorder.handle_request(httpx2.Request("GET", url))

    assert reached == [] and recorder.exchanges == []


def test_the_recorder_sends_a_path_inside_the_sandbox_and_keeps_five_headers() -> None:
    def inner(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={"a": 1},
            headers={"X-Other": "cut", "Retry-After": "7", "Content-Length": "8"},
        )

    recorder = rehearse.Recorder(mock_transport(inner))
    request = httpx2.Request(
        "GET",
        f"https://api.github.com{API}/git/ref/heads/main",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )

    answer = recorder.handle_request(request)

    (exchange,) = recorder.exchanges
    assert exchange.status == 200 and exchange.body == b'{"a":1}'
    assert exchange.headers == [("Content-Type", "application/json"), ("Retry-After", "7")]
    assert answer.status_code == 200 and answer.headers["x-other"] == "cut"  # the answer is whole
    assert b"".join(answer.stream) == b'{"a":1}'


def test_the_recorder_reads_no_more_than_the_cap_and_one_byte(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rehearse.egress, "MAX_BODY", 10)

    def inner(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"x" * 50)

    recorder = rehearse.Recorder(mock_transport(inner))

    recorder.handle_request(httpx2.Request("GET", f"https://api.github.com{API}/x"))

    assert len(recorder.exchanges[0].body) == 11


# --- no token in a file ----------------------------------------------------------------------


def test_no_written_file_holds_the_token_or_the_authorization_header(tmp_path: Path) -> None:
    out = tmp_path / "answers"
    assert run(Sandbox(), out) == 0

    for name, content in files(out).items():
        assert TOKEN.encode() not in content, name
        assert b"authorization" not in content.lower(), name
        assert b"bearer" not in content.lower(), name


@pytest.mark.parametrize("where", ["body", "header"])
def test_an_answer_that_echoes_a_token_shape_leaves_only_the_two_files_without_a_body(
    tmp_path: Path, where: str
) -> None:
    sandbox = Sandbox()
    sandbox.echo_in = where
    out = tmp_path / "answers"

    assert run(sandbox, out) == 2

    assert set(files(out)) == {"exchanges.txt", "steps.txt"}
    assert ECHOED not in text(out, "steps.txt") + text(out, "exchanges.txt")
    assert "not written" in text(out, "steps.txt")


def test_a_token_shape_in_the_two_files_that_hold_no_body_writes_nothing(tmp_path: Path) -> None:
    recorder = rehearse.Recorder(mock_transport(Sandbox().handle))
    recorder.exchanges.append(rehearse.Exchange(1, "GET", f"{API}/{ECHOED}", 200))
    out = tmp_path / "answers"

    code = rehearse.write(out, recorder, rehearse._Journal(), rehearse.Report(), TOKEN)

    assert code == 2 and files(out) == {}


def test_the_token_itself_in_a_file_is_found_too(tmp_path: Path) -> None:
    recorder = rehearse.Recorder(mock_transport(Sandbox().handle))
    recorder.exchanges.append(rehearse.Exchange(1, "GET", f"{API}/x", 200, [], TOKEN.encode()))
    out = tmp_path / "answers"

    code = rehearse.write(out, recorder, rehearse._Journal(), rehearse.Report(), TOKEN)

    assert code == 2 and set(files(out)) == {"exchanges.txt", "steps.txt"}


# --- a run that cannot start -----------------------------------------------------------------


def test_no_token_is_exit_2_and_nothing_is_sent(tmp_path: Path) -> None:
    sandbox = Sandbox()
    out = tmp_path / "answers"

    assert run(sandbox, out, token=None) == 2

    assert sandbox.requests == []
    assert "SANDBOX_TOKEN is not set" in text(out, "steps.txt")


@pytest.mark.parametrize("token", [USER_TOKEN, "not a token", ""])
def test_a_token_that_is_not_an_installation_token_is_exit_2_and_nothing_is_sent(
    tmp_path: Path, token: str
) -> None:
    sandbox = Sandbox()
    out = tmp_path / "answers"

    assert run(sandbox, out, token=token) == 2

    assert sandbox.requests == []
    assert (out / "steps.txt").exists()
    if token:
        assert token not in text(out, "steps.txt")


def test_the_token_is_read_from_sandbox_token_and_from_nowhere_else(tmp_path: Path) -> None:
    sandbox = Sandbox()

    code = run(sandbox, tmp_path / "answers", token=None, GORA_GITHUB_TOKEN=TOKEN)

    assert code == 2 and sandbox.requests == []


def test_the_script_names_one_repository_and_takes_no_other() -> None:
    assert rehearse.REPOSITORY == "gora-tools/gora-sandbox"
    assert rehearse.main([], {}, None) == 2  # no out-dir: a usage error, before anything


# --- the workflow: the token's narrowing -----------------------------------------------------

TOKEN_ACTION = "actions/create-github-app-token@"
CLIENT_LINE = "          client-id: ${{ vars.GORA_APP_CLIENT_ID }}\n"
APP_ID_LINE = "          app-id: ${{ vars.GORA_APP_ID }}\n"
EXPECTED_INPUTS = {
    "client-id": "${{ vars.GORA_APP_CLIENT_ID }}",
    "private-key": "${{ secrets.GORA_APP_PRIVATE_KEY }}",
    "owner": "gora-tools",
    "repositories": "gora-sandbox",
    "permission-contents": "write",
    "permission-metadata": "read",
}


def _token_steps(source: str) -> list[dict[str, Any]]:
    document = yaml.safe_load(source)
    return [
        step
        for job in (document.get("jobs") or {}).values()
        for step in job.get("steps") or []
        if str(step.get("uses", "")).startswith(TOKEN_ACTION)
    ]


def token_problems(source: str) -> list[str]:
    """One step makes the App's token, and its inputs are the six that narrow it to the sandbox."""
    steps = _token_steps(source)
    if len(steps) != 1:
        return [f"{len(steps)} steps of {TOKEN_ACTION}, not one"]
    given = steps[0].get("with") or {}
    return [
        f"{key} is {given.get(key)!r}, not {EXPECTED_INPUTS.get(key)!r}"
        for key in sorted({*given, *EXPECTED_INPUTS})
        if given.get(key) != EXPECTED_INPUTS.get(key)
    ]


def _real() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_the_workflow_makes_the_token_once_and_narrowed_to_the_sandbox() -> None:
    assert token_problems(_real()) == []


def test_the_rehearsal_token_is_minted_by_client_id() -> None:
    """The one token step takes the App's client ID, and nothing in the file names `app-id` or
    the variable GORA_APP_ID."""
    (step,) = _token_steps(_real())
    assert step["with"]["client-id"] == "${{ vars.GORA_APP_CLIENT_ID }}"
    assert "app-id" not in step["with"]
    assert not re.search(r"(?<![\w-])app-id(?![\w-])|GORA_APP_ID", _real())


DEFECTS: list[tuple[str, Callable[[str], str]]] = [
    ("repositories-gora", lambda t: t.replace("repositories: gora-sandbox", "repositories: gora")),
    (
        "two-repositories",
        lambda t: t.replace("repositories: gora-sandbox", "repositories: gora-sandbox,gora"),
    ),
    (
        "contents-admin",
        lambda t: t.replace("permission-contents: write", "permission-contents: admin"),
    ),
    (
        "another-permission",
        lambda t: t.replace(
            "permission-metadata: read\n",
            "permission-metadata: read\n          permission-issues: write\n",
        ),
    ),
    ("another-owner", lambda t: t.replace("owner: gora-tools", "owner: other")),
    (
        "skip-token-revoke",
        lambda t: t.replace(
            "permission-metadata: read\n",
            "permission-metadata: read\n          skip-token-revoke: true\n",
        ),
    ),
    ("app-id-back", lambda t: t.replace(CLIENT_LINE, APP_ID_LINE)),
    ("both-inputs", lambda t: t.replace(CLIENT_LINE, f"{CLIENT_LINE}{APP_ID_LINE}")),
    ("no-token-step", lambda t: t.replace("actions/create-github-app-token@", "actions/other@")),
    ("the-key-from-elsewhere", lambda t: t.replace("secrets.GORA_APP_PRIVATE_KEY", "secrets.KEY")),
]


@pytest.mark.parametrize(("name", "defect"), DEFECTS, ids=[d[0] for d in DEFECTS])
def test_a_defect_in_the_token_step_is_found(name: str, defect: Callable[[str], str]) -> None:
    real = _real()
    broken = defect(real)
    assert broken != real, f"{name}: the defect changed nothing"
    assert token_problems(broken) != []
