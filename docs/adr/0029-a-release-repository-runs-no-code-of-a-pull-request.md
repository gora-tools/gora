---
status: accepted
date: 2026-12-06
decision-makers: the maintainer
---

# A release repository runs no code of a pull request

## Context and Problem Statement

A project connects on GORA's terms (ADR-019 section 3, release-model section 9). One of them keeps
GORA's secret where GORA's writes run: the release repository's pipeline, reachable only by the
pipeline definition on `main` (on GitHub Actions, an environment whose deployment branches are
`main` only). That condition names where the definition comes from, not what the definition runs.

Two events of GitHub Actions run the definition on the default branch for a pull request's sake:
`pull_request_target` and `workflow_run`. Their jobs get the repository's secrets and a write
token, whoever opened the pull request (GitHub Docs, "Securely using pull_request_target"). A job
of such a workflow that checks out the pull request's head and runs it hands GORA's key to the
author of that pull request; on a public release repository, such as GORA's own (ADR-026), anyone.
Whether a job of these events passes a deployment-branch rule of `main` only is not stated in
GitHub's documentation and not measured; this record does not lean on the answer.

## Considered Options

* A release repository's pipeline never runs a pull request's code; a workflow started for a pull
  request reads it through the host's API.
* No `pull_request_target` or `workflow_run` in a release repository at all.
* The host's approval of workflows from forks as the protection.

## Decision Outcome

Chosen option: "never runs a pull request's code", because it is the only one that closes the hole
and keeps what GORA needs. `workflow_run` is how the pipeline's workflows chain: the stage loop and
the verification run after the candidate workflow (`stage-loop.yml`, `verify.yml`), so banning the
event would break the loop of stages. The host's approval does not reach the hole: workflows
started by `pull_request_target` "will always run, regardless of approval settings" (GitHub Docs,
"Managing GitHub Actions settings for a repository"); the approval holds back `pull_request` runs
from forks, which get no secret.

* **No code of a pull request.** A workflow of a release repository that can reach GORA's secret
  (a job that names its environment, or any job of an event that runs in the base's context:
  `pull_request_target`, `workflow_run`, `issue_comment`) never checks out, builds, installs or
  runs anything a pull request brings, and treats an artifact a pull request's run uploaded as
  data. It reads a pull request through the host's API, as the gate-change check does (ADR-016
  rule 7).
* **A public release repository keeps the host's own ban.** GitHub blocks `pull_request_target` in
  public repositories by default since 2026-12-02, and an event policy can be scoped to specific
  workflow files (GitHub changelog, ["pull_request_target enforcement begins December
  2"](https://blog.github.com/changelog/2026-12-02-github-actions-will-block-pull-request-target-by-default-in-affected-public-repo/)).
  A public release repository keeps that default and allows the
  event only through an Actions event policy that names, one by one, each workflow file that needs
  it; the host blocks any other workflow on that event, not only review. Which workflow of a
  release repository needs it, if any, is the design of that repository's pipeline.
* **Approval of outside contributors** on a public release repository ("Require approval for all
  external contributors") keeps runs from forks off the repository's runners. Those runs get no
  secret; the setting protects the runners, not the key.

### Consequences

* Good, because the key of GORA's App is out of reach of anyone who can open a pull request.
* Good, because on a public release repository the host refuses every workflow on
  `pull_request_target` but those the policy names, whatever review misses.
* Bad, because on a private release repository the rule is held by review of the workflows alone
  (they are gate files, ADR-016 rule 7) until `gora check` reads them: the host's default ban does
  not apply there.

### Confirmation

Release-model section 9 gains the condition, citing this record; until `gora check` reads a release
repository's workflows, its event policy and its approval setting, section 13 lists that check as
not built. GitHub's changelog of 2026-12-02 confirms the default ban in public repositories from
that day and that the policy can be scoped to specific workflow files.
