# ADR-018: Trust and Promotion Policy

**Status:** Accepted
**Date:** 2026-10-02

---

## Context

ADR-003 and ADR-004 say what a release is: one immutable digest that
moves through stages and is never rebuilt. This ADR decides when
GORA trusts a digest, what evidence it must carry, who may sign it,
and what a final release requires.

Research behind it (2026-10-02, sources below): SLSA v1.2 Build
track and its verification and VSA specifications; GitHub artifact
attestations; Sigstore cosign; the in-toto attestation predicates;
Kargo; JFrog Release Bundles v2 and Sonatype Nexus; CISA SBOM
minimum elements; BSI TR-03183-2; Red Hat SBOM guidelines.

## Decision

### 1. Registration

A digest in the registry is not a release. It becomes a candidate
only when GORA has verified it and registered it: an annotated tag
`vX.Y.Z-rc` on the source commit, naming the digest; the registry
tag `X.Y.Z-rc` on the digest; and a verification summary. A digest
GORA has not registered cannot be promoted, so an image published
before its verification finishes is harmless.

### 2. Evidence

Every digest a node can pull carries, attached to the digest: a
signature, on the index and on each platform manifest; signed SLSA
provenance v1, for each platform manifest and for the index; and
one CycloneDX SBOM, 1.6 or newer, for each platform manifest. A
project's policy may raise the SBOM floor
(`evidence.sbom.minVersion`), never lower it. Any tool may write the
evidence: GORA checks the statement, its predicate and its signer,
never the tool. Of an SBOM GORA checks the form only: an attestation
for every platform manifest, signed by one of the artifact's
builders, its subject that manifest's digest, CycloneDX JSON, its
`specVersion` at least the floor; its content is the project's.

GORA records the build level the evidence gives and never requires
one; requiring a level is a project's policy. `SLSA_BUILD_LEVEL_3`
needs three facts together: the builder is a Sigstore identity, it
is a reusable workflow (the certificate's `.18`), and the runner is
GitHub-hosted (`.11`). Any other build is `SLSA_BUILD_LEVEL_2`, and
a key always is, since GORA cannot see who can reach a key.

### 3. Trusted signers

The trusted signers are the policy's `builders`, each a Sigstore
identity (an issuer and an exact identity, with the instance whose
trust root verifies it) or a public key; each artifact's declaration
names the ones that may sign its candidates. No regular expression.
The required evidence is the same for every project and is not a
policy field, so no policy can weaken it.

A signer that is a CI identity counts only from a certificate that
names the artifact's source repository by its immutable identifier,
the ref `refs/heads/main` and the source commit the image carries.

Provenance has one form: SLSA provenance v1 of the build type
`https://actions.github.io/buildtypes/workflow/v1`, in an in-toto
Statement v1 or v0.1 (`_type` compared as a whole string), with
exactly one subject. No field is missing and none is added. A
statement counts for a digest when: the event is `push` and the
workflow ref is `refs/heads/main` (L5); its subject is the image the
declaration names, at that digest; the workflow repository is the
declaration's source repository, and its id the one the host gives;
`resolvedDependencies[0]` is that repository at the source ref, and
its commit the one the image carries (L9); and `invocationId` is a
run of that repository. For a Sigstore identity the statement must
agree with the certificate (`.13`, `.14`, `.15`, `.18`, `.11`); for
a key the signer asserts these facts, and GORA compares them with
the host and the image.

The policy digest is the SHA-256 of the RFC 8785 serialisation of
the policy and the artifact's declaration, as parsed. GORA records
it with every decision, so a decision can be replayed against the
policy that made it.

### 4. When GORA verifies

- At registration: every piece of evidence of section 2, from a
  trusted signer. Anything missing or unverifiable is a refusal.
- At every promotion: again, against the current policy; an earlier
  stage's result is not trusted. A promotion takes an eligible
  version, one the stage before held and verified (ADR-024).
- A rollback targets only a digest the stage held before and that
  is not rejected (ADR-004).

Each verification produces a SLSA Verification Summary Attestation
(`https://slsa.dev/verification_summary/v1`), signed as an attester
the policy names (`attesters`) and attached to the digest as an OCI
referrer, or behind the referrers fallback tag where the registry
serves no referrers API, as GHCR does not. It names the verifier,
the resource, the policy (URI and digest), the result and the
verified level. The state file records a pointer, `spec.evidence`:
the summary's digest, the policy digest, the result and the time.
GORA also writes a summary for each result of a stage's
verification it counts, `PASSED` or `FAILED`, so the result
outlives the host's commit statuses.

The evidence check verifies each bundle of a digest with the
policy's builders as signers. A bundle of an attester the policy
names, bound to the release repository at `main`, is left out of the
evidence set; a bundle of neither a builder nor such an attester is
refused.

### 5. Release BOM

A Release BOM is not an SBOM: it says which artifacts, at which
digests, form a stage. It is computed, never stored (ADR-027).

### 6. Version identity

A version is SemVer without build metadata (ADR-003).

### 7. The final release is a retag

When the promotion into `prod` is merged, GORA tags the source
commit `vX.Y.Z`, an annotated tag naming the digest, and adds the
registry tag `X.Y.Z` to the same digest by reading its manifest by
digest and writing it under the tag, never new content. A tag never
moves: GORA reads it first, does nothing if it already names the
digest, and refuses if it names another; it relies on no registry's
immutability rule. Signatures and attestations carry over, since
they are bound to the digest. Only GORA's machine identity writes,
from the release repository's pipeline or GORA's server.

## Why not otherwise

- **slsa-github-generator.** It was the reference way to reach SLSA Build L3 on GitHub, but the
  project is no longer maintained and its README sends new users to GitHub artifact
  attestations.
- **BuildKit provenance alone.** It is useful build metadata but unsigned: SLSA Build L1. It
  cannot prove which workflow produced the digest.
- **A regular expression for the signer.** A pattern trusts every workflow it matches,
  including future ones; an exact identity, bound by the certificate to one repository and
  `main`, trusts one.
- **Verification only at admission (Kyverno, policy-controller).** Admission protects a cluster,
  not the release decision: the decision is GORA's, made before any cluster sees the digest
  (ADR-019), and a promotion that admission would later reject should not be made. Admission
  stays as defence in depth, checking GORA's VSA.
- **The full verification result inside the state.** It would make the manifest the
  evidence store and tie it to one verifier's format. A signed VSA on the digest is the
  standard, portable form; the manifest keeps a pointer.
- **SPDX 2.3 alongside CycloneDX.** Two formats double the attestations to verify and keep in
  sync, and SPDX 2.3 does not meet BSI TR-03183-2.
- **Building the final release from its git tag.** It produces a new digest that no stage has
  run, even from the same commit: build inputs (base images, timestamps, the toolchain) are not
  bit-for-bit reproducible today. The final must be the digest that was verified.
- **Trusting the previous stage's result at promote.** Policies change and keys are revoked;
  verifying again at each promotion is cheap and keeps every decision tied to the current
  policy digest.

## Consequences

- Registration needs registry access and the pinned Sigstore trust
  root (ADR-005); tests use recorded fixtures, never the network.
- GORA's attester is a Sigstore identity on the public instance:
  its reusable attesting workflow at `main` of the release
  repository (ADR-027).
- `release-policy.yaml` is part of the release contract and is
  reviewed by its owners (L25).

## Sources

- SLSA v1.2 levels, verification, VSA: https://slsa.dev/spec/v1.2/verifying-artifacts ,
  https://slsa.dev/spec/v1.2/verification_summary
- slsa-github-generator status:
  https://github.com/slsa-framework/slsa-github-generator/blob/main/internal/builders/container/README.md
- GitHub artifact attestations and SLSA L3:
  https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/increase-security-rating
- cosign verify-attestation: https://github.com/sigstore/cosign/blob/main/doc/cosign_verify-attestation.md
- in-toto predicates (SLSA, CycloneDX, VSA, release):
  https://github.com/in-toto/attestation/tree/main/spec/predicates
- CycloneDX BOM-Link: https://cyclonedx.org/capabilities/bomlink/
- BSI TR-03183-2 format requirement (secondary summary): https://sbomify.com/2026/01/26/sbom-generation-tools-comparison/
- syft output formats: https://github.com/anchore/syft/wiki/output-formats
- CISA SBOM minimum elements (2025 draft; a 2026 final edition is reported by secondary sources):
  https://www.cisa.gov/news-events/alerts/2025/08/22/cisa-requests-public-comment-updated-guidance-software-bill-materials
- Red Hat SBOM guidelines (component vs product SBOM):
  https://redhatproductsecurity.github.io/security-data-guidelines/sbom/
- Kargo Freight and verification: https://docs.kargo.io/user-guide/how-to-guides/working-with-freight
- JFrog Release Bundles v2: https://docs.jfrog.com/governance/docs/understanding-release-bundles-v2
- SemVer 2.0.0: https://semver.org/
