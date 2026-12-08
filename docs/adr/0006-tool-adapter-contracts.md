# ADR-006: Tool Adapter Contracts

**Status:** Accepted
**Date:** 2026-04-11

Amended by ADR 0030: ports are declared in `services/ports/`, not by the service that consumes them, and ADR 0030 replaces the list of its section Ports; release-model section 13 names the ports.

---

## Context

GORA reaches external systems: the code host, the registry, Git, Slack and, later, a signer.
Without explicit boundaries these integrations become uncontrolled, unauditable and dangerous.

## Decision

Tool adapters are the only approved integration boundary between GORA and external systems.

### Ports

A service reaches an external system only through a port, a protocol declared in `services/` by
the service that consumes it, with the errors it may raise. An adapter implements a port; a
service imports the port, never the adapter. The ports: `CodeHost`, `TagWriter`,
`PromotionHost`, `Registry`, `RegistryTagger`, `BundleVerifier`, `SlackPoster`.

Which adapter serves a port is chosen by the host in the name it is given
(`adapters/code_hosts.py`, `adapters/registries.py`): one entry per host; a host with no entry is
refused before any setting is read. There is no plug-in mechanism: a second host is a second
entry.

### Design principles

**Bounded operations.** An adapter exposes narrow, explicit operations only.

**Deterministic behavior.** Adapter operations must be predictable, typed, schema-validated, and safe for workflow execution.

**Auditability.** Every write emits one audit event with its outcome.

### Common contract requirements

All adapter methods define: operation name, input schema, output schema, side effects, idempotency expectations, retry semantics, authorization requirements.

### What GORA writes

GORA writes only: on the code host — a tree, a commit, a branch under `gora/`, a pull request
opened or closed, its commit status `gora`, the host's auto-merge on it, and an annotated version
tag; on the registry — a registry tag on a digest it already holds; in Slack — a message
(ADR-015).

It never merges (the host's auto-merge does, L15), never writes to a cluster or deploys
(ADR-019), never builds or starts a build (L7). GORA's verification summaries are pushed by the
pipeline, not by an adapter (ADR-027).

Every write is check-then-act: it reads first and ends in exactly one outcome — created,
present, refused or failed — recorded in one audit event. A tag never moves. A write is never
retried.

### GitHub

Two objects on one core: a reader, which serves `CodeHost` and never writes, and a writer, which
writes only as GORA's GitHub App and serves `TagWriter` and `PromotionHost`. A write to a branch
outside `gora/` is refused before the request. Every answer is checked against what was asked;
no raw dictionary leaves an adapter; no 404 is read as "absent", since GitHub also answers 404
for what a token cannot see. A tag of a tag is refused: GORA tags commits only.

### Egress

Every outbound client is built and every request sent in one module, `adapters/egress.py`. The
host of each adapter is a constant of the code; no constructor takes a URL or a client. No
variable of the environment reaches a client: `trust_env` off, no proxy, a TLS context of GORA's
own (certificate and host name verified, TLS 1.2 or later, strict X.509, certifi's CA
certificates only).

Every request is bounded: a deadline of 60 s, a cap on the body of 64 MiB, a path of at most
2,048 characters that begins with `/` and has no empty, `.` or `..` part; the body is never
decoded. A bound is a refusal that names it, never a partial answer.

No redirect is followed, except a GHCR blob's one redirect to its storage host, which is followed
without a token. No request is retried, except the registry's reads: at most three attempts after
a timeout, a read or protocol error, or a 502–504, within the same deadline.

### Tokens and messages

GORA takes only installation tokens of a GitHub App (`ghs_`), never a person's token, for a read
or a write; a token goes only to its adapter's host. A message names the operation and the rule
and never holds a token, a query string or the library's text; a host's error text is shown on
one line only when it is short printable ASCII and holds neither the request's credential nor a
string in the shape of that host's tokens.

### Git

The Git adapter reads content — commits, trees, blobs — from a local full clone and never writes;
the state of a repository — branch heads, tags — comes from the code host (L10, L22). It runs
three git commands (`rev-parse`, `cat-file --batch`, `rev-list --first-parent`), checks every
object it uses against its name, and parses commits and trees itself, so no git setting shapes
an answer. git runs by the absolute path `GORA_GIT` (default `/usr/bin/git`), with an environment
built from `PATH` alone and no transport allowed. A shallow or filtered clone, an alternate
object store and a `.git` that is a link are refused.

### Signing

GORA's signing keys — its App's private key, and an attester's key when an attester is a key —
are held by a signer that never releases them (ADR-023). The port is two operations,
`sign(message)` and `public_key()`; one adapter per signer, AWS KMS first. Its credential is the
workload's identity alone (ADR-017), and the egress rule holds for every client it builds, its
credential provider's included.

### Sigstore

Serves `BundleVerifier`: verifies a bundle against the signers the policy names and returns the
payload and the certificate's fields; the evidence rules stay in the domain. It never returns a
payload from a signer the caller did not name. Everything it raises leaves as `SigstoreError`. The
library and the pinned root are ADR-005's.

### Registry

Serves `Registry` (a manifest by digest, the Sigstore bundles attached to it) and
`RegistryTagger` (a registry tag on a digest). GHCR only, public packages only. Bundles are read
from cosign's referrers fallback tag, since GHCR does not serve the referrers API. Every answer
is checked against its digest; an absent tag or an index with no bundle is an error, never an
empty answer. The tag write sends only bytes the registry already holds under the digest.

## Consequences

- No workflow or agent may bypass the adapter layer to reach external systems
- New external integrations require a new adapter with explicit contract definition
- Adapter contracts serve as the security boundary for all GORA operations
