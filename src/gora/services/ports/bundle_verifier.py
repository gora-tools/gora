"""The verification of a Sigstore bundle, through one port (ADR-006)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from gora.domain.evidence.certificate import Certificate
from gora.domain.release_repository.v1alpha1 import IdentitySigner


class SigstoreError(RuntimeError):
    """A bundle, or the pinned trusted root, did not pass: the adapter's reason for the step."""


@dataclass(frozen=True)
class Signed:
    """What a verified bundle signed: the DSSE payload, and its signing certificate's fields."""

    payload: bytes
    certificate: Certificate


class BundleVerifier(Protocol):
    """What the evidence check needs of the adapter that verifies a Sigstore bundle:
    ``SigstoreVerifier`` keeps it."""

    def verify(self, bundle: bytes, *, signers: Sequence[IdentitySigner]) -> Signed:
        """The payload ``bundle`` signed and its certificate's fields, once it verifies against
        one of ``signers``; a ``SigstoreError`` otherwise."""
        ...
