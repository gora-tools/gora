# ADR-021: Platforms — One Image Index, Every Gate on Native Hardware

**Status:** Accepted
**Date:** 2026-10-03

Amended by ADR 0028: a commit whose every changed path is a document inherits its base's source and behaviour checks (sections 4 and 5).

---

## Context

- The release image is built for `linux/amd64` only. Users run Kubernetes nodes on both
  `linux/amd64` and `linux/arm64` (AWS Graviton, Ampere, Apple silicon for local clusters),
  and Kubernetes tools publish one image for both (Argo CD, Kargo, cert-manager).
- The local container gates run `linux/amd64` because CI does. On Apple silicon that is emulation
  (Rosetta). On 2026-10-02 two runs of the suite hung there: processes started from a thread pool
  deadlocked the interpreter, and in 17 of the 20 hangs measured afterwards nothing inside the
  process ran again (TESTING rule 8).
- The gate mixes two kinds of check. Lint, format, type and shell checks read source text: their
  result does not depend on the processor architecture. Tests and the image smoke run code:
  their result can.
  One source-check tool, `shellcheck-py`, ships no wheel for `linux/arm64` and would build from
  source, downloading a binary at install time.
- GitHub's hosted `linux/arm64` runners (`ubuntu-24.04-arm`) are available to private
  repositories since 2026-01-29, within the plan's free minutes.

## Decision

### 1. Two platforms, one image index, one digest

GORA supports `linux/amd64` and `linux/arm64`. A candidate is **one OCI image index** with one image
manifest per platform. The index digest is the release identity (ADR-003): it is the digest the
state records, the digest every stage promotes and the final release retags (ADR-018 section 7). A
node pulls the index and runs its own platform.

### 2. Each platform is built and smoke-tested on its own hardware

The release workflow builds each platform on a native runner (`ubuntu-24.04` for amd64,
`ubuntu-24.04-arm` for arm64), pushes it by digest without a tag, and runs the smoke test on
that pushed digest on the same runner. A final job assembles the index from the two digests.
No build step runs under emulation.

### 3. Evidence covers every digest a node can pull

Every digest a node can pull carries its evidence: the index and each platform manifest (ADR-018
section 2).

### 4. Gates are placed by what they read

- **Source checks** — ruff check, ruff format `--check`, mypy and shellcheck. Their result
  does not depend on the processor architecture, so they run **once** per commit: in CI in one
  job on `ubuntu-24.04`, and locally on the developer's own machine.
- **Behaviour checks** — the test suite, the image build and its smoke run. They run on **every
  supported platform, on native hardware**: in CI as a matrix over `ubuntu-24.04` and
  `ubuntu-24.04-arm`; locally on the host operating system and in a Linux container of the host's
  own architecture. The product's tests that run against git also run in the release image's own
  userland, on its git, in a Dockerfile stage `test` that is built and run before every push, on
  every platform, and never pushed.
- The development dependencies are split the same way: the source-check tools in one group,
  the test tools in another. A behaviour job installs only its group, so no platform installs a
  tool that has no build for it. `uv.lock` stays one universal lock.
- The gate-change check is neither: it stays as ADR-016 rule 7 defines it, a
  `pull_request_target` workflow defined on the base branch that reads a pull request's files
  through the API and runs nothing from it. It runs in CI only, once per pull request event.

### 5. CI is the gate of record; local runs are a safety net

A commit is green when CI is green, on native hardware for every supported platform. Nothing
else is evidence. Local runs are a developer's safety net before a push: they save a CI round
trip and catch most failures early, and they never stand in for CI.

Locally, the container gates default to the host's native architecture. Another platform can
still be requested for diagnosis; such a run says it is emulated and is never reported as
evidence that a gate passed. Native hardware for the other platform is CI's job.

Versions follow where a result is produced. In CI and in the release image they are exact and
declared once, beside the artifact that delivers them: the Python the image ships as
`BASE_PYTHON_VERSION` beside the base digest, and uv in the uv stage of the release Dockerfile, both
read by `scripts/gate/versions.sh`. On a developer's machine they are a floor: `.python-version`
names the minor version, and `[tool.uv] required-version` the lowest uv proven to run the project.
TESTING rule 3 lists every input and where it is declared.

### 6. Releases are built only in CI

A release image is built only by `build.yml`, on a push to `main` (ADR-022 section 4). A
locally built image carries no provenance from the trusted identity, so GORA
cannot accept it as a candidate (ADR-018 section 4). Local builds exist for the smoke test.

### 7. Time limits

Every gate run ends in bounded time and leaves nothing running: pytest-timeout on every test,
`bounded.sh` and `run-container.sh` with their labels and removal, `timeout-minutes` on every CI
job, and a report line at the end of every bounded run. A limit is a constant, at least 10 times the
slowest run the pull request that sets or changes it shows: the slowest run, with its unit and where
it was measured, is a fact in the description, and the report lines go in the proof comment (ADR-016
rule 1). `tests/unit/test_limits.py` holds that every job has a `timeout-minutes`, that an outer
limit is above every limit it contains, and that every bounded run is named by its limit. No dataset
of run times is kept: a limit that is too tight already fails loudly at its limit, and data from a
developer's machine would make a verdict depend on what is not evidence (section 5). TESTING rule 8
states the rule.

## Why not otherwise

- **amd64 only, arm64 later.** Moving from a single image to an index changes what a release
  digest points at after users have pinned digests. Deciding before the first verified release
  avoids that.
- **Cross-building with QEMU on one runner.** Slower, and the build and smoke would run under
  emulation, the failure mode of 2026-10-02.
- **The emulated platform as the local gate.** It hung, it is slow, and its result is not what
  native hardware produces; CI has the native hardware.
- **Every check on every platform.** Source checks give identical results, cost runner minutes
  twice, and pull in tools some platforms cannot install.

## Consequences

- CI gets three kinds of job, besides the gate-change workflow: `check` (once), `test` (amd64,
  arm64) and `image` (build and smoke, amd64, arm64). Which jobs a ruleset requires is set by
  a human after their first run.
- The Makefile separates the source checks from the behaviour checks; `make verify` still runs
  both on the developer's machine. `PLATFORM` defaults to the host's architecture, and
  `docker-platform-check` keeps refusing a platform the host cannot run.
- Rosetta and the emulated platform stay available on a developer's machine for diagnosis;
  GORA's gates do not need them.
- `linux/arm64` runners have 4 vCPUs for a public repository and 2 for a private one; the arm64 jobs
  of a private project are slower.

## Sources

- arm64 hosted runners in private repositories, GitHub changelog 2026-01-29:
  https://github.blog/changelog/2026-01-29-arm64-standard-runners-are-now-available-in-private-repositories/
- OCI image index specification: https://github.com/opencontainers/image-spec/blob/main/image-index.md
- shellcheck-py release files (no linux aarch64 wheel): https://pypi.org/project/shellcheck-py/#files
