---
status: accepted
date: 2026-12-08
decision-makers: the maintainer
---

# Waking the stage loop

Amends ADR-019 sections 4, 5, 7 and its Consequences, and ADR-023 sections 2, 6, 8 and 12. Leaves
ADR-022 section 14, ADR-023 section 11, ADR-024 section 3 and ADR-027 section 2 unchanged, and says
why (section "What this changes").

## Context and Problem Statement

The stage loop is level-triggered (ADR-023 section 8): each run computes what to do from Git, the
code host and the registry, and keeps no state between runs. It runs in the release repository's
pipeline, the one place that holds what its writes need: GORA's App token (ADR-023 section 11), the
pipeline token GHCR takes for a registry tag (ADR-022 section 14, the exception of L22) and the
attester's identity, a reusable workflow at `main` (ADR-027 section 7).

**Today**, on gora, code and release share one repository. The loop (`stage-loop.yml`) starts at
the end of each Candidate run on `main` (`workflow_run`), so a new build of gora reaches it at once;
on a commit status the policy names; on its schedule; and on a person's dispatch. No review starts
it (`stage-loop.yml:14-15`): only the first, `auto`, stage is built.

**Once code and release are separate** (ADR-019 section 1), a build is a fact of another
repository, and Actions events do not cross repositories: only the schedule and a person find it.
The schedule is not a guarantee. Measured on gora from the cron's first day (2026-12-03 01:50Z) to
2026-12-08 08:29Z: `stage-loop.yml` (`17,47 * * * *`) ran in 12 of 253 slots, 2.3 a day, 2 to 30
minutes late, none cancelled; `verify.yml` (`23,53`, its own concurrency group) ran in the same 12
windows. Runs are not created; the cause is not established. GitHub documents that the `schedule`
event can be delayed, that "some queued jobs may be dropped", and that scheduled workflows of a
public repository are disabled after 60 days without activity.

Two more gaps. A review cannot start the loop as it stands: `pull_request_review` runs on the pull
request's ref, which the loop's guard refuses (`stage-loop.yml:84`). And the safety of concurrent
runs is not stated: GORA's status is posted on a SHA, last write wins (`adapter.py:379-404`), and a
branch is moved by reading it, then writing with `force` (`adapter.py:350-373`). Many refusals (a
rollback opened, a rejection asked for, an approval withdrawn) do not move a pull request's head,
so a run that read the state before them and posts `success` after a newer run posted `failure`
would let the host merge a promotion GORA refuses.

How does GORA learn of a build within seconds, with a delay it can bound and a failure someone
detects, without a credential in a project's CI, without moving the loop out of the place that
holds its writes, and with writes that stay correct whatever wakes the loop and however often?

## Decision Drivers

* A project's CI holds no credential of GORA: connecting is creating the release repository and
  installing GORA's App (ADR-019 section 3, Consequences).
* GORA acts on a code host only as its own identity, with the narrowest scope the host allows
  (L22); a registry write and an attestation happen only in the release repository's pipeline from
  `main` (ADR-022 section 14, ADR-027).
* The loop stays level-triggered: a wake-up is a hint, never an instruction, and carries no
  authority; the worst a forged or repeated one can do is cost a run.
* One writer per project is the safety; a conditional write is the second line, not the first.
* The delay is a bound with stated conditions, and a broken condition is detected within a known
  period.
* What MVP 1 builds stays in the final shape.

## Considered Options

* The host's scheduler alone.
* A signal from the code repository's CI with a token of the release repository.
* A receiver that starts the pipeline through a second App with Actions: write.
* A `workflow_run` webhook of the code repository's build (Actions: read on it).
* GORA's server runs the loop in process on a `registry_package` webhook.
* GORA's server wakes the release repository's pipeline with `repository_dispatch`, as GORA's App,
  on a `registry_package` webhook and on its own timer.

## Decision Outcome

Chosen option: "GORA's server wakes the release repository's pipeline", because the loop stays
where its writes can run (the App token, the registry token, the attester's identity) and where one
concurrency group makes it the project's one writer, while a build reaches it in tens of seconds and
the server holds no release logic and writes no release state. The server is smaller than one that
runs the loop: a receiver, a timer, redelivery, a heartbeat and one call.

### 1. Layers, and which one is the guarantee

1. **The signal** — a webhook; only speed.
2. **The server's timer** — the guarantee: every `T_r` it wakes the pipeline of every release
   repository it serves, and it asks the host to redeliver the deliveries that failed (redelivery
   is a port, with GitHub's App webhook deliveries in its adapter; GitHub does not redeliver by
   itself).
3. **The host's scheduler** — optional, without a guarantee, and no watchdog (section 6); and a
   person's run of the pipeline, always.

A registry other than GHCR, or one whose webhooks no adapter reads, is served by layers 2 and 3
alone, until an adapter reads its events.

### 2. The signal: the build's pointer, through GORA's App

A build leaves a pointer in the registry, the tag `src-<commit>` (ADR-019 section 4), and writes it
last: after the index's signature and provenance, so that its publication means "this build can be
judged". Today the index's one tag is written by `assemble` before `cosign sign` and `cosign attest`
(`build.yml:205-235`); the pointer must not repeat that order.

GORA's App subscribes to `registry_package` with the repository permission Packages: read on each
code repository; GitHub documents the event for App webhooks with that permission. The permission
reads, writes nothing, and comes with the server, not before: each installation approves it. A
container package sends the event only when it is connected to the code repository (published from
that repository's workflow with `GITHUB_TOKEN`, or labelled `org.opencontainers.image.source`).

**Measured** in `gora-sandbox` on 2026-12-08 (run 48040103740): a repository webhook subscribed to
`registry_package` and `package`, and an index of two platforms, as the pointer is. The workflow's
`GITHUB_TOKEN` connected the package to the repository. Every delivery carried `action: published`;
none `updated`.

| Write | `registry_package` deliveries | after the write |
| --- | --- | --- |
| the index and its two platform manifests, by digest, no tag | 3, one per manifest | within 4 s of the push's end |
| a first tag on the existing index | 1 | 2.5 s |
| a second tag, `src-<commit>`, on the same index | 1 | 3.3 s |

A tag on an existing digest is an event of its own; a build's own pushes send more hints, one per
manifest; each delivery has its own `X-GitHub-Delivery`. Neither the tag in the payload nor the
delivery to an App rather than a repository webhook changes the design: the receiver reads no tag,
and the first delivery to GORA's App is a condition of the server's first slice being done.

An App has one webhook URL. "GORA's App" is the App of a GORA installation: whoever runs a server
registers the App that is its identity and points its webhook at that server; GORA's own App points
at GORA's own server.

### 3. The receiver, in the layers of ADR-0030

The inbound adapter, `transport/webhook`, reads the body within a cap, checks `X-Hub-Signature-256`
in constant time before parsing, and hands the core a neutral hint: "the code repository R may have
changed". A service maps R to the release repositories that declare it; the adapter knows no
project. A delivery already seen, by `X-GitHub-Delivery`, is ignored within a bounded memory; after
a restart a repeated delivery costs one wake-up. A cap on wake-ups per release repository bounds
what replayed deliveries can cost.

**Coalescing** is the pipeline's: the loop's job has one concurrency group per release repository
and does not cancel a run in progress, so the host keeps one run and at most one waiting, and a
newer waiting run replaces the older. A hint that arrives during a run yields exactly one run after
it, which reads everything the hint was about.

### 4. The wake-up: `repository_dispatch` as GORA's App, with a narrowed token

The server wakes the pipeline with `repository_dispatch` on the release repository. The token for
the call is an installation token of GORA's App made for that one call with the permissions
`{contents: write}` and the repositories `[the release repository]`, and revoked after it: narrower
than the App's own permissions, as L22 and ADR-023 section 11 require. A token made without them
gets every permission granted to the App, GORA's status and pull requests included. The App already
has Contents: write on the release repository, to commit its `gora/*` branches
(`stage-loop.yml:29-31`): no new permission for the call.

The dispatch runs the pipeline's definition on the default branch, so the run is a run from `main`,
with the environment only `main` reaches (ADR-023 section 11, ADR-0029). Its payload carries
nothing the loop reads: the loop reads Git, the host and the registry. The run's asker is no person
(ADR-023 section 7): it is an event, like a status.

What the narrowed token could still do beyond the call is write contents of that one repository;
the server uses it for the call only, the token lives for one operation, the signer's journal
records each JWT, and the release repository's rulesets bound what any token of the App can write.
It cannot post GORA's status or touch a pull request. To verify with the adapter: that a
`repository_dispatch` made with an installation token starts the workflow (GitHub withholds new
runs only from events made with `GITHUB_TOKEN`).

### 5. The server holds no private key of the App

The server ships with the signing adapter, as a condition, not a wish: the process that takes
traffic from the internet never holds the App's private key. The signer holds it (ADR-023 section
11, custody) and signs the App's JWT. A server without a signer does not start. Which signer can
import the App's key is a question for the signer's design.

### 6. The bound, its conditions, and who watches it

GORA publishes the bound `T = T_r + T_wait + T_run`: the timer's period, the wait for a runner and
the run's length. It holds while the server runs, the signer answers, the host and the registry
answer, and runs succeed. With a delivered signal the delay is the delivery, the call and the
runner's start: tens of seconds.

**Heartbeat.** For each release repository the server reads the time and conclusion of the loop's
last runs from the host's history of workflow runs, with the repository permission Actions: read on
the release repository: read only, the host's own record, and no new write. The loop's run
computes, per pair, the age of the oldest fact it has not acted on: a pointer with no registration,
a stage that finished its verifications with no next promotion opened, an open promotion whose GORA
status no longer matches its eligibility. A merge is the host's (L15), never a fact GORA waits on.
Past `T`, `gora status` shows the pair late.

**Watchdog.** A loop that does not run cannot report its lag. The server's health reports, per
release repository, a last successful run older than `T` and a timer that did not fire; an external
check with a known period `P` reads it, and its existence is a condition of the server's first
slice, not "where there is one". A broken condition is detected within `P + T`. The host's
scheduler is not a watchdog: its own measured rate is 2.3 runs a day.

### 7. One writer per project; every write conditional

**The rule.** Every job that writes, as GORA, what a promotion's decision depends on (GORA's status,
a `gora/*` branch, a pull request, auto-merge, a close, a tag, a registry tag) runs in the release
repository's one concurrency group, whatever wakes it: the server, a status, the scheduler, a
person. Two jobs write outside it today, each safe for the same reason, that it writes once and the
loop is conservative until it has: `register` (`candidate.yml`, group `register-gora`) writes only
tags that do not exist yet, and with one form it moves into `reconcile`; `attest.yml` (group
`attest-gora-<digest>`, `attest.yml:74-75`) writes a digest's attestation once, and until it exists
the loop waits or closes, so no wrong merge follows.

**The second line.** Each write states what it expects where the host lets it, and says why it is
safe where it cannot:

| Write | Conditional, or why safe with one writer |
| --- | --- |
| a `gora/*` branch created | creating a ref fails when it exists |
| a `gora/*` branch moved | GraphQL `updateRefs` with `beforeOid` (the head the run read) and `force`; GitHub: "All updates are performed atomically". `createCommitOnBranch` does not serve: it puts a commit on top of the branch's head, and GORA recomputes the branch from `main`. `write_branch` changes from read-then-force to this |
| a commit | content-addressed; an unused commit is harmless. Created through the API with no author, committer or signature, so GitHub signs it (ADR-023 section 8); moving the ref does not touch it |
| a pull request | one per head branch: to verify with the adapter that the host refuses a second |
| auto-merge | `expectedHeadOid` (`adapter.py:406-425`) |
| GORA's status | not conditional: the host keeps the last status per context on a SHA. Safe because runs of one release repository never overlap, and each run evaluates every open pull request again (ADR-024 section 3); a refusal posts `failure` before it closes (`reconcile.py:716-723`) |
| a pull request closed | idempotent: closing a closed pull request changes nothing |
| a version tag, a state tag | creating a ref fails when it exists |
| a registry tag | the pipeline token's write, in the one group; never moved: a tag already on the digest is `present`, a tag on another digest is refused and nothing is written (`ghcr/adapter.py:463-465`) |
| a Slack message | at least once, and the one write that can repeat: keyed by the commit of the fact once that is built (release-model section 13, #35); until then a repeated run may post twice. It decides nothing |

### 8. MVP 1, and what it keeps

Until the server, the release repository's own events and a person wake the loop. For gora today,
the Candidate run still does (code and release are one repository). Once code and release are
separate, a new build of gora is found by the scheduler, without a guarantee, and by a person's run.
A review does not start the loop: its trigger is to be built, as a chain under ADR-0029 — a
workflow on `pull_request_review` that holds no secret and runs nothing of the pull request, then
the loop on `workflow_run`, from `main`; until then, after the owner approves `prod`, a person's
run.

MVP 1's triggers stay in the final shape: the scheduler as the third layer, a person's run as
ADR-019 section 4 states it, the release repository's events as they are. What changes under them
is an adapter: `write_branch` becomes conditional (section 7), at the latest with the server.

### What this changes

* **ADR-019 section 4.** The core runs in the pipeline "on a periodic reconciliation and on a
  person's request"; it also runs when GORA's server wakes it. "The credentials that change release
  state live there only": the server holds none, but obtains through the signer, for one call, a
  token narrowed to `contents: write` on the release repository, which could write that
  repository's contents and is used only to wake the pipeline (section 4).
* **ADR-019 section 5.** The server's first slice is the receiver, the timer, redelivery, the
  heartbeat and the wake-up; it runs no stage loop and writes no release state; it runs only with
  the signing adapter, so its secrets never include the App's key. "A delivery already seen ... is
  ignored" holds within a bounded memory, and after a restart a repeat costs one wake-up.
* **ADR-019 section 7.** CDEvents stays the candidate format of events at the boundary; this record
  decides the transport and the guarantee, and GitHub's webhook is the receiver's first adapter.
* **ADR-019 Consequences.** With a server, GORA's App also holds Packages: read on the code
  repositories and Actions: read on the release repository, and a server's App points its webhook
  at that server.
* **ADR-023 section 2.** `gora reconcile` runs "on events and as the periodic reconciliation, never
  on a person's request": a person, the server and the scheduler may wake it; a wake-up is no
  request, carries no input and lifts no hold.
* **ADR-023 section 6.** Idempotent by key, and conditional where the host allows (section 7).
* **ADR-023 section 8, "When the loop runs".** The periodic reconciliation is the server's timer
  once the server exists; the host's scheduler is optional; the bound `T` and its conditions are
  published; concurrent runs are excluded by the one group, and conditional writes are the second
  line.
* **ADR-023 section 12.** "GORA keeps its open pull requests current with `main`": each update is a
  conditional move of the branch (section 7).

**Unchanged, and why:** ADR-022 section 14 (registry writes stay the pipeline token's, in a job from
`main`); ADR-023 section 11 (the server is already a place GORA's secret may live, a token is
already narrowed to its operation, and custody in a signer is already its rule; this record adds
only that the server's first slice waits for the signer); ADR-024 section 3 (GORA evaluates its
status again on every run); ADR-027 section 2 (attestation stays in the pipeline). The laws: L15
(the host merges), L16 (state changes only through GORA's pull requests; no new writer of state),
L20 (a timer is a re-check, not a schedule, as ADR-023 section 8 says), L21, L22 (GORA's identity
only, the narrowest scope, and the exception stays the pipeline's), L24 (strengthened by a bound
and a watchdog).

### Consequences

* Good, because a build reaches the loop in tens of seconds, with no credential in a project's CI.
* Good, because the loop, its writes and its one writer stay where they are; the server adds no
  writer of release state, and its token cannot post GORA's status.
* Good, because a lost event costs at most `T`, and a broken condition is seen within `P + T`.
* Bad, because GORA becomes something to host and watch; its unavailability delays releases and
  never corrupts them.
* Bad, because each installation of GORA's App approves Packages: read and Actions: read, and an
  operator of a server registers an App of their own.
* Neutral: until the server, the delay from a build to the loop in a separate release repository
  is the scheduler's or a person's, known and stated.

## Why not otherwise

* **The host's scheduler alone.** 2.3 runs a day out of 48; documented to drop queued jobs and to
  switch off in a quiet public repository.
* **A signal from the code repository's CI.** A token of the release repository in every project's
  CI, against "connecting means installing GORA's App".
* **A second App with Actions: write.** The permission disables workflows and deletes runs and
  their logs; it is not narrow, and it is a second identity.
* **`workflow_run` of the build, through Actions: read on the code repository.** An event about a
  CI run, not about the build GORA reads; a second kind of event adds no guarantee the timer does
  not give.
* **The server runs the loop in process.** It cannot write a registry tag (GHCR takes no
  installation token of a custom App, ADR-022 section 14) nor attest (the attester is a workflow's
  identity, ADR-027), and it would be a second writer beside the pipeline, so GORA's status, which
  the host cannot write conditionally, could be overwritten by a stale run.
* **A server that holds the App's key until a signer exists.** The most valuable key in the one
  process open to the internet.
* **A heartbeat the run writes for itself.** A new write and a mechanism of GORA's own, where the
  host already keeps the authoritative history of runs.
* **A controller with CRDs.** A second source of truth beside Git (ADR-019).

## Open points

1. That a `repository_dispatch` made with an installation token starts the workflow (section 4).
2. That the host refuses a second pull request with the same head (section 7).
3. `T_r`: its value and where it is set (the server's configuration, not the policy).
4. Which signer imports the App's key (section 5), with the signer's design.

## Sources

* GitHub Docs, [webhook events and
  payloads](https://docs.github.com/en/webhooks/webhook-events-and-payloads): `registry_package`
  (availability: repository, organization, app; App permission Packages: read; `published`,
  `updated`), read 2026-12-08.
* GitHub Docs, [events that trigger
  workflows](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows):
  `schedule` (delays, dropped jobs, 60 days), `registry_package` (once per manifest),
  `repository_dispatch`, read 2026-12-08.
* GitHub Docs, [permissions required for GitHub
  Apps](https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps):
  Actions: write; Contents: write for `repository_dispatch`, read 2026-12-08.
* GitHub Docs, [handling failed webhook
  deliveries](https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries):
  "does not automatically redeliver", read 2026-12-08.
* GitHub Docs, [connecting a repository to a
  package](https://docs.github.com/en/packages/learn-github-packages/connecting-a-repository-to-a-package),
  read 2026-12-08.
* GitHub GraphQL, [`updateRefs` and `RefUpdate`](https://docs.github.com/en/graphql/reference/git):
  `beforeOid`, `force`, atomic, read 2026-12-08.
* Kargo, [GitHub webhook
  receiver](https://docs.kargo.io/user-guide/reference-docs/webhook-receivers/github): Packages
  read-only, "Registry package".
