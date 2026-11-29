# Evidence fixtures

The Sigstore bundles of the two platform manifests of GORA's first live candidate, as
`ghcr.io` served them: the evidence that `gora.services.evidence` verifies
(`tests/unit/test_evidence.py`, `tests/unit/test_attestations.py`).

## What they are

The candidate is the image index `sha256:2001a74729cdbfcde78bc50c216cce4783966fa56f618416ee8fb0770389c7d7`
of `ghcr.io/gora-tools/gora`, built by `build.yml` run 46029301799 from commit
`b7381742aef72c1d22d9a00bfd62c014f22b38f3`. Each file is one Sigstore bundle (v0.3), the one
layer of an artifact manifest behind the fallback tag `sha256-<hex>` of a platform manifest.
They were recorded on 2026-11-29, anonymously, by `record_manifest_bundles.py` of the
control plane's run `feat/evidence-check`, which fetches each blob by its digest and refuses a
body whose sha256 differs. They are committed as recorded and never edited.

| File | Platform manifest | Statement | Bytes |
| --- | --- | --- | --- |
| `manifest-amd64-signature.json` | `sha256:70287dfb…b7f6` | signature, `https://sigstore.dev/cosign/sign/v1` (cosign, Statement v1) | 10,463 |
| `manifest-amd64-provenance.json` | `sha256:70287dfb…b7f6` | provenance, `https://slsa.dev/provenance/v1` (Statement v0.1) | 11,499 |
| `manifest-amd64-sbom.json` | `sha256:70287dfb…b7f6` | SBOM, `https://cyclonedx.org/bom`, CycloneDX 1.7 (syft, Statement v0.1) | 2,263,007 |
| `manifest-arm64-signature.json` | `sha256:92b117f1…7ff8` | signature | 10,467 |
| `manifest-arm64-provenance.json` | `sha256:92b117f1…7ff8` | provenance | 11,635 |
| `manifest-arm64-sbom.json` | `sha256:92b117f1…7ff8` | SBOM, CycloneDX 1.7 | 2,267,675 |

Each statement's subject is its platform manifest's digest. `fixtures.sha256` of the run holds
the sha256 of each file.

## What is not here

The index itself and the two bundles of the index, a signature and provenance, are already
recorded, from the same run, in `tests/fixtures/registry/ghcr/`: `index.json`, `bundle-1.json`
and `bundle-2.json`. That directory is one recording of 2026-11-27 and its `recorded.json` and
`test_registry.py` describe it, so these six are kept apart.

`manifest-amd64-provenance.json` is the same bundle as
`tests/fixtures/provenance/gora.sigstore.json` as a JSON value: the same envelope, certificate,
transparency-log entry and timestamps. This file is the registry's own bytes; that one is
`cosign download attestation`'s serialisation of it, which writes the bundle again, kept for the
tests that use it (`test_provenance_own_build.py`, `test_sigstore_adapter.py`).

## What they prove

TESTING rule 5 asks that a checker of foreign evidence be proven on a foreign producer's
statement. The signature and CycloneDX statements are cosign's and syft's, tools GORA does not
write, read by checks GORA does. The provenance is GORA's own: its predicate comes from
`.github/actions/provenance-predicate`, so it is the second fixture. Its checker,
`provenance.verify`, is proven on a foreign producer's statement, vaultwarden's, in
`test_provenance.py`.
