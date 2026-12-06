# ADR-013: Promotion PR Workflow

**Status:** Accepted
**Date:** 2026-07-07

---

## Context

A promotion, a rollback, a rejection, a retirement and a migration are each a pull request that
GORA computes and opens in the release repository. This ADR fixes how GORA builds that pull
request and how it is merged.

## Decision

### GORA opens, the host merges

GORA opens the pull request and enables the code host's auto-merge on it; it has no merge
operation (L15). The host merges once the gate is met: `auto` - the required checks;
`approval` - the required checks and the reviews the policy names; a rollback or a rejection -
the required checks, since the request of a person the policy allows is the decision. In an `approval` stage
GORA requests the review of the approvers the policy names. Nobody merges a GORA pull request by
hand. The stage loop opens a promotion by itself, and a person's request opens one too
(ADR-023).

### Branches and keys

One open pull request per key, on a branch only GORA writes:

- `gora/promote/<stage>/<artifact>` - a promotion, or a rollback of kind A;
- `gora/rollback/<stage>` - a rollback of kind B;
- `gora/reject/<artifact>/<version>` - a rejection;
- `gora/retire/<name>` - the retirement of an artifact or a stage;
- `gora/migrate` - a migration of GORA's files to the policy's schema version.

The same key with the same content finds the open pull request. New content comes only from a
person's request: GORA closes the open one, deletes its branch and opens a new one; the stage
loop never replaces an open pull request. A promotion or a rollback is refused while a rollback
of that artifact into that stage is open.

### Trailers

GORA's commit and the pull request body end with one trailer line per fact:
`Gora-promotion: <stage> <artifact> <version> <digest>`,
`Gora-rejection: <artifact> <version> <digest>`, `Gora-retirement: <name>`,
`Gora-migration: <from> <to>`. The title is a Conventional Commit (ADR-024).

### Computed from the base

A pull request is computed from the release repository's `main` as it is: GORA reads the state,
the policy and the declarations at its head, applies the domain rule in memory and commits only
the change, so the diff is exactly the promotion. When `main` moves, GORA resets its branch to
the new head and recomputes. GORA never moves a branch outside `gora/`. An approval binds to the
promotion, not to the head commit: it counts while the branch carries exactly what GORA
computed, and a commit anyone else pushes turns GORA's status red.

## Consequences

- The pull request is the review, the gate and the record of a promotion.
- GORA does not deploy, reconcile a cluster or run a project's CI.
