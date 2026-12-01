# ADR-011: Self-Release Pipeline

**Status:** Accepted
**Date:** 2026-07-07
**Amended:** 2026-10-02 — trust model (ADR-018); immutable image, a build only for a candidate
**Amended:** 2026-10-03 — two platforms on native runners (ADR-021)
**Amended:** 2026-10-03 — the build follows `main`; GORA creates the tag (ADR-022)
**Amended:** 2026-10-08 — GORA's own stages; the final tag on entering `prod` (ADR-024)
**Amended:** 2026-10-08 — the ADR-005 stack, the Milestone 3 exit, ADR-020 reserved (correction)
**Amended:** 2026-10-08 — accepted (status)
**Amended:** 2026-10-09 — the ADR-004 constraint reads without a release line (ADR-024)
**Amended:** 2026-10-09 — GORA's own release files (ADR-026)
**Amended:** 2026-10-09 — provenance with `cosign`; any tool (ADR-027)
**Amended:** 2026-10-10 — the repository is public (ADR-027)
**Amended:** 2026-10-10 — the `cut-rc` procedure ends with manifest v0.1 (ADR-026)
**Amended:** 2026-10-11 — GORA's identity on GitHub exists (ADR-022)
**Amended:** 2026-10-19 — the predicate GORA's workflow signs is `workflow/v1` (ADR-018)
**Amended:** 2026-10-20 — the release image carries git, from one Debian snapshot (ADR-006)
**Amended:** 2026-10-22 — `0.2.1-rc` in the entry of 2026-10-08 (correction)
**Amended:** 2026-11-05 — GORA's own base image, built from the same snapshot, rarely
**Amended:** 2026-11-07 — the release image starts from the base, by digest; the Debian files leave its inputs
**Amended:** 2026-11-07 — the image scan runs from GORA's own scanner image; one reusable
workflow builds GORA's own images
**Amended:** 2026-11-09 — the release Dockerfile declares the Python and the git it ships,
beside the base digest
**Amended:** 2026-11-09 — the base takes Debian and Python security updates: every Debian
package of the base is the snapshot's; Python's patch moves with the `python` digest
**Amended:** 2026-11-13 — the base's interpreter carries no installed Python distribution: pip
leaves the base
**Amended:** 2026-11-13 — the limits of the workflows' jobs rest on their pull request's
measurement, not on records (ADR-021)
**Amended:** 2026-11-13 — the image scan is wired (entry of 2026-11-07): every pull request and
the release scan the release image of each platform with the pinned scanner; exceptions expire
within 90 days; the scanner's package is public
**Amended:** 2026-11-15 — the App's key moves to a signer; the job's token is narrowed (ADR-023)
**Amended:** 2026-11-26 — build.yml builds and signs the candidate on a push to main (ADR-018,
ADR-021, ADR-022)
**Amended:** 2026-11-27 — the first live build, and the release package is public (ADR-018)
**Amended:** 2026-11-27 — GORA reads the bundles from the fallback tag (ADR-006)
**Amended:** 2026-11-28 — the tag-started build is removed; build.yml is the only build (ADR-011)
**Amended:** 2026-11-30 — the build pushes by digest, and registration adds the registry tag

---

## Context

Milestone 3 (ADR-009) is a hard gate: GORA must release itself using its own release
engine. To do that deterministically we must fix how the release artifact is produced,
what GORA's own release stages are, how the artifact digest flows into the manifest,
whether artifacts are signed, and where the automation boundary sits.

Constraints from existing ADRs:

- ADR-002 — deterministic code owns sequencing; no unrestricted model-to-system execution.
- ADR-003 — the artifact digest is the release identity; the version tag is human-facing.
- ADR-004 — promotion preserves digest identity and follows a linear path per release line.

  *Amended 2026-10-09 (ADR-024 section 1):* there is no release line; ADR-004 holds linearity
  per artifact, by the order of promotion and by moving only forward.
- ADR-005 — stack is GitHub Actions, Docker, cosign; container registry is GHCR.

  *Amended 2026-10-08 (correction):* ADR-005 names GitHub Actions and Docker; cosign and GHCR
  are this ADR's choice.
- ADR-007 — no premature orchestration; favour synchronous, operator-driven steps first.

## Decision

### Artifact and registry

The release artifact is the GORA container image built from
`deployments/docker/Dockerfile`, published to GHCR at
`ghcr.io/gora-tools/gora`. Release identity is the image **digest** (`sha256:…`),
per ADR-003. The semantic version tag (e.g. `1.2.3-rc.1`, `1.2.3`) is human-facing only.

### Trigger

A candidate is built by `build.yml`, called by `candidate.yml` on a push to `main` for an
artifact `gora changes` names. No workflow runs on a tag, so a version tag GORA creates starts
no build. The existing CI workflow (lint/format/type/test) continues to run on push and pull
request to `main` and is unchanged.

*Superseded 2026-10-02 (see Amendments and ADR-018 section 7):* only a release-candidate tag
builds; a final tag such as `v0.2.0` never builds, the final release is a retag
of the verified candidate digest.

*Amended 2026-10-03 (ADR-022):* the build runs on a commit to `main` that changed GORA's inputs;
GORA verifies it and creates the rc tag on that commit. Until registration is implemented, the
operator pushes the rc tag and the tag starts the build.

*Amended 2026-10-10:* see the note of 2026-10-10 under "Digest flow".

*Amended 2026-11-26:* the build that follows `main` exists: `build.yml`, called by `candidate.yml`
on a push to `main` for an artifact `gora changes` names (the entry of this date). `release.yml`
and its tag trigger stay until Milestone 3 removes them.

### Signed OCI artifacts (SBOM + provenance + signature)

Every published image is a **signed, attested OCI artifact**, not just a container.
Three things are produced at publish time and bound to the image **digest**:

- **SBOM** — generated with `syft` (SPDX or CycloneDX) and attached as a cosign
  attestation, so the contents of the artifact are inspectable.
- **Provenance** — SLSA build provenance generated by BuildKit at build time
  (docker/build-push-action `provenance: mode=max`) and stored as an OCI attestation
  in the registry — no platform-proprietary attestations API — so *how* and *from what
  commit* the image was built is verifiable.
- **Signature** — the image is signed with **cosign keyless** (OIDC via the Actions
  `id-token`).

*Amended 2026-10-08 (correction, ADR-018):* the SBOM is CycloneDX, and signed provenance comes
from GitHub artifact attestations run from a reusable workflow; see Amendments.

*Amended 2026-10-09 (ADR-027 section 7):* GitHub artifact attestations need GitHub Enterprise Cloud
in a private repository, so GORA's own provenance and SBOM will be attested with `cosign` from a
reusable release workflow; GORA verifies the statement and its signer, whichever tool made it.

*Amended 2026-10-10 (ADR-027 sections 7 and 8):* the repository is public since 2026-10-10, so
the reason above, Enterprise Cloud for a private repository, no longer applies. `cosign` stays:
GORA depends on no host's tool or plan (ADR-027 section 7).

*Amended 2026-10-19 (ADR-018 section 3):* the predicate GORA's own workflow signs is
`workflow/v1`, made from the claims of the run's OIDC token as GitHub's toolkit makes it,
since GORA's evidence check refuses any other form; the tool that writes it is chosen with
that workflow.

*Amended 2026-11-26:* that workflow is `build.yml`, the tool that writes the predicate is `cosign
attest`, from the file one generator makes, and the SBOM is CycloneDX (the entry of this date).

All three are verifiable from the digest alone (`cosign verify`,
`cosign verify-attestation`). This makes GORA's own release identity not only
immutable (digest) but *trustworthy* (signed + attested) from the first
self-release — matching the ADR-005 stack and the target of signed OCI artifacts
(cosign + SBOM + provenance). SBOM and provenance are built fresh here; there is no
reusable prior-art for them (see `docs/reference/prior-art-bom-poc.md`, which covers
the promotion model only).

*Amended 2026-10-08 (correction):* the stack this paragraph matches is this ADR's; ADR-005 names
GitHub Actions and Docker, not cosign (see "Constraints from existing ADRs").

### GORA's own stages

Stages are **environment-style and start with `dev`** — GORA's self-manifest reflects
the real promotion mechanism from day one rather than a symbolic candidate→released
shortcut. The promotion graph is linear (ADR-004) and extends to further environments
(e.g. `prod`) as GORA gains real runtime targets; AWS is the planned cloud for GORA.
Promotion moves the same digest across stages — no rebuild.

*Amended 2026-10-08 (ADR-024 section 9):* GORA's stages are `dev` (`auto`), `staging`
(`approval`) and `prod` (`approval`). GORA's release pipeline runs the version `prod` holds; the
final tag `vX.Y.Z` is created when a version enters `prod`.

### Digest flow and automation boundary (ADR-007)

- CI **produces** the immutable, signed artifact and surfaces its digest (job output /
  step summary). CI does **not** mutate the manifest in M3.
- An operator — or the delegated Claude Code agent — records and promotes via the CLI:

  ```bash
  gora cut-rc --image ghcr.io/gora-tools/gora --version <v> --digest <sha256 from CI>
  gora promote dev
  # commit the updated release-manifest.yaml  (Git = source of truth)
  ```

- Fully automated `cut-rc` + promotion PRs (CI/agent-driven) are explicitly **deferred to
  Milestone 4** (GitHub adapter, ADR-006). M3 stays CLI-driven and deterministic.

*Amended 2026-10-08 (ADR-019 section 2, ADR-023 section 2):* the manifest is never committed by
hand: it changes only through a pull request whose content GORA computed, and until GORA opens
it, the operator opens it from an ordinary branch. Registration replaces `cut-rc`.

*Amended 2026-10-10 (ADR-026 section 16):* this procedure ended with manifest v0.1: `cut-rc`
and `promote` are removed, and no version tag is pushed by hand any more, since only GORA
creates them (L10). Registration and the stage loop replace it (ADR-023 section 2).

*Amended 2026-10-11 (ADR-022 section 14):* GORA's identity on GitHub is the GitHub App
`gora-release` (the name `gora` was taken), acting as `gora-release[bot]`. The organization
`gora-tools` owns it, and it is installed on this repository alone, with read and write on
contents, pull requests and commit statuses, read on metadata, nothing else, and no webhook.
Its id and private key are a variable and a secret of the environment `gora`, whose deployment
branches are `main` alone; a workflow mints an installation token for one run with
`actions/create-github-app-token`. The rulesets `release-tags-creation` and
`state-tags-creation` let it alone create `v*` and `prod/*` tags, `gora-branches` lets it alone
create, update and delete `gora/**` branches, and `protect-release-tags` and
`protect-state-tags` let no one, the App included, update or delete a tag. The organization
permission "Members: read" is added with the first check of who may ask or approve.

*Amended 2026-11-15 (ADR-023 section 11):* until the signing adapter exists, the private key is
that secret and the workflow mints a token as above. Once it does, the key is held by a signer
that never releases it, the pipeline signs as the run's OIDC identity, and the token is made for
one operation, narrowed to the repositories and the permissions the job needs and revoked when
the job ends. Decided, not built (release-model section 13).

### Self-manifest

`release-manifest.yaml` (schema v0.1) lives at the repo root — GORA's own release
contract, managed by GORA's own engine.

*Amended 2026-10-09 (ADR-026 section 16):* GORA's own release files are those of any project:
`release-policy.yaml`, `artifacts/gora/artifact.yaml`, `.github/CODEOWNERS`, and the `state/` and
`rejections/` trees GORA writes. The pull request that adds them deletes `release-manifest.yaml`,
whose history stays in Git, and carries no entry over: the first state file is the first
promotion of `0.2.1-rc` into `dev`.

## Consequences

- GORA dogfoods its own contract: `cut-rc`/`promote` operate on GORA's real published
  digest, validating the entire release model — the M3 exit criterion.

  *Amended 2026-10-08 (correction, ADR-009):* the exit of Milestone 3 is restated in the model
  of ADR-024: `gora register` and the stage loop promote a version of GORA into `prod`.
- Two GitHub Actions workflows: the CI (lint/test) and `build.yml`, the build of a candidate
  (build → sign → push) on a push to `main`.

  *Amended 2026-10-08 (correction, ADR-022):* the build moves to a commit on `main`; see
  Amendments.
- Signed OCI artifacts require GHCR + OIDC permissions on the release job
  (`packages: write`, `id-token: write`), plus `syft` and `cosign` available in the
  workflow. Provenance is registry-native (BuildKit), so no `attestations: write`
  permission or GitHub attestations API is needed.

  *Amended 2026-10-08 (correction, ADR-018):* signed provenance uses GitHub artifact
  attestations; see Amendments.
- The `dev`-first environment model lets the promotion graph grow with real environments
  (AWS) instead of being retrofitted later.
- Manifest updates stay human/agent-initiated in M3; automation is a deliberate M4 step,
  preserving ADR-007. *Amended 2026-10-08 (ADR-023 sections 7 and 8):* every manifest change is
  a GORA pull request merged by the host's auto-merge; see "Digest flow".
- **ADR numbering:** this ADR takes 011; the planned Project Intelligence / ADR Sync ADR
  becomes ADR-020. *Amended 2026-10-08 (correction):* ADR-020 is reserved for it; it is not
  scheduled (the workflow catalog).

## Connectors (context, not scope)

GitHub and Slack are the first integration targets; Bitbucket and others follow later.
These are adapter concerns (ADR-006) and out of scope for the M3 self-release pipeline.

## Amendments

### 2026-10-02 — trust model decided in ADR-018

What this ADR built is a signed image with attached evidence; what it does not yet give is a
*verified* release. Corrections, decided in ADR-018:

- The BuildKit provenance described above is **not signed**: SLSA Build L1 at most. Signed
  provenance moves to GitHub artifact attestations (`actions/attest`) run from a reusable
  workflow, SLSA Build L3, stored in the registry (`push-to-registry`). The sentence "no
  platform-proprietary attestations API" is superseded: the attestation is a standard in-toto
  statement in the registry, and verification does not call the GitHub API.
- The SBOM format becomes **CycloneDX 1.6** (replacing SPDX), one per image.
- The verify step matches the signer by **exact identity**, not by regular expression.
- "Trustworthy from the first self-release" holds only once GORA verifies the evidence before
  `cut-rc` (ADR-018 section 4). Until then the image is signed, not verified.

### 2026-10-02 — the image is immutable at run time; a build only for a candidate

- The image's entrypoint is `uv run gora`, which synchronises the virtual environment every
  time the container starts (it installs the project on each start). A released artifact must
  not change itself at run time: the same digest must behave the same, offline, and with a
  read-only root filesystem (the usual Kubernetes setting). The entrypoint runs the CLI already
  installed in the image's virtual environment, with no sync and no network.
- The release workflow builds only for a release-candidate tag (`v<version>` with a
  pre-release part). A final version is never built; it is a retag of the verified candidate
  digest, performed by GORA after the final promotion pull request is merged (ADR-018
  section 7).

### 2026-10-03 — two platforms, built on native runners

ADR-021: the release image is one OCI image index for `linux/amd64` and `linux/arm64`. Each
platform is built and smoke-tested on its own native runner and pushed by digest; a final job
assembles the index, whose digest is the release identity. Signature, provenance and SBOM
cover the index and each platform manifest (ADR-018 section 2, amended). No build runs under
emulation, and a release image is built only by this workflow, never on a developer's machine.

### 2026-10-03 — the build follows `main`; GORA creates the tag

ADR-022 makes every merge to `main` that changes an artifact's inputs a candidate. The release
workflow will build on that commit, once, and GORA will register the candidate: compute the
version, create the annotated tag `vX.Y.Z-rc.N` on the source commit, and add the registry tag.
A tag will no longer start a build. Until registration exists, the operator pushes the rc tag
by hand and the tag starts the build; the tags pushed so far stay valid.

### 2026-10-08 — GORA's own stages; the final tag on entering `prod`

ADR-024 decides the versions and the order of promotion. GORA's stages are `dev`, `staging` and
`prod`, and GORA's release pipeline runs the version `prod` holds; a candidate's version is
`X.Y.Z-rc`, and the final tag `vX.Y.Z` is created when the version enters `prod`. The
hand-pushed tags are not candidates of the model; GORA's policy declares the
initial version `0.2.1`, which orders after them (ADR-024 section 9). The section "Digest
flow" also gains a pointer to ADR-019 section 2 and ADR-023: the manifest changes only through a
pull request, and registration replaces `cut-rc`.

*Amended 2026-10-22 (correction, ADR-024 section 9):* the initial version is written `0.2.1-rc`, as
ADR-024's amendment of 2026-10-16 says of this entry.

### 2026-10-08 — the ADR-005 stack, the Milestone 3 exit, ADR-020 reserved

A correction: ADR-005 names GitHub Actions and Docker, not cosign or GHCR; the exit of Milestone
3 is the one restated in ADR-009; ADR-020 is a reserved number, not a scheduled ADR.

### 2026-10-08 — accepted

The decision is accepted: the release model and the ADRs after it build on it. Its status was
Proposed.

### 2026-10-09 — the ADR-004 constraint reads without a release line

The Context names ADR-004's linear path per release line; ADR-024 removed release lines, and
ADR-004 holds linearity per artifact. A note in place says so.

### 2026-10-09 — GORA's own release files

ADR-026 decides the release files. For this ADR: "Self-manifest" reads as GORA's own release
repository of ADR-026 section 16; `release-manifest.yaml` is deleted, not converted.

### 2026-10-09 — provenance with `cosign`; any tool

ADR-027 makes GORA independent of the tool and the plan that make a signature. For this ADR:
GORA's own provenance and SBOM will be attested with `cosign` from a reusable release workflow,
since GitHub artifact attestations need Enterprise Cloud in a private repository; "moves to GitHub
artifact attestations" in the entry of 2026-10-02 reads accordingly.

### 2026-10-10 — the repository is public

The reason the entry of 2026-10-09 gives for `cosign`, that artifact attestations need
Enterprise Cloud in a private repository, no longer applies: the repository is public since
2026-10-10. `cosign` stays, since GORA depends on no host's tool or plan (ADR-027 section 7).

### 2026-10-10 — the `cut-rc` procedure ends with manifest v0.1

The pull request that adds GORA's release files removes `cut-rc` and `promote` (ADR-026 section
16), so the procedure under "Digest flow" has no commands. No version tag is pushed by hand any
more, since only GORA creates them (L10); registration and the stage loop replace it (ADR-023
section 2).

### 2026-10-11 — GORA's identity on GitHub exists

The maintainer built GORA's GitHub App, its environment and the rulesets that reserve tag
creation and `gora/*` branches to it; "Digest flow" names them. A push of a version tag, of a
state tag and of a `gora/*` branch from the maintainer's account was each refused on
2026-10-11; the pull request that records this carries the output.

### 2026-10-19 — the predicate GORA's workflow signs is `workflow/v1`

ADR-018 section 3, amended (D5), names one form of provenance. The note of 2026-10-10 under
*Signature* gains one: GORA's own provenance is that form, whichever tool writes it.

### 2026-10-20 — the release image carries git, from one Debian snapshot

GORA reads a repository's content with git (ADR-006, Git adapter), so the release image
carries it. The base stays the Docker Official Image `python` on Debian, by the digest of
its index, its tag naming the Debian release (`python:3.12-slim-trixie`): glibc, the wheels
`uv.lock` pins, both platforms, Debian's security process. Without the codename a digest
bump would move the image to the next Debian release unseen. Weighed on 2026-10-20 and not
taken: Docker Hardened Images (Python 3.12 and git on Debian 13, signed provenance, free
since 2025-12; its runtime has no shell and no apt, so git and its libraries would be
carried across stages; to be revisited), Chainguard (an exact 3.12 only on a paid plan),
distroless (no 3.12, no git), Alpine (musl: every wheel changes), and Python from
python-build-standalone on `debian` (its bundled libraries are patched outside Debian's
security process).

The packages come from one snapshot of the Debian archive, which replaces the base's sources:
`deployments/docker/debian.sources` names `snapshot.debian.org` for `trixie` and
`trixie-updates`, and for `trixie-security`, each at the import it was taken from, and
`deployments/docker/debian.lock` pins the SHA-256 of each Release file (`InRelease`) that
snapshot serves; both are inputs of the artifact (L8; *amended 2026-11-07:* they are not, since
the release image installs nothing, see the entry "the release image starts from the base, by
digest; the Debian files leave its inputs"). A time names the latest
import before it that the archive holds when it is asked, so a time in the future would name
another import later; and `snapshot.debian.org` serves every file by a redirect to its content address
(`/file/<sha1>`), so apt cannot tell an exact import from a time. The lock can: after
`apt-get update` the build compares the Release files apt fetched, their signatures checked,
with the lock, and any other set fails the build. A Release file holds the hashes of the
package indices, and they the hashes of the packages, which apt checks as it downloads them:
the base digest, the lock and `GIT_VERSION` fix every package the install brings, and the same
commit installs the same packages for as long as the base digest and the snapshot are served.
The build depends on `snapshot.debian.org` as it depends on PyPI for `uv.lock`. `apt-get
update` fails on any error, so a snapshot that is unreachable, or reachable in part, fails the
build, which never falls back to the live archive; the build refuses any other apt source. A
snapshot's Release files are past their `Valid-Until` by design, so that date is not checked;
their signatures are, with the base's Debian keyring. `GIT_VERSION` asserts the version the
snapshot holds, and `make image-smoke` checks the installed package and `git --version` against
it, read-only and offline (TESTING rule 3).

Freshness is decided here and not built (release-model section 13); until it is, the
snapshot, its lock and `GIT_VERSION` move by hand, together, in one pull request.

*Amended 2026-11-09:* the snapshot governs every Debian package of the base, not git's closure
alone: the build upgrades what the `python` image carries to the snapshot's versions and checks
that nothing is left to upgrade, kept back or at a version the snapshot does not serve (the
entry "the base takes Debian and Python security updates"). A Debian security update is taken
when the snapshot moves; Python's, when the `python` digest and `PYTHON_VERSION` move with it.

*Amended 2026-11-05:* the build that depends on `snapshot.debian.org`, and on Docker Hub for
the `python` base, is the build of GORA's own base image, below, which a person runs when the
base must change. The release image starts from that image once the pull request that says so
is merged; until then it installs git as this entry describes.

*Amended 2026-11-07:* the release image starts from that image, so it installs nothing; this
entry now describes how the base is built. The snapshot, its lock and `GIT_VERSION` move
together in the base's pull request, and a person then runs `base.yml` and moves the digest.

- **The image scan.** Grype scans the release image of every pull request and fails on a
  vulnerability that has a fix and is of high or critical severity. An exception names the
  vulnerability, the package, the reason and the date it expires, and a test fails on one
  past that date: Grype's ignore rules carry no date. A scheduled run scans `main` and the
  latest release. GitHub notifies the user who last changed a scheduled workflow's cron
  schedule, and disables a public repository's scheduled workflows after 60 days without
  activity; the pull request that builds the scan says how each is met. The same tool
  scans `uv.lock`. Trivy was weighed: its ignore file with an expiry date is experimental,
  and its releases and actions were compromised in March 2026 (CVE-2026-33634); syft, which
  writes GORA's SBOM, and Grype come from one vendor, and Grype reads that SBOM.
  *Amended 2026-11-07:* the scan of a pull request runs with no network, from GORA's own
  scanner image, which carries the database; see the entry "the image scan runs from GORA's
  own scanner image, with its database in it". The scheduled run scans with the newest
  database, as a warning and not as a gate.
  *Amended 2026-11-13:* the scan of the release image is built, for every pull request and for
  the release (the entry "the image scan is wired", below); the scan of `uv.lock` and the
  scheduled run are not.
- **The updater.** A weekly workflow runs apt in the pinned base against the archive's
  latest imports, reads the candidate git, and opens one pull request that moves both
  imports, the lock and `GIT_VERSION` together; apt checks the signatures, as the build
  does. A pull
  request opened with a workflow's `GITHUB_TOKEN` starts no workflow, so it runs as a second
  App, `gora-updater` (contents and pull requests, this repository only), never
  `gora-release`, which bypasses the creation rulesets. The pins of cosign, syft, buildx and
  crane are not its business.

### 2026-10-22 — `0.2.1-rc` in the entry of 2026-10-08

A correction. ADR-024's amendment of 2026-10-16 says that "`0.2.1`" in this ADR's entry of
2026-10-08 reads `0.2.1-rc`, the form of `initialVersion` and of GORA's declaration; this ADR
had no note saying so. A note in place says so.

### 2026-11-05 — GORA's own base image, built from the same snapshot, rarely

**Why.** Every input of the release image is pinned by hash, so trust is done; availability is
not. Each build fetched from four services: Docker Hub (the `python` base), snapshot.debian.org
(git and the packages it depends on), PyPI (`uv.lock`) and GHCR (uv). On 2026-11-04 and
2026-11-05 snapshot.debian.org answered `503 first byte timeout`, `503 Backend fetch failed`
and `504 Gateway Timeout`, and every image build failed, on `main` after four merges. The
entry of 2026-10-20 said the build depends on the snapshot as it depends on PyPI; it does, and
a release image that can be built only when a third party answers is not one GORA can rebuild
on demand.

**Decision.** GORA keeps a base image of its own: Debian, Python and git, and nothing of GORA.
`deployments/docker/base.Dockerfile` starts from the same `python:3.12-slim-trixie` digest
the release Dockerfile pins, checks `PYTHON_VERSION` as the release Dockerfile does, and
installs `git=$GIT_VERSION` from the snapshot `debian.sources` names, checked against
`debian.lock`: the same steps and the same checks, moved, not rewritten. The image carries
`org.opencontainers.image.source` and the two snapshot ids it was built from. Apt retries a
failed download ten times (`Acquire::Retries=10`) and times out an HTTP or HTTPS connection
after 60 seconds (`Acquire::http::Timeout`, `Acquire::https::Timeout`), in this Dockerfile and
nowhere else: the base is built rarely, and the release image is built on every change.
*Amended 2026-11-07:* the release Dockerfile no longer pins that digest or checks
`PYTHON_VERSION`: it starts from the base, which declares both.
*Amended 2026-11-09:* `PYTHON_VERSION` and `GIT_VERSION` are what the next build of the base must
contain, checked by that build and by its smoke; what the release image ships is declared by the
release Dockerfile (the entry "the release Dockerfile declares the Python and the git it
ships").

*Amended 2026-11-09:* between the lock check and the install of git, the build runs `apt-get
upgrade`, and after the install it fails if apt would still upgrade or keep back a package, or
finds one at a version the snapshot does not serve, so that the snapshot governs every Debian
package of the base (the entry "the base takes Debian and Python security updates").

*Amended 2026-11-13:* the base holds no installed Python distribution either: the build removes
the pip the `python` image ships and fails on any distribution left, and the smoke lists none
(the entry "the base's interpreter carries no installed distribution").

**Where it lives.** `ghcr.io/gora-tools/gora-base`, as one image index for linux/amd64 and
linux/arm64, whose digest is its identity. Nothing names it by tag: the only tag is
`run-<run id>-<attempt>`, which a registry needs to keep an index and no one reads.

**Who rebuilds it.** A person, by starting `.github/workflows/base.yml` on `main`, when the
`python` digest, the snapshot or `GIT_VERSION` moves. The workflow refuses any other ref, and
no event starts it. It builds each platform on its native runner, with no cache and
BuildKit provenance (`mode=max`), as the release image is built; smokes each platform (the
interpreter is `PYTHON_VERSION`, `/usr/bin/git` belongs to the package `git=$GIT_VERSION`, and
`git --version` prints its upstream version) in a registry on the runner; and only then does
one job, the only one that may write packages, move those images, unchanged, to GHCR by
digest and assemble the index. It prints the index digest as its result. `GITHUB_TOKEN`
pushes it; no GitHub App is involved. If an anonymous pull of the digest is refused, a person
makes the package public, and a person puts the digest in the release Dockerfile. An updater
that runs the workflow and moves the digest is not built.

**What is in force.** `tests/unit/test_build_pins.py` holds `base.Dockerfile` to the checks the
release Dockerfile has (pinned by digest; one exact git by one `apt-get`, from the sources and
under the lock), to the apt retries and timeouts above, to a scope of Debian, Python and git,
and, until the release image starts from it, to the same `PYTHON_VERSION`, `GIT_VERSION` and
`python` digest as the release Dockerfile; and holds `base.yml` to a trigger that is
`workflow_dispatch` alone, a first job that exits 1 unless the ref is `refs/heads/main` and
that every other job waits for, a write permission for the publishing job alone, and pushes
by digest. Each job of `base.yml` has a `timeout-minutes`, as the release workflow's jobs
have (TESTING rule 8; *amended 2026-11-13:* held by `tests/unit/test_limits.py`, which replaces
the records of the callers' runs that a tool kept, retired with its data, ADR-021). The release
image does not yet start from the base; the pull request that makes it so removes the
declarations and the `apt-get` from the release Dockerfile, and with them the agreement test.

*Amended 2026-11-07:* that pull request is the entry "the release image starts from the base, by
digest; the Debian files leave its inputs". The agreement test is gone with the declarations it
compared.

*Amended 2026-11-09:* it also holds the order of the apt step: the upgrade, which installs no new
package, after the lock check and before the install of git, and the check after it that
nothing is left to upgrade, kept back or at a version the snapshot does not serve (the entry
"the base takes Debian and Python security updates" says what is held of each).

*Amended 2026-11-07 (the scanner entry below):* the workflow is no longer `base.yml` alone.
`base.yml` is a caller of the reusable workflow `own-image.yml`, which builds the base image
and the scanner image alike; `base.yml` holds the trigger (`workflow_dispatch` alone), its
concurrency group and the call, and `own-image.yml` holds the guard, the build, the smoke and
the push. The statements above about `base.yml` hold of the pair: the trigger of the caller,
the guard, the permissions, the push by digest and the limits of the jobs of the reusable
workflow. The jobs of `own-image.yml` have a `timeout-minutes`, as the release workflow's jobs
have; the callers' jobs have none, which GitHub does not allow on a job that calls a reusable
workflow (*amended 2026-11-13:* the records kept for them are retired, ADR-021).

The main-only guard is a step of `own-image.yml` (before 2026-11-07, of `base.yml`), which
reads the ref of the caller's run, so a writer can run a changed copy of the workflow from a
branch: it holds against a mistake, not against a writer. The release image
names a base only by a digest that a reviewed pull request moves. The proof that a base was
built from `main` is its signature, decided with the builder's reusable workflow `build.yml`
and not built (release-model section 13).

### 2026-11-07 — the release image starts from the base, by digest; the Debian files leave its inputs

**Decision.** The build stage and the runtime stage of `deployments/docker/Dockerfile` both
start `FROM ghcr.io/gora-tools/gora-base@sha256:<digest>`, the index `base.yml` printed. The uv
stage stays as it is. No Docker Hub image and no package install remain in the release
Dockerfile, so a build of the release image reaches GHCR and PyPI and nothing else.

**One declaration per fact.** `PYTHON_VERSION`, `GIT_VERSION` and the Debian files
(`debian.sources`, `debian.lock`) are declared in `base.Dockerfile` alone.
`scripts/gate/versions.sh` reads the Python there and the uv in the release Dockerfile; the
Makefile reads `GIT_VERSION` there. `make image-smoke` still checks the git package and the
interpreter in the release image, so a base that does not hold what `base.Dockerfile`
declares fails the smoke test.
*Amended 2026-11-09:* the release Dockerfile also declares what the image ships of the base it
names, beside the digest: `BASE_PYTHON_VERSION` and `BASE_GIT_VERSION`. `versions.sh`, the
Makefile and the smoke test read those; the base's `PYTHON_VERSION` and `GIT_VERSION` are for
the build of the base (the entry "the release Dockerfile declares the Python and the git it
ships").

**The artifact's inputs (L8).** `artifacts/gora/artifact.yaml` no longer lists `debian.sources`
and `debian.lock`: nothing of the release image's build reads them. What the image is built
from is the base, and the digest that names it is a line of `deployments/docker/Dockerfile`,
an input: moving the digest is a change of an input and makes a candidate; rebuilding the base
changes none until the digest moves. `artifacts/gora/artifact.yaml` is a release file, never
an input (L8): editing its list makes no candidate, and no law changes.

**Who moves the base.** Dependabot keeps proposing the digest of `python:3.12-slim-trixie` in
`base.Dockerfile`, and does not touch the base reference, which has a digest and no tag. A base
bump is applied by a person running `base.yml` on `main` and moving the digest in the release
Dockerfile in a pull request. An updater that does both is not built.

**What is in force.** `tests/unit/test_build_pins.py` holds that the release Dockerfile has no
FROM but the uv stage and `ghcr.io/gora-tools/gora-base@sha256:<64 hex>`, runs no apt or
dpkg, and declares neither the Python, the git nor a Debian file; that `base.Dockerfile` is
the only Dockerfile with an apt step; that `versions.sh` takes the Python from the base and
reads none from the release Dockerfile; and that Dependabot ignores the base reference. The
agreement test of the entry of 2026-11-05 is removed with what it compared.
*Amended 2026-11-09:* `versions.sh` takes the Python from the release Dockerfile's
`BASE_PYTHON_VERSION` and reads none from `base.Dockerfile`; the release Dockerfile still
declares neither the base's `PYTHON_VERSION` nor its `GIT_VERSION`.

### 2026-11-07 — the image scan runs from GORA's own scanner image, with its database in it

**Why.** The entry of 2026-10-20 decides that Grype scans the release image of every pull
request and fails on a fixable high or critical vulnerability. Grype downloads its
vulnerability database on every run by default. Each build would then depend on Anchore's
distribution service, and the verdict on a pull request would change from one day to the next
for the same commit: a fix published upstream overnight would turn every open pull request red,
related to the image or not.

**Decision.** The database is a pinned input of the gate, as the base image is an input of the
build.

- **The scanner is GORA's own image,** `ghcr.io/gora-tools/gora-scanner`: Grype's image, by the
  digest of its index, and the database downloaded when GORA's image is built, whose checksum
  Grype checks against the one its listing publishes. One digest pins the tool and the data
  that were tested together, which matters because the database schema is tied to the Grype
  version.
- **A person builds it, from `main` only,** with the workflow that builds the base image, and
  it is pushed to GHCR by digest. It is a build input: it changes no byte of the release image,
  so L8 does not apply. A gate names it by digest.
- **A pull request is scanned with no network.** Grype's database update, its database age
  check and its check for a newer Grype are off in the image. Freshness is not a property of a
  pull request but of the digest, which a pull request moves, by hand until the updater
  exists. New findings appear in the pull request that moves the digest, beside their fix or
  an exception, and in no other.
- **A scheduled run scans with the newest database,** as an early warning and not as a gate.
- **Weighed and not taken.** The live database, failing closed: each build depends on Anchore,
  and a pull request goes red for a reason unrelated to its change. The database archive
  pinned apart from the tool: two pins that can drift, where the schema is tied to the Grype
  version. A scan of each pull request against `main` that fails only on what is new: two scans,
  and the database still live.

**Grounds.** Anchore's documentation lists the settings that make this possible: the database
update (`db.auto-update`), its age check (`db.validate-age`, "ensure db build is no older than
the max-allowed-built-age") and the address it downloads from (`db.update-url`), at
<https://oss.anchore.com/docs/reference/grype/configuration/>; the guide says to set
`db.validate-age: false` to disable the age validation
(<https://oss.anchore.com/docs/guides/vulnerability/database/>). The pinned Grype's own
`grype config` prints the same settings with their environment variables, and `grype db`
lists `import` among its commands (measured at v0.121.2). A scanner's database hosted on GHCR
has failed CI broadly before: in October 2024 the Trivy database hit GHCR's rate limits, and a
Trivy maintainer wrote that "currently, the only ways are to use [ECR Public] ... or self-host
DBs on another registry"
(<https://github.com/aquasecurity/trivy/discussions/7668>, 2024-10-08). OSV-Scanner separates
the scan of a pull request from the scheduled one: the first "will only report new
vulnerabilities introduced through the pull request", the second "will scan your project on a
set schedule and report all known vulnerabilities"
(<https://google.github.io/osv-scanner/github-action/>).

**The image** (`deployments/docker/scanner.Dockerfile`).

- It starts from Grype's image, `ghcr.io/anchore/grype:v0.121.2`, by the digest of its index.
  Anchore publishes the same index, with the same digest, on GHCR and on Docker Hub (measured
  2026-11-07), for linux/amd64, linux/arm64, linux/ppc64le and linux/s390x. GHCR is the
  one taken: the same bytes, and GHCR is the registry the build already reaches for GORA's
  own images and for uv, so the scanner's build reaches no registry more. Both platforms GORA
  builds are in the index.
- The base is built from scratch (Grype and its CA certificates, no shell), so the database is
  downloaded by `RUN ["/grype", "db", "update"]` into `/grype-db` (`GRYPE_DB_CACHE_DIR`), and
  the next step, `grype db status`, fails the build unless what is installed is valid.
- The environment turns off `GRYPE_DB_AUTO_UPDATE` ("check for database updates on
  execution"), `GRYPE_DB_VALIDATE_AGE` ("ensure db build is no older than the
  max-allowed-built-age") and `GRYPE_CHECK_FOR_APP_UPDATE` ("enable/disable checking for
  application updates on startup"), each quoted from `grype config` at the pinned version. The
  check of the database against its hash on each start (`GRYPE_DB_VALIDATE_BY_HASH_ON_START`)
  stays on.
- The fix filter applies before the fail threshold: at the pinned version, a package with an
  unfixed critical finding exits 2 with `--fail-on high`, and exits 0 with `--only-fixed
  --fail-on high` (measured on `libc6`, with no network). A finding with no fix therefore does
  not fail a pull request, which is the decision of the entry of 2026-10-20.
- `deployments/docker/scanner-data-sources.md` is copied into the image. It lists the data
  sources of the database as Anchore's page lists them
  (<https://oss.anchore.com/docs/reference/grype/data-sources/>). Neither that page nor the
  guide states a licence for any source or for the database, so the file gives each source's
  terms only where a page of the source itself was read: GitHub Security Advisories are
  CC-BY 4.0 (the advisory database's README). For the Debian Security Tracker its page says
  only that the data is publicly available, and NVD's pages returned no text when read; both,
  and every other source, are "not found", and none is stated from memory. Whether the GHCR
  package is public is a person's decision after the first run. *Amended 2026-11-13:* the
  person made it public on 2026-11-08; the grounds are in the entry "the image scan is wired".
- The image's source is a label; its revision is the annotation the workflow sets, as for the
  base.

**The workflow.** One reusable workflow, `.github/workflows/own-image.yml`, builds GORA's own
images. `base.yml` and `scanner.yml` are its callers: `workflow_dispatch` alone, a concurrency
group each, the permissions the called jobs need, and one call that passes the Dockerfile, the
GHCR repository and the kind of image (`base` or `scanner`), which selects the smoke. The guard,
the native builds without a cache, BuildKit provenance, the smoke in a registry on the runner,
the push by digest, `packages: write` in the publishing job alone and the one tag of the index
are those of the entry of 2026-11-05, unchanged. The smoke is `scripts/gate/own-image-smoke.sh`:
for the base, the checks the workflow held; for the scanner, with `--network none` and a
read-only root file system, the Grype version and the status of the database, the scan of a
package with a known fixed vulnerability (`pkg:pypi/certifi@2026.6.17`, GHSA-6q48-6c7w-9gw2,
fixed in 2026.10.18), which must exit 2 and report it, and of its fixed version, which must
exit 0.

**What is in force.** `tests/unit/test_build_pins.py` holds `scanner.Dockerfile` to one base by
tag and digest, the download and the status check, the database's directory, and the three
settings that keep it offline; holds both callers to a `workflow_dispatch` that is the only
trigger, a group of their own and one call with its inputs; holds the reusable workflow to the
statements of the entry of 2026-11-05; and runs the smoke script against a stand-in for docker
to show that each of its checks can fail. `scanner.Dockerfile` and its data-sources file are
gate-defining (ADR-016, rule 7). The limits of the called jobs are the `timeout-minutes` of
`own-image.yml`'s jobs, which `tests/unit/test_limits.py` requires of every job that does not
call a reusable workflow; each is at least 10x the slowest run its pull request shows
(TESTING rule 8). *Amended 2026-11-13:* this replaces the records of the callers' runs that a
tool kept, with its table of runs and its mapping of a called job shown as
`<caller job> / <called job>` to the reusable workflow's job; the tool and its data are
retired (ADR-021, the entry of 2026-11-13).

**Not built.** The scan of the release image and of `uv.lock`, the scheduled run, and the
updater that runs `scanner.yml` and moves the digest (release-model section 13). No gate names
the scanner image yet. *Amended 2026-11-13:* the scan of the release image is built and a gate
names the scanner image (the entry "the image scan is wired"); the scan of `uv.lock`, the
scheduled run and the updater are not.

### 2026-11-09 — the release Dockerfile declares the Python and the git it ships

**Finding.** The entry "the release image starts from the base, by digest; the Debian files
leave its inputs" had one declaration serve two facts that change at different times. `PYTHON_VERSION` and `GIT_VERSION` in `base.Dockerfile` say what the next build
of the base must contain. `scripts/gate/versions.sh` (the Python CI installs), `make
image-smoke` and the `test` job read the same lines as what the release image ships, which is a
property of the base digest the release Dockerfile names. The base is built from `main` only,
after its pull request merges, and the release Dockerfile moves to the new digest in the pull
request after that. A pull request that moved Python in the base (3.12.15 to 3.12.16) could
therefore never be green: its `image` check, on both platforms, failed with `image-smoke:
Python 3.12.15, not Python 3.12.16`, since the release image still shipped the old base while
the checks already expected the new one. Every security update to the base would meet the same
deadlock.

**Decision.** Each fact is declared beside the artifact that delivers it, and checked by the
build that produces it.

- `base.Dockerfile` keeps `PYTHON_VERSION` and `GIT_VERSION`: what the build of the base must
  contain, checked by that build and by the base's smoke, as before.
- The release Dockerfile declares what the release image ships, beside the base digest it
  starts from, in its runtime stage: `ARG BASE_PYTHON_VERSION` and `ARG BASE_GIT_VERSION`,
  carried by the labels `tools.gora.python-version` and `tools.gora.git-version`, so that the
  declarations are part of the image. `scripts/gate/versions.sh` gives CI its exact Python from
  the first; `make image-smoke` compares the release image's interpreter and git package with
  them.
- In steady state the two pairs are equal. They differ only between the pull request that
  moves `base.Dockerfile` and the pull request that moves the release Dockerfile to the new
  digest; that second pull request moves the digest and both `BASE_*` values together, and
  `image-smoke` holds them to what the base carries. No test holds the two pairs equal: that
  would bring the deadlock back.

**What is in force.** `tests/unit/test_build_pins.py` holds that the release Dockerfile declares
each `BASE_*` once, in its runtime stage, as one exact version, and labels the image with both;
that `versions.sh` reads the Python there and not from `base.Dockerfile` (a base beside it at
another patch does not change its answer); and that the Makefile reads the git there and names
`base.Dockerfile` in comments only.

### 2026-11-09 — the base takes Debian and Python security updates

**Finding.** GORA's pinned scanner, offline, on the release image of `main` (linux/arm64),
reported on 2026-11-08 these findings that have a fix, all from the base:

| Package | Installed | Fixed in | Vulnerability | Severity |
| --- | --- | --- | --- | --- |
| libbrotli1 | 1.1.0-2+b7 | 1.1.0-2+deb13u1 | CVE-2026-111497 (KEV) | Critical |
| python (binary) | 3.12.15 | 3.12.16 | CVE-2026-115557 | Critical |
| apt, libapt-pkg7.0 | 3.0.3 | 3.0.4 | CVE-2026-109518 | High |
| zlib1g | 1:1.3.dfsg+really1.3.1-1+b1 | 1:1.3.dfsg+really1.3.1-1+deb13u1 | CVE-2026-76844, CVE-2026-85091 | High |

Moving the snapshot alone would not have fixed them. `base.Dockerfile` installed git from the
snapshot and nothing else; every other Debian package of the base was the one the `python` image
had been built with (apt, zlib1g and the rest). Moving the snapshot changed only git's closure,
and a security update to a package the `python` image already carried reached the base only when
Docker rebuilt that image and its digest moved. The header of `base.Dockerfile` said that no
security update is taken until the snapshot is moved, which reads as if moving it took them; it
did not. Python is built by Docker, not by Debian: its fix comes only with a `python` digest whose
interpreter is the fixed patch.

**Decision.** The snapshot governs every Debian package of the base, not only git's. After
`apt-get update` and the lock check, the build upgrades what the `python` image carries to the
snapshot's versions (`apt-get upgrade`, which installs no new package), then installs git, and
then checks three things, each of which fails the build and names the packages: that a simulated
upgrade lists none, that it keeps none back, and that no installed package is at a version that
no configured source serves (`apt list --installed` marks it `local`). The simulated upgrade
proves only that no package is older than the snapshot's: a package the `python` image carries at
a version the snapshot does not serve, newer or not in Debian, passes it. With the third check
every installed Debian package of the base is at the version the snapshot serves. With the base
digest and the lock fixed, the result is the same for the same commit, as the install of git
already is. Python's patch moves with the `python` digest and `PYTHON_VERSION`, as before: the
release image and CI take it when the pull request that moves the release Dockerfile to the new
base digest moves `BASE_PYTHON_VERSION` with it. Moving the snapshot and the `python` digest
together, in one pull request, is how the base takes security updates. The updater of the entry
of 2026-10-20 will do that when it is built; until then a person does.

**Consequence.** The snapshot must be at least as new as the `python` image the base starts
from. An older one fails the build at the third check: that is how the snapshot and the `python`
digest are held together.

A pull request that moves the base is accepted when a local build of `base.Dockerfile` passes the
base's smoke (`scripts/gate/own-image-smoke.sh base`) and the image, scanned offline by GORA's
scanner image with `--only-fixed --fail-on high`, exits 0. No gate runs that scan yet (release-model
section 13). *Amended 2026-11-13:* every pull request runs it, as `make image-scan`.

**Weighed on 2026-11-09 and not taken.**

- *apko on Wolfi*, a declarative, minimal, reproducible image built from locked packages
  ([apko](https://www.chainguard.dev/docs/open-source/build-tools/apko/getting-started-with-apko)).
  Public Wolfi removes non-latest package versions after 12 months and has announced 3
  ([Chainguard support article, 2025](https://support.chainguard.dev/hc/en-us/articles/40115247885211-Chainguard-will-introduce-a-policy-to-remove-older-versions-of-Wolfi-packages);
  [package model](https://edu.chainguard.dev/chainguard/chainguard-images/features/packages/package-model/)).
  The same commit could then not rebuild its base for long, and the base would follow one
  company's policy; snapshot.debian.org keeps every import.
- *Docker Hardened Images, Python on Debian 13*, Docker's minimal runtime with no shell. Adding git
  to the runtime needs the paid customization
  ([DHI customization](https://docs.docker.com/dhi/how-to/customize/)).
- *Ubuntu chisel.* Slices for `python3.12` and `git` are not known to exist
  ([chisel-releases](https://ubuntu.com/chisel/docs/latest/reference/chisel-releases/)), and
  Ubuntu's Python is versioned by its backports.
- *Copying Python, git and their libraries by hand into an empty final stage.* The dependencies
  are tracked by hand.

The runtime therefore keeps Debian's userland (a shell, apt, dpkg), now governed by the snapshot
and scanned. A runtime without them is revisited when one of the paths above changes: a Debian
declarative builder, a retention the rebuild can rely on, or git in a free minimal runtime.

**What is in force.** `tests/unit/test_build_pins.py` holds the apt step of `base.Dockerfile`:
update, the lock check, the upgrade, the install of git alone, the check, and the removal of the
lists, in that order and in one `RUN`. The upgrade is held by an allow-list: `apt-get upgrade`
with `--yes`, `--no-install-recommends` and the install's `-o Acquire::` retries and timeouts,
and nothing else; any other word fails, and `dist-upgrade`, `full-upgrade`, `--with-new-pkgs`
and `-o APT::Get::Upgrade-Allow-New=true` each have a defect case. The check is held for all
three detections, the `Inst ` lines of the simulated upgrade, its kept-back heading and the
packages `apt list --installed` marks `local`, each with a defect case in which it is removed.
What the tests do not hold is what apt prints: that an unserved package is marked `local` is
shown by building the base with a snapshot older than the `python` image, which fails the
build.

### 2026-11-13 — the base's interpreter carries no installed distribution

**Finding.** GORA's pinned scanner, offline, on the release image built from the base
`8cc5ca87…` (measured for the pull request that moved the release image to it, 2026-11-11)
reported 14 findings, none Critical or High: 6 of them in pip 25.0.1, the other 8 in the
interpreter. The `python` image ships pip, which its `ensurepip` installs under `/usr/local`, and
it is the only installed distribution of that base's interpreter (listed on linux/arm64,
2026-11-13). Nothing of GORA runs it: the release image's build stage installs GORA's packages
with uv into `/app/.venv`, whose interpreter does not see the base's site-packages. pip was noise
in every scan and SBOM of the release image.

**Decision.** The base's interpreter carries no installed Python distribution. GORA's Python
packages come only from `uv.lock`, into `/app/.venv`, in the release image. After it checks
`PYTHON_VERSION`, the build of the base runs `python -m pip uninstall --yes
--root-user-action=ignore pip` and fails, naming what it found, if `importlib.metadata` still
lists a distribution; the option is pip's own and quiets its warning about running as root. The
stdlib stays whole: `ensurepip` and its bundled wheel are part of the interpreter, not an
installed package. The release image lost pip when its `FROM` lines moved to the digest of a base
rebuilt so (the entry of 2026-11-05), in the pull request that added the step of `make
image-smoke` below.

**What is in force.** The base's smoke prints `smoke: installed distributions: none` and fails
on any name. `tests/unit/test_build_pins.py` holds the uninstall as one exact command, the only
use of pip the base has, and the check after it, and refuses a base without either; each has a
defect case in which it is removed, and `RUN pip install uv` is still found. `make image-smoke`
runs the release image's base interpreter (`/usr/local/bin/python`, not the venv's), prints
`image-smoke: distributions of the base interpreter: none`, or the names, and fails on any; CI
runs it on both platforms. A base that still had pip fails it, which `make docker-smoke` on a
commit with the step and the old digest shows.

### 2026-11-13 — the image scan is wired

**Finding.** The entry of 2026-11-07 gave the scan its scanner and left the scan unbuilt. GORA's
pinned scanner (`ghcr.io/gora-tools/gora-scanner@sha256:28c40a41…`, Grype 0.121.3), offline, on
the release image of `main` at #162 (linux/arm64, 2026-11-13), exits 0 with `--only-fixed
--fail-on high`: 8 findings, 6 Medium, 1 Low and 1 Negligible, none High or Critical, all in
the `python` binary (3.12.16), none in a package of `uv.lock`. The same bytes gave the same
findings read from an OCI archive file, from an OCI layout directory and from standard input.

**Decision.** The scan is a gate, and the rules of the entry of 2026-10-20 hold as built.

- **Where it runs.** `make image-scan` runs in `.github/actions/build-image`, after the smoke:
  every pull request and the release workflow scan the image of each platform, on its native
  runner, before the candidate is signed, attested or assembled (in the release the platform
  image is pushed to GHCR by digest first, as for the smoke). No job and no workflow is new. The
  same target runs in `make docker-smoke` after `image-smoke`, so the rehearsal is the release
  path and `make red-first CHECK=docker-smoke` proves the scan red with no change to
  `red-first.sh`.
- **The rule.** The scan fails on a vulnerability that has a fix and is of high or critical
  severity (`--only-fixed --fail-on high`). A vulnerability without a fix, or below high, is
  printed and does not fail.
- **The input.** One kind of file: the image as an OCI layout. The build action saves the pushed
  image once, with crane, as the layout CI's assemble job pushes on, and the scan reads that
  one; a local run takes `docker save` of the image in the daemon, which writes the same layout
  (measured on colima's containerd store). The scan is a function of the commit: the image's
  bytes, the scanner's digest and the exceptions file.
- **Offline, and never through a host path or the Docker socket.** The scanner container has no
  network, a read-only root file system and a tmpfs at `/tmp`, and reads a Docker volume mounted
  read-only. A bind mount depends on what the daemon's machine shares with the host (colima
  shares `$HOME`, not `$TMPDIR`, where `red-first.sh` exports) and mounts empty, silently,
  what it cannot see; the repository's gates stream to a container's standard input instead
  (`git archive`, `docker build -`). The scanner reads the layout from standard input, as an
  archive (measured: same findings), but its configuration, the exceptions file, takes a path,
  and none reaches a container with a read-only root by other means: Grype's `ignore` is a list
  of maps and its environment variable splits at the comma (measured: `'ignore[0]' expected a
  map or struct, got "string"`), and `docker cp` into a created container is refused (`container
  rootfs is marked read-only`). So the volume is filled through standard input, by a container of
  the pinned `linux-gate` image, offline and read-only: the layout as a tar stream, then the
  exceptions file. The volume has one fixed name; a scan that finds it present exits 2 naming the
  `docker volume rm` that clears it, and removes it when it ends, green or red.
- **The exceptions.** `scripts/gate/scan-exceptions.yaml` is Grype's configuration, passed to
  the scanner as it is (measured at the pinned version: the extra keys are ignored, and the
  rule ignores the finding). Each entry has `vulnerability`, `package.name`, `reason` (one
  sentence) and `expires`, an ISO date, and no other key at any level; Grype ignores a key it
  does not know, so `tests/unit/test_scan_exceptions.py` refuses a misspelt one, an entry without
  `vulnerability` (it would ignore every advisory of its package), an expired entry and one that
  expires more than 90 days after the day the test runs (UTC). The scan itself refuses an
  expired entry (exit 2, naming it) before anything starts, so a run outside the suite honours
  the date; the scanner image has no shell, so that check is the host's. An entry holds through
  its own date. The file is empty, and an entry is written only on the maintainer's decision.
  The scan has no database age check (the entry of 2026-11-07): the only date that turns a pull
  request red is an exception's.
- **The limit.** `SCAN_TIMEOUT`, held by TESTING rule 8 like the others, for the whole scan:
  `make image-scan` runs `image-scan.sh` under `bounded.sh`, so `docker save`, the volume, the
  staging container and the scanner end at one limit. The scanner image is built from scratch
  and has no `timeout(1)`, and adding a binary would rebuild it and move its digest, so both
  containers run with `run-container.sh --outer-bound`: no limit inside, the `bounded.sh` run
  they are in is their limit, and the script removes the container on TERM. A `make` killed
  with `-9` can leave a container running, until the next gate run refuses on the label and
  names the `docker rm -f`.
- **The package is public.** The person made `ghcr.io/gora-tools/gora-scanner` public on
  2026-11-08. GitHub Security Advisories are CC-BY 4.0, and the attribution travels in the
  image (`scanner-data-sources.md`); the Debian Security Tracker's data is public; Anchore
  publishes the combined database openly.

**What is in force.** `tests/unit/test_image_scan.py` runs `image-scan.sh` against a stand-in for
docker: the scanner's flags (no network, read-only, tmpfs, the volume read-only, the rule, the
configuration), that no host path or socket is ever mounted, the container that fills the volume,
the stream, the removal of the volume whatever the verdict, a leftover volume, a wrong call, and
every refusal on an exception's date. `tests/unit/test_bounded.py` holds `--outer-bound` (no
`--entrypoint`, the container removed on TERM) and `--stdin`.
`tests/unit/test_build_pins.py` holds the scanner's stage as a digest. `scripts/gate/` is
gate-defining by its prefix (ADR-016 rule 7, `test_gate_change.py`), the exceptions file with it,
and Dependabot ignores `ghcr.io/gora-tools/gora-scanner`: only a person moves the digest, after
running `scanner.yml`.

**Not built.** The scan of `uv.lock`, the scheduled run and the updater that runs
`scanner.yml` and moves the digest (release-model section 13).

### 2026-11-15 — GORA's App key moves to a signer, and the job's token is narrowed

ADR-023 section 11 decides that GORA's signing keys are held by a signer that never releases
them, and that an installation token is made for one operation, narrowed and revoked. Decided,
not built. For this ADR: the note of 2026-10-11 in "Digest flow and automation boundary" says
that the App's private key is a secret of the environment `gora` and that a workflow mints a
token for one run; both hold until the signing adapter exists, and a note in place says what
follows it.

### 2026-11-26 — build.yml builds and signs the candidate

**Finding.** GORA had no build that GORA can verify. `release.yml` builds on a version tag that
nobody pushes any more (release-model L10), signs keyless with a pinned cosign, attests an SPDX
SBOM and leaves its provenance as BuildKit's own, unsigned; it is not a reusable workflow, so its
identity is the workflow that ran and its build cannot be Build L3 (ADR-018 section 2).
`release-policy.yaml` names the builder `https://github.com/gora-tools/gora/.github/workflows/
build.yml@refs/heads/main`, which did not exist. The job `changes` of `candidate.yml` answers, on
every push to `main`, which artifacts the commit is a candidate of, and nothing used the answer.

**Decision** (maintainer, 2026-11-26). A reusable workflow, `.github/workflows/build.yml`, builds
one candidate from the commit that ran it, signs it and attests it as ADR-018 section 2 and
ADR-021 section 3 ask: a signature on the index and on each platform manifest; provenance for each
platform manifest, from its build job, and for the index, from the job that assembles it; one
CycloneDX SBOM for each platform manifest. A second job of `candidate.yml`, `build`, calls it when
the answer of `changes` names `gora`, the order ADR-022 section 4 gives: ask, then build.

- **The tools come with their actions.** `sigstore/cosign-installer` installs the cosign release
  it carries and `anchore/sbom-action` runs the syft release it carries; both are pinned by commit
  and neither is given a version input, so Dependabot moves the tool with the action and there is
  no pin code. cosign v3 writes the new bundle format; where GHCR keeps it, as OCI 1.1 referrers
  or as the fallback tag, is open in ADR-018, "Consequences", and is read from the first live run,
  never assumed.

  *Amended 2026-11-27:* the first live run has happened, and GHCR keeps the bundles behind the
  fallback tag (the entry "the first live build, and the release package is public").
- **cosign writes in-toto Statement v0.1** for every predicate type (measured on cosign v3.1.5
  and read in its source), which GORA's form accepts (ADR-018, the entry of 2026-11-26). So
  `cosign attest --type slsaprovenance1` and `--type cyclonedx` are used as they are.
- **The predicate has one generator**, `.github/actions/provenance-predicate`: a composite action
  with `action.yml` and `predicate.py`, on the standard library of the runner's python3. It reads
  the run's OIDC token, decodes its payload and writes the `workflow/v1` predicate GORA reads
  (ADR-018 section 3), and refuses a predicate GORA's form would refuse. It is Python and not
  `bash` with `jq` because the gate image `linux-gate` has no `jq`, so a test that ran the script
  could not pass `make verify-linux`. It is an action and not a file under `scripts/gate/`, which
  is this repository's gates: a local path in a reusable workflow resolves in the caller's
  checkout, and when another repository calls `build.yml` every local reference becomes
  `gora-tools/gora/.github/actions/...@<sha>`, so the action carries its file. The token is never
  printed.
- **`build.yml` builds exactly `github.sha` and takes no ref input**, because the builder's
  certificate must carry the source commit (`.13`) and `refs/heads/main` (`.14`) that GORA checks
  (ADR-027 section 7, ADR-018 section 3). Its caller runs on `push` only: GORA's provenance form
  requires the event `push` and the ref `refs/heads/main` (L5), so a `workflow_dispatch` run would
  produce evidence GORA refuses. The job `build` of the caller has a concurrency group.
- **The build pushes by digest, and registration adds the registry tag.** The platform images are
  pushed by digest, and the index carries one tag, `run-<run id>-<attempt>`, a name of the run
  that no one reads, as `own-image.yml` does; the tool and the action that is reused need a tag,
  though a registry could keep an index by digest alone. No tag the build pushes names a version:
  `X.Y.Z-rc` is registration's, which `gora register` adds to the digest in the job `register`
  of `candidate.yml`, with the run's own token (ADR-022 section 14).
- **The merge of the change that adds it is its first live build, and that is the model.** Nothing
  is registered, so `gora changes` names `gora` for every first-parent commit after its
  declaration that changes more than release files (ADR-026 section 9). After the first
  registration a push that changes only `.github/` does not build, since the artifact's inputs do
  not differ from the newest registered candidate's (release-model L8).
- **The build job holds no GORA identity**: `id-token: write`, `packages: write` and
  `contents: read`, no environment, no secret of the repository, no `secrets:` passed by the
  caller. The one read of `secrets` is the login to GHCR, the run's own token, as `release.yml` and
  `own-image.yml` write it; the App's key stays in the job `changes` and nowhere else.
- **A skipped commit is accepted.** The group of the job `build` lets one run build while one
  waits, and GitHub drops an older waiting run when a newer one queues, so a commit pushed between
  two others may get no build. Before registration that costs nothing: a candidate is compared
  with the newest registered one, never with its parent, so the next commit carries what the
  skipped one changed (ADR-022 section 4).
- **A job `verify` is temporary.** It proves the first live run from the digests alone (the
  pipeline verifies its own artifact, TESTING rule 5) and uploads the verified evidence, the first
  real statement of GORA's own build. GORA's verification at registration replaces it, so it is not
  a second, standing verifier.

  *Amended 2026-11-27:* the job ran on the first live run and uploaded the artifact `evidence`; the
  fixture of that statement is committed (the entry "the first live build, and the release package
  is public").

**What is in force.** `tests/unit/test_build_workflow.py` reads `build.yml`, `candidate.yml`,
`release-policy.yaml` and the artifact's declaration and holds each statement above, each shown red
on a defect of its class; `tests/unit/test_provenance_predicate.py` runs the generator on a
synthetic token and holds the predicate to GORA's own reader, the token out of every stream and
file; `tests/unit/test_candidate.py` holds the job `build` as a call that holds no GORA identity
and the two jobs that ask as they were. `build.yml` cannot run in a pull request, which is neither
a push nor `main`: nothing of it has run, and the test of its file is all the proof until the
merge.

**Not built.** Registration, the version tag and the registry tag of a version; the removal of
`release.yml` and its pins of cosign and syft; GORA's own check of the SBOM and its verification
of this evidence; the fixture of the first live statement, which the next pull request commits from
the artifact the job `verify` uploads; the reusable workflow `attest.yml`. Open until the first
live run: where GHCR keeps what cosign v3 wrote.

*Amended 2026-11-27:* the fixture of the first live statement is committed, and where GHCR keeps
what cosign v3 wrote is measured (the entry "the first live build, and the release package is
public"); GORA's reading of it is not built.

*Amended 2026-11-27 (ADR-006, the Registry Adapter):* GORA reads what cosign v3 wrote: the
registry adapter reads each digest's bundles from the fallback tag. Verifying them is the
Sigstore adapter's, not built (ADR-005, the note of 2026-11-27).

### 2026-11-27 — the first live build, and the release package is public

**Finding.** The first live run of `build.yml` is run 46029301799, the push of b738174 (the merge
of #186). All seven jobs were green, and its job `verify` passed `cosign verify` and
`verify-attestation` on the index and on both platform manifests, with the exact identity
`https://github.com/gora-tools/gora/.github/workflows/build.yml@refs/heads/main`, the issuer, the
repository, the ref and the sha, and uploaded the artifact `evidence`. Measured on 2026-11-27 from
that run's log and artifact:

- the actions installed cosign v3.1.4 and syft v1.54.0, the release each carries;
- `cosign download attestation` returns Sigstore bundles v0.3
  (`application/vnd.dev.sigstore.bundle.v0.3+json`), each with its Fulcio certificate and one
  transparency-log entry; for each digest it returns the image's signature too, itself a DSSE
  statement (`predicateType` `https://sigstore.dev/cosign/sign/v1`, Statement v1);
- provenance and CycloneDX are in-toto Statement v0.1, subject `ghcr.io/gora-tools/gora`;
- the SBOMs are CycloneDX 1.7 (4788 and 4794 components), above the floor 1.6 (ADR-018, the entry
  of 2026-11-27);
- GORA's own `read_statement` accepts all three provenance statements, and `verify` gives the
  linux/amd64 one `SLSA_BUILD_LEVEL_3` with the fields its certificate carries;
- the package `ghcr.io/gora-tools/gora` refused an anonymous pull (UNAUTHORIZED): nobody, a
  project or GORA's registry adapter, could verify GORA's image without credentials.

**Decision.**

- **The second fixture.** The provenance bundle of the linux/amd64 platform manifest
  (`sha256:70287dfb8128158ace293fa9341af2b216a21193fe3215bbe289424ae61cb7f6`), byte for byte as
  `cosign download attestation` gave it, is `tests/fixtures/provenance/gora.sigstore.json`: the
  one provenance bundle of that digest, which passed `verify-attestation` in that run. It is
  TESTING rule 5's second fixture, held by `tests/unit/test_provenance_own_build.py`. It proves
  that a real statement of GORA's own build passes GORA's form and binding at Build L3, against
  certificate fields that are literals read with `openssl` from the bundle's certificate; GORA
  parses no X.509 and verifies no signature, and a test ties the fields to the bundle once the
  Sigstore adapter parses the certificate. One fixture, not three: the index's and the arm64 one's
  are the same producer and the same form.
- **The package is public.** The maintainer made `ghcr.io/gora-tools/gora` public on 2026-11-27,
  as a person made `ghcr.io/gora-tools/gora-scanner` public after its first run (the entry "the
  image scan is wired"). Anonymous verification is the point of the evidence: no consumer and no
  adapter of GORA should need a credential to read an image GORA promotes. It cannot be undone on
  GHCR. No token's scope is widened for it.
- **Where GHCR keeps the bundles**, measured anonymously on 2026-11-27 once the package was
  public: GHCR answers `404` to the OCI 1.1 referrers API
  (`/v2/gora-tools/gora/referrers/<digest>`) for the index and both manifests, and keeps each
  digest's bundles behind the referrers fallback tag `sha256-<digest>`, one for each of the three
  digests; `cosign tree` lists them as "artifacts via OCI referrer" (signature, provenance and,
  for the manifests, CycloneDX). GORA's reading of them, and the answer to ADR-018's open question
  in "Consequences", are left to the registry adapter, not built.

Two statements that the first live run makes history are left as they are: the header of
`build.yml` ("its first live run is the push that merges it") and the docstring of
`tests/unit/test_provenance_predicate.py`.

### 2026-11-27 — GORA reads the bundles from the fallback tag

The registry adapter (ADR-006) reads the bundles cosign v3 wrote from the referrers fallback tag,
where the entry "the first live build, and the release package is public" measured them. The note
in place after "Not built" says so; verifying them is not built.
