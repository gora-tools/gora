# ADR-009: MVP Scope and Milestones

**Status:** Accepted
**Date:** 2026-04-11

---

## Context

GORA has a broad long-term vision (ADR-001). Without explicit MVP boundaries and sequencing, the project risks premature expansion. This ADR defines what gets built first and in what order.

## Decision

### MVP objectives

The MVP must prove that GORA can:

1. Execute a deterministic release workflow end-to-end (self-releasing)
2. Manage release contracts for GORA itself and at least one external project (cally-platform)
3. Establish the core: registration, promotion, rollback and rejection in the release repository
4. Validate the CLI as the primary interaction model

### MVP target projects

| Project | Role |
| --------- | ------ |
| gora | Self-releasing — GORA manages its own release pipeline |
| cally-platform | External proving ground — SaaS platform for real-world validation |

### MVP exit

1. Self-release. A merge to `main` of gora that changes its inputs is built once into one image
   index, with its signature, provenance and SBOM. `gora register` verifies the evidence,
   computes the version, and creates the tag `vX.Y.Z-rc` and the registry tag `X.Y.Z-rc`. GORA
   promotes the version in `gora-release` through `dev` (auto, smoke), `staging` (auto, e2e) and
   `prod` (the owner's approval). The code host's auto-merge merges each promotion, and nobody
   merges by hand. The merge into `prod` creates the tag `vX.Y.Z`, the registry tag `X.Y.Z` and
   the platform state. Every step is in the audit journal, each decision has a VSA, and Slack
   posts one message per fact.
2. An external project. cally-platform is released by the same mechanism, through its own
   release repository.

The order of work is the backlog's, not this record's.

### Build order priority

1. Highest-value workflows first
2. Git-backed / read-only before privileged mutations
3. Validate each layer before expanding scope

## Consequences

- Self-releasing (Milestone 3) is a hard gate — it validates the entire model
- cally-platform integration validates GORA against real-world multi-service delivery
