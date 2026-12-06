# ADR-015: Slack Connector

**Status:** Accepted
**Date:** 2026-07-07

---

## Context

Slack shows people what GORA did. It is optional and never a source of truth (ADR-002).
Commands from Slack are ADR-014's.

## Decision

### One message per fact

GORA posts one message for each fact the release repository records: a promotion merged into a
stage, a rollback included, and a rejection. It posts after the fact is in Git, and nothing when
a pull request is opened: in an `approval` stage the approvers are asked for their review on the
code host (ADR-013). A message is keyed by the commit that records its fact, so no fact is posted
twice. Delivery is best effort: a failed post is a warning, the exit code does not change, and
Git stays the record.

### Messages

- Promotion: `Promoted <version> to <stage>`.
- Rollback: `Rolled back <stage> to <version>`.
- Rejection: `Rejected <version> of <artifact>`.

Each carries the detail `Image: <image>@<digest>`. A message is one `rich_text` block: words are
GORA's constants, values are bold, the digest is code, and nothing in a value is parsed as
markup; every value passes through `gora.text.visible`. The fallback text escapes `&`, `<` and
`>`, ampersand first; `mrkdwn`, `unfurl_links` and `unfurl_media` are off. A text over 3,000
characters or a fallback over 4,000 is refused before any request. Residual: the fallback cannot
turn off `:name:` shortcodes, and no identifier grammar admits that shape.

### Adapter

`post_message(channel, notification) -> SlackMessage`, sent through `egress` (ADR-006); every
post is audited. The adapter renders a `Notification` and owns every Slack rule; the notifier
stays Slack-agnostic.

### Settings

`GORA_SLACK_ENABLED` (off by default), `GORA_SLACK_BOT_TOKEN`, `GORA_SLACK_CHANNEL`; commands
later add `GORA_SLACK_APP_TOKEN` and `GORA_SLACK_SIGNING_SECRET`. Enabled with a setting
missing, a command prints once which settings are empty, never a value; a post that went out
prints its channel.

## Consequences

- Slack is optional: unconfigured, GORA is CLI-only.
- Notifications need no `slack-bolt`; commands will.
