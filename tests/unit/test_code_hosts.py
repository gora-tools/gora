"""Which adapter reads a repository (ADR-006): the code host its full name begins with.

What is held: the host is the part of the full name before its first ``/``, and one entry of a
read-only mapping names the adapter that reads it; a host with no entry is a caller's error,
named through ``visible``, before any setting is read or request made; the GitHub entry checks
the full name, reads ``GORA_GITHUB_TOKEN`` and returns the reader, whose one request carries
that token; the token's value is in no text the settings or an error shows. Registration's one
write, ``tag_writer``, is chosen the same way from a mapping with the same hosts, and for
``github.com`` it is the writer, whose events go to the audit logger it is given.
"""

import inspect
import json
from typing import Any, NoReturn, cast

import httpx2
import pytest

from gora.adapters import code_hosts
from gora.adapters.code_hosts import (
    CODE_HOSTS,
    GRAMMARS,
    HOST_TOO_LONG,
    MAX_HOST,
    NO_HOST,
    NO_PROMOTION_TOKEN,
    NO_TOKEN,
    NO_WRITE_TOKEN,
    PROMOTION_HOSTS,
    TAG_WRITERS,
    check_repository,
    code_host,
    promotion_host,
    tag_writer,
)
from gora.adapters.github import GitHubAdapter, GitHubReader
from gora.adapters.github._http import NOT_BEARER, NOT_INSTALLATION
from gora.audit.logger import AuditLogger
from gora.config.settings import Settings
from gora.domain.release.identifiers import SOURCE_REPOSITORY
from tests.audit_fakes import mock_transport
from tests.unit.test_github_reader import replay

SENTINEL = "ghs_-fake-sentinel-hosts-1"
REPOSITORY = "github.com/gora-tools/gora-fixtures"


class Untouched:
    """Settings that fail the test when anything is read from them."""

    def __getattr__(self, name: str) -> NoReturn:
        raise AssertionError(f"a setting was read: {name}")


class Requests:
    """A transport handler that records every request and answers none of them."""

    def __init__(self) -> None:
        self.seen: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.seen.append(request)
        raise AssertionError("a request was made")


def settings_with_token(monkeypatch: pytest.MonkeyPatch, token: str = SENTINEL) -> Settings:
    """The settings of a process whose environment holds ``GORA_GITHUB_TOKEN``."""
    monkeypatch.setenv("GORA_GITHUB_TOKEN", token)
    return Settings()


def asked(repository: str, settings: Settings, requests: Requests) -> ValueError:
    """The ``ValueError`` of ``code_host``, with no request made."""
    with pytest.raises(ValueError) as info:
        code_host(repository, settings, transport=mock_transport(requests))
    assert requests.seen == []
    return info.value


# --- the host ------------------------------------------------------------------------------


def test_one_host_has_an_adapter_and_the_mapping_cannot_be_changed() -> None:
    assert list(CODE_HOSTS) == ["github.com"]

    with pytest.raises(TypeError):
        CODE_HOSTS["gitlab.com"] = CODE_HOSTS["github.com"]  # type: ignore[index]


def test_every_host_with_an_adapter_has_a_grammar_and_no_other_has() -> None:
    """``check_repository`` reads ``GRAMMARS`` and ``code_host`` builds from ``CODE_HOSTS``: a host
    in one and not the other would be a ``KeyError`` or an adapter built without its check."""
    assert list(GRAMMARS) == list(CODE_HOSTS) == ["github.com"]
    assert GRAMMARS["github.com"] is SOURCE_REPOSITORY
    with pytest.raises(TypeError):
        GRAMMARS["gitlab.com"] = SOURCE_REPOSITORY  # type: ignore[index]


CHECKED = [
    "",
    "/o/r",
    "gitlab.com/o/r",
    "GitHub.com/o/r",
    "r",
    "a" * 254 + "/o/r",
    "github.com",
    "github.com/owner",
    "github.com/Owner/name",
    "github.com/owner/name.git",
    "github.com/owner/..",
    "github.com/owner/name\n",
]


@pytest.mark.parametrize("repository", CHECKED)
def test_check_repository_refuses_what_code_host_refuses_with_the_same_message(
    repository: str,
) -> None:
    """One check of a full name, not two copies: ``code_host`` calls it, and it reads no setting
    and makes no request, so it is what ``--source`` is given to."""
    with pytest.raises(ValueError) as checked:
        check_repository(repository)

    error = asked(repository, cast("Settings", Untouched()), Requests())

    assert str(checked.value) == str(error)


@pytest.mark.parametrize("repository", [REPOSITORY, "github.com/o/r", "github.com/a-b/c.d_e"])
def test_check_repository_accepts_a_full_name_of_a_host_that_has_an_adapter(
    repository: str,
) -> None:
    check_repository(repository)  # no ValueError


@pytest.mark.parametrize(
    "repository",
    ["gitlab.com/o/r", "bitbucket.org/o/r", "GitHub.com/o/r", "github.com.evil.example/o/r", "r"],
)
def test_a_host_with_no_entry_is_named_and_asks_nothing(repository: str) -> None:
    requests = Requests()

    error = asked(repository, cast("Settings", Untouched()), requests)

    assert str(error) == f"no adapter reads the code host {repository.partition('/')[0]}"


def test_a_host_is_shown_as_visible_shows_it() -> None:
    """A control character in the host is escaped, so the message holds no terminal sequence."""
    host = f"evil{chr(27)}[2J{chr(0x202E)}.example"

    error = asked(f"{host}/o/r", cast("Settings", Untouched()), Requests())

    assert str(error) == "no adapter reads the code host evil\\x1b[2J\\u202e.example"
    assert chr(27) not in str(error)
    assert chr(0x202E) not in str(error)


@pytest.mark.parametrize("repository", ["", "/o/r", "/"])
def test_an_empty_host_has_its_own_words(repository: str) -> None:
    error = asked(repository, cast("Settings", Untouched()), Requests())

    assert str(error) == NO_HOST


def test_a_host_of_253_characters_is_named_and_one_of_254_is_not() -> None:
    """Calibration: the longest DNS name is named; one more is not shown at all."""
    longest = "a" * 63 + "." + "b" * 63 + "." + "c" * 63 + "." + "d" * 61
    assert len(longest) == MAX_HOST == 253

    named = asked(f"{longest}/o/r", cast("Settings", Untouched()), Requests())
    over = asked(f"{longest}d/o/r", cast("Settings", Untouched()), Requests())

    assert str(named) == f"no adapter reads the code host {longest}"
    assert str(over) == HOST_TOO_LONG
    assert "dddd" not in str(over)


# --- the GitHub entry ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "repository",
    [
        "github.com",
        "github.com/",
        "github.com/owner",
        "github.com/owner/name/extra",
        "github.com/Owner/name",
        "github.com/owner/Name",
        "github.com/owner/name.git",
        "github.com/owner/..",
        "github.com/-owner/name",
        "github.com/owner/name\n",
    ],
)
def test_a_full_name_the_grammar_refuses_is_refused_before_any_request(
    repository: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = asked(repository, settings_with_token(monkeypatch), Requests())

    assert str(error) == f"repository {SOURCE_REPOSITORY.problem(repository)}"


def test_a_refused_full_name_is_not_in_the_error() -> None:
    error = asked("github.com/Sentinel-Owner-4f1a/x", Settings(), Requests())

    assert "Sentinel" not in str(error)


def test_the_name_is_checked_before_the_token_is_read() -> None:
    """A full name that is refused never reads the settings, the token included."""
    error = asked("github.com/Owner/name", cast("Settings", Untouched()), Requests())

    assert str(error) == f"repository {SOURCE_REPOSITORY.problem('github.com/Owner/name')}"


@pytest.mark.parametrize(
    ("token", "rule"),
    [
        ("ghp_-fake-hosts-2", NOT_INSTALLATION),
        ("github_pat_-fake-hosts-2", NOT_INSTALLATION),
        ("ghs_", NOT_INSTALLATION),
        ("ghs_-fake hosts", NOT_BEARER),
    ],
)
def test_a_token_the_core_refuses_is_refused_by_code_host_with_the_core_s_text(
    monkeypatch: pytest.MonkeyPatch, token: str, rule: str
) -> None:
    requests = Requests()

    error = asked(REPOSITORY, settings_with_token(monkeypatch, token), requests)

    assert str(error) == rule
    assert token not in str(error) and token not in repr(error)


def test_an_empty_token_names_the_setting_that_holds_it() -> None:
    error = asked(REPOSITORY, Settings(), Requests())

    assert str(error) == NO_TOKEN
    assert "GORA_GITHUB_TOKEN" in str(error)


def test_a_known_repository_sends_one_request_to_github_with_the_token_of_the_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return replay("repo")

    host = code_host(
        REPOSITORY, settings_with_token(monkeypatch), transport=mock_transport(handler)
    )

    assert seen == []  # building the adapter asks nothing
    assert isinstance(host, GitHubReader)
    assert host.repository_id() == "1457970812"
    (request,) = seen
    assert request.method == "GET"
    assert request.url.host == "api.github.com"
    assert request.url.path == "/repos/gora-tools/gora-fixtures"
    assert request.headers["authorization"] == f"Bearer {SENTINEL}"


def test_the_token_is_unwrapped_in_one_place_of_the_module() -> None:
    assert inspect.getsource(code_hosts).count("get_secret_value()") == 1


# --- the writer ----------------------------------------------------------------------------


class RecordingAudit(AuditLogger):
    """An audit logger that keeps the action of every event it records."""

    def __init__(self) -> None:
        super().__init__("cli")
        self.actions: list[str] = []

    def record(self, action: str, **details: Any) -> dict[str, Any]:
        self.actions.append(action)
        return super().record(action, **details)


def test_every_host_with_an_adapter_has_a_writer_and_no_other_has() -> None:
    """``tag_writer`` checks the name with ``GRAMMARS`` and builds from ``TAG_WRITERS``: a host
    in one and not the other would be a ``KeyError`` or a writer built without its check."""
    assert list(TAG_WRITERS) == list(CODE_HOSTS) == list(GRAMMARS) == ["github.com"]
    assert list(PROMOTION_HOSTS) == list(CODE_HOSTS)
    with pytest.raises(TypeError):
        TAG_WRITERS["gitlab.com"] = TAG_WRITERS["github.com"]  # type: ignore[index]
    with pytest.raises(TypeError):
        PROMOTION_HOSTS["gitlab.com"] = PROMOTION_HOSTS["github.com"]  # type: ignore[index]


@pytest.mark.parametrize("repository", CHECKED)
def test_promotion_host_refuses_what_check_repository_refuses_before_a_setting_is_read(
    repository: str,
) -> None:
    requests = Requests()
    with pytest.raises(ValueError) as checked:
        check_repository(repository)

    with pytest.raises(ValueError) as refused:
        promotion_host(
            repository,
            cast("Settings", Untouched()),
            audit=RecordingAudit(),
            transport=mock_transport(requests),
        )

    assert str(refused.value) == str(checked.value)
    assert requests.seen == []


def test_promotion_host_with_an_empty_token_names_the_setting_and_asks_nothing() -> None:
    requests = Requests()

    with pytest.raises(ValueError) as refused:
        promotion_host(
            REPOSITORY, Settings(), audit=RecordingAudit(), transport=mock_transport(requests)
        )

    assert str(refused.value) == NO_PROMOTION_TOKEN and "GORA_GITHUB_TOKEN" in NO_PROMOTION_TOKEN
    assert requests.seen == []


def test_promotion_host_for_github_is_the_adapter_with_the_token_and_the_audit_it_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Building it asks nothing; a read carries the token of the settings, to the repository
    named, and a write's event goes to the audit logger the caller gave."""
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.method == "GET":
            return httpx2.Response(200, json=[])  # no rule, no branch
        body = json.loads(request.content)
        return httpx2.Response(
            201, json={"ref": body["ref"], "object": {"type": "commit", "sha": body["sha"]}}
        )

    audit = RecordingAudit()
    host = promotion_host(
        REPOSITORY, settings_with_token(monkeypatch), audit=audit, transport=mock_transport(handler)
    )

    assert seen == []  # building it asks nothing
    assert isinstance(host, GitHubAdapter)
    assert host.branch_rules("main").merge_queue is False
    assert audit.actions == []  # a read leaves no event
    assert host.write_branch("gora/promote/dev/gora", "1f" * 20) == "created"
    assert audit.actions == ["github.write_branch"]
    assert {request.headers["authorization"] for request in seen} == {f"Bearer {SENTINEL}"}
    assert all(r.url.path.startswith("/repos/gora-tools/gora-fixtures/") for r in seen)


@pytest.mark.parametrize("repository", CHECKED)
def test_tag_writer_refuses_what_check_repository_refuses_before_a_setting_is_read(
    repository: str,
) -> None:
    requests = Requests()
    with pytest.raises(ValueError) as checked:
        check_repository(repository)

    with pytest.raises(ValueError) as refused:
        tag_writer(
            repository,
            cast("Settings", Untouched()),
            audit=RecordingAudit(),
            transport=mock_transport(requests),
        )

    assert str(refused.value) == str(checked.value)
    assert requests.seen == []


def test_tag_writer_with_an_empty_token_names_the_setting_and_writes_nothing() -> None:
    requests = Requests()

    with pytest.raises(ValueError) as refused:
        tag_writer(
            REPOSITORY, Settings(), audit=RecordingAudit(), transport=mock_transport(requests)
        )

    assert str(refused.value) == NO_WRITE_TOKEN and "GORA_GITHUB_TOKEN" in NO_WRITE_TOKEN
    assert requests.seen == []


def test_tag_writer_for_github_is_the_writer_with_the_token_and_the_audit_it_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Building it asks nothing; its write carries the token of the settings, to the repository
    named, and its events go to the audit logger the caller gave."""
    seen: list[httpx2.Request] = []
    commit = "1f" * 20

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        body = json.loads(request.content) if request.content else {}
        if request.method == "GET":
            return httpx2.Response(200, json=[])  # no tag under the prefix
        if request.url.path.endswith("/git/tags"):
            return httpx2.Response(
                201,
                json={
                    "sha": "7a" * 20,
                    "tag": body["tag"],
                    "message": body["message"],
                    "object": {"type": "commit", "sha": body["object"]},
                },
            )
        return httpx2.Response(
            201, json={"ref": body["ref"], "object": {"type": "tag", "sha": body["sha"]}}
        )

    audit = RecordingAudit()
    writer = tag_writer(
        REPOSITORY, settings_with_token(monkeypatch), audit=audit, transport=mock_transport(handler)
    )

    assert seen == []  # building the writer asks nothing
    assert isinstance(writer, GitHubAdapter)
    tag = writer.create_tag("v1.0.0-rc", commit, "gora 1.0.0-rc\n")
    assert (tag.name, tag.commit, tag.message) == ("v1.0.0-rc", commit, "gora 1.0.0-rc\n")
    assert audit.actions == ["github.create_tag_object", "github.create_tag"]
    assert {request.headers["authorization"] for request in seen} == {f"Bearer {SENTINEL}"}
    assert all(r.url.path.startswith("/repos/gora-tools/gora-fixtures/") for r in seen)


# --- the token is never shown --------------------------------------------------------------


def test_the_token_is_in_neither_the_repr_nor_the_str_of_the_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with_token(monkeypatch)

    assert settings.github_token.get_secret_value() == SENTINEL
    assert SENTINEL not in repr(settings)
    assert SENTINEL not in str(settings)
    assert SENTINEL not in repr(settings.github_token)
    assert SENTINEL not in str(settings.github_token)
    assert SENTINEL not in repr(settings.model_dump())


def test_the_token_is_in_no_error_of_code_host(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = settings_with_token(monkeypatch)
    errors = [
        asked(repository, settings, Requests())
        for repository in ["", "gitlab.com/o/r", "github.com/Owner/name", "github.com/o"]
    ]

    assert len(errors) == 4  # calibration: each of the refusals above was one
    for error in errors:
        assert SENTINEL not in str(error)
        assert SENTINEL not in repr(error)
