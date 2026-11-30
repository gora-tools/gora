"""Fakes for the registration tests: the code host, the registry, the verifier, the tag writer
and the audit logger, and a stand-in for the evidence check (``gora.services.registration``,
``gora register``).

The host answers from a table and records every question; the registry serves documents by
digest and records every read; the verifier refuses every bundle and records each one it was
asked; the writer keeps the tags it holds, records every tag it is asked to write and answers as
the GitHub writer does; the audit logger keeps every event it records. ``StubEvidence`` replaces
``verify_candidate`` where a test is about what registration does with a verified candidate and
not about the evidence, which ``tests/unit/test_evidence.py`` and the end-to-end test of
``tests/integration/test_register.py`` hold on the real bundles.
"""

import json
from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import Any

from gora.adapters.ghcr import RegistryError
from gora.adapters.github import TagExistsError
from gora.adapters.github.adapter import TAG_EXISTS
from gora.adapters.sigstore import Signed, SigstoreError
from gora.audit.logger import AuditLogger
from gora.domain.evidence.index import INDEX_MEDIA_TYPE, REVISION
from gora.domain.evidence.provenance import BuildLevel
from gora.domain.release.tags import Tag
from gora.domain.release_repository.v1alpha1 import IdentitySigner
from gora.services.registration import TagWriter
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


class FakeWriter:
    """A tag writer that holds ``held`` and records every tag it is asked to write.

    It answers as ``GitHubAdapter.create_tag`` does: a tag it holds with this commit and this
    message is returned and nothing is made; one it holds with another is ``TagExistsError``; any
    other is made and held from then on.
    """

    def __init__(self, held: Sequence[Tag] = ()) -> None:
        self.held = {tag.name: tag for tag in held}
        self.asked: list[tuple[str, str, str]] = []
        self.made: list[Tag] = []

    def create_tag(self, name: str, commit: str, message: str) -> Tag:
        self.asked.append((name, commit, message))
        found = self.held.get(name)
        if found is not None:
            if (found.commit, found.message) != (commit, message):
                raise TagExistsError(TAG_EXISTS)
            return found
        tag = Tag(name, commit, message)
        self.held[name] = tag
        self.made.append(tag)
        return tag


writer_port: TagWriter = FakeWriter()  # the fake serves the port: mypy checks it here


class Recorder(AuditLogger):
    """An audit logger that also keeps every event it records, in order."""

    def __init__(self, actor: str = "cli") -> None:
        super().__init__(actor)
        self.events: list[dict[str, Any]] = []

    def record(self, action: str, **details: Any) -> dict[str, Any]:
        event = super().record(action, **details)
        self.events.append(event)
        return event

    @property
    def actions(self) -> list[str]:
        return [str(event["action"]) for event in self.events]


class StubEvidence:
    """What replaces ``verify_candidate``: it records each call and answers a verified candidate
    of ``level``, as far as registration reads one."""

    def __init__(self, level: BuildLevel = BuildLevel.L3) -> None:
        self.level = level
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **given: Any) -> SimpleNamespace:
        self.calls.append(given)
        return SimpleNamespace(level=self.level)
