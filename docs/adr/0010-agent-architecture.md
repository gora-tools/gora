# ADR-010: Agent Architecture

**Status:** Accepted
**Date:** 2026-04-11

---

## Context

GORA may include AI-assisted workflows for intent interpretation, release summarization, and operational diagnostics. Without explicit boundaries, AI integration degrades into "prompt-driven infrastructure" — unreliable, unauditable, and dangerous.

## Decision

### Strategic principle

GORA uses AI as an assistant layer, not as the execution engine. The agent interprets intent and proposes actions; deterministic workflow code executes the important parts.

### Agent role boundaries

**Agent responsibilities:**

- Intent classification (parsing user commands into workflow types)
- Parameter extraction (identifying service, version, target environment from natural language)
- Summarization (release notes, deployment status, incident context)
- Drafting (PR descriptions, ADR text, runbook entries)
- Risk assessment (flagging potential issues in promotion candidates)

**Agent must NOT:**

- Own workflow state
- Make promotion decisions autonomously
- Execute privileged operations directly
- Bypass the adapter layer
- Retry or compensate on behalf of failed workflows
- Handle approvals
- Decide whether a step already ran

### Architecture

```text
Slack / CLI / API
    -> agent (optional: intent, formatting)
        -> services
            -> ports and adapters
                -> external systems
```

The agent layer is optional. All workflows must be executable without AI involvement (via CLI or API with explicit parameters).

The MVP has no agent: CLI and Slack commands map directly to services. Natural-language intent
and AI summaries come later, behind the same routing seam, and change no service.

### Long-term vision

This evolution is additive. The deterministic release engine remains the core. The agent is an interface enhancement, not a replacement for explicit workflow logic.

## Consequences

- MVP has no AI dependency — all operations work through CLI and explicit commands
- Agent capabilities are layered on incrementally, validated by usage data
- The agent layer never becomes a required path for release operations
- AI integration is always bounded by the same adapter contracts as any other caller
