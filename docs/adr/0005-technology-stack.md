# ADR-005: Technology Stack

**Status:** Accepted
**Date:** 2026-04-11

---

## Context

GORA needs a technology stack that supports rapid MVP development by a small team (initially one person), while remaining production-grade and extensible for long-term evolution.

The stack must support a CLI, an HTTP API and Slack as interfaces, and bounded adapters for external systems, with no orchestration engine.

## Decision

### Stack

| Component | Choice | Rationale |
| --------- | ------ | --------- |
| Language | Python | Fast MVP iteration, strong ecosystem for API/automation/AI |
| API framework | FastAPI | Async-capable, typed, OpenAPI generation, production-grade |
| HTTP client | httpx2 | Maintained fork of httpx 0.28.1, same API; `TestClient` and the SDKs use it |
| Sigstore verification | sigstore (sigstore-python) | Sigstore's own verifier: bundle, DSSE, Fulcio chain, SCT, log entry; in process, offline, from a pinned trusted root |
| Slack integration | Slack Bolt (Python) | Official SDK, event/command/interaction handling |
| CLI framework | Typer | Type-hint based, auto-generated help, Click underneath |
| Workflow execution | None | One reconciliation pass per command (ADR-002) |
| Data persistence | Git only | The release repository is the state |
| CI | GitHub Actions | Native for GitHub, free tier, sufficient for MVP |
| Containerization | Docker | Standard packaging and deployment |

GORA has one HTTP client library, `httpx2`. `httpx` stopped at 0.28.1 while its maintainers
moved to an incompatible 1.0 line; `httpx2` is a maintained fork with the same API. GORA's TLS
context, proxy rule and bounds (ADR-006) go to it unchanged.

### Sigstore verification

GORA verifies a Sigstore bundle in process with `sigstore` (sigstore-python), through the
Sigstore adapter, `gora.adapters.sigstore`, and with nothing else.

The verifier is built only from a trusted root GORA pins,
`src/gora/adapters/sigstore/trusted_root.json`, whose bytes are compared with a recorded sha256
before anything is parsed.

GORA calls none of the library's networked paths: no TUF update, no log query, no signing, no
OIDC. A test holds it, and verification does no I/O.

A bundle from a log or an authority the pinned root lacks is refused. The root changes only by a
pull request.

Not verified: a bundle of GitHub's instance for a private repository, and a signature by a
`publicKey`. The adapter refuses such a signer until a library verifies it or an ADR decides
GORA's own code.

Why not otherwise:

- cosign as a subprocess puts a Go binary of about 145 MB in the release image and moves
  verification across a process boundary;
- GORA's own verifier on `cryptography` would rebuild what a maintained library is for;
- sigstore-go is not Python.

### Persistence

Git is the only store of release state: the release repository. A future index or server is a
read-optimized projection; Git stays the source of truth.

### Build and development

| Tool | Purpose |
| ---- | ------- |
| Make | Task runner (lint, test, build, run) |
| pytest | Testing |
| ruff | Linting and formatting |
| mypy | Type checking |
| Docker | Local and CI builds |
| uv | Python dependency management |
| import-linter | Layer contracts (ADR-002) |

## Consequences

- Repository structure follows Python project conventions (see ADR-008)
- All adapters, workflows, and core logic are Python modules
- GORA needs no infrastructure of its own: Git, the code host, the registry and a Python runtime.
