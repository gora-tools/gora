"""Sigstore adapter: verifies a bundle offline, from a pinned trusted root (ADR-005, ADR-006).

Registration verifies a candidate's evidence before it makes a tag (ADR-018 section 4, ADR-027
section 7), and this is how GORA verifies a signature. ``SigstoreVerifier.verify(bundle,
signers=...)`` returns what the bundle signed, the DSSE payload as ``provenance.verify`` takes
it, and the fields of its certificate as the domain's ``Certificate``. The evidence rules stay
in the domain (``certificate_problems``, ``provenance``): the adapter only reads the values.

- **The library.** sigstore-python (``sigstore``), in process: its ``Verifier`` checks the
  bundle, the DSSE signature, the Fulcio chain, the SCT and the transparency-log entry. It is
  built only from a ``TrustedRoot``: no URL, no TUF and no network. None of the library's
  networked paths is called; ``tests/unit/test_sigstore_adapter.py`` holds that by a walk over
  every module of ``src/``.
- **The caller's errors** are ``ValueError``s, raised before anything is read: no signer, and a
  signer whose ``sigstore`` is not ``public``. ADR-027 section 7 makes that field the instance
  whose trust root verifies the signer, and GORA pins only the public instance's root.
- **The order.** (1) The bundle is parsed by the library (``Bundle.from_json``). (2) A signing
  certificate whose public key is not an elliptic-curve key is refused, before the library
  verifies: on such a key sigstore 4.5.1 raises a raw ``TypeError``. (3) The library verifies
  it against ``AnyOf`` the signers' ``Identity``, the SAN and the issuer compared exactly, so it
  never returns a payload from a signer the caller did not name. (4) A payload type that is not
  ``application/vnd.in-toto+json`` is refused: the library leaves that check to its caller.
  (5) The certificate's fields are read: ``identity``, its one URI SAN; ``issuer``,
  ``source_commit``, ``source_ref``, ``repository_id``, ``build_config`` and
  ``runner_environment``, Fulcio's extensions, each by the ``oid`` of the library's policy
  class and decoded as a DER UTF8String. An absent extension is the empty string.
- **The bundles it verifies.** A bundle carries exactly one transparency-log entry and a
  certificate (the library's rule), so a bundle of GitHub's instance with no log entry and a
  signature by a public key are refused while parsing, as not a Sigstore bundle; both stay
  decided, not built (ADR-027 section 7). The time window of ADR-027 section 7 is the
  domain's, at registration.
- **The boundary.** Whatever the library raises, at any step, leaves as ``SigstoreError``, raised
  from it, whose message is the adapter's fixed reason for that step. For "not a Sigstore
  bundle" and "the bundle does not verify" the library's own text follows when
  ``egress.is_safe`` holds for it. Nothing but ``SigstoreError`` and the caller's
  ``ValueError`` leaves ``verify``.

**The pinned trusted root,** ``trusted_root.json`` beside this module: a byte-for-byte copy of
``sigstore/_store/https%3A%2F%2Ftuf-repo-cdn.sigstore.dev/trusted_root.json`` from the
``sigstore`` 4.5.1 wheel that ``uv.lock`` pins (``sigstore-4.5.1-py3-none-any.whl``, sha256
``02e000197b34980f1d382741d6f83c2fecbcef7debf7304f36a5253f3c892cd9``), taken on 2026-11-28; its
sha256 is ``TRUSTED_ROOT_SHA256``. ``SigstoreVerifier()`` reads its bytes through
``importlib.resources``, refuses them unless they hash to that constant, and only then parses
the file with ``TrustedRoot.from_file``. The root goes stale when Sigstore rotates a key or
adds a log or an authority: GORA fails closed, refusing such a bundle, and never refreshes a
root at run time. It changes only by a pull request that copies it from a newer locked wheel
and changes the constant (ADR-005).
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources

from cryptography import x509
from cryptography.hazmat import asn1
from cryptography.hazmat.primitives.asymmetric import ec
from sigstore.models import Bundle, TrustedRoot
from sigstore.verify import Verifier
from sigstore.verify.policy import (
    AnyOf,
    Identity,
    OIDCBuildConfigURI,
    OIDCIssuerV2,
    OIDCRunnerEnvironment,
    OIDCSourceRepositoryDigest,
    OIDCSourceRepositoryIdentifier,
    OIDCSourceRepositoryRef,
    VerificationPolicy,
)

from gora.adapters import egress
from gora.domain.evidence.certificate import Certificate
from gora.domain.release_repository.v1alpha1 import IdentitySigner

PACKAGE = "gora.adapters.sigstore"
TRUSTED_ROOT_FILE = "trusted_root.json"
TRUSTED_ROOT_SHA256 = "6494e21ea73fa7ee769f85f57d5a3e6a08725eae1e38c755fc3517c9e6bc0b66"

IN_TOTO = "application/vnd.in-toto+json"
PUBLIC = "public"

# The caller's errors.
NO_SIGNER = "verify names at least one signer"
NOT_PUBLIC = "a signer's sigstore is not public: GORA pins only the public instance's trusted root"

# The adapter's fixed reasons, one per step.
NOT_A_BUNDLE = "not a Sigstore bundle"
NOT_ECDSA = "the signing key is not ECDSA"
DOES_NOT_VERIFY = "the bundle does not verify"
NOT_IN_TOTO = "the payload is not in-toto"
NOT_ONE_URI = "the certificate's identity is not one URI"
NOT_UTF8 = "an extension is not a UTF8String"
ROOT_MISMATCH = "the pinned trusted root does not hash to its recorded sha256"
ROOT_UNREADABLE = "the trusted root does not load"


class SigstoreError(RuntimeError):
    """A bundle, or the pinned trusted root, did not pass: the adapter's reason for the step."""


@dataclass(frozen=True)
class Signed:
    """What a verified bundle signed: the DSSE payload, and its signing certificate's fields."""

    payload: bytes
    certificate: Certificate


def _with_text(reason: str, error: Exception) -> str:
    """``reason``, followed by the library's text when it is safe to show."""
    text = str(error)
    if text and egress.is_safe(text, egress.MESSAGE_LIMIT):
        return f"{reason}: {text}"
    return reason


def _pinned_root() -> TrustedRoot:
    """GORA's pinned trusted root, refused unless its bytes hash to ``TRUSTED_ROOT_SHA256``."""
    resource = resources.files(PACKAGE).joinpath(TRUSTED_ROOT_FILE)
    try:
        with resources.as_file(resource) as path:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != TRUSTED_ROOT_SHA256:
                raise SigstoreError(ROOT_MISMATCH)
            return TrustedRoot.from_file(str(path))
    except SigstoreError:
        raise
    except Exception as exc:
        raise SigstoreError(ROOT_UNREADABLE) from exc


def _uri(certificate: x509.Certificate) -> str:
    try:
        names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        uris = names.value.get_values_for_type(x509.UniformResourceIdentifier)
    except Exception as exc:
        raise SigstoreError(NOT_ONE_URI) from exc
    if len(uris) != 1:
        raise SigstoreError(NOT_ONE_URI)
    return uris[0]


def _extension(certificate: x509.Certificate, oid: x509.ObjectIdentifier) -> str:
    """The extension ``oid`` as a DER UTF8String, or the empty string when it is absent."""
    try:
        extension = certificate.extensions.get_extension_for_oid(oid).value
    except x509.ExtensionNotFound:
        return ""
    except Exception as exc:
        raise SigstoreError(NOT_UTF8) from exc
    if not isinstance(extension, x509.UnrecognizedExtension):
        raise SigstoreError(NOT_UTF8)
    try:
        return asn1.decode_der(str, extension.value)
    except Exception as exc:
        raise SigstoreError(NOT_UTF8) from exc


def _certificate(certificate: x509.Certificate) -> Certificate:
    return Certificate(
        issuer=_extension(certificate, OIDCIssuerV2.oid),
        identity=_uri(certificate),
        source_commit=_extension(certificate, OIDCSourceRepositoryDigest.oid),
        source_ref=_extension(certificate, OIDCSourceRepositoryRef.oid),
        repository_id=_extension(certificate, OIDCSourceRepositoryIdentifier.oid),
        build_config=_extension(certificate, OIDCBuildConfigURI.oid),
        runner_environment=_extension(certificate, OIDCRunnerEnvironment.oid),
    )


class SigstoreVerifier:
    """Verifies a Sigstore bundle of the public instance, offline, from a trusted root.

    Built with no argument, it loads GORA's pinned root. ``trusted_root`` is for a test.
    """

    def __init__(self, *, trusted_root: TrustedRoot | None = None) -> None:
        root = _pinned_root() if trusted_root is None else trusted_root
        try:
            self._verifier = Verifier(trusted_root=root)
        except Exception as exc:
            raise SigstoreError(ROOT_UNREADABLE) from exc

    def verify(self, bundle: bytes, *, signers: Sequence[IdentitySigner]) -> Signed:
        """The payload ``bundle`` signed and its certificate's fields, once it verifies against
        one of ``signers``; otherwise a ``SigstoreError`` with the reason of the failed step."""
        if not signers:
            raise ValueError(NO_SIGNER)
        if any(signer.sigstore != PUBLIC for signer in signers):
            raise ValueError(NOT_PUBLIC)

        try:
            parsed = Bundle.from_json(bundle)
        except Exception as exc:
            raise SigstoreError(_with_text(NOT_A_BUNDLE, exc)) from exc

        try:
            key = parsed.signing_certificate.public_key()
        except Exception as exc:
            raise SigstoreError(NOT_ECDSA) from exc
        if not isinstance(key, ec.EllipticCurvePublicKey):
            raise SigstoreError(NOT_ECDSA)

        policies: list[VerificationPolicy] = [
            Identity(identity=signer.identity, issuer=signer.issuer) for signer in signers
        ]
        try:
            payload_type, payload = self._verifier.verify_dsse(parsed, AnyOf(policies))
        except Exception as exc:
            raise SigstoreError(_with_text(DOES_NOT_VERIFY, exc)) from exc

        if payload_type != IN_TOTO:
            raise SigstoreError(NOT_IN_TOTO)

        return Signed(payload=payload, certificate=_certificate(parsed.signing_certificate))
