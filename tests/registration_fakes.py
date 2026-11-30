"""Fakes for the registration tests: the code host, the registry and the verifier, and a stand-in
for the evidence check (``gora.services.registration``, ``gora register --dry-run``).

The host answers from a table and records every question; the registry serves documents by
digest and records every read; the verifier refuses every bundle and records each one it was
asked. ``StubEvidence`` replaces ``verify_candidate`` where a test is about what registration
does with a verified candidate and not about the evidence, which ``tests/unit/test_evidence.py``
and the end-to-end test of ``tests/integration/test_register.py`` hold on the real bundles.
"""

import json
from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import Any

from gora.adapters.ghcr import RegistryError
from gora.adapters.sigstore import Signed, SigstoreError
from gora.domain.evidence.index import INDEX_MEDIA_TYPE, REVISION
from gora.domain.evidence.provenance import BuildLevel
from gora.domain.release.tags import Tag
from gora.domain.release_repository.v1alpha1 import IdentitySigner
from gora.services.registry import Registry

# Two platform manifests of an index a test makes up.
AMD64 = "sha256:" + "11" * 32
ARM64 = "sha256:" + "22" * 32


def index_bytes(revision: str | None) -> bytes:
    """An image index of two platform manifests, carrying ``revision`` as its source commit, or
    no annotation at all for None."""
    document: dict[str, Any] = {
        "schemaVersion": 2,
        "mediaType": INDEX_MEDIA_TYPE,
        "manifests": [
            {"digest": AMD64, "platform": {"os": "linux", "architecture": "amd64"}},
            {"digest": ARM64, "platform": {"os": "linux", "architecture": "arm64"}},
        ],
    }
    if revision is not None:
        document["annotations"] = {REVISION: revision}
    return json.dumps(document).encode()


class FakeHost:
    """A code host that answers from a table and records every question.

    ``appears`` are names of tags the host holds from its second listing on: a tag made between
    two reads of the same host.
    """

    def __init__(
        self,
        head: str,
        tags: Sequence[Tag] = (),
        *,
        repository_id: str = "1",
        appears: Sequence[str] = (),
    ) -> None:
        self.head = head
        self.tags = {tag.name: tag for tag in tags}
        self.id = repository_id
        self.appears = tuple(appears)
        self.calls: list[str] = []
        self._listings = 0

    def repository_id(self) -> str:
        self.calls.append("repository_id")
        return self.id

    def branch_head(self, branch: str) -> str:
        self.calls.append(f"branch_head {branch}")
        assert branch == "main"
        return self.head

    def tag_names(self, tag_prefix: str) -> tuple[str, ...]:
        self.calls.append(f"tag_names {tag_prefix}")
        names = list(self.tags)
        if self._listings:
            names += self.appears
        self._listings += 1
        return tuple(name for name in names if name.startswith(f"{tag_prefix}v"))

    def tag(self, name: str) -> Tag:
        self.calls.append(f"tag {name}")
        return self.tags[name]


class FakeRegistry:
    """A registry that serves documents and bundles by digest and records every read. A digest
    it does not hold is a ``RegistryError``, as the adapter's is for a missing tag."""

    def __init__(
        self,
        documents: Mapping[str, bytes],
        attached: Mapping[str, Sequence[bytes]] | None = None,
    ) -> None:
        self.documents = dict(documents)
        self.attached = {digest: tuple(each) for digest, each in (attached or {}).items()}
        self.manifest_reads: list[str] = []
        self.bundle_reads: list[str] = []

    def manifest(self, digest: str) -> bytes:
        self.manifest_reads.append(digest)
        if digest not in self.documents:
            raise RegistryError("the manifest is not in the registry")
        return self.documents[digest]

    def bundles(self, digest: str) -> tuple[bytes, ...]:
        self.bundle_reads.append(digest)
        if digest not in self.attached:
            raise RegistryError("the fallback tag does not exist")
        return self.attached[digest]

    @property
    def reads(self) -> list[str]:
        return [*self.manifest_reads, *self.bundle_reads]


registry_port: Registry = FakeRegistry({})  # the fake serves the port: mypy checks it here


class Images:
    """The factory from an image to a registry, which records each image it is asked for."""

    def __init__(self, registry: FakeRegistry) -> None:
        self.registry = registry
        self.asked: list[str] = []

    def __call__(self, image: str) -> Registry:
        self.asked.append(image)
        return self.registry


class RefusingVerifier:
    """A verifier for which no bundle verifies: every one is a ``SigstoreError``."""

    def __init__(self) -> None:
        self.asked: list[bytes] = []

    def verify(self, bundle: bytes, *, signers: Sequence[IdentitySigner]) -> Signed:
        self.asked.append(bundle)
        raise SigstoreError("the bundle does not verify")


class StubEvidence:
    """What replaces ``verify_candidate``: it records each call and answers a verified candidate
    of ``level``, as far as registration reads one."""

    def __init__(self, level: BuildLevel = BuildLevel.L3) -> None:
        self.level = level
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **given: Any) -> SimpleNamespace:
        self.calls.append(given)
        return SimpleNamespace(level=self.level)
