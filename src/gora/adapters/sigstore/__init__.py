"""Sigstore tool adapter: verifies a bundle offline, from a pinned trusted root."""

from gora.adapters.sigstore.adapter import Signed, SigstoreError, SigstoreVerifier

__all__ = ["Signed", "SigstoreError", "SigstoreVerifier"]
