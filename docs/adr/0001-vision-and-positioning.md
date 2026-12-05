# ADR-001: Vision and Positioning

**Status:** Accepted
**Date:** 2026-04-11

---

## Context

Modern delivery pipelines have build systems (CI) and deployment systems (CD), but no authoritative release contract between them.

Release state is fragmented across pipelines, scripts, wiki pages, and human communication. Teams lack clarity on what artifact is being tested, what is eligible for promotion, how promotion is controlled, and how rollback is performed safely.

Existing tools address pieces of this problem. ArgoCD reconciles Git to cluster state. Tekton runs pipelines. But no tool owns the full release lifecycle as a deterministic, platform-agnostic mechanism.

## Decision

GORA is a deterministic GitOps Release Engine.

It manages the full release lifecycle from candidate creation through promotion, verification, and rollback. Policy-driven. Git-backed. Platform-agnostic. Self-releasing.

### Core positioning

GORA sits between CI and CD as the release control layer:

```txt
CI produces immutable artifacts
    -> GORA defines release state in Git
        -> CD deploys from that state
```

### What GORA is

- A release contract and promotion engine
- It supports feature delivery on trunk; feature flags and the rollback of a feature belong to the application
- Platform-agnostic: CI and CD are reached through adapters (Jenkins, Tekton, Argo CD, Argo Rollouts and others)

### What GORA is not

- A build engine (not a replacement for Tekton, Jenkins, GitHub Actions)
- A cluster reconciler (not a replacement for ArgoCD)
- A runtime traffic router (not a replacement for Argo Rollouts)
- An implementation of any specific organization's delivery model

### Self-releasing requirement

GORA must release itself with the same mechanisms it gives projects, through its own release repository `gora-release`; if it cannot, the model is incomplete.

### Target scale

Scale comes from artifacts and projects. There are exactly three stages: `dev`, `staging`, `prod`.

## Consequences

- All architectural decisions must preserve release-engine-first positioning
- GORA reads CI and CD through read-only adapters
- The release contract data model extends with artifacts and projects
