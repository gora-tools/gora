# ADR-019: Operating Model — GORA Owns the Release Repository

**Status:** Accepted
**Date:** 2026-10-03

Amended by ADR 0029: a release repository's pipeline runs no code of a pull request, a condition of connecting (section 3).

Amended by ADR 0031: GORA's server wakes the release repository's pipeline with `repository_dispatch`, on a build's `registry_package` event and on its own timer; it runs no stage loop, writes no release state and holds no key of the App (sections 4, 5, 7, Consequences).

---

## Context

The ADR set says what a release is (ADR-003, ADR-004), how it is trusted (ADR-018) and how a
promotion becomes a pull request (ADR-013). This ADR says where GORA runs, which repository holds
a project's release state, how a project connects, and what the server is beside the CLI. GORA
serves two kinds of delivery with one core: a pipeline that deploys from Git when a change is
merged, with no cluster, and Kubernetes with Argo CD reconciling from Git.

Three shapes were compared (research 2026-10-02, sources below):

- **A CLI in CI only.** GORA runs when a pipeline calls it, as `cosign`, `argocd` or
  `terraform` do. Everything a release needs works this way, but nothing can wait for an
  event: a soak time, an Argo CD health result, an approval in Slack. There is no UI and no
  SSO.
- **A Kubernetes controller with CRDs**, as Kargo and GitOps Promoter are. Its state lives in
  the cluster (CRD status), next to Git. That is a second source of truth (ADR-002), and it is
  Kargo's ground (ADR-012). Kargo's control plane requires Kubernetes; GitOps Promoter calls
  itself experimental. Argo CD is moving toward promotion through Git branches as well (its
  Source Hydrator, beta in Argo CD 3.5, writes rendered manifests to branches).
- **A service with Git as its state.** API, worker, UI and webhooks over the same engine, the
  way Argo CD keeps desired state in Git while running in a cluster.

## Decision

### 1. The release repository is separate

A project is one system, and its release repository is a Git repository of its own, separate
from every repository its code is built in. It holds the release files (ADR-026): the policy, the
declarations of the artifacts, `state/`, `rejections/` and the code-owner file. A system has one
release repository and any number of code repositories; a different system is a different
project. GORA is a project like any other: its code is `gora-tools/gora`, its release repository
`gora-tools/gora-release` (ADR-011). There is one shape and no special case.

### 2. Who writes what

People write the policy, the declarations and the code-owner file, in pull requests their owners
decide (L25). Only GORA writes `state/` and `rejections/`, through its own pull requests, which
the host merges once their gate is met (ADR-013, L15, L16); nothing is pushed to `main`. Besides
its `gora/*` branches in the release repository, GORA creates only tags: version tags on the
source commit in the code repository, and state tags `prod/YYYY.MM.DD.N` in the release
repository (ADR-022). A change to release state that GORA did not make is a defect to refuse,
never a state to adopt.

### 3. A project connects on GORA's terms

A project is connected when its release repository names its artifacts, the code repository each
is built in, its stages and the builders it trusts (ADR-026), and when it meets the conditions
GORA checks (release-model section 9). A code repository's CI builds, signs and pushes the image,
and holds no credential of GORA. Which commit is a candidate is GORA's decision, at registration,
from the declaration's inputs: a build filter in a project's CI only saves work and carries no
authority.

### 4. The core runs in the release repository's pipeline

The engine, the contract, the adapters (ADR-006) and the CLI are the core, and every release
operation works with the core alone. GORA runs in the release repository's pipeline (GitHub
Actions now; a Tekton task is the same call), on a periodic reconciliation and on a person's
request; the credentials that change release state live there only. GORA's App is installed on
the release repository and on each code repository, where it reads the code and creates the
version tags. GORA finds a build through a pointer the build leaves in the registry, and trusts
the digest only through its provenance (ADR-018).

### 5. The server is the next layer over the same services

The server (ADR-014: HTTP API, Slack, intent routing, a read-only UI) calls the same services as
the CLI; no release logic lives in a transport. It adds what a pipeline run cannot do: receive
webhooks, show the release repository, sign users in. It runs the stage loop on events and as a
periodic reconciliation, acts on a code host only as GORA's identity, and keeps no release state
and no pending approval: an approval is a review on the code host, and the open pull request is
the wait. Its supported installation is an OCI image and a Helm chart on Kubernetes. No CRD is
release state, and GORA is not a Kubernetes controller.

It is hardened, and what comes in is verified before it is read:

- **Inbound is verified before it is read as data.** The body is read within a cap, its
  signature is checked with a constant-time comparison, and only then is it parsed; a request
  that fails is refused, with nothing of its body logged. GitHub signs a webhook delivery in
  `X-Hub-Signature-256`, an HMAC-SHA256 of the raw body with the webhook secret, and signs no
  timestamp: a delivery already seen, by its unique `X-GitHub-Delivery`, is ignored. Slack signs
  a request in `X-Slack-Signature`, `v0=` and an HMAC-SHA256 of
  `v0:<X-Slack-Request-Timestamp>:<raw body>` with the signing secret, and asks that a timestamp
  more than five minutes from local time be refused: GORA refuses it. GitHub's documentation asks
  for a constant-time comparison, Slack's for an HMAC compare function.
- **The pod.** It meets the Pod Security Standard `restricted`: non-root, no privilege
  escalation, every capability dropped, seccomp `RuntimeDefault`. The standard does not ask for
  a read-only root file system (its page, read 2026-11-15, has no such control); GORA's pod has
  one as well. No Kubernetes API token is mounted, since GORA calls no Kubernetes API; the
  projected web-identity token (ADR-017) is the only token in the pod. The image is referenced
  by digest.
- **The network.** A NetworkPolicy denies by default, lets in only the ingress controller and
  lets out DNS and HTTPS. A NetworkPolicy selects no DNS name, so "only the hosts the adapters
  name" (the code host, Slack, the signer) needs a CNI that enforces names, or an egress gateway:
  the chart ships the standard policy and, for such a CNI, the one by name. Nothing here claims
  more than that.
- **Secrets the server holds** (the webhook secret, Slack's signing secret and bot token) are
  given to the process by whoever starts it, from a secret store (ADR-017), never in the chart's
  values or the image. Once the signing adapter exists, GORA's signing keys are not among them
  (ADR-023 section 11).
- **Incoming Slack** (Bolt, on `slack_sdk`) is built with its proxy given explicitly, none, so
  the environment does not choose it, as the egress rule holds for outbound (ADR-006). `slack_sdk`
  3.41.0 reads `HTTPS_PROXY` and `HTTP_PROXY` when no proxy is given
  (`proxy_env_variable_loader.py`, used by `web/base_client.py`, read 2026-11-15).

### 6. GORA writes desired state; CD applies it

GORA writes to Git and never deploys. What applies the state is the CD system, in one of two
forms:

- **A pipeline that deploys on merge.** A job triggered by the merge of a promotion reads the
  stage's digest and deploys exactly that digest to a VM, a container service or a serverless
  runtime. Any CI that runs on a merge can do it.
- **A GitOps reconciler.** With Kubernetes, Argo CD reconciles the environments from Git, and
  Argo Rollouts runs progressive delivery.

The evidence a promotion counts is the commit statuses of the policy's reporters and GORA's
attested records of them (ADR-024, ADR-027); Argo CD reports `deploy` through its notifications
controller. GORA never writes to a cluster.

### 7. Events at the boundary

CDEvents (CD Foundation, on CloudEvents) is the candidate format for events GORA receives
(an artifact published or signed) and sends (a service deployed, upgraded or rolled back). It
is evaluated when the server is built; the specification is not at 1.0 yet. It is a boundary
format, never a dependency of the core.

## Why not otherwise

- **Code and release in one repository.** It made GORA a special case of its own model: a matrix
  of pull request classes on one `main`, release files excluded from every input set, promotions
  in the same merge queue as code, two paths of registration, and GORA's key in a code
  repository. One shape removes all of them, and GORA is released exactly as it releases others.
- **CLI only, permanently.** No events and no UI: the release engine would stay a tool that
  pipelines call, never a system projects connect to.
- **A CRD controller.** A second source of truth beside Git, Kubernetes required to run
  anything, and Kargo's model rather than GORA's.
- **Hosted service first.** Release state must stay in the user's Git; a server is something a
  user can run in their own cluster before it is anything else.

## Consequences

- Release state has one writer, and a change GORA did not make is refused (L16).
- A pipeline that deploys on merge reads a stage's digest from the state in a machine-readable
  form; that read is part of the core.
- A project's CI needs no credential of GORA: connecting a project means creating its release
  repository and installing GORA's App on its code repositories.
- Licensing and product packaging are not recorded here (ADR-012); the core is complete without
  the server.

## Sources

- Kargo architecture (control plane on Kubernetes, CRDs, sharded controllers):
  https://docs.kargo.io/operator-guide/architecture
- GitOps Promoter (Kubernetes controller, "experimental"):
  https://github.com/argoproj-labs/gitops-promoter
- Promotion tools compared (GitOps Promoter, Kargo, Telefonistka, Codefresh):
  https://gitops-promoter.readthedocs.io/en/latest/tool-comparison/
- Argo CD Source Hydrator (beta in 3.5, hydrated manifests pushed to branches):
  https://argo-cd.readthedocs.io/en/latest/user-guide/source-hydrator/
- CDEvents specification: https://cdevents.dev/
- GitHub, validating webhook deliveries (read 2026-11-15):
  https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries
- GitHub, webhook events and payloads, the delivery headers (read 2026-11-15):
  https://docs.github.com/en/webhooks/webhook-events-and-payloads
- Slack, verifying requests from Slack (read 2026-11-15):
  https://docs.slack.dev/authentication/verifying-requests-from-slack
- Kubernetes, Pod Security Standards (read 2026-11-15):
  https://kubernetes.io/docs/concepts/security/pod-security-standards/
