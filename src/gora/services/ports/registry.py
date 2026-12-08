"""An image registry's evidence, read through one port, and the registry tag, written through
another (ADR-006, ADR-018, ADR-024 section 2).

Registration verifies the evidence attached to a digest, and that evidence is kept in the
registry the image is in. ``Registry`` is what the services need of the adapter that reads
one, and each registry has an adapter that serves it (``gora.adapters.registries`` says which
one reads an image). ``RegistryTagger`` is registration's one write to a registry: the registry
tag ``X.Y.Z-rc`` on the digest of a candidate. Both live in ``services/ports/``, below the
scenarios that use them, as every port does (ADR-0030). A leaf adapter imports from this module
only the port it serves and that port's errors (``RegistryError``, ``RegistryTagMovedError``),
and nothing else of a service: this module imports only ``typing``, so neither side makes a
cycle. The mapping that chooses an adapter names the port as the type its factories return, so
that mypy checks each adapter against it.
"""

from typing import Literal, Protocol

TAG_MOVED = "a registry tag is a pointer: GORA never moves one"


class RegistryError(RuntimeError):
    """A registry call failed: an error status, a transport error, or a bad response."""


class RegistryTagMovedError(Exception):
    """The registry tag is on another digest. A registry tag is a pointer, and GORA never moves
    one: the message names the tag and the rule, and no digest of the host's."""


class Registry(Protocol):
    """The two reads of a digest and its evidence, and no write.

    The contract every adapter keeps:

    - **No write.** An adapter of this port holds no method that changes the registry.
    - **Every answer is checked against what was asked.** A body hashes to the digest it was
      asked by, its type is the expected one, and a value the registry sends that is not the
      one expected is the adapter's error, never a value.
    - **A missing tag is an error,** never an empty answer: ``bundles`` never answers empty,
      since an empty answer would read as no evidence required.
    - **A caller's mistake is a ``ValueError``,** raised before any request: a digest outside
      its grammar.
    """

    def manifest(self, digest: str) -> bytes:
        """The bytes of the image index or image manifest at ``digest``, which hash to it."""
        ...

    def bundles(self, digest: str) -> tuple[bytes, ...]:
        """The bytes of each Sigstore bundle attached to ``digest``, in the registry's order.

        At least one: a digest with no bundle is an error that names it.
        """
        ...


class RegistryTagger(Protocol):
    """Registration's one write to a registry: a registry tag on a digest (ADR-024 section 2).

    The git tag and the digest are the source of truth, and a registry tag is a pointer. A
    registry such as GHCR protects no tag, unlike a git tag under a ruleset, so the write is
    check-then-act and never a move. The contract every adapter keeps:

    - **Exactly what it is given.** The digest and the tag are the caller's, and the adapter
      writes them as they are.
    - **Check-then-act, never a move.** It reads the tag first: absent, it writes it and answers
      ``created``; on this digest, it writes nothing and answers ``present``; on another digest,
      it raises ``RegistryTagMovedError`` and writes nothing. A write is never retried.
    - **Audited.** Every call that passes the caller's checks records its own event, with no
      token, header or body in it.
    - **A caller's mistake is a ``ValueError``,** raised before any request.
    """

    def tag(self, digest: str, tag: str) -> Literal["created", "present"]:
        """The registry tag ``tag`` on ``digest``, made by this call or found made so."""
        ...
