# ADR-003: Release Contract Model

**Status:** Accepted
**Date:** 2026-04-11

---

## Context

Without a deterministic release contract, teams lose clarity on what artifact is being tested, what is eligible for promotion, whether final release rebuilt the artifact, and what rollback actually means.

GORA needs a contract that makes release state explicit, Git-native, and auditable.

## Decision

### Release repository

The contract is a project's release repository. People write its policy
(`release-policy.yaml`) and the declarations of its artifacts (`artifacts/<a>/artifact.yaml`).
Only GORA writes `state/`, one file per artifact and stage, and `rejections/`. The files, their
schema and their writers are ADR-026's.

#### Contract rules

- A version maps to one digest; a digest may carry an rc version and its final version.
- A stage file records the version and digest promoted into it: the desired state the CD system
  applies, not a plan of what comes next.
- The contract stays in Git, and its history is the audit trail.

#### Build identity vs release identity

These are separate concerns:

| Type | Purpose | Examples |
| ---- | ------- | -------- |
| Build identity | CI traceability | `dev-a1b2c3d`, `build-1042` |
| Release identity | Promotion and release control | `1.2.0-rc`, `1.2.0` |

A build may exist without becoming a candidate. A candidate must always point to a real immutable build output.

#### BOM vs SBOM

These are complementary, not competing:

| Concept | What it describes | Owner |
| ------- | ------------------- | ----------------------- |
| Release composition (GORA) | Which artifacts, at which versions and digests, a stage holds | The `state/` tree |
| SBOM (cosign/provenance) | What is inside an artifact — dependencies, licenses, provenance | CI / supply chain tooling |

GORA requires SBOM evidence where the policy asks for it (`evidence.sbom`) and verifies it; it does not generate or own SBOMs.

### Identifiers

Every identifier that enters GORA, from a release file or the CLI, is checked against one
grammar, defined once in `src/gora/domain/release/identifiers.py` and published in the schemas.
Each grammar is bounded by the formats the identifier becomes: SemVer, OCI tags, git refs,
GitHub names and Sigstore identities. GORA may be stricter than any of them, never looser.

A version has no build metadata, because SemVer ignores it for precedence and an OCI tag has no
`+`. A version never changes content (SemVer rule 3).

Patterns stay in the common subset of Python `re` and ECMA-262. A value that breaks a grammar is
refused before anything is written; the error names the field and the rule, never the value.
Tests run the grammars against the real `git` binary.

### Published contract

The schema of each kind of release file is published under `contracts/schemas/v1alpha1/`,
generated from the models and written deterministically. A test fails when a committed schema
differs from the generated one.

### Versions

GORA's own versions follow SemVer: `0.x` may break, and `1.0.0` is a stable contract. The schema
version is each file's `apiVersion`, independent of GORA's version. A schema version never
changes: any change, a field added included, is a new schema version with a conversion that
loses nothing. Each version of GORA reads and writes a named set of schema versions and refuses
any other.

## Consequences

- CD systems consume `state/`; they do not define release state.
- `state/` is the single source of what is released where.
- A schema change is a new schema version (see Versions).
