# ADR-002: Architectural Principles

**Status:** Accepted
**Date:** 2026-04-11

---

## Context

GORA integrates with external systems (Git, registries, deployment controllers, cloud providers) and may include AI-assisted workflows. Without explicit architectural constraints, systems like this degrade into prompt-driven spaghetti with uncontrolled blast radius.

## Decision

The following principles are non-negotiable and govern all GORA design decisions.

### Release state

- Git is the source of truth for release state
- OCI registry is the source of artifact identity
- Release is a state, not an event
- Artifacts are immutable; promotion moves the same digest

### Execution model

- Deterministic code owns workflow sequencing
- LLMs interpret intent but do not control privileged execution
- No unrestricted model-to-system execution is permitted

### Interface boundaries

- Slack is interface only, never source of truth
- The release repository remains authoritative state
- External integrations occur only through bounded tool adapters
- Adapters expose narrow, explicit operations only
- Never expose raw shell, raw kubectl, raw AWS CLI, arbitrary HTTP proxying, or unrestricted provider SDK access

### Governance

- Mutating operations require policy enforcement and approval where appropriate
- Every adapter invocation must be attributable and auditable
- Privileged actions must pass policy enforcement before execution

### Trust

- Authority comes only from a GORA check at the moment of the decision; an event, a tag, a branch or a green CI authorizes nothing by itself
- An artifact is its digest. It is trusted only with evidence from the policy's signers, and its builder and its attester are different identities
- Only GORA writes `state/` and `rejections/`, and GORA checks their history itself
- The host is a transport and a point of enforcement: GORA checks that it enforces, and refuses when it does not. From the host GORA takes only a person's identity (a review, a request), and only against the policy's groups
- What cannot be checked is refused

### Contract

- GORA sets the terms: a project meets the contract, and GORA checks it and names what is missing
- The core does not change for a project. A project differs by two configuration files, `release-policy.yaml` and `artifacts/<a>/artifact.yaml`; environment variables carry only credentials. A new platform is a new adapter behind an existing port. `domain` and `services` depend only on ports, adapters are wired in `transport/cli`, and import-linter holds it

### Evolution

- Favor pragmatic phased implementation over premature overengineering
- There is no orchestration engine: each command is one reconciliation pass over Git, the host and the registry, and state lives only in Git
- The code is one repository and one package
- Expand platform scope only as additive evolution on top of the release control core

## Consequences

- Every new adapter, workflow, or integration must be evaluated against these principles
- Violations are design bugs, not tradeoffs
- These principles apply regardless of who is implementing (human or AI agent)
