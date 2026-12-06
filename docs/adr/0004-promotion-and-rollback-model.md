# ADR-004: Promotion and Rollback Model

**Status:** Accepted
**Date:** 2026-04-11

---

## Context

Promotion is the core operation in GORA. Without a strict model, promotion degrades into ad-hoc pipeline logic where artifacts get rebuilt, digests change silently, and rollback becomes tribal knowledge.

## Decision

### Promotion model

Promotion does not create a new artifact. Promotion moves the same immutable artifact through release stages. That is the foundation.

```text
build -> X.Y.Z-rc (candidate) -> dev -> staging -> prod (X.Y.Z)
```

The same digest throughout.

#### Stages

There are exactly three stages, in this order: `dev`, `staging`, `prod`. A project chooses each
stage's gate (`auto` or `approval`) and its verifications, nothing else. A stage holds a digest
until it takes an eligible version.

#### Final promotion

The promotion into `prod` is the final one. Every stage before it holds `X.Y.Z-rc`, and `prod`
holds `X.Y.Z` on the same digest. It is a retag, not a rebuild.

```text
1.2.0-rc -> 1.2.0
digest unchanged
```

#### Promotion rules

- Promotion MUST preserve digest identity
- Final release MUST reuse the validated candidate digest
- Stage progression MUST remain visible in Git state
- Promotion MUST be auditable
- A rejected candidate never moves (its file is in `rejections/`); a fix is a new candidate

### Order of promotion

Linearity is held per artifact:

- Into an `approval` stage GORA offers the oldest offered version once it is eligible; into an
  `auto` stage, the newest eligible version.
- A person may ask for any eligible version. Only a person skips a version in an `approval`
  stage or rejects one.
- There is one open promotion per artifact and stage.
- Promotion only moves forward.

The stage math is ADR-024's.

### Rollback

A rollback is a promotion forward to a digest the stage held before and that is not rejected.
History is never rewritten.

- Kind A returns one artifact and rejects the version it leaves.
- Kind B returns every artifact of the stage to its version in a named platform state
  `prod/YYYY.MM.DD.N`, and rejects the versions the request names. A migration is an artifact
  like any other. An artifact the state does not contain keeps its version.
- A rollback that would move an artifact to a newer version or to a rejected digest is refused.
- After a rollback, the stage takes nothing for the artifacts it moved until a person asks.

#### Rollback rules

- Rollback is not a rebuild
- Rollback target must already be known and auditable
- Rollback is represented as Git state change (auditable)
- Rollback does not require redeployment from source — it promotes a known good digest

### Promotion vs deployment

These are related but distinct:

| Concept | Definition | Owner |
| --------- | ----------- | ------- |
| Promotion | A release control decision. Moves a selected artifact into the next approved release state. | GORA |
| Deployment | The act of reconciling runtime state to the promoted Git-defined target. | CD system (ArgoCD, etc.) |

GORA controls promotion. CD systems execute deployment.

## Consequences

- All rollback operations go through Git, making them auditable by default
- The lifecycle of a version: `X.Y.Z-rc` through the stages, then `X.Y.Z` in `prod`, and rollback as a forward promotion at any point
