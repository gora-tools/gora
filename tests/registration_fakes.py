"""Fakes for the registration and summary tests: the code host, the registry, the verifiers, the
tag writer, the registry tagger and the audit logger, and a stand-in for the evidence check
(``gora.services.registration``, ``gora register``, ``gora.services.summary``, ``gora summary``).

The host answers from a table and records every question; the registry serves documents by
digest and records every read; the refusing verifier refuses every bundle and records each one
it was asked; the attester's verifier answers a given statement and certificate for a summary's
bundle when the attester is among the signers, since no real signed summary exists, with the
statement and certificate made by ``summary_statement`` and ``attester_certificate``; the writer
keeps the tags it holds, records every tag it is asked to write and answers as the GitHub writer
does; the tagger does the same for registry tags, as the GHCR tagger does; the
audit logger keeps every event it records. ``StubEvidence`` replaces
``verify_candidate`` where a test is about what registration does with a verified candidate and
not about the evidence, which ``tests/unit/test_evidence.py`` and the end-to-end test of
``tests/integration/test_register.py`` hold on the real bundles.
"""

import dataclasses
import json
from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import Any, Literal

from gora.adapters.ghcr import RegistryError
from gora.adapters.github import TagExistsError
from gora.adapters.github.adapter import TAG_EXISTS
from gora.adapters.sigstore import Signed, SigstoreError
from gora.audit.logger import AuditLogger
from gora.domain.evidence.certificate import Certificate
from gora.domain.evidence.index import INDEX_MEDIA_TYPE, REVISION
from gora.domain.evidence.provenance import BuildLevel
from gora.domain.release.tags import Tag
from gora.domain.release_repository.v1alpha1 import IdentitySigner
from gora.services.registration import TagWriter
from gora.services.registry import TAG_MOVED, Registry, RegistryTagger, RegistryTagMovedError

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


class AttesterVerifier:
    """A verifier for the attester's bundles, for which no real signed summary exists.

    Each bundle of ``summaries`` verifies, against signers among which is ``attester``, as the
    ``Signed`` it maps to, and is a ``SigstoreError`` against any other signers; every other
    bundle goes to ``inner``, or is a ``SigstoreError`` without one. No signer at all is a
    ``ValueError``, as it is for ``SigstoreVerifier``. Each question is recorded.
    """

    def __init__(
        self,
        attester: IdentitySigner,
        summaries: Mapping[bytes, Signed],
        inner: Any = None,
    ) -> None:
        self.attester = attester
        self.summaries = dict(summaries)
        self.inner = inner
        self.asked: list[tuple[bytes, tuple[str, ...]]] = []

    def verify(self, bundle: bytes, *, signers: Sequence[IdentitySigner]) -> Signed:
        if not signers:
            raise ValueError("signers names at least one signer")
        self.asked.append((bundle, tuple(signer.identity for signer in signers)))
        if bundle in self.summaries:
            named = {(signer.issuer, signer.identity) for signer in signers}
            if (self.attester.issuer, self.attester.identity) in named:
                return self.summaries[bundle]
            raise SigstoreError("the bundle does not verify")
        if self.inner is None:
            raise SigstoreError("the bundle does not verify")
        signed: Signed = self.inner.verify(bundle, signers=signers)
        return signed


def attester_certificate(
    attester: IdentitySigner, repository: str, /, **changes: str
) -> Certificate:
    """The certificate of a summary ``attester`` signed in the repository whose host identifier
    is ``repository``, at ``main``, the fields ``changes`` names replaced."""
    certificate = Certificate(
        issuer=attester.issuer,
        identity=attester.identity,
        source_commit="",
        source_ref="refs/heads/main",
        repository_id=repository,
        build_config=attester.identity,
        runner_environment="github-hosted",
    )
    return dataclasses.replace(certificate, **changes)


def summary_statement(digest: str, predicate: dict[str, Any], **changes: Any) -> bytes:
    """The in-toto v1 statement of a verification summary of ``digest`` with ``predicate``, its
    top-level fields ``changes`` names replaced."""
    statement: dict[str, Any] = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": "image", "digest": {"sha256": digest.removeprefix("sha256:")}}],
        "predicateType": "https://slsa.dev/verification_summary/v1",
        "predicate": predicate,
    }
    statement.update(changes)
    return json.dumps(statement).encode()


class FakeWriter:
    """A tag writer that holds ``held`` and records every tag it is asked to write.

    It answers as ``GitHubAdapter.create_tag`` does: a tag it holds with this commit and this
    message is returned and nothing is made; one it holds with another is ``TagExistsError``; any
    other is made and held from then on. ``order`` is a list shared with a tagger's, where each
    tag asked is appended.
    """

    def __init__(self, held: Sequence[Tag] = (), *, order: list[str] | None = None) -> None:
        self.held = {tag.name: tag for tag in held}
        self.order = order
        self.asked: list[tuple[str, str, str]] = []
        self.made: list[Tag] = []

    def create_tag(self, name: str, commit: str, message: str) -> Tag:
        self.asked.append((name, commit, message))
        if self.order is not None:
            self.order.append(f"git {name}")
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


class FakeTagger:
    """A registry tagger that holds ``held``, a registry tag to the digest it points to, and
    records every tag it is asked to write and every image it was made for.

    It answers as ``GhcrTagger.tag`` does: a tag it holds on this digest is ``present`` and
    nothing is made; one on another digest is ``RegistryTagMovedError``; any other is made and
    held from then on, ``created``. ``fails`` makes every call a ``RegistryError`` with those
    words, as a failed write is. Called with an image, it is the factory of the port: it records
    the image and answers itself. ``order`` is a list shared with a writer's, where each tag
    asked is appended.
    """

    def __init__(
        self,
        held: Mapping[str, str] | None = None,
        *,
        fails: str | None = None,
        order: list[str] | None = None,
    ) -> None:
        self.held = dict(held or {})
        self.fails = fails
        self.order = order
        self.images: list[str] = []
        self.asked: list[tuple[str, str]] = []
        self.made: list[tuple[str, str]] = []

    def __call__(self, image: str) -> "FakeTagger":
        self.images.append(image)
        return self

    def tag(self, digest: str, tag: str) -> Literal["created", "present"]:
        self.asked.append((digest, tag))
        if self.order is not None:
            self.order.append(f"registry {tag}")
        if self.fails is not None:
            raise RegistryError(self.fails)
        found = self.held.get(tag)
        if found == digest:
            return "present"
        if found is not None:
            raise RegistryTagMovedError(f"the registry tag {tag} is on another digest: {TAG_MOVED}")
        self.held[tag] = digest
        self.made.append((digest, tag))
        return "created"


tagger_port: RegistryTagger = FakeTagger()  # the fake serves the port: mypy checks it here


class Recorder(AuditLogger):
    """An audit logger that also keeps every event it records, in order, and appends each to
    ``order`` when it is given."""

    def __init__(self, actor: str = "cli", *, order: list[str] | None = None) -> None:
        super().__init__(actor)
        self.order = order
        self.events: list[dict[str, Any]] = []

    def record(self, action: str, **details: Any) -> dict[str, Any]:
        event = super().record(action, **details)
        self.events.append(event)
        if self.order is not None:
            self.order.append(f"event {action}")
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
