# ADR-005: Technology Stack

**Status:** Accepted
**Date:** 2026-04-11
**Amended:** 2026-10-08 — persistence, rollback and CLI follow the release model (ADR-022, 023)
**Amended:** 2026-10-08 — durable orchestration is not planned (correction)
**Amended:** 2026-11-15 — the HTTP client is httpx2 (ADR-013 chose httpx)
**Amended:** 2026-11-28 — Sigstore verification is sigstore-python, from a pinned trusted root (ADR-018)

---

## Context

GORA needs a technology stack that supports rapid MVP development by a small team (initially one person), while remaining production-grade and extensible for long-term evolution.

The stack must support: API surface for Slack/CLI/HTTP triggers, bounded tool adapters for external systems, synchronous workflow execution (initially), and future evolution toward durable orchestration.

*Amended 2026-10-08 (correction, ADR-007):* durable orchestration is not planned.

## Decision

### MVP stack

| Component | Choice | Rationale |
| --------- | ------ | --------- |
| Language | Python | Fast MVP iteration, strong ecosystem for API/automation/AI |
| API framework | FastAPI | Async-capable, typed, OpenAPI generation, production-grade |
| HTTP client | httpx2 | Maintained fork of httpx 0.28.1, same API; `TestClient` and the SDKs use it |
| Sigstore verification | sigstore (sigstore-python) | Sigstore's own verifier: bundle, DSSE, Fulcio chain, SCT, log entry; in process, offline, from a pinned trusted root |
| Slack integration | Slack Bolt (Python) | Official SDK, event/command/interaction handling |
| CLI framework | Typer | Type-hint based, auto-generated help, Click underneath |
| Workflow execution | Service-layer synchronous | No orchestration overhead until justified |
| Data persistence | Git-only (manifest as release state) | Auditable, deterministic, zero-ops |
| CI | GitHub Actions | Native for GitHub, free tier, sufficient for MVP |
| Containerization | Docker | Standard packaging and deployment |

*Amended 2026-11-15 (the HTTP client; ADR-013, ADR-006):* GORA's one HTTP client library is
`httpx2`, in place of the `httpx` that ADR-013 chose, and `httpx` and `httpcore` leave
`uv.lock`. Measured on 2026-11-15: `httpx` 0.28.1 (2024-12-06) is the last stable `httpx`, and
its maintainers' line is `1.0.devN`, with breaking changes. `httpx2` 2.16.0 (2026-10-21) is the
latest release of the fork, on `httpcore2` 2.16.0 (2026-10-21) and `truststore` 0.10.5
(2026-10-12). `httpx2` is published from GitHub Actions with PyPI Trusted Publishing, and its
wheels carry no PEP 740 attestation, so the bytes GORA runs are the ones `uv.lock` pins by hash.
Starlette 1.7.0's `TestClient` imports `httpx2` first and falls back to `httpx` with a
deprecation warning, and `anthropic` 2.8.0, `openai` 3.51.0 and `mcp` 2.3.0 require `httpx2`.
The names the adapters and the tests use exist in `httpx2` with the same meaning, and the limits
ADR-006 measured are the same: 65,536 characters in a URL and 100 KiB in an incomplete event.
GORA's TLS context is its own (ADR-006, the egress rule) and goes to `httpx2` as `verify`,
unchanged, so the trust store, the proxy rule and every bound are as they were; `httpcore2`
imports `truststore` and does not use it under that context.

**Sigstore verification (ADR-018, ADR-027 section 7, ADR-006).** GORA verifies a Sigstore bundle
with `sigstore` (sigstore-python), in process, and with nothing else: the Sigstore adapter,
`gora.adapters.sigstore`. The version is 4.5.1 (2026-10-20; Apache-2.0; Python 3.10 or newer).
Measured on it by `tests/unit/test_sigstore_adapter.py`: a `Verifier` built from a trusted root
read from a file (`TrustedRoot.from_file`, the public instance's root as the package ships it:
two logs, two certificate authorities, two CT logs, one timestamp authority), with no TUF
client, verifies both fixtures of `tests/fixtures/provenance/` (log entries `dsse/0.0.1`) with
`verify_dsse` against the exact identity and the issuer. It returns the payloads whose hashes
`test_provenance.py` and `test_provenance_own_build.py` pin, and the fields of GORA's own
bundle's certificate equal the literals read there with `openssl`. It refuses the bundle with
one byte of the payload changed (`DSSE: invalid signature`) and with another identity or issuer
as the only signer (`0 of 1 policies succeeded`). Its limits, read in its source: a bundle must
carry a certificate and exactly one transparency-log entry (`sigstore/models.py`, "expected
certificate in bundle", "expected exactly one log entry in bundle"); the key that verifies is
always the certificate's (`verify_dsse` in `sigstore/verify/verifier.py`); and on a certificate
whose key is not an elliptic-curve key, `verify_dsse` raises a raw `TypeError`, not a
`VerificationError`, so the adapter refuses such a key by name before the library verifies. So
it verifies a keyless signature of the public instance, which is what GORA's own builder writes,
and neither a bundle of GitHub's instance for a private repository, which carries a signed
timestamp and no log entry (GitHub's documentation; no such bundle has been measured), nor a
signature by a `publicKey` (ADR-027 section 7). Those two stay decided, not built
(release-model section 13): the adapter refuses a signer of `sigstore: github` as a caller's
error, until a library verifies such a bundle or an ADR decides GORA's own code for it.

GORA builds the verifier only from a trusted root it pins:
`src/gora/adapters/sigstore/trusted_root.json`, a byte-for-byte copy of the public instance's
root that the locked `sigstore` wheel ships, its source, the date it was taken and its sha256
recorded in the adapter's docstring, the sha256 also a constant. The adapter compares the file's
bytes with that constant before it parses anything and refuses a mismatch. GORA calls none of
the library's networked paths: no TUF update, no query of a log, no signing, no OIDC. A check
holds it, not this text: a walk over every module under `src/` finds no attribute named
`production` or `staging`, none of the names `ClientTrustConfig`, `SigningContext`,
`TrustUpdater` or `UnsafeNoOp`, no import from `sigstore.sign`, `sigstore.oidc` or
`sigstore._internal`, and no import of `requests`, `urllib3` or `tuf`, each kind shown found on
a defect of its class; and the real-fixture tests verify under the network guard of TESTING
rule 6, which fails a test that resolves a name or opens a socket, so the verification is shown
to do no I/O. The egress rule (ADR-006) holds because verification does no I/O: the registry
adapter fetches the bundle and hands over its bytes.

The pinned root goes stale when Sigstore rotates a key or adds a log or an authority, and
Dependabot does not move it. GORA fails closed: a bundle logged by a log or certified by an
authority the pinned root lacks is refused, and GORA never refreshes a root at run time. The
root changes only by a pull request that copies it from a newer locked wheel and changes the
constant. A refresh script that verifies a newer root through TUF is not built.

`uv.lock` gains 15 packages: `sigstore` 4.5.1, `sigstore-models` 0.0.6, `sigstore-rekor-types`
0.0.18, `tuf` 7.0.1, `securesystemslib` 1.6.0, `rfc3161-client` 1.0.9, `rfc8785` 0.1.4, `id`
1.6.1, `pyjwt` 2.15.1, `platformdirs` 4.14.5, `requests` 2.34.2, `urllib3` 2.8.0,
`charset-normalizer` 3.5.2, `dnspython` 2.9.2 and `email-validator` 2.4.0, each uploaded at
least 14 days before 2026-11-28; `cryptography` (declared from 50.0.2, since the adapter
imports it), `pydantic` and `rich` were in it already, and no locked version changed. `httpx2`
stays GORA's one HTTP client: `requests`, `urllib3` and `tuf` serve the library's paths GORA does
not call, and no module of GORA imports them.

Why 4.5.1 and not 4.6.0: 4.6.0 (2026-11-22) was younger than the two weeks a release must be,
and GORA needs nothing from it; its changelog adds retries and `urllib3` to networked paths GORA
does not call, Ed25519 certificates, Python 3.15, and a `VerificationError` in place of the raw
exception for an RSA signing key, which the adapter refuses first. The lock holds 4.5.1, and
`platformdirs` 4.14.5 and `charset-normalizer` 3.5.2 for the same reason, through
`uv lock --upgrade-package`; Dependabot proposes the newer releases.

Why not otherwise:
- **cosign as a subprocess** verifies all three kinds, but puts a Go binary of 145,688,404 bytes
  (`cosign-linux-amd64` v3.1.4) in the release image, a second surface for the image job's
  scan, text across a process boundary, and network defaults switched off flag by flag. GORA's
  CI running cosign is not GORA running it.
- **GORA's own verifier on `cryptography`**: a certificate chain, SCTs and log proofs are what a
  maintained library is for. For the two kinds sigstore-python lacks, only by an ADR, when a
  project needs one.
- **sigstore-go** (what `gh attestation verify` runs) is not Python.

### Persistence model

**MVP: Git-only.** Release manifests live in Git. All promotion history is Git log. Rollback is Git revert. RC state, stage pointers, and release identity — all represented as manifest commits. No database required.

*Amended 2026-10-08 (ADR-022 sections 6 and 10):* Git stays the only store, but two
statements above are replaced. A rollback is a promotion pull request forward to a digest the
stage held before, never a `git revert`. A candidate is not in the manifest: it lives in its
version tag, its registry tag and its verification attestation; the manifest holds what each
stage holds.

**Future: Git + SQLite.** When the number of managed services and RC history grows (dozens of services, thousands of RCs), add SQLite as a local cache/index for fast queries and filtering. Zero-ops, file-based, fits CLI-first model.

**Later: Git + Postgres.** Only if GORA evolves into a hosted multi-tenant service. Postgres for metadata, audit history, multi-user state. Not on the MVP horizon.

Git always remains the source of truth for release state. Any database layer is a read-optimized projection, not the primary store.

### CI strategy

**Now: GitHub Actions.** Native integration with GitHub repos (gora, cally-platform, zrjes-tooling). Sufficient for: running tests, building artifacts, publishing container images, validating manifests.

**Later: cloud-native CI (Tekton *or* Argo Workflows).** When Kubernetes infrastructure exists and in-cluster CI is justified. The choice is deliberately left open — Tekton (CNCF-neutral) vs Argo Workflows (unifies with an Argo CD / Rollouts / Kargo stack) — and decided *then*, not now, to avoid committing to an engine not yet used. GORA stays **CI-engine-agnostic**: the CI adapter (ADR-006) abstracts the provider, so GORA never depends on any one CI engine.

### Explicitly deferred

| Component | Deferred until |
| --------- | -------------- |
| Temporal | Workflows require approval wait states, long-running execution, or retry/resume/compensation (see ADR-007). *Amended 2026-10-08 (ADR-023 section 8):* a wait for an approval is an open pull request on the code host, not a wait state inside GORA. |
| Postgres | State management complexity exceeds what Git-backed manifests + SQLite can handle |
| Redis | Caching or pub/sub requirements emerge |
| Frontend/UI | Core release engine is proven and CLI/Slack interface is insufficient |
| Cloud-native CI (Tekton / Argo Workflows) | Kubernetes infrastructure is available and GHA limitations are blocking; engine chosen then, via the CI adapter |

### CLI

GORA CLI is the primary local interface for release operations:

```txt
gora status
gora cut-rc
gora promote
gora rollback
```

Implementation: Python CLI with Typer, operating directly on Git-backed manifests.

*Amended 2026-10-08 (ADR-023 section 2):* `register` replaces `cut-rc`, and the CLI, the HTTP
API and Slack share one grammar.

### Build and development

| Tool | Purpose |
| ---- | ------- |
| Make | Task runner (lint, test, build, run) |
| pytest | Testing |
| ruff | Linting and formatting |
| mypy | Type checking |
| Docker | Local and CI builds |
| uv | Python dependency management |

## Consequences

- Repository structure follows Python project conventions (see ADR-008)
- The previous Go-style layout (cmd/, internal/, pkg/) from early planning is superseded
- All adapters, workflows, and core logic are Python modules
- Migration to Go for performance-critical components remains possible but is not planned for MVP
- Git-only persistence means GORA has zero infrastructure dependencies for MVP — only Git and a Python runtime
- CI adapter abstraction keeps GORA CI-engine-agnostic (GitHub Actions now; Tekton or Argo Workflows later) — migration is bounded

## Amendments

### 2026-10-08 — persistence, rollback and the CLI follow the release model

Git stays the only store of release state. A rollback is a forward promotion, never a
`git revert`; a candidate lives in its tags and attestation, not in the manifest; the CLI's
commands are those of ADR-023; an approval waits as an open pull request, not inside GORA.

### 2026-10-08 — durable orchestration is not planned

A correction: the Context names an evolution toward durable orchestration; ADR-007 records that
phase 3 is not planned.

### 2026-11-15 — the HTTP client is httpx2

The stack names its HTTP client: `httpx2`, a maintained fork of `httpx` 0.28.1 with the same
API, which ADR-013 had chosen as `httpx`. The note under "MVP stack" holds the measurements.
ADR-013, ADR-006 and ADR-015 say `httpx2` where they name the library GORA runs on; what they
measured on `httpx` stays as it was written.
