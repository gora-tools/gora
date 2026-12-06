# ADR-011: Self-Release Pipeline

**Status:** Accepted
**Date:** 2026-07-07

---

## Context

GORA must release itself with the mechanisms it gives projects
(ADR-001). This ADR fixes where GORA's code and release state live,
how its artifact is built and attested, what its stages are, and
what image runs its pipeline.

## Decision

### Repositories

GORA's code is `gora-tools/gora`; its release repository is
`gora-tools/gora-release`, which holds GORA's policy, its artifact
declaration, `state/`, `rejections/` and the stage loop. The code
repository builds; the release repository promotes. How a release
repository reads a separate code repository is ADR-026's.

### Artifact

One OCI image index for linux/amd64 and linux/arm64 (ADR-021),
`ghcr.io/gora-tools/gora`, a public package, so that anyone verifies
it without a credential. Its identity is the digest. The image runs
the CLI installed in it: no sync at start, offline, a read-only
root.

### Build

`build.yml`, a reusable workflow, builds a candidate when
`candidate.yml` runs on a push to `main` and `gora changes` names
`gora`; it builds exactly that commit and takes no ref. No workflow
runs on a tag. Platform images and the index are pushed by digest,
and the only tag a build pushes names the run; version tags are
registration's. The build job holds no GORA identity. A commit
skipped by the build's concurrency is accepted: the next candidate
carries its change.

### Evidence

Every digest the build pushes, the index and each platform manifest,
is signed keyless with cosign and carries provenance of the form
`workflow/v1` (ADR-018) from the job that built it; each platform
manifest carries one CycloneDX SBOM. cosign writes them, not a
host's attestation service: GORA depends on no host's tool or plan
(ADR-027). The predicate has one generator, the action
`.github/actions/provenance-predicate`; it is an action and not a
gate script, because a local reference in a reusable workflow
resolves in the caller's checkout. GHCR keeps the bundles behind the
referrers fallback tag.

### Stages

- `dev`: `auto`, verification `smoke`.
- `staging`: `auto`, verification `e2e`: the candidate image runs
  `gora register --dry-run` and `gora reconcile --dry-run` against
  `gora-release`.
- `prod`: `approval` by the owner.

The promotion into `prod` creates the tag `vX.Y.Z` and the registry
tag `X.Y.Z` (ADR-004). A rollback of GORA is an ordinary rollback
(ADR-004).

### Pipeline image

GORA's pipeline runs GORA's image by a digest written in its
workflows. The digest moves only by a pull request, and only to a
digest that `prod` holds and that is not rejected; it never follows
`prod` by itself. Until a version of GORA first enters `prod`, it
names a registered candidate that is not rejected.

### Identity

GORA acts on GitHub as its App `gora-release`
(`gora-release[bot]`). Where its key is held and which job may use
it are ADR-022's and ADR-023's; its installations, environments and
rulesets are code in gora-infra.

### Base image

The release image starts from GORA's own base image,
`ghcr.io/gora-tools/gora-base`, by digest: Debian, Python and git,
and nothing of GORA. The base starts from `python:3.12-slim-trixie`
by digest; every Debian package comes from one import of
snapshot.debian.org, checked against `debian.lock`, and the build
fails if any package is not the snapshot's. The base's interpreter
carries no installed distribution. A person rebuilds it with
`base.yml` from `main`, natively for each platform, pushed by
digest, and moves the digest in the release Dockerfile by a pull
request, with `BASE_PYTHON_VERSION` and `BASE_GIT_VERSION` beside
it. Why: every build of the release image then reaches only GHCR
and PyPI, and the same commit rebuilds the same base.

### Image scan

Every pull request and every build scan the release image of each
platform, offline, with GORA's own scanner image (Grype and its
database, pinned by one digest), and fail on a vulnerability with a
fix of high or critical severity. An exception names the
vulnerability, the package, a reason and an expiry date at most 90
days ahead; an expired one fails. The scanner's digest moves by a
pull request.

### Alternatives

Docker Hardened Images, Chainguard, distroless, Alpine,
python-build-standalone, apko on Wolfi and Ubuntu chisel were
weighed for the base and not taken: no free git in a minimal
runtime, musl, packages outside Debian's security process, or a
retention the rebuild cannot rely on. Trivy was weighed for the
scan and not taken. A live vulnerability database was not taken: a
pull request's verdict would change overnight.

## Consequences

- A failure of GORA's own release is a defect of the model.
- Done by hand only: the owner's approval into `prod`, moving the
  pipeline digest, and rebuilding the base and scanner images.
