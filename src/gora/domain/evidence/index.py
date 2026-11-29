"""An OCI image index, read for the platform manifests whose evidence a candidate needs
(ADR-018 section 2 and its amendment of 2026-10-03, ADR-021; L9 of release-model section 10).

Pure: the registry adapter reads the bytes and checks that they hash to the digest asked for;
this module reads what they say, and nothing else.

**What it takes.** The index's media type is ``application/vnd.oci.image.index.v1+json``. Its
platform manifests are the entries whose annotation ``vnd.docker.reference.type`` is not
``attestation-manifest``: buildx writes one such entry for each platform manifest when it
attests (``provenance: mode=max``), a manifest of ``unknown/unknown`` that holds the build's own
attestations and is not an image a node can pull. Each platform manifest names a ``platform``
with a non-empty ``os`` and ``architecture``, and there is at least one. Their digests are
returned in the index's order, a digest the index lists twice once, with the index's
``org.opencontainers.image.revision`` annotation, the empty string when it has none.

Anything else is an ``EvidenceError`` with a fixed reason, a path and no value. No bound on the
size or the count is made here: the registry adapter bounds the body it reads.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from gora.domain.evidence.provenance import EvidenceError
from gora.domain.release.identifiers import DIGEST
from gora.domain.release_repository.v1alpha1 import Problems

INDEX_MEDIA_TYPE = "application/vnd.oci.image.index.v1+json"
REVISION = "org.opencontainers.image.revision"
REFERENCE_TYPE = "vnd.docker.reference.type"
ATTESTATION_MANIFEST = "attestation-manifest"

NOT_JSON = "is not UTF-8 JSON whose objects each name a key once"
NOT_OBJECT = "must be an object"
NOT_A_LIST = "must be a list"
NOT_A_STRING = "must be a string"
NOT_AN_INDEX = f"must be {INDEX_MEDIA_TYPE}"
NOT_A_DIGEST = DIGEST.rule
NO_PLATFORM = "must name a platform: an object with a non-empty os and architecture"
NO_MANIFEST = "must list at least one platform manifest"


@dataclass(frozen=True)
class Index:
    """The platform manifests of an image index, and the source commit the index carries."""

    manifests: tuple[str, ...]
    revision: str


def platform_manifests(index: bytes) -> Index:
    """The platform manifests ``index`` lists, in its order, and its revision annotation."""
    document = _object(index)
    problems: Problems = []
    if document.get("mediaType") != INDEX_MEDIA_TYPE:
        problems.append(("mediaType", NOT_AN_INDEX))
    digests: list[str] = []
    entries = document.get("manifests")
    if not isinstance(entries, list):
        problems.append(("manifests", NOT_A_LIST))
    else:
        for position, entry in enumerate(entries):
            digest = _entry(entry, f"manifests[{position}]", problems)
            if digest is not None and digest not in digests:
                digests.append(digest)
        if not problems and not digests:
            problems.append(("manifests", NO_MANIFEST))
    revision = _revision(document, problems)
    if problems:
        raise EvidenceError(problems)
    return Index(manifests=tuple(digests), revision=revision)


def _entry(entry: Any, at: str, problems: Problems) -> str | None:
    """The digest of ``entry`` when it is a platform manifest; None for an attestation
    manifest, or for an entry that has problems, which are added."""
    if not isinstance(entry, dict):
        problems.append((at, NOT_OBJECT))
        return None
    annotations = entry.get("annotations", {})
    if not isinstance(annotations, dict):
        problems.append((f"{at}.annotations", NOT_OBJECT))
        return None
    if annotations.get(REFERENCE_TYPE) == ATTESTATION_MANIFEST:
        return None
    found = len(problems)
    digest = entry.get("digest")
    if not isinstance(digest, str) or not DIGEST.is_valid(digest):
        problems.append((f"{at}.digest", NOT_A_DIGEST))
    platform = entry.get("platform")
    if not isinstance(platform, dict) or not all(
        isinstance(platform.get(key), str) and platform[key] for key in ("os", "architecture")
    ):
        problems.append((f"{at}.platform", NO_PLATFORM))
    return digest if len(problems) == found and isinstance(digest, str) else None


def _revision(document: dict[str, Any], problems: Problems) -> str:
    annotations = document.get("annotations", {})
    if not isinstance(annotations, dict):
        problems.append(("annotations", NOT_OBJECT))
        return ""
    revision = annotations.get(REVISION, "")
    if not isinstance(revision, str):
        problems.append((f"annotations[{REVISION}]", NOT_A_STRING))
        return ""
    return revision


def _object(data: bytes) -> dict[str, Any]:
    try:
        document = json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_keys, parse_constant=_no_constant
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise EvidenceError([("", NOT_JSON)]) from None
    if not isinstance(document, dict):
        raise EvidenceError([("", NOT_OBJECT)])
    return document


def _unique_keys(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError(NOT_JSON)
    return dict(pairs)


def _no_constant(_: str) -> Any:
    raise ValueError(NOT_JSON)
