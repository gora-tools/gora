# GORA

## Deterministic GitOps Release Engine

Promotes one immutable artifact from a merge on `main` through gated stages to `prod`, and rolls
a stage back to what it held before. Policy-driven. Git-backed. Platform-agnostic. Built to
release itself.

## Problem

Modern delivery pipelines have build systems and deployment systems, but no authoritative release
contract between them.

Release state is fragmented across pipelines, scripts, and human communication. Teams lack clarity
on what artifact is eligible for promotion, how promotion is controlled, and how rollback is
performed safely.

## How GORA works

```txt
CI produces immutable artifacts
    -> GORA defines release state in Git (manifest)
        -> CD deploys from that state
```

GORA is the release control layer between CI and CD. It is not a build engine and not a cluster
reconciler.

## Core principles

- Git is the source of release state
- Artifacts are immutable (digest-based)
- Promotion moves the same artifact (no rebuild)
- A merge to `main` that changes an artifact's inputs is built once; once GORA registers the
  build, it is a candidate with its own version `X.Y.Z-rc`, which becomes `X.Y.Z` when it
  enters `prod`
- GORA offers every version the stage before verified to every stage a person approves, in
  order; only a person skips one there, and nothing waits for a newer one
- Release is a state, not an event
- Rollback is a forward promotion to a digest the stage held before; history is never rewritten

## Status

Under active development. The model is decided; what is built and what is not yet is listed in
[release-model section 13](docs/architecture/release-model.md#13-where-gora-is-today). The
milestones are in [ADR-009](docs/adr/0009-mvp-scope-and-milestones.md). GORA's own release files
are `release-policy.yaml`, `artifacts/gora/artifact.yaml` and `.github/CODEOWNERS` (ADR-026
section 16); `dev` holds a version of GORA: the first state file was the first promotion
into `dev`, of the newest eligible candidate; candidates registered before `attest.yml` carry no
verification summary and are never eligible. CI is the gate every change passes, on native `linux/amd64` and
`linux/arm64`; `make verify` runs the checks of its `check` and `test` jobs locally, and
`make docker-smoke` builds and checks the image ([TESTING.md](TESTING.md)).

## Configuration

GORA reads **only the process environment**. No file is read: not from the working directory,
not from a default location. A secret is set by whoever starts the process, never found by it.

| Variable | Meaning | Default |
| --- | --- | --- |
| `GORA_GITHUB_ORG` | GitHub organisation (declared; no command reads it yet) | `gora-tools` |
| `GORA_PROJECT` | The project a command acts on: its release repository, by its full name with its host, `github.com/<owner>/<name>`. The global option `-p, --project` wins; GORA guesses none from a clone | unset |
| `GORA_GITHUB_TOKEN` | An installation token (`ghs_`). In CI, for `gora changes` and `gora register`, GORA's App's, made by the jobs `changes` and `register` of `candidate.yml`, each for its own command: for its reads on GitHub and, in the job `register`, for the rc tag `gora register` writes, its token alone able to create one. For `gora reconcile`, GORA's App's, made by the job `reconcile` of `stage-loop.yml` for that command, with `contents: write`, `pull-requests: write`, `statuses: write` and `metadata: read`, for its reads and its writes of a promotion. For `gora summary`, in the job of `attest.yml`, the run's `GITHUB_TOKEN` with `contents: read`, for its read. A token of a user account is refused; a secret, never printed | unset |
| `GORA_REGISTRY_TOKEN` | An installation token (`ghs_`), in CI the run's `GITHUB_TOKEN` of the job `register` of `candidate.yml`, with `packages: write`, for the registry tag `gora register` writes on `ghcr.io` (ADR-022 section 14); a token of a user account is refused; a secret, never printed | unset |
| `GORA_GITHUB_APP_ID` | GORA's App's id on the host, a positive integer, read only for the approval guard of `gora reconcile`: it opens a promotion into an `approval` stage only while the host requires GORA's status `gora` from that App. It is not a second source of the id: on GitHub its value comes only from the environment variable `GORA_APP_ID` of the environment `gora`, which gora-infra writes from the App's declaration (`${{ vars.GORA_APP_ID }}` in `stage-loop.yml`, the workflow that runs the command), and no other variable on GitHub holds it. Unset or empty, no `approval` stage is opened; an `auto` stage needs neither | unset |
| `GORA_SLACK_ENABLED` | Post release events to Slack; Slack is off unless `true` (`gora reconcile` posts the promotion pull request and the merged promotion) | `false` |
| `GORA_SLACK_BOT_TOKEN` | Slack bot token used to post notifications (`gora reconcile` reads it) | unset |
| `GORA_SLACK_CHANNEL` | Channel id notifications are posted to (`gora reconcile` reads it) | unset |
| `GORA_SLACK_APP_TOKEN` | Slack app-level token for incoming commands (declared; not read yet) | unset |
| `GORA_SLACK_SIGNING_SECRET` | Verifies Slack HTTP requests (declared; not read yet) | unset |
| `GORA_LOG_LEVEL` | Log level (declared; no command reads it yet) | `INFO` |
| `GORA_GIT` | Absolute path of the git the Git adapter runs, never looked up on `PATH`; a relative or empty value is refused (`gora changes`, `gora register`, `gora reconcile`, with or without `--dry-run`, and `gora summary` run it) | `/usr/bin/git` |
| `GORA_AUDIT_LOG` | Absolute path of the audit journal, or `-` for standard error; empty counts as unset, relative is a usage error | see below |
| `GORA_REVISION` | The source commit the image was built from; the release image sets it at build (`gora version`) | `unknown` |
| `GORA_VERSION` | The version GORA runs as; a deployment sets it, since the artifact does not carry it (L9) | `not set` |

A command that reads a repository needs a project and a token, and reads the clone in the
current directory, never searched for and never fetched into. The token is an installation token
(`ghs_`), in CI the App's, made by the jobs `changes` and `register` of
`.github/workflows/candidate.yml`, each for its own command: `changes` on every push to `main`,
narrowed to read, and `register` on each push that is a candidate of `gora`, for `gora` alone
with `contents: write` and `metadata: read`, so that `gora register` can create the rc tag
(ADR-022 section 14, ADR-023 section 11); the job `reconcile` of
`.github/workflows/stage-loop.yml` makes one of its own for `gora reconcile`, for `gora` alone
with `contents: write`, `pull-requests: write`, `statuses: write` and `metadata: read`;
`gora summary` runs in CI in the one job of
`.github/workflows/attest.yml`, the attester's, whose token is the run's own `GITHUB_TOKEN` with
`contents: read`, set as `GORA_GITHUB_TOKEN` in the env of the steps that run it (ADR-022
section 14). GORA refuses a token of a user account and reads no `GITHUB_TOKEN` by that name.
Any installation token passes, the `GITHUB_TOKEN` of Actions included when it is set as
`GORA_GITHUB_TOKEN`: GORA does not tell its App's token from another (ADR-022 section 14). What
holds the boundary is where the token comes from: in `candidate.yml` it is the output of the step
that makes the App's token, in each of the two jobs, and so it is in the job `reconcile` of
`stage-loop.yml`, and in `attest.yml` it is `${{ github.token }}`, and tests of the three files
hold that. A token
exists only in CI, so the jobs run only on `main`, `changes` on every push since the merge of
#184. In a workflow the project is a literal, `GORA_PROJECT: github.com/<owner>/<name>`:
`${{ github.repository }}` has no host and keeps the host's case.
`gora reconcile` is one run of the stage loop for the first stage of the policy: it opens GORA's
promotion pull request, keeps it on the head of `main`, posts GORA's status `gora` and enables
the code host's auto-merge, with `GORA_GITHUB_TOKEN` as GORA's App (ADR-022 section 14); with
`--dry-run` it writes nothing. It reads `GORA_GITHUB_APP_ID`, `GORA_VERSION` (a state file
records the GORA that wrote it, so a run that writes needs one) and the Slack settings.
`.github/workflows/stage-loop.yml` runs it from the pipeline's image by digest, on `main`, at
the end of each Candidate run, on a status of a verification the policy names, every 30 minutes
and on a person's dispatch.
`.github/workflows/verify.yml` runs no GORA command: its job `smoke` is the reporter
`app/gora-verify` of the policy. It reads what each stage holds of `gora` from the trailer of the
commit that set it and from the rc tag, runs the digest the stage holds read-only and offline,
and posts the commit status `<stage>/gora/smoke` on that commit with the token of the App
`gora-verify` (`statuses: write` and `metadata: read`), `failure` only for a check that ran.
`gora register` without `--dry-run` also needs `GORA_REGISTRY_TOKEN` for the registry tag it
adds to the digest: a registry write is made with the pipeline token of the release repository
(L22), which `candidate.yml` sets from `${{ github.token }}` in the env of the step that runs
`gora register` alone; an empty one, or a token of a user account, is a usage error before
anything is read.

Who asked is the transport's, not a setting (ADR-023 section 7): the journal's actor is `cli`,
or, when `GITHUB_ACTIONS` is `true`, `github:` and the login in `GITHUB_TRIGGERING_ACTOR`, which
GitHub Actions sets; a value that is no GitHub login refuses the write, exit 1. Neither is a
setting of GORA's, and only a command that writes reads them.

Every mutating command appends one JSON line per event to the audit journal (ADR-017), and
opens it before it does anything else, its own arguments included; `gora register` without
`--dry-run` is the first, and records the events of the tag it writes and the event
`registration`; `gora reconcile` without `--dry-run` records the events of the commit, the branch,
the pull request, the status, auto-merge and the close it makes, and of its merge check. Its
location, in order: `GORA_AUDIT_LOG`,
then `$XDG_STATE_HOME/gora/audit.jsonl` (when set and absolute), then
`$HOME/.local/state/gora/audit.jsonl`. The directory is created `0700` and the file `0600`.
`gora version`, `gora changes`, `gora register --dry-run`, `gora reconcile --dry-run` and
`gora summary`, which only read, never create it, and neither does a `gora reconcile` run for
GORA's own status, `--status-context gora`, which does nothing.
A container with a read-only `HOME` needs `GORA_AUDIT_LOG` for mutating commands. A process that
runs without a person, a pipeline or GORA's server, sets `GORA_AUDIT_LOG=-`: each event is one
JSON line on standard error, no file is created, and standard error must be blocking and not the
null device (ADR-027 section 3); the job `register` of `candidate.yml` does.

Exit codes: `0` ok, `1` refused or failed, `2` usage, and from `gora register` and
`gora reconcile` on, `3` completed with an incomplete audit: the rc tag is made, or the run is
done, its answer is printed as on `0`, and the events the journal missed follow on stderr, one
JSON line each, after a line that says how many were not recorded. `gora register --dry-run` and
`gora reconcile --dry-run` never give it. `gora reconcile` also exits `1` for a problem it found
once its run is done and its answer printed: a commit the host does not verify, an auto-merge
that reads back otherwise than it was enabled, a merged promotion that is not exactly GORA's. A
pair that is blocked or in sync is an answer and exits `0`. Details:
[ADR-017](docs/adr/0017-audit-journal-and-config-sources.md).

## Documentation

The release model, with its diagrams and laws, is mapped in
[`docs/architecture/release-model.md`](docs/architecture/release-model.md). Architecture
Decision Records are in [`docs/adr/`](docs/adr/); how one changes is in
[`CLAUDE.md`](CLAUDE.md), under "Documents":

| ADR | Decision | Status |
| --- | --- | --- |
| [0001](docs/adr/0001-vision-and-positioning.md) | Vision and positioning | Accepted, amended |
| [0002](docs/adr/0002-architectural-principles.md) | Architectural principles | Accepted |
| [0003](docs/adr/0003-release-contract-model.md) | Release contract model: the manifest, identifier grammar, schema v0.1 (retired) | Accepted, amended |
| [0004](docs/adr/0004-promotion-and-rollback-model.md) | Promotion and rollback model | Accepted, amended |
| [0005](docs/adr/0005-technology-stack.md) | Technology stack | Accepted, amended |
| [0006](docs/adr/0006-tool-adapter-contracts.md) | Tool adapter contracts | Accepted, amended |
| [0007](docs/adr/0007-workflow-execution-model.md) | Workflow execution model | Accepted, amended |
| [0008](docs/adr/0008-repository-structure.md) | Repository structure | Accepted, amended |
| [0009](docs/adr/0009-mvp-scope-and-milestones.md) | MVP scope and milestones | Accepted, amended |
| [0010](docs/adr/0010-agent-architecture.md) | Agent architecture | Accepted, amended; implementation pending |
| [0011](docs/adr/0011-self-release-pipeline.md) | Self-release pipeline: signed OCI image, SBOM, provenance | Accepted, amended |
| [0012](docs/adr/0012-positioning-vs-promotion-executors.md) | Positioning vs promotion executors (Kargo / Argo) | Accepted, amended |
| [0013](docs/adr/0013-promotion-pr-workflow.md) | Promotion PR workflow (GitHub adapter) | Accepted, amended; implementation pending |
| [0014](docs/adr/0014-api-slack-intent-routing.md) | API, Slack and intent routing (M5) | Accepted, amended; implementation pending |
| [0015](docs/adr/0015-slack-connector.md) | Slack connector (notifications and commands) | Accepted, amended; notifier and adapter built, `gora reconcile` posts the promotion pull request and the merged promotion |
| [0016](docs/adr/0016-a-gate-must-prove-it-can-fail.md) | A gate must prove it can fail | Accepted, amended |
| [0017](docs/adr/0017-audit-journal-and-config-sources.md) | Audit journal and configuration sources | Accepted, amended |
| [0018](docs/adr/0018-trust-and-promotion-policy.md) | Trust and promotion policy: verification, SBOM, provenance, VSA | Accepted, amended; implementation pending |
| [0019](docs/adr/0019-operating-model.md) | Operating model: GORA owns the release repository; projects connect by contract | Accepted, amended |
| 0020 | Reserved for Project Intelligence / ADR Sync (pinned by ADR-014) | — |
| [0021](docs/adr/0021-platforms-and-native-gates.md) | Platforms: one image index (amd64, arm64), every gate on native hardware | Accepted, amended; implemented except section 3 |
| [0022](docs/adr/0022-lifecycle-on-trunk.md) | Lifecycle on trunk: a candidate per merge, promotion through gates, platform states | Accepted, amended; implementation pending |
| [0023](docs/adr/0023-command-model-and-stage-loop.md) | Command model and the stage loop: one grammar for CLI, API and Slack; no artifact stalls unseen | Accepted, amended; implementation pending |
| [0024](docs/adr/0024-versions-and-promotion.md) | Versions and promotion: one version per candidate, final in `prod`, eligible versions in order | Accepted, amended; implementation pending |
| [0025](docs/adr/0025-dependencies-and-migrations.md) | No dependencies between artifacts: a migration is an artifact like any other | Accepted |
| [0026](docs/adr/0026-release-repository.md) | The release repository: its files, who writes them, their schema; owners decide policy | Accepted, amended; implementation pending |
| [0027](docs/adr/0027-release-record.md) | The release record: attested verification results, signers by identity or key, the journal as a stream, the change log, a computed Release BOM | Accepted, amended; implementation pending |

Workflow catalog: [`docs/catalog/workflow-catalog.md`](docs/catalog/workflow-catalog.md).
Background, never a decision:
[GORA and feature-based delivery](docs/reference/gora-vs-feature-based-delivery.md),
[prior art](docs/reference/prior-art-bom-poc.md),
[the host's plans against the laws (2026-10-24)](docs/reference/github-plans.md).

## License

Apache License 2.0 — see [LICENSE](LICENSE).
