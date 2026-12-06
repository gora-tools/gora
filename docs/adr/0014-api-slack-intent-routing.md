# ADR-014: API, Slack & Intent Routing

**Status:** Accepted
**Date:** 2026-07-07

---

## Context

After the MVP, the release engine is exposed beyond the CLI: an HTTP API, a Slack app, intent
routing and a read-only UI, the same services through new transports (ADR-005, ADR-010).

## Decision

### Principle — transports are thin; services are the truth

CLI, API and Slack call the same services, and no release logic lives in a transport (ADR-008).
Slack is interface only (ADR-002).

### HTTP API

Resource-oriented under `/v1`, one resource for each CLI command (ADR-023); `GET /healthz` stays
outside `/v1` as the liveness probe. Bodies are typed, and their schemas are published under
`contracts/schemas/api/v1/`.

### Slack

Notifications are ADR-015's. `/gora` takes the same words as the CLI, and the service checks who
may ask. An approval is a review on the code host, never in Slack, and GORA never merges. Socket
Mode first, with no public endpoint; signed HTTP events once GORA is hosted publicly. The Slack
adapter is bounded (ADR-006).

### Intent routing

Structured commands with deterministic parsing first; LLM intent later, behind the same seam
(ADR-010).

### UI

A read-only web UI: a projection of Git and the API, with no auth or database of its own.

### Auth — done properly from the start

Read endpoints: open on localhost, read-token for remote. Mutating endpoints and Slack
commands: require a token; Slack requests are verified (signing secret / Socket-Mode auth).
Auth is per-adapter (ADR-006) — a GitHub App installation token (ADR-006), Slack app tokens. No secrets in Git.

### Server

The server is deployed Kubernetes-first, as an OCI image and a Helm chart, with Git as its only
release state. The core and its CLI need no server.

## Consequences

- The API is the stable seam for the UI and future integrations.
- Transports stay thin; the mechanism core is untouched. The Slack integration is a bounded
  adapter (ADR-006).
- **GitHub and Slack become supported production adapters.**
