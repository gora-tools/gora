# Evidence fixtures

The Sigstore bundles of the two platform manifests of GORA's first live candidate, as
`ghcr.io` served them: the evidence that `gora.services.evidence` verifies
(`tests/unit/test_evidence.py`, `tests/unit/test_attestations.py`).

## What they are

The candidate is the image index `sha256:2001a74729cdbfcde78bc50c216cce4783966fa56f618416ee8fb0770389c7d7`
of `ghcr.io/gora-tools/gora`, built by `build.yml` run 46029301799 from commit
`b7381742aef72c1d22d9a00bfd62c014f22b38f3`. Each file is one Sigstore bundle (v0.3), the one
layer of an artifact manifest behind the fallback tag `sha256-<hex>` of a platform manifest.
They were recorded on 2026-11-29, anonymously, by a script that fetched each blob by its digest
and refused a body whose sha256 differed. They are committed as recorded and never edited.

The two platform manifests of the index:

- `linux/amd64`: `sha256:70287dfb8128158ace293fa9341af2b216a21193fe3215bbe289424ae61cb7f6`
- `linux/arm64`: `sha256:92b117f166ad8b0afe37cda790f80dcf421e0e3b50bdab4e6511ba663e1b7ff8`

| File | Platform manifest | Statement | Bytes |
| --- | --- | --- | --- |
| `manifest-amd64-signature.json` | `linux/amd64` | signature, `https://sigstore.dev/cosign/sign/v1` (cosign, Statement v1) | 10,463 |
| `manifest-amd64-provenance.json` | `linux/amd64` | provenance, `https://slsa.dev/provenance/v1` (Statement v0.1) | 11,499 |
| `manifest-amd64-sbom.json` | `linux/amd64` | SBOM, `https://cyclonedx.org/bom`, CycloneDX 1.7 (syft, Statement v0.1) | 2,263,007 |
| `manifest-arm64-signature.json` | `linux/arm64` | signature | 10,467 |
| `manifest-arm64-provenance.json` | `linux/arm64` | provenance | 11,635 |
| `manifest-arm64-sbom.json` | `linux/arm64` | SBOM, CycloneDX 1.7 | 2,267,675 |

Each statement's subject is its platform manifest's digest. The sha256 of each file is the
digest of the blob it was fetched as, so anyone can fetch it again, anonymously, from
`https://ghcr.io/v2/gora-tools/gora/blobs/sha256:<hex>` with GHCR's anonymous pull token, and
check the files here with `shasum -a 256 -c`, run in this directory on these lines:

```text
6fa0a05f20247755dd06968e815d2c0181a2060c16e99c14d71391f861ac552a  manifest-amd64-signature.json
fe080fe708b35b1b7501f42be4c106246d78992f0efe7dcd481dbfe2c93389df  manifest-amd64-provenance.json
ab02232bf90b7c51675643e04490aa85b4b87f4a0694c3b39cc4328d91170831  manifest-amd64-sbom.json
be4f58f1d97fe097d8dba68274f75e4a4bdb94a8ca2b0ddef694dbfbe71bdd87  manifest-arm64-signature.json
65437caa82a7dba73de20102f0b5edd496c0f2ca8c28d94bb8f2040b01bf6196  manifest-arm64-provenance.json
fb43f1af88503d9b030aeabdb3a14e80788c633e017dc35b443d80d31d3ee922  manifest-arm64-sbom.json
```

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
