"""Which adapter reads an image, and which writes its registry tag: the registry its name begins
with (ADR-006).

An image is named by its repository, ``<registry>/<path>``, the form ``IMAGE`` accepts
(``gora.domain.release.identifiers``). The part before the first ``/`` is the registry, and the
adapter that reads it is one entry of one read-only mapping. A second registry is a second
entry: there is no registration function and no plug-in mechanism, so what GORA reads is what
this module names.

``check_image`` is the one check of an image: ``IMAGE`` and the registry's entry, with no
request made. ``registry`` takes an image, checks it, and returns the port (``Registry``). A
caller's error is a ``ValueError`` before any request: an image outside ``IMAGE``, or on a
registry with no entry, which is named through ``gora.text.visible``. A message is value-free
but for the registry.

``registry_tagger`` does the same for registration's one write to a registry, the port
``RegistryTagger`` (``gora.services.ports.registry``), from a mapping of its own whose
registries are those of ``REGISTRIES`` (a test holds the two equal): for ``ghcr.io`` it is
``GhcrTagger``, given the audit logger its events go to. Called, it reads the setting
``GORA_REGISTRY_TOKEN``, unwrapped here and nowhere else, and checks it at once: empty is a
``ValueError``, and so is a
token the GitHub core refuses (not a ``b64token``, or not an installation token, ``ghs_``: GORA
takes no person's token, L22), so a caller learns of it before anything is read. It returns a
factory from an image to the port, which checks the image as ``registry`` does. No message
holds a token.
"""

from collections.abc import Callable, Mapping
from types import MappingProxyType

import httpx2

from gora.adapters.ghcr import GhcrRegistry, GhcrTagger
from gora.adapters.github._http import check_token
from gora.audit.logger import AuditLogger
from gora.config.settings import Settings
from gora.domain.release.identifiers import IMAGE
from gora.services.ports.registry import Registry, RegistryTagger
from gora.text import visible

REGISTRY_VAR = "GORA_REGISTRY_TOKEN"
NO_REGISTRY_TOKEN = f"{REGISTRY_VAR} is required to write a registry tag on ghcr.io"

type Factory = Callable[[str, httpx2.BaseTransport | None], Registry]
type TaggerFactory = Callable[[str, str, AuditLogger, httpx2.BaseTransport | None], RegistryTagger]


def _ghcr(path: str, transport: httpx2.BaseTransport | None) -> Registry:
    return GhcrRegistry(path, transport=transport)


def _ghcr_tagger(
    path: str, token: str, audit: AuditLogger, transport: httpx2.BaseTransport | None
) -> RegistryTagger:
    return GhcrTagger(path, token, audit=audit, transport=transport)


# One entry for each registry GORA reads. The adapter is checked against ``Registry`` where its
# factory returns it. It is a constant of the code: no setting adds a registry.
REGISTRIES: Mapping[str, Factory] = MappingProxyType({"ghcr.io": _ghcr})
# One entry for each registry GORA writes a registry tag to, checked against ``RegistryTagger``
# the same way; its registries are those of ``REGISTRIES``.
REGISTRY_TAGGERS: Mapping[str, TaggerFactory] = MappingProxyType({"ghcr.io": _ghcr_tagger})


def check_image(image: str) -> None:
    """``ValueError`` unless ``image`` is a name ``IMAGE`` accepts on a registry GORA reads.

    The grammar, then the registry's entry; nothing is requested.
    """
    problem = IMAGE.problem(image)
    if problem is not None:
        raise ValueError(f"image {problem}")
    host = image.partition("/")[0]
    if host not in REGISTRIES:
        raise ValueError(f"no adapter reads the registry {visible(host)}")


def registry(image: str, *, transport: httpx2.BaseTransport | None = None) -> Registry:
    """The adapter that reads ``image``, by the registry the name begins with."""
    check_image(image)
    host, _, path = image.partition("/")
    return REGISTRIES[host](path, transport)


def registry_tagger(
    settings: Settings,
    *,
    audit: AuditLogger,
    transport: httpx2.BaseTransport | None = None,
) -> Callable[[str], RegistryTagger]:
    """The factory from an image to the adapter that writes its registry tag, with
    ``GORA_REGISTRY_TOKEN``, checked now; its events go to ``audit``."""
    token = settings.registry_token.get_secret_value()
    if not token:
        raise ValueError(NO_REGISTRY_TOKEN)
    check_token(token)

    def tagger(image: str) -> RegistryTagger:
        check_image(image)
        host, _, path = image.partition("/")
        return REGISTRY_TAGGERS[host](path, token, audit, transport)

    return tagger
