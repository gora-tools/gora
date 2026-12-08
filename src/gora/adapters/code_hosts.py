"""Which adapter reads a repository: the code host its full name begins with (ADR-006).

A repository is named by its full name, ``<host>/<owner>/<name>``, the form a release file
holds (``SOURCE_REPOSITORY``). The part before the first ``/`` is the host, and the adapter
that reads it is one entry of one read-only mapping, with its own grammar of a full name and
its own setting, which its factory reads from ``Settings``. A second host is a second entry:
there is no registration function and no plug-in mechanism, so what GORA reads is what this
module names.

``check_repository`` is the one check of a full name: the host's entry and its grammar, with no
setting read and no request made. ``code_host`` takes a full name and the settings, checks the
name, and returns the port (``CodeHost``). ``tag_writer`` does the same for registration's one
write, the port ``TagWriter`` (``gora.services.ports.tag_writer``), from a mapping of its own whose
hosts are those of ``CODE_HOSTS`` (a test holds the two equal): for ``github.com`` it is the
writer, ``GitHubAdapter``, given the audit logger its events go to. ``promotion_host`` does the
same for the stage loop's reads and writes, the port ``PromotionHost``
(``gora.services.ports.promotion_host``), from a third mapping. A caller's error is a
``ValueError`` before any request: a host with no entry, which is named through
``gora.text.visible`` (an empty host, and one too long to name, have their own words), a full
name its host's grammar refuses, an empty setting, or a token the GitHub core refuses (a token
that is not a Bearer token's ``b64token``, or not an installation token, ``ghs_``: GORA takes no
person's token, L22). A message is value-free but for the host, and never holds a token.
"""

from collections.abc import Callable, Mapping
from types import MappingProxyType

import httpx2

from gora.adapters.github import GitHubAdapter, GitHubReader
from gora.audit.logger import AuditLogger
from gora.config.settings import Settings
from gora.domain.release.identifiers import SOURCE_REPOSITORY, Grammar
from gora.services.ports.code_host import CodeHost
from gora.services.ports.promotion_host import PromotionHost
from gora.services.ports.tag_writer import TagWriter
from gora.text import visible

GITHUB_VAR = "GORA_GITHUB_TOKEN"

# The longest host name there is: a DNS name of 253 characters.
MAX_HOST = 253

NO_HOST = "a repository's full name begins with its host"
HOST_TOO_LONG = f"the host of a repository's full name is over {MAX_HOST} characters"
NO_TOKEN = f"{GITHUB_VAR} is required to read a repository on github.com"
NO_WRITE_TOKEN = f"{GITHUB_VAR} is required to write a tag to a repository on github.com"
NO_PROMOTION_TOKEN = f"{GITHUB_VAR} is required to promote on a repository on github.com"

type Factory = Callable[[str, Settings, httpx2.BaseTransport | None], CodeHost]
type WriterFactory = Callable[[str, Settings, AuditLogger, httpx2.BaseTransport | None], TagWriter]
type PromotionFactory = Callable[
    [str, Settings, AuditLogger, httpx2.BaseTransport | None], PromotionHost
]


def _github_token(settings: Settings, missing: str) -> str:
    """``GORA_GITHUB_TOKEN``, unwrapped here and nowhere else; ``missing`` when it is empty."""
    token = settings.github_token.get_secret_value()
    if not token:
        raise ValueError(missing)
    return token


def _github(
    repository: str, settings: Settings, transport: httpx2.BaseTransport | None
) -> CodeHost:
    token = _github_token(settings, NO_TOKEN)
    return GitHubReader(repository.removeprefix("github.com/"), token, transport=transport)


def _github_writer(
    repository: str,
    settings: Settings,
    audit: AuditLogger,
    transport: httpx2.BaseTransport | None,
) -> TagWriter:
    token = _github_token(settings, NO_WRITE_TOKEN)
    return GitHubAdapter(
        repository.removeprefix("github.com/"), token, audit=audit, transport=transport
    )


def _github_promotions(
    repository: str,
    settings: Settings,
    audit: AuditLogger,
    transport: httpx2.BaseTransport | None,
) -> PromotionHost:
    token = _github_token(settings, NO_PROMOTION_TOKEN)
    return GitHubAdapter(
        repository.removeprefix("github.com/"), token, audit=audit, transport=transport
    )


# One entry for each host GORA reads. The adapter is checked against ``CodeHost`` where its
# factory returns it. ``GRAMMARS``, ``TAG_WRITERS`` and ``PROMOTION_HOSTS`` have the same hosts:
# a test holds the four equal.
CODE_HOSTS: Mapping[str, Factory] = MappingProxyType({"github.com": _github})
GRAMMARS: Mapping[str, Grammar] = MappingProxyType({"github.com": SOURCE_REPOSITORY})
# One entry for each host GORA writes a tag to, checked against ``TagWriter`` the same way.
TAG_WRITERS: Mapping[str, WriterFactory] = MappingProxyType({"github.com": _github_writer})
# One entry for each host GORA promotes on, checked against ``PromotionHost`` the same way.
PROMOTION_HOSTS: Mapping[str, PromotionFactory] = MappingProxyType(
    {"github.com": _github_promotions}
)


def check_repository(repository: str) -> None:
    """``ValueError`` unless ``repository`` is a full name a host GORA reads accepts.

    The host's entry, then its grammar; no setting is read and nothing is requested.
    """
    host = repository.partition("/")[0]
    if not host:
        raise ValueError(NO_HOST)
    if len(host) > MAX_HOST:
        raise ValueError(HOST_TOO_LONG)
    grammar = GRAMMARS.get(host)
    if grammar is None:
        raise ValueError(f"no adapter reads the code host {visible(host)}")
    problem = grammar.problem(repository)
    if problem is not None:
        raise ValueError(f"repository {problem}")


def code_host(
    repository: str, settings: Settings, *, transport: httpx2.BaseTransport | None = None
) -> CodeHost:
    """The adapter that reads ``repository``, a full name, by the host the name begins with."""
    check_repository(repository)
    factory = CODE_HOSTS[repository.partition("/")[0]]
    return factory(repository, settings, transport)


def tag_writer(
    repository: str,
    settings: Settings,
    *,
    audit: AuditLogger,
    transport: httpx2.BaseTransport | None = None,
) -> TagWriter:
    """The adapter that writes a tag to ``repository``, a full name, by the host the name begins
    with; its events go to ``audit``."""
    check_repository(repository)
    factory = TAG_WRITERS[repository.partition("/")[0]]
    return factory(repository, settings, audit, transport)


def promotion_host(
    repository: str,
    settings: Settings,
    *,
    audit: AuditLogger,
    transport: httpx2.BaseTransport | None = None,
) -> PromotionHost:
    """The adapter that reads and writes the promotions of ``repository``, a full name, by the
    host the name begins with; its events go to ``audit``."""
    check_repository(repository)
    factory = PROMOTION_HOSTS[repository.partition("/")[0]]
    return factory(repository, settings, audit, transport)
