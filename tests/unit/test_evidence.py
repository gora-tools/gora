"""The evidence check verifies GORA's real candidate, and refuses what is not its full set
(ADR-018 sections 2 and 4, ADR-027 sections 6 and 7; TESTING rule 5).

What the registry holds is the candidate of build.yml run 46029301799, ``ghcr.io/gora-tools/gora``
at ``sha256:2001a747…``: the index and its two bundles are ``tests/fixtures/registry/ghcr``, and
the six bundles of its two platform manifests are ``tests/fixtures/evidence`` (its README says
what each is). The registry is a fake that serves them by digest, and the verifier is the real
``SigstoreVerifier`` with GORA's pinned root, so a signature, a certificate and a statement are
read as they are in production. The suite is offline (TESTING rule 6). No real signed summary of
GORA's attester exists yet, so a summary's bundle is served by ``AttesterVerifier``
(``tests/registration_fakes.py``), which answers a given statement and certificate when the
attester is among the signers, and hands every other bundle to the real verifier.

TESTING rule 5 asks that a checker of foreign evidence be proven on a foreign producer's
statement. The signature and CycloneDX statements are cosign's and syft's, tools GORA does not
write, read by checks GORA does; the provenance is GORA's own, and its checker is proven on
vaultwarden's statement in ``test_provenance.py``. Expectations are written out literally.
"""

import ast
import base64
import copy
import dataclasses
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

import gora
from gora.adapters.sigstore import SigstoreVerifier
from gora.domain.evidence import attestations, summary
from gora.domain.evidence import certificate as cert
from gora.domain.evidence.provenance import (
    ANOTHER_DIGEST,
    NOT_STRING,
    WRONG_STATEMENT_TYPE,
    BuildLevel,
    EvidenceError,
)
from gora.domain.release_repository.v1alpha1 import IdentitySigner, KeySigner, Policy
from gora.services import evidence, registration
from gora.services.evidence import VerifiedCandidate, verify_candidate
from gora.services.ports.bundle_verifier import BundleVerifier, Signed
from gora.services.ports.registry import RegistryError
from tests.registration_fakes import AttesterVerifier, attester_certificate, summary_statement
from tests.unit import test_provenance as foreign
from tests.unit import test_provenance_own_build as own
from tests.unit.test_release_keys import ED25519

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(gora.__file__).parent
FIXTURES = ROOT / "tests" / "fixtures"
REGISTRY = FIXTURES / "registry" / "ghcr"
EVIDENCE = FIXTURES / "evidence"

IMAGE = "ghcr.io/gora-tools/gora"
REPOSITORY = "github.com/gora-tools/gora"
REPOSITORY_ID = "1205220004"
COMMIT = "b7381742aef72c1d22d9a00bfd62c014f22b38f3"
INDEX = "sha256:2001a74729cdbfcde78bc50c216cce4783966fa56f618416ee8fb0770389c7d7"
AMD64 = "sha256:70287dfb8128158ace293fa9341af2b216a21193fe3215bbe289424ae61cb7f6"
ARM64 = "sha256:92b117f166ad8b0afe37cda790f80dcf421e0e3b50bdab4e6511ba663e1b7ff8"
ATTESTATIONS = (
    "sha256:a6f0f007530dbf81798aa45e3c809398d7339f25628ebcfcbd6f435407c9080e",
    "sha256:9d5a651127e7f8b30c21abbaade88ef9064fc71d2b360aa429fd461a4af2bfcd",
)
# The short forms the problems name.
SHORT_INDEX, SHORT_AMD64, SHORT_ARM64 = "sha256:2001a747", "sha256:70287dfb", "sha256:92b117f1"
OTHER_COMMIT = "a" * 40
IN_TOTO_V1 = "https://in-toto.io/Statement/v1"

BUILDER = IdentitySigner.model_validate({"issuer": own.ISSUER, "identity": own.BUILDER})
ATTESTER = IdentitySigner.model_validate(
    {
        "issuer": own.ISSUER,
        "identity": "https://github.com/gora-tools/gora/.github/workflows/attest.yml@refs/heads/main",
    }
)
# What no real signed summary exists for: the bytes a fake verifier knows as the attester's.
SUMMARY_BUNDLE = b"a summary bundle the fake verifier knows"

INDEX_BYTES = (REGISTRY / "index.json").read_bytes()
FOREIGN_BUNDLE = (FIXTURES / "provenance" / "vaultwarden.sigstore.json").read_bytes()


def _bundle(platform: str, kind: str) -> bytes:
    return (EVIDENCE / f"manifest-{platform}-{kind}.json").read_bytes()


class FakeRegistry:
    """The registry as recorded: the index by its digest, and each digest's bundles in order.

    A digest it does not hold is a ``RegistryError``, as the adapter's is for a missing tag, so a
    read of an attestation manifest, which holds no bundle, fails the test that makes it.
    """

    def __init__(self) -> None:
        self.documents = {INDEX: INDEX_BYTES}
        self.attached: dict[str, list[bytes]] = {
            INDEX: [
                (REGISTRY / "bundle-1.json").read_bytes(),
                (REGISTRY / "bundle-2.json").read_bytes(),
            ],
            AMD64: [_bundle("amd64", kind) for kind in ("signature", "provenance", "sbom")],
            ARM64: [_bundle("arm64", kind) for kind in ("signature", "provenance", "sbom")],
        }
        self.manifest_reads: list[str] = []
        self.bundle_reads: list[str] = []

    def manifest(self, digest: str) -> bytes:
        self.manifest_reads.append(digest)
        return self.documents[digest]

    def bundles(self, digest: str) -> tuple[bytes, ...]:
        self.bundle_reads.append(digest)
        if digest not in self.attached:
            raise RegistryError("the fallback tag does not exist")
        return tuple(self.attached[digest])


class Cached:
    """The real verifier, asked once of each bundle and signers: the same answers, faster."""

    def __init__(self, inner: BundleVerifier) -> None:
        self.inner = inner
        self.answers: dict[tuple[bytes, tuple[tuple[str, str], ...]], Signed] = {}

    def verify(self, bundle: bytes, *, signers: Sequence[IdentitySigner]) -> Signed:
        key = (bundle, tuple((signer.issuer, signer.identity) for signer in signers))
        if key not in self.answers:
            self.answers[key] = self.inner.verify(bundle, signers=signers)
        return self.answers[key]


class Altered:
    """A verifier that wraps another and changes what it returns for one bundle.

    ``certificate`` replaces fields of the certificate, ``payload`` the whole payload; the
    bundle's own verification is still the real one, or the bundle is not one it knows and the
    answer is made from the real certificate of ``like``.
    """

    def __init__(
        self,
        inner: BundleVerifier,
        bundle: bytes,
        *,
        like: bytes | None = None,
        payload: bytes | None = None,
        certificate: dict[str, str] | None = None,
    ) -> None:
        self.inner, self.bundle, self.like = inner, bundle, like
        self.payload, self.certificate = payload, certificate or {}

    def verify(self, bundle: bytes, *, signers: Sequence[IdentitySigner]) -> Signed:
        if bundle != self.bundle:
            return self.inner.verify(bundle, signers=signers)
        signed = self.inner.verify(self.like or bundle, signers=signers)
        return Signed(
            payload=self.payload if self.payload is not None else signed.payload,
            certificate=dataclasses.replace(signed.certificate, **self.certificate),
        )


@pytest.fixture(scope="module")
def real() -> SigstoreVerifier:
    return SigstoreVerifier()


@pytest.fixture(scope="module")
def cached(real: SigstoreVerifier) -> Cached:
    return Cached(real)


def run(registry: FakeRegistry | None, verifier: BundleVerifier, **given: Any) -> VerifiedCandidate:
    arguments: dict[str, Any] = {
        "image": IMAGE,
        "digest": INDEX,
        "commit": COMMIT,
        "repository": REPOSITORY,
        "repository_id": REPOSITORY_ID,
        "builders": [BUILDER],
        "attesters": [ATTESTER],
        "sbom_floor": "1.6",
        "registry": registry or FakeRegistry(),
        "verifier": verifier,
    }
    arguments.update(given)
    return verify_candidate(**arguments)


def refused(
    registry: FakeRegistry | None, verifier: BundleVerifier, **given: Any
) -> list[tuple[str, str]]:
    with pytest.raises(EvidenceError) as caught:
        run(registry, verifier, **given)
    return caught.value.problems


def candidate(**changes: Any) -> VerifiedCandidate:
    """A ``VerifiedCandidate`` the way a test makes one: with the module's sentinel."""
    fields: dict[str, Any] = {
        "image": IMAGE,
        "index": INDEX,
        "commit": COMMIT,
        "manifests": (AMD64, ARM64),
        "level": BuildLevel.L3,
    }
    fields.update(changes)
    return VerifiedCandidate(evidence._SENTINEL, **fields)


def kind_of(verifier: BundleVerifier, bundle: bytes) -> str:
    signed = verifier.verify(bundle, signers=[BUILDER])
    return str(attestations.kind(signed.payload))


# --- the real candidate --------------------------------------------------------------------


def test_the_real_candidate_verifies_at_level_3(real: SigstoreVerifier) -> None:
    verified = run(None, real)
    assert verified.image == IMAGE
    assert verified.index == INDEX
    assert verified.commit == COMMIT
    assert verified.manifests == (AMD64, ARM64)
    assert verified.level is BuildLevel.L3
    assert verified == candidate()


def test_the_builder_is_the_one_release_policy_names() -> None:
    policy = yaml.safe_load((ROOT / "release-policy.yaml").read_text(encoding="utf-8"))
    builders = [IdentitySigner.model_validate(b) for b in policy["spec"]["builders"].values()]
    assert builders == [BUILDER]
    assert policy["spec"]["evidence"]["sbom"] == {"format": "cyclonedx", "minVersion": "1.6"}


def test_it_reads_the_index_and_the_bundles_of_the_platform_manifests_only(
    cached: Cached,
) -> None:
    registry = FakeRegistry()
    run(registry, cached)
    assert registry.manifest_reads == [INDEX]
    assert registry.bundle_reads == [INDEX, AMD64, ARM64]
    assert not set(registry.bundle_reads) & set(ATTESTATIONS)


def test_the_real_bundles_hold_the_set_the_decision_names(cached: Cached) -> None:
    registry = FakeRegistry()
    kinds = {
        digest: sorted(kind_of(cached, bundle) for bundle in registry.attached[digest])
        for digest in (INDEX, AMD64, ARM64)
    }
    provenance = "https://slsa.dev/provenance/v1"
    signature = "https://sigstore.dev/cosign/sign/v1"
    assert kinds[INDEX] == sorted([provenance, signature])
    for digest in (AMD64, ARM64):
        assert kinds[digest] == sorted([provenance, signature, "https://cyclonedx.org/bom"])


# --- the set is full -----------------------------------------------------------------------


def test_a_manifest_without_its_sbom_is_refused(cached: Cached) -> None:
    registry = FakeRegistry()
    del registry.attached[AMD64][2]
    assert refused(registry, cached) == [(f"{SHORT_AMD64}.sbom", evidence.IS_MISSING)]


def test_a_manifest_without_its_signature_is_refused(cached: Cached) -> None:
    registry = FakeRegistry()
    del registry.attached[ARM64][0]
    assert refused(registry, cached) == [(f"{SHORT_ARM64}.signature", evidence.IS_MISSING)]


def test_a_manifest_without_its_provenance_is_refused(cached: Cached) -> None:
    registry = FakeRegistry()
    del registry.attached[ARM64][1]
    assert refused(registry, cached) == [(f"{SHORT_ARM64}.provenance", evidence.IS_MISSING)]


def test_an_index_without_its_provenance_is_refused(cached: Cached) -> None:
    registry = FakeRegistry()
    provenance = [
        b for b in registry.attached[INDEX] if kind_of(cached, b).endswith("provenance/v1")
    ]
    registry.attached[INDEX].remove(provenance[0])
    assert refused(registry, cached) == [(f"{SHORT_INDEX}.provenance", evidence.IS_MISSING)]


def test_an_index_without_its_signature_is_refused(cached: Cached) -> None:
    registry = FakeRegistry()
    signature = [b for b in registry.attached[INDEX] if kind_of(cached, b).endswith("sign/v1")]
    registry.attached[INDEX].remove(signature[0])
    assert refused(registry, cached) == [(f"{SHORT_INDEX}.signature", evidence.IS_MISSING)]


def test_a_second_provenance_for_one_manifest_is_refused(cached: Cached) -> None:
    registry = FakeRegistry()
    registry.attached[ARM64].append(_bundle("amd64", "provenance"))
    assert refused(registry, cached) == [(f"{SHORT_ARM64}.provenance", evidence.IS_REPEATED)]


def test_a_second_sbom_for_one_manifest_is_refused(cached: Cached) -> None:
    registry = FakeRegistry()
    registry.attached[AMD64].append(_bundle("arm64", "sbom"))
    assert refused(registry, cached) == [(f"{SHORT_AMD64}.sbom", evidence.IS_REPEATED)]


def test_every_missing_piece_is_listed(cached: Cached) -> None:
    registry = FakeRegistry()
    del registry.attached[AMD64][2]
    del registry.attached[ARM64][0]
    assert refused(registry, cached) == [
        (f"{SHORT_AMD64}.sbom", evidence.IS_MISSING),
        (f"{SHORT_ARM64}.signature", evidence.IS_MISSING),
    ]


def test_a_verified_bundle_of_another_predicate_type_is_neither_required_nor_refused(
    cached: Cached,
) -> None:
    registry = FakeRegistry()
    extra = b"a bundle the fake verifier knows"
    registry.attached[AMD64].append(extra)
    other = json.dumps({"_type": IN_TOTO_V1, "predicateType": "https://example.test/x"})
    verifier = Altered(cached, extra, like=_bundle("amd64", "signature"), payload=other.encode())
    assert run(registry, verifier) == candidate()


# --- a bundle is the builder's or the attester's, or the candidate is refused --------------


def test_a_bundle_signed_by_another_identity_is_refused_though_the_set_is_full(
    cached: Cached,
) -> None:
    registry = FakeRegistry()
    registry.attached[ARM64].append(FOREIGN_BUNDLE)
    assert refused(registry, cached) == [(f"{SHORT_ARM64}.bundle[3]", evidence.DOES_NOT_VERIFY)]


def test_a_bundle_whose_bytes_changed_is_refused(cached: Cached) -> None:
    registry = FakeRegistry()
    document = json.loads(registry.attached[AMD64][2])
    payload = bytearray(base64.b64decode(document["dsseEnvelope"]["payload"]))
    payload[10] ^= 0x01
    document["dsseEnvelope"]["payload"] = base64.b64encode(bytes(payload)).decode()
    registry.attached[AMD64][2] = json.dumps(document).encode()
    assert refused(registry, cached) == [
        (f"{SHORT_AMD64}.bundle[2]", evidence.DOES_NOT_VERIFY),
        (f"{SHORT_AMD64}.sbom", evidence.IS_MISSING),
    ]


def test_bytes_that_are_no_bundle_are_refused(cached: Cached) -> None:
    registry = FakeRegistry()
    registry.attached[INDEX].append(b"not a bundle")
    assert refused(registry, cached) == [(f"{SHORT_INDEX}.bundle[2]", evidence.DOES_NOT_VERIFY)]


def test_a_verified_bundle_that_is_no_statement_is_refused(cached: Cached) -> None:
    registry = FakeRegistry()
    extra = b"a bundle the fake verifier knows"
    registry.attached[AMD64].append(extra)
    verifier = Altered(cached, extra, like=_bundle("amd64", "signature"), payload=b"{}")
    assert refused(registry, verifier) == [
        (f"{SHORT_AMD64}.bundle[3]._type", WRONG_STATEMENT_TYPE),
        (f"{SHORT_AMD64}.bundle[3].predicateType", NOT_STRING),
    ]


# --- an attester's summary sits on the digest it is about ----------------------------------


def _summary_signed(**certificate: str) -> Signed:
    """The attester's summary of the real candidate, signed with the attester's certificate
    bound to GORA's repository at ``main``, the fields ``certificate`` names replaced."""
    predicate = summary.predicate(
        project=REPOSITORY,
        attester="gora-attest",
        image=IMAGE,
        digest=INDEX,
        head=COMMIT,
        policy_digest="sha256:" + "cd" * 32,
        level=BuildLevel.L3,
        now=datetime(2026, 11, 30, 12, 0, tzinfo=UTC),
    )
    return Signed(
        payload=summary_statement(INDEX, predicate.model_dump(mode="json", by_alias=True)),
        certificate=attester_certificate(ATTESTER, REPOSITORY_ID, **certificate),
    )


def _with_summary(cached: Cached, signed: Signed) -> tuple[FakeRegistry, AttesterVerifier]:
    registry = FakeRegistry()
    registry.attached[INDEX].append(SUMMARY_BUNDLE)
    return registry, AttesterVerifier(ATTESTER, {SUMMARY_BUNDLE: signed}, inner=cached)


def test_the_attester_is_the_one_release_policy_names() -> None:
    policy = yaml.safe_load((ROOT / "release-policy.yaml").read_text(encoding="utf-8"))
    attesters = [IdentitySigner.model_validate(a) for a in policy["spec"]["attesters"].values()]
    assert attesters == [ATTESTER]


def test_a_summary_of_the_attester_is_left_out_of_the_set(cached: Cached) -> None:
    registry, verifier = _with_summary(cached, _summary_signed())
    assert run(registry, verifier) == candidate()  # the same level, Build L3
    # Verified with the builders first, then with the attesters.
    assert [ids for bundle, ids in verifier.asked if bundle == SUMMARY_BUNDLE] == [
        (BUILDER.identity,),
        (ATTESTER.identity,),
    ]


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"repository_id": "1205220005"}, id="another-repository"),
        pytest.param({"source_ref": "refs/heads/other"}, id="another-ref"),
        pytest.param({"repository_id": ""}, id="no-repository"),
    ],
)
def test_a_bundle_of_the_attester_s_identity_from_another_repository_is_refused(
    cached: Cached, fields: dict[str, str]
) -> None:
    registry, verifier = _with_summary(cached, _summary_signed(**fields))
    assert refused(registry, verifier) == [
        (f"{SHORT_INDEX}.bundle[2]", evidence.ATTESTER_ELSEWHERE)
    ]


def test_a_summary_with_no_attester_passed_verifies_as_neither_and_is_refused(
    cached: Cached,
) -> None:
    registry, verifier = _with_summary(cached, _summary_signed())
    assert refused(registry, verifier, attesters=[]) == [
        (f"{SHORT_INDEX}.bundle[2]", evidence.DOES_NOT_VERIFY)
    ]
    # With no attester, the second verification is skipped.
    assert [ids for bundle, ids in verifier.asked if bundle == SUMMARY_BUNDLE] == [
        (BUILDER.identity,)
    ]


def test_a_bundle_that_verifies_as_neither_is_refused_though_the_set_is_full(
    cached: Cached,
) -> None:
    other = IdentitySigner.model_validate({"issuer": own.ISSUER, "identity": own.CALLER})
    registry = FakeRegistry()
    registry.attached[INDEX].append(SUMMARY_BUNDLE)
    verifier = AttesterVerifier(other, {SUMMARY_BUNDLE: _summary_signed()}, inner=cached)
    assert refused(registry, verifier) == [(f"{SHORT_INDEX}.bundle[2]", evidence.DOES_NOT_VERIFY)]


def test_an_attester_that_is_a_key_is_not_passed_and_its_bundle_is_refused(
    cached: Cached,
) -> None:
    policy = yaml.safe_load((ROOT / "release-policy.yaml").read_text(encoding="utf-8"))
    policy["spec"]["attesters"] = {"gora-attest": {"publicKey": ED25519}}
    attesters = registration.public_attesters(Policy.model_validate(policy))
    assert attesters == []
    registry, verifier = _with_summary(cached, _summary_signed())
    assert refused(registry, verifier, attesters=attesters) == [
        (f"{SHORT_INDEX}.bundle[2]", evidence.DOES_NOT_VERIFY)
    ]


def test_an_attester_of_github_s_instance_is_not_passed() -> None:
    policy = yaml.safe_load((ROOT / "release-policy.yaml").read_text(encoding="utf-8"))
    policy["spec"]["attesters"]["gora-attest"]["sigstore"] = "github"
    assert registration.public_attesters(Policy.model_validate(policy)) == []
    del policy["spec"]["attesters"]["gora-attest"]["sigstore"]
    assert registration.public_attesters(Policy.model_validate(policy)) == [ATTESTER]


def test_another_commit_is_refused_before_any_bundle_is_read(cached: Cached) -> None:
    registry = FakeRegistry()
    assert refused(registry, cached, commit=OTHER_COMMIT) == [
        (f"{SHORT_INDEX}.index", evidence.ANOTHER_REVISION)
    ]
    assert registry.bundle_reads == []


def test_an_index_that_is_not_one_is_refused_with_its_digest(cached: Cached) -> None:
    registry = FakeRegistry()
    registry.documents[INDEX] = b"{}"
    problems = refused(registry, cached)
    assert problems
    assert all(path.startswith(f"{SHORT_INDEX}.index") for path, _ in problems)
    assert registry.bundle_reads == []


# --- the SBOM floor ------------------------------------------------------------------------


def test_a_floor_above_the_sboms_version_refuses_each_manifest(cached: Cached) -> None:
    assert refused(None, cached, sbom_floor="1.8") == [
        (f"{SHORT_AMD64}.sbom.predicate.specVersion", attestations.BELOW_FLOOR),
        (f"{SHORT_ARM64}.sbom.predicate.specVersion", attestations.BELOW_FLOOR),
    ]


def test_a_floor_at_the_sboms_version_passes(cached: Cached) -> None:
    assert run(None, cached, sbom_floor="1.7") == candidate()


# --- the certificate's binding -------------------------------------------------------------

BINDINGS = [
    pytest.param(
        {"repository_id": "1205220005"},
        ("sourceRepositoryIdentifier", cert.ANOTHER_REPOSITORY),
        id="repository",
    ),
    pytest.param(
        {"source_ref": "refs/heads/other"}, ("sourceRepositoryRef", cert.NOT_MAIN), id="ref"
    ),
    pytest.param(
        {"source_commit": OTHER_COMMIT},
        ("sourceRepositoryDigest", cert.ANOTHER_COMMIT),
        id="commit",
    ),
]


@pytest.mark.parametrize(("fields", "found"), BINDINGS)
@pytest.mark.parametrize("kind", ["signature", "sbom"])
def test_a_signature_or_an_sbom_counts_only_with_its_binding(
    cached: Cached, kind: str, fields: dict[str, str], found: tuple[str, str]
) -> None:
    bundle = _bundle("amd64", kind)
    verifier = Altered(cached, bundle, certificate=fields)
    assert refused(None, verifier) == [(f"{SHORT_AMD64}.{kind}.certificate.{found[0]}", found[1])]


@pytest.mark.parametrize("kind", ["signature", "sbom"])
def test_another_workflow_of_the_repository_is_not_the_builder(cached: Cached, kind: str) -> None:
    bundle = _bundle("arm64", kind)
    verifier = Altered(cached, bundle, certificate={"identity": own.CALLER})
    assert refused(None, verifier) == [
        (f"{SHORT_ARM64}.{kind}.certificate.identity", cert.NOT_A_SIGNER)
    ]


def test_a_provenance_counts_only_with_its_binding(cached: Cached) -> None:
    bundle = _bundle("amd64", "provenance")
    verifier = Altered(cached, bundle, certificate={"source_commit": OTHER_COMMIT})
    assert refused(None, verifier) == [
        (f"{SHORT_AMD64}.provenance.certificate.sourceRepositoryDigest", cert.ANOTHER_COMMIT)
    ]


def test_a_statement_of_another_digest_is_refused(cached: Cached) -> None:
    registry = FakeRegistry()
    registry.attached[ARM64][0] = _bundle("amd64", "signature")
    assert refused(registry, cached) == [
        (f"{SHORT_ARM64}.signature.subject[0].digest.sha256", ANOTHER_DIGEST)
    ]


# --- the caller's mistakes -----------------------------------------------------------------


def test_a_builder_that_is_a_key_is_refused_before_any_read(cached: Cached) -> None:
    registry = FakeRegistry()
    key = KeySigner.model_validate({"publicKey": ED25519})
    with pytest.raises(ValueError, match=r"builder 2 is a publicKey signer"):
        run(registry, cached, builders=[BUILDER, key])
    assert registry.manifest_reads == []
    assert registry.bundle_reads == []


def test_no_builder_is_refused_before_any_read(cached: Cached) -> None:
    registry = FakeRegistry()
    with pytest.raises(ValueError, match="at least one builder"):
        run(registry, cached, builders=[])
    assert registry.manifest_reads == []


def test_an_argument_outside_its_grammar_is_refused_before_any_read(cached: Cached) -> None:
    registry = FakeRegistry()
    with pytest.raises(ValueError, match="digest"):
        run(registry, cached, digest="sha256:abc")
    with pytest.raises(ValueError, match="floor"):
        run(registry, cached, sbom_floor="1.5")
    assert registry.manifest_reads == []


def test_a_builder_of_github_s_instance_is_the_adapter_s_refusal(real: SigstoreVerifier) -> None:
    github = IdentitySigner.model_validate(
        {"issuer": own.ISSUER, "identity": own.BUILDER, "sigstore": "github"}
    )
    with pytest.raises(ValueError, match="sigstore is not public"):
        run(None, real, builders=[github])


def test_a_registry_error_passes_through_unchanged(cached: Cached) -> None:
    registry = FakeRegistry()
    del registry.attached[AMD64]
    with pytest.raises(RegistryError, match="the fallback tag does not exist"):
        run(registry, cached)


def test_a_signer_of_the_foreign_fixture_is_not_the_builder(cached: Cached) -> None:
    other = IdentitySigner.model_validate({"issuer": foreign.ISSUER, "identity": foreign.WORKFLOW})
    registry = FakeRegistry()
    problems = refused(registry, cached, builders=[other])
    assert (f"{SHORT_INDEX}.bundle[0]", evidence.DOES_NOT_VERIFY) in problems


# --- only the check makes a VerifiedCandidate ----------------------------------------------


def test_a_candidate_cannot_be_made_without_the_sentinel() -> None:
    fields: dict[str, Any] = {
        "image": IMAGE,
        "index": INDEX,
        "commit": COMMIT,
        "manifests": (AMD64, ARM64),
        "level": BuildLevel.L3,
    }
    with pytest.raises(TypeError, match="only verify_candidate"):
        VerifiedCandidate(object(), **fields)
    with pytest.raises(TypeError):
        VerifiedCandidate(**fields)
    with pytest.raises(TypeError, match="only verify_candidate"):
        VerifiedCandidate(None, **fields)


def test_a_candidate_cannot_be_copied() -> None:
    made = candidate()
    with pytest.raises(TypeError):
        dataclasses.replace(made)  # type: ignore[type-var]
    with pytest.raises(TypeError):
        copy.copy(made)
    with pytest.raises(TypeError):
        copy.deepcopy(made)


def test_a_candidate_is_immutable() -> None:
    made = candidate()
    for name in ("image", "index", "commit", "manifests", "level", "_index"):
        with pytest.raises(AttributeError):
            setattr(made, name, "x")
    with pytest.raises(AttributeError):
        delattr(made, "index")
    with pytest.raises(AttributeError):
        made.other = 1


def test_a_candidate_is_equal_by_value() -> None:
    assert candidate() == candidate(manifests=[AMD64, ARM64])
    assert hash(candidate()) == hash(candidate())
    assert candidate() != candidate(level=BuildLevel.L2)
    assert candidate() != candidate(manifests=(ARM64, AMD64))
    assert candidate() != (IMAGE, INDEX)
    assert len({candidate(), candidate()}) == 1


def references(source: str) -> list[str]:
    """Each reference to the sentinel, by name, attribute, import or string, and each call of
    ``VerifiedCandidate``."""
    found = []
    for node in ast.walk(ast.parse(source)):
        named = (
            getattr(node, "id", None)  # a name
            or getattr(node, "attr", None)  # an attribute
            or getattr(node, "name", None)  # an import
            or getattr(node, "value", None)  # a string
        )
        if named == "_SENTINEL":
            found.append("_SENTINEL")
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name == "VerifiedCandidate":
                found.append("VerifiedCandidate(")
    return found


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("from gora.services.evidence import _SENTINEL", ["_SENTINEL"]),
        ("evidence._SENTINEL", ["_SENTINEL"]),
        ("VerifiedCandidate(_SENTINEL)", ["_SENTINEL", "VerifiedCandidate("]),
        ('getattr(evidence, "_SENTINEL")', ["_SENTINEL"]),
        ("evidence.VerifiedCandidate(token, image=x)", ["VerifiedCandidate("]),
    ],
)
def test_a_reach_for_the_sentinel_or_a_call_is_found(source: str, found: list[str]) -> None:
    assert sorted(references(source)) == sorted(found)


@pytest.mark.parametrize(
    "source",
    [
        "from gora.services.evidence import VerifiedCandidate, verify_candidate",
        "def register(candidate: VerifiedCandidate) -> None: ...",
        "isinstance(value, VerifiedCandidate)",
    ],
)
def test_a_use_of_the_type_is_not_a_reach(source: str) -> None:
    assert references(source) == []


def test_the_walk_finds_the_service_s_own_reach() -> None:
    source = (SRC / "services" / "evidence.py").read_text(encoding="utf-8")
    assert "_SENTINEL" in references(source)
    assert "VerifiedCandidate(" in references(source)


OTHERS = sorted(path for path in SRC.rglob("*.py") if path != SRC / "services" / "evidence.py")


def test_the_walk_covers_the_package() -> None:
    assert len(OTHERS) > 20


@pytest.mark.parametrize("path", OTHERS, ids=lambda p: p.relative_to(SRC).as_posix())
def test_no_module_but_the_service_makes_a_verified_candidate(path: Path) -> None:
    assert references(path.read_text(encoding="utf-8")) == []
