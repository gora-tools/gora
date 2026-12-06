# ADR-012: Positioning vs Promotion Executors (Kargo / Argo)

**Status:** Accepted
**Date:** 2026-07-07

---

## Context

GORA's promotion overlaps with existing promotion executors — most closely **Kargo**
(Akuity). Any technical evaluator will ask "why not just use Kargo?". This ADR fixes the
boundary so the answer is deterministic and, more importantly, so the codebase does not
drift into re-implementing Kargo.

## Background — what Kargo is

A Kubernetes-native continuous-promotion platform. Its domain model is expressed as
Kubernetes CRDs:

- **Warehouse** — subscribes to artifact sources (images, Git, Helm charts), stages them.
- **Freight** — a bundle of versioned artifact references, promoted as a single unit.
- **Stage** — pipeline stages, chained into a delivery graph.
- **Promotion** — a request to move Freight into a Stage, with promotion steps.
- **Project** — the grouping.

Kargo requires a Kubernetes cluster and integrates with Argo CD. Its API surface is
Kubernetes CRDs (`kubectl` / GitOps).

## Decision

### Boundary

GORA is the promotion: a promotion is a GORA pull request that the code host merges, and the CD
system only applies the state. GORA's core needs no cluster: the engine, the contract and the
CLI run in a pipeline with Git alone. With Kubernetes, Argo CD reconciles from the release
repository; GORA reads it and never drives it (ADR-006). Kargo has no role beside GORA: a Kargo
promotion would be a second writer of promotion state (L16).

### What GORA does not do

- No Kubernetes CRD API and no in-cluster controller.
- No Freight or Warehouse: one file per artifact and stage, one digest in each. The minimalism
  is the product.
- No cluster requirement: a pipeline and Git are enough.

### Differentiators

- Release identity is the digest (ADR-003).
- A deterministic engine behind bounded adapters (ADR-002, ADR-006).
- A core with no cluster and few dependencies.

## Consequences

- The release repository and the CLI must remain fully usable with **zero Kubernetes**. Any K8s
  integration is an adapter (ADR-006), never a core requirement.
- Resist feature parity with Kargo: the state stays digest-only and thin.
- Beside Argo CD, GORA writes the desired state and Argo CD applies it: promotion state has one
  owner.
- Market / product framing lives outside the repo (private strategy note); this ADR captures
  only the **technical** boundary.
