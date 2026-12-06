# ADR-008: Repository Structure

**Status:** Accepted
**Date:** 2026-04-11

---

## Context

GORA is one Python package (ADR-005). Its layout keeps the core's boundaries explicit and checked.

## Decision

### Design goals

1. Keep core platform boundaries explicit
2. Separate interfaces from workflow logic and adapter logic
3. Support incremental implementation without major refactoring
4. Remain understandable for a single maintainer or small team

### Layers

- `domain/` — models and rules, no I/O; imports nothing of GORA outside `domain/`.
- `services/` — sequencing: load, apply a domain rule, write, audit; imports `domain/` and the
  ports it declares, never `adapters/`.
- `adapters/` — the implementations of the ports (ADR-006).
- `transport/` and `api/` — thin: parse input, wire adapters into services, render output;
  adapters are wired here and nowhere else.
- `audit/` and `config/` — the audit journal and the `GORA_*` settings (ADR-017).

Every interface — CLI, API, Slack — shares one implementation and one audit path through
`services/`.

import-linter holds these rules: `domain` is independent, `services` do not import `adapters`. A
package exists when it holds code. The tree is the repository itself; no document keeps a copy
of it.

## Consequences

- Standard Python packaging with pyproject.toml
- Layer boundaries are checked by import-linter, not by review.
