"""The Sigstore adapter verifies a bundle offline, from a pinned trusted root (ADR-005, ADR-006).

What this proves, offline and under TESTING rule 6's network guard, which fails a test that
resolves a name or opens a socket: the two real bundles of ``tests/fixtures/provenance/`` verify
with sigstore 4.5.1 and GORA's pinned root, so the verification does no I/O; the payload each
returns is the one ``test_provenance.py`` and ``test_provenance_own_build.py`` pin by hash, and
GORA's own bundle's certificate fields are, field by field, the literals that file read with
``openssl``. A changed payload, another signer, an RSA signing key, a bundle without its log
entry and a root that does not hash to its constant are refused, each with its reason; and no
module of ``src/`` reaches a networked path of the library, each kind of reach shown found on a
defect of its class before the walk is trusted on the real tree. Expectations are literal.
"""

import ast
import base64
import datetime
import hashlib
import json
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat import asn1
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from sigstore.models import TrustedRoot
from sigstore.verify import Verifier
from sigstore.verify.policy import OIDCIssuerV2, OIDCSourceRepositoryDigest

import gora
from gora.adapters import sigstore as package
from gora.adapters.sigstore import SigstoreVerifier, adapter
from gora.domain.evidence.certificate import Certificate
from gora.domain.release_repository.v1alpha1 import IdentitySigner
from gora.services.ports.bundle_verifier import Signed, SigstoreError
from tests.unit import test_provenance as foreign
from tests.unit import test_provenance_own_build as own

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(gora.__file__).parent
FIXTURES = ROOT / "tests" / "fixtures" / "provenance"
GORA_BUNDLE = FIXTURES / "gora.sigstore.json"
FOREIGN_BUNDLE = FIXTURES / "vaultwarden.sigstore.json"
PINNED = SRC / "adapters" / "sigstore" / "trusted_root.json"

# The sha256 of the public instance's root in the sigstore 4.5.1 wheel, measured by the control
# plane in that wheel (sha256 02e00019…) and again by this test in the installed package.
WHEEL_ROOT_SHA256 = "6494e21ea73fa7ee769f85f57d5a3e6a08725eae1e38c755fc3517c9e6bc0b66"
WHEEL_ROOT = ("_store", "https%3A%2F%2Ftuf-repo-cdn.sigstore.dev", "trusted_root.json")

OTHER = "https://github.com/gora-tools/gora/.github/workflows/other.yml@refs/heads/main"


def signer(identity: str, issuer: str = own.ISSUER, sigstore: str = "public") -> IdentitySigner:
    return IdentitySigner.model_validate(
        {"issuer": issuer, "identity": identity, "sigstore": sigstore}
    )


BUILDER = signer(own.BUILDER)
FOREIGN = signer(foreign.WORKFLOW, foreign.ISSUER)


@pytest.fixture(scope="module")
def verifier() -> SigstoreVerifier:
    return SigstoreVerifier()


def bundle(path: Path = GORA_BUNDLE) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(path.read_bytes())
    return loaded


def encoded(document: dict[str, Any]) -> bytes:
    return json.dumps(document).encode()


def refused(verifier: SigstoreVerifier, data: bytes, signers: list[IdentitySigner]) -> str:
    with pytest.raises(SigstoreError) as caught:
        verifier.verify(data, signers=signers)
    return str(caught.value)


# --- the real bundles ----------------------------------------------------------------------


def test_gora_s_own_bundle_verifies_with_its_builder(verifier: SigstoreVerifier) -> None:
    signed = verifier.verify(GORA_BUNDLE.read_bytes(), signers=[BUILDER])
    assert hashlib.sha256(signed.payload).hexdigest() == own.PAYLOAD_SHA256
    assert signed.payload == own.payload()


def test_its_certificate_fields_are_the_literals_openssl_read(
    verifier: SigstoreVerifier,
) -> None:
    signed = verifier.verify(GORA_BUNDLE.read_bytes(), signers=[BUILDER])
    assert signed.certificate == own.CERTIFICATE
    assert signed.certificate == Certificate(
        issuer="https://token.actions.githubusercontent.com",
        identity="https://github.com/gora-tools/gora/.github/workflows/build.yml@refs/heads/main",
        source_commit="b7381742aef72c1d22d9a00bfd62c014f22b38f3",
        source_ref="refs/heads/main",
        repository_id="1205220004",
        build_config=(
            "https://github.com/gora-tools/gora/.github/workflows/candidate.yml@refs/heads/main"
        ),
        runner_environment="github-hosted",
    )


def test_the_foreign_bundle_verifies_with_its_signer(verifier: SigstoreVerifier) -> None:
    signed = verifier.verify(FOREIGN_BUNDLE.read_bytes(), signers=[FOREIGN])
    assert hashlib.sha256(signed.payload).hexdigest() == foreign.PAYLOAD_SHA256
    assert signed.certificate == foreign.CERTIFICATE


def test_two_signers_one_of_them_right_verify(verifier: SigstoreVerifier) -> None:
    signed = verifier.verify(GORA_BUNDLE.read_bytes(), signers=[signer(OTHER), BUILDER])
    assert hashlib.sha256(signed.payload).hexdigest() == own.PAYLOAD_SHA256


def test_a_root_handed_over_verifies_as_the_pinned_one() -> None:
    handed = SigstoreVerifier(trusted_root=TrustedRoot.from_file(str(PINNED)))
    signed = handed.verify(GORA_BUNDLE.read_bytes(), signers=[BUILDER])
    assert signed == Signed(payload=own.payload(), certificate=own.CERTIFICATE)


def test_the_package_exports_the_adapter() -> None:
    assert package.__all__ == ["SigstoreVerifier"]
    assert issubclass(SigstoreError, RuntimeError)


# --- refusals ------------------------------------------------------------------------------


def test_one_byte_of_the_payload_changed_does_not_verify(verifier: SigstoreVerifier) -> None:
    document = bundle()
    payload = bytearray(base64.b64decode(document["dsseEnvelope"]["payload"]))
    payload[0] ^= 0x01
    document["dsseEnvelope"]["payload"] = base64.b64encode(bytes(payload)).decode()
    message = refused(verifier, encoded(document), [BUILDER])
    assert message == "the bundle does not verify: DSSE: invalid signature"


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(signer(OTHER), id="another-identity"),
        pytest.param(signer(own.BUILDER, "https://token.actions.example.com"), id="another-issuer"),
    ],
)
def test_another_signer_alone_does_not_verify(
    verifier: SigstoreVerifier, other: IdentitySigner
) -> None:
    message = refused(verifier, GORA_BUNDLE.read_bytes(), [other])
    assert message == "the bundle does not verify: 0 of 1 policies succeeded"


def _name(text: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


def leaf(
    key: rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey,
    *,
    uris: tuple[str, ...] = (own.BUILDER,),
    extensions: tuple[tuple[x509.ObjectIdentifier, bytes], ...] = (),
) -> bytes:
    """A self-signed X.509 v3 leaf, not a CA, KeyUsage digitalSignature, EKU codeSigning: no
    leaf check refuses it first. Its DER bytes."""
    start = datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name("leaf"))
        .issuer_name(_name("leaf"))
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(start)
        .not_valid_after(start + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CODE_SIGNING]), critical=False)
    )
    if uris:
        names = [x509.UniformResourceIdentifier(uri) for uri in uris]
        builder = builder.add_extension(x509.SubjectAlternativeName(names), critical=True)
    for oid, value in extensions:
        builder = builder.add_extension(x509.UnrecognizedExtension(oid, value), critical=False)
    certificate = builder.sign(key, hashes.SHA256())
    return certificate.public_bytes(serialization.Encoding.DER)


def with_certificate(der: bytes) -> bytes:
    document = bundle()
    document["verificationMaterial"]["certificate"]["rawBytes"] = base64.b64encode(der).decode()
    return encoded(document)


def test_an_rsa_signing_key_is_refused_by_the_adapter(verifier: SigstoreVerifier) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    message = refused(verifier, with_certificate(leaf(key)), [BUILDER])
    assert message == "the signing key is not ECDSA"


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"not json", id="not-json"),
        pytest.param(b'{"mediaType": "application/json"}', id="json-no-bundle"),
        pytest.param(b"[]", id="json-array"),
    ],
)
def test_what_is_no_bundle_is_refused(verifier: SigstoreVerifier, data: bytes) -> None:
    message = refused(verifier, data, [BUILDER])
    assert message.startswith("not a Sigstore bundle")


def test_a_bundle_without_its_log_entry_is_no_bundle(verifier: SigstoreVerifier) -> None:
    document = bundle()
    document["verificationMaterial"]["tlogEntries"] = []
    message = refused(verifier, encoded(document), [BUILDER])
    assert message == "not a Sigstore bundle: expected exactly one log entry in bundle"


def test_a_root_that_does_not_hash_to_its_constant_is_refused_before_it_is_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parsed: list[str] = []

    def from_file(path: str) -> TrustedRoot:
        parsed.append(path)
        raise AssertionError("parsed")

    monkeypatch.setattr(adapter, "TRUSTED_ROOT_SHA256", hashlib.sha256(b"another root").hexdigest())
    monkeypatch.setattr(TrustedRoot, "from_file", from_file)
    with pytest.raises(SigstoreError) as caught:
        SigstoreVerifier()
    assert str(caught.value) == "the pinned trusted root does not hash to its recorded sha256"
    assert parsed == []


def test_no_signer_is_the_caller_s_error_before_anything_is_read(
    verifier: SigstoreVerifier,
) -> None:
    with pytest.raises(ValueError, match=r"^verify names at least one signer$"):
        verifier.verify(b"not json", signers=[])


@pytest.mark.parametrize(
    "signers",
    [
        pytest.param([signer(own.BUILDER, sigstore="github")], id="alone"),
        pytest.param([BUILDER, signer(own.BUILDER, sigstore="github")], id="beside-public"),
    ],
)
def test_a_signer_of_github_s_instance_is_the_caller_s_error(
    verifier: SigstoreVerifier, signers: list[IdentitySigner]
) -> None:
    with pytest.raises(ValueError, match=r"^a signer's sigstore is not public: "):
        verifier.verify(b"not json", signers=signers)


# --- the boundary --------------------------------------------------------------------------


def _returning(payload_type: str) -> Callable[..., tuple[str, bytes]]:
    def verify_dsse(self: Verifier, bundle: object, policy: object) -> tuple[str, bytes]:
        return payload_type, b"{}"

    return verify_dsse


def test_a_raw_exception_of_the_library_leaves_as_the_adapter_s_error(
    verifier: SigstoreVerifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    def verify_dsse(self: Verifier, bundle: object, policy: object) -> tuple[str, bytes]:
        raise TypeError("raw")

    monkeypatch.setattr(Verifier, "verify_dsse", verify_dsse)
    with pytest.raises(SigstoreError) as caught:
        verifier.verify(GORA_BUNDLE.read_bytes(), signers=[BUILDER])
    assert str(caught.value) == "the bundle does not verify: raw"
    assert isinstance(caught.value.__cause__, TypeError)


def test_the_library_s_text_is_left_out_when_it_is_not_safe(
    verifier: SigstoreVerifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    def verify_dsse(self: Verifier, bundle: object, policy: object) -> tuple[str, bytes]:
        raise TypeError("line\x1b[2Jbreak")

    monkeypatch.setattr(Verifier, "verify_dsse", verify_dsse)
    assert refused(verifier, GORA_BUNDLE.read_bytes(), [BUILDER]) == "the bundle does not verify"


def test_a_payload_that_is_not_in_toto_is_refused(
    verifier: SigstoreVerifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Verifier, "verify_dsse", _returning("text/plain"))
    message = refused(verifier, GORA_BUNDLE.read_bytes(), [BUILDER])
    assert message == "the payload is not in-toto"


def _utf8(text: str) -> bytes:
    return asn1.encode_der(text)


CRAFTED = [
    pytest.param(
        {"uris": ()},
        "the certificate's identity is not one URI",
        id="no-uri",
    ),
    pytest.param(
        {"uris": (own.BUILDER, OTHER)},
        "the certificate's identity is not one URI",
        id="two-uris",
    ),
    pytest.param(
        {"extensions": ((OIDCIssuerV2.oid, b"\x13\x03abc"),)},
        "an extension is not a UTF8String",
        id="printable-string",
    ),
    pytest.param(
        {"extensions": ((OIDCSourceRepositoryDigest.oid, b"abc"),)},
        "an extension is not a UTF8String",
        id="not-der",
    ),
]


@pytest.mark.parametrize(("shape", "reason"), CRAFTED)
def test_a_certificate_field_that_cannot_be_read_is_refused(
    verifier: SigstoreVerifier,
    monkeypatch: pytest.MonkeyPatch,
    shape: dict[str, Any],
    reason: str,
) -> None:
    monkeypatch.setattr(Verifier, "verify_dsse", _returning("application/vnd.in-toto+json"))
    der = leaf(ec.generate_private_key(ec.SECP256R1()), **shape)
    assert refused(verifier, with_certificate(der), [BUILDER]) == reason


def test_an_absent_extension_is_the_empty_string(
    verifier: SigstoreVerifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Verifier, "verify_dsse", _returning("application/vnd.in-toto+json"))
    der = leaf(
        ec.generate_private_key(ec.SECP256R1()),
        extensions=((OIDCIssuerV2.oid, _utf8(own.ISSUER)),),
    )
    signed = verifier.verify(with_certificate(der), signers=[BUILDER])
    assert signed.certificate == Certificate(
        issuer=own.ISSUER,
        identity=own.BUILDER,
        source_commit="",
        source_ref="",
        repository_id="",
        build_config="",
        runner_environment="",
    )


# --- the pinned root -----------------------------------------------------------------------


def test_the_pinned_root_hashes_to_its_constant() -> None:
    assert adapter.TRUSTED_ROOT_SHA256 == WHEEL_ROOT_SHA256
    assert hashlib.sha256(PINNED.read_bytes()).hexdigest() == WHEEL_ROOT_SHA256


def test_the_pinned_root_is_the_one_the_locked_library_ships() -> None:
    shipped = resources.files("sigstore").joinpath(*WHEEL_ROOT).read_bytes()
    assert shipped == PINNED.read_bytes()


# --- no networked path ---------------------------------------------------------------------

NETWORKED_ATTRIBUTES = frozenset({"production", "staging"})
NETWORKED_NAMES = frozenset({"ClientTrustConfig", "SigningContext", "TrustUpdater", "UnsafeNoOp"})
NETWORKED_SIGSTORE = frozenset({"sigstore.sign", "sigstore.oidc", "sigstore._internal"})
NETWORKED_MODULES = frozenset({"requests", "urllib3", "tuf"})


def _sigstore_networked(module: str) -> bool:
    return any(module == m or module.startswith(f"{m}.") for m in NETWORKED_SIGSTORE)


def _top(module: str) -> str:
    return module.partition(".")[0]


def _import_reaches(node: ast.Import | ast.ImportFrom) -> list[str]:
    found = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            if _sigstore_networked(alias.name) or _top(alias.name) in NETWORKED_MODULES:
                found.append(f"import {alias.name}")
        return found
    module = node.module or ""
    if _sigstore_networked(module) or _top(module) in NETWORKED_MODULES:
        return [f"from {module}"]
    for alias in node.names:
        if _sigstore_networked(f"{module}.{alias.name}"):
            found.append(f"from {module} import {alias.name}")
    return found


def networked(source: str) -> list[str]:
    """Each reach of a networked path of the library: an attribute named ``production`` or
    ``staging``; a name of ``NETWORKED_NAMES``, however it is spelled; an import from
    ``sigstore.sign``, ``sigstore.oidc`` or ``sigstore._internal``; an import of ``requests``,
    ``urllib3`` or ``tuf``."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute):
            if node.attr in NETWORKED_ATTRIBUTES:
                found.append(f".{node.attr}")
            elif node.attr in NETWORKED_NAMES:
                found.append(node.attr)
        elif isinstance(node, ast.Name) and node.id in NETWORKED_NAMES:
            found.append(node.id)
        elif isinstance(node, ast.alias) and node.name in NETWORKED_NAMES:
            found.append(node.name)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            found += _import_reaches(node)
    return found


def test_the_walk_reads_the_adapter() -> None:
    modules = sorted(SRC.rglob("*.py"))
    assert len(modules) > 20
    assert SRC / "adapters" / "sigstore" / "adapter.py" in modules


@pytest.mark.parametrize(
    "path", sorted(SRC.rglob("*.py")), ids=lambda p: p.relative_to(SRC).as_posix()
)
def test_no_module_reaches_a_networked_path(path: Path) -> None:
    assert networked(path.read_text(encoding="utf-8")) == []


REACHES = [
    # an attribute named production or staging
    ("Verifier.production()", [".production"]),
    ("Verifier.staging(offline=True)", [".staging"]),
    ("sigstore.models.ClientTrustConfig.production()", [".production", "ClientTrustConfig"]),
    ("factory = Verifier.production", [".production"]),
    # the names, however they are spelled
    ("from sigstore.models import ClientTrustConfig", ["ClientTrustConfig"]),
    ("from sigstore.sign import SigningContext", ["from sigstore.sign", "SigningContext"]),
    ("TrustUpdater(url, False)", ["TrustUpdater"]),
    ("from sigstore.verify.policy import UnsafeNoOp", ["UnsafeNoOp"]),
    ("policy = sigstore.verify.policy.UnsafeNoOp()", ["UnsafeNoOp"]),
    # an import from sigstore.sign, sigstore.oidc or sigstore._internal
    ("import sigstore.oidc", ["import sigstore.oidc"]),
    ("from sigstore.oidc import Issuer", ["from sigstore.oidc"]),
    ("from sigstore._internal.tuf import x", ["from sigstore._internal.tuf"]),
    ("from sigstore import sign", ["from sigstore import sign"]),
    ("from sigstore import _internal", ["from sigstore import _internal"]),
    # an import of requests, urllib3 or tuf
    ("import requests", ["import requests"]),
    ("import urllib3.util", ["import urllib3.util"]),
    ("from tuf.ngclient import Updater", ["from tuf.ngclient"]),
    ("from requests import Session", ["from requests"]),
]


@pytest.mark.parametrize(("source", "found"), REACHES, ids=[s for s, _ in REACHES])
def test_a_reach_of_a_networked_path_is_found(source: str, found: list[str]) -> None:
    assert networked(source) == found


@pytest.mark.parametrize(
    "source",
    [
        "from sigstore.verify import Verifier",
        "from sigstore.models import Bundle, TrustedRoot",
        "from sigstore.verify.policy import AnyOf, Identity",
        "import httpx2",
        "settings.product",
        "from sigstore import verify",
        "import requests_toolbelt_like_name_is_not_requests",
    ],
)
def test_what_reaches_no_networked_path_is_not_found(source: str) -> None:
    assert networked(source) == []
