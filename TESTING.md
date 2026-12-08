# GORA Testing Policy

Authoritative — as binding as an ADR. In the spirit of Debian Policy: quality is a **rule,
not a wish**. GORA is a release-control mechanism, so it holds itself to a higher bar than
what it manages. "Release when it's ready."

## Non-negotiable rules

1. **The gate is defined once, and placed by what it reads** (ADR-021 section 4). The checks
   are `Makefile` targets, and CI calls them.
   - **Source checks**, `make check`: `make sync` (`uv sync --locked --all-extras --group
     check --group build --no-build-isolation-package gora`: a stale `uv.lock` fails it),
     then, in check mode with no cache, ruff check +
     shellcheck on every tracked `*.sh` + `lint-imports pyproject.toml` (the import contracts,
     read from that file alone) + ruff format --check + mypy on `src/gora` and
     `tests`; ruff reads `src/`, `tests/`, `scripts/` and `.github/actions/`, where the one
     Python script of an action lives (`provenance-predicate`; mypy does not read it, its test
     and ruff hold it). They read text, whose result does not depend on the processor: **once** per
     commit.
   - **Behaviour checks**, `make behaviour`: `make sync-test` (the `test` group, and `build`
     as above), then pytest. They run code: on **every supported platform**.
   - `make full` runs both on one machine. `make verify` is `make check`, the Run gate before
     a commit; the tests are the Test gate's (`make test`).

   The development tools are two PEP 735 dependency groups in `pyproject.toml`, installed
   only when a target names one and never in the release image: `test` (pytest,
   pytest-timeout, pytest-cov, jsonschema) and `check` (ruff, mypy and its stubs,
   shellcheck-py, import-linter, and `test`, because mypy reads the tests). A behaviour run installs no
   tool that has no build for its platform: `shellcheck-py` ships no `linux/arm64` wheel. No
   step writes what it checks (ADR-016 rule 4). CI runs every check on the exact Python and
   uv the release image is built with; locally any patch of the minor version
   `.python-version` names, and any uv from the floor up (rule 3). The suite refuses any other
   minor version. The group `build` (the build backend, rule 3) is installed by every sync
   that installs the project, and builds it: an isolated build would resolve the backend
   from the index, unhashed.

   **CI is the gate of record** (ADR-021 section 5): a commit is green when CI is green, on
   native hardware for every supported platform. Local runs save a round trip and catch most
   failures early; they are never reported as evidence. `.github/workflows/ci.yml`:

   | Check | Runner | Runs |
   | --- | --- | --- |
   | `check` | `ubuntu-24.04` | `make check` |
   | `test (linux/amd64)`, `test (linux/arm64)` | `ubuntu-24.04`, `ubuntu-24.04-arm` | `make behaviour` |
   | `image (linux/amd64)`, `image (linux/arm64)` | `ubuntu-24.04`, `ubuntu-24.04-arm` | the release image built from the checkout (tracked files only, no layer cache, bases pulled by digest), its git tests run first on the image's own git (the Dockerfile's stage `test`, never pushed), then the stage `runtime` pushed by digest to a registry on the runner, `make image-smoke` on that digest, the commit built included (L9), then the pushed image saved once as an OCI layout and `make image-scan` on that layout: GORA's pinned scanner, offline, fails the job on a vulnerability with a fix, high or critical (rule 3, GORA's scanner image) |
   | `assemble` | `ubuntu-24.04` | both images, byte for byte, into one image index, checked to hold exactly `linux/amd64` and `linux/arm64` at the digests the image jobs built, the index and each platform manifest carrying the commit built as `org.opencontainers.image.revision` (`scripts/gate/revision.sh`, L9) |

   A change whose every path is a document (the list in `scripts/gate/scope.sh`) inherits these
   checks from its base (ADR-0028): `check` and `assemble` are skipped and report success, the
   matrix jobs run and skip their steps, and a failed `scope` runs them all.

   `image` and `assemble` run `.github/actions/build-image` and `.github/actions/assemble-index`,
   the steps the workflow that builds the candidate runs (ADR-021 sections 1–2):
   `.github/workflows/build.yml`, called by `candidate.yml` on a push to `main`. Every pull
   request that changes code rehearses the release path, the scan included, and nothing is pushed to GHCR from a
   pull request. The action makes the OCI layout
   once; the scan reads it and the `assemble` job pushes it on. `build.yml` itself cannot run in
   a pull request (it needs a push to `main` and the OIDC identity of the run):
   `tests/unit/test_build_workflow.py` and `tests/unit/test_provenance_predicate.py` hold its
   shape and its predicate. Its first live run has happened: run 46029301799, on the merge of
   #186, green, and its evidence is the second fixture of rule 5,
   `tests/fixtures/provenance/gora.sigstore.json`.

   A step of a workflow or an action that holds a pipe runs under `shell: bash`, which is
   `pipefail`, or sets `pipefail` itself: GitHub's default shell ends a pipe with the status of
   its last command, so `versions.sh | tee` exiting 2 would leave the outputs empty and the
   step green. `tests/unit/test_build_pins.py` reads every `run:`.

   Two more required checks run from their own workflows. `pr-title` (`ubuntu-24.04`,
   `.github/workflows/pr-title.yml`) checks every pull request title as a Conventional Commit
   with `scripts/gate/pr-title.sh` (L11), when the title can change and on every new head, and
   that the subject it makes on `main`, with ` (#<number>)`, is at most 72 bytes; the
   titles Dependabot generates are exempt from the length by actor, never by text. Its second
   step, `scripts/gate/pr-body.sh`, checks the body (ADR-022 section 2).
   `gate-change` is the commit status of `.github/workflows/gate-change.yml`, which marks a
   change to a gate-defining file, or a test removed, no longer collected or switched off,
   until it is reviewed (ADR-016 rule 7).
2. **Gates reproduce production, not the working tree.** The pre-push gate is
   **`make verify-export`**: `make full` on committed `HEAD`, in a fresh `git archive`
   export, so the working tree and the caches cannot make it green. It refuses a dirty tree
   and prints the commit it checked. **`make verify-linux`** runs the behaviour checks on
   `HEAD` inside a Linux container, as root; use it on macOS. `make docker-smoke` builds the
   Dockerfile's stage `test` from `git archive HEAD` (the git tests on the image's own git,
   nothing exported), then the release image, the stage `runtime`, and runs `make image-smoke`
   on it, read-only and offline (`--read-only --network none`): the image's platform,
   entrypoint and user (the Dockerfile's `USER`), its `org.opencontainers.image.revision` label
   against the commit built, its `org.opencontainers.image.licenses` label (`Apache-2.0`), the
   `gora` distribution's `License-Expression` and its `LICENSE` and `NOTICE`, byte for byte as
   the commit built holds them, `python --version` against the `BASE_PYTHON_VERSION` and the git
   package against the `BASE_GIT_VERSION` that `deployments/docker/Dockerfile` declares beside
   the base digest, no tool of either dependency group in the image, no installed distribution
   in the base interpreter (`/usr/local/bin/python`, not the venv's), then `version`, which must
   print that commit
   as its revision and no version (L9). It then runs **`make image-scan`** on the same image:
   GORA's pinned scanner, offline, fails on a vulnerability that has a fix and is of high or
   critical severity (`--only-fixed --fail-on high`), with the exceptions of
   `scripts/gate/scan-exceptions.yaml` (rule 3), so that `make red-first CHECK=docker-smoke`
   proves the scan red as it proves the smoke. Every one of these checks a commit: **commit
   first**, then run them.

   The container gates (`verify-linux`, `docker-build`, `docker-smoke`) run on the **Docker
   host's own platform** by default (ADR-021 section 5): `linux/arm64` on Apple silicon,
   `linux/amd64` on an x86-64 host. No gate runs under emulation. `make
   docker-platform-check` runs first and stops (exit 2) when the host cannot run `PLATFORM`.
   Another platform can be requested for diagnosis (`PLATFORM=linux/amd64` on Apple silicon,
   with colima `--vm-type vz --vz-rosetta` or Docker Desktop's Rosetta setting); such a run
   says at its start and end `PLATFORM=linux/amd64 is emulated on this linux/arm64 Docker
   host: not a gate`, and is never reported as a gate result. Native hardware for the other
   platform is CI's.
3. **Determinism first — dogfood the thesis.** Committed lockfiles, digest-pinned artifacts,
   reproducible builds. Apply GORA's own standard to GORA.

   **Exact where a result is produced, a range where a developer works** (ADR-021, amendment
   2026-10-03). CI and the release image are where results are produced: there every input
   is one exact version. A developer's machine is a safety net (rule 1): there Python and uv
   are a range, so a patch release does not ripple onto it. **One declaration per input**;
   everything else derives from it or is checked against it, by
   `tests/unit/test_build_pins.py`, which fails on an unpinned input or two that disagree:

   | Input | Declared once in | Exact or range | Derived or checked | Updated by |
   | --- | --- | --- | --- | --- |
   | Python, release and CI | what the release image ships: `ARG BASE_PYTHON_VERSION` in the runtime stage of `deployments/docker/Dockerfile`, beside the base digest it belongs to, and in the image's label `tools.gora.python-version`; what the next build of the base must contain: `ARG PYTHON_VERSION` in `deployments/docker/base.Dockerfile`, under the `python:3.12-slim-trixie` digest | exact patch | the build of the base fails on a python image with another interpreter, when a person runs `base.yml`; `scripts/gate/versions.sh` reads the release's declaration and gives it to CI's setup-uv (`python-version`), and the `test` job checks the suite ran on it; `make image-smoke` compares `python --version` in the release image with it; no test holds the two declarations equal, since they differ between the pull request that moves the base and the one that moves the release's digest | the reviewer: `PYTHON_VERSION` in the pull request that moves the python digest of the base, `BASE_PYTHON_VERSION` in the one that moves the release to the new base digest; a security update to Python arrives only with the python digest |
   | Python, developer | `.python-version` | minor (`3.12`): any patch | the suite refuses another minor version; the test checks it is the release's minor | by hand, with a new minor version (a decision, not an update) |
   | uv, release and CI | the `uv` stage of `deployments/docker/Dockerfile`, by digest | exact | `versions.sh` gives it to setup-uv (`version`); the `linux-gate` image carries the same version | Dependabot, `docker` (with `linux-gate`, one group) |
   | uv, developer | `[tool.uv] required-version` in `pyproject.toml` | floor (`>=0.8.12`) | uv refuses to run below it (every uv from 0.5.21 reads the setting); the test keeps it a floor, not above the pin | by hand, only when the project needs a newer uv feature or lock format — never with a pin bump. The floor is the lowest uv proven to run `make verify-export` here (0.8.12, 2026-10-21: the first uv that installs a package built without isolation after the group it needs, which every sync of the gates relies on; 0.8.11 and the releases below it fail on the missing backend, not on the lock, which 0.5.21 reads at revision 5) |
   | Base images | `python:3.12-slim-trixie` by the digest of its multi-platform index, in `deployments/docker/base.Dockerfile` only: the tag names the Debian release | exact | the one python base, and the codename is the one `debian.sources` names | Dependabot, `docker`; minor and major versions are ignored |
   | GORA's base image | `deployments/docker/base.Dockerfile`: Debian, Python and git, and no installed Python distribution (the build removes the pip the `python` image ships and fails on any distribution left, and the base's smoke lists none), built by `.github/workflows/base.yml`, a caller of the reusable workflow `.github/workflows/own-image.yml` that GORA's own images share, and pushed to `ghcr.io/gora-tools/gora-base` as an index of both platforms, by digest; both stages of `deployments/docker/Dockerfile` start `FROM` it | exact (the index digest; nothing names it by tag) | `tests/unit/test_build_pins.py` reads the base Dockerfile (the pins and checks below, the apt retries, a scope of Debian, Python and git, the pip uninstall as the one use of pip and the check that no distribution is left), the caller (`workflow_dispatch` only; a concurrency group of its own; one call with its inputs) and the reusable workflow (called, never started; the first job refuses any ref but `main` and every job waits for it; `packages: write` in the publishing job alone; each platform built natively, uncached, smoked by `scripts/gate/own-image-smoke.sh` in a registry on the runner before the push; pushed by digest) and the release Dockerfile (no `FROM` but the uv stage and `ghcr.io/gora-tools/gora-base@sha256:<64 hex>`; no `apt-get` or `dpkg`; no `ARG PYTHON_VERSION`, `ARG GIT_VERSION` or Debian file; `base.Dockerfile` is the only Dockerfile with an apt step) | a person, by running `base.yml` on `main` when the `python` digest, the snapshot or `GIT_VERSION` moves; the digest it prints is then moved by hand into the release Dockerfile, which is an input of the artifact (L8), together with the Python and the git it declares for what the image ships (`BASE_PYTHON_VERSION`, `BASE_GIT_VERSION`); Dependabot ignores the reference, which has no tag; a security update to a Debian package or to Python reaches the base only so, with the snapshot and the `python` digest moved together in one pull request |
   | GORA's scanner image | `deployments/docker/scanner.Dockerfile`: Grype's image `ghcr.io/anchore/grype:v<X.Y.Z>@sha256:<64 hex>` (the digest of its index, both platforms) and the vulnerability database it downloads when the image is built, into `/grype-db`; built by `.github/workflows/scanner.yml`, a caller of `own-image.yml`, and pushed to `ghcr.io/gora-tools/gora-scanner` as an index of both platforms, by digest. The database's data sources and their terms are in `deployments/docker/scanner-data-sources.md`, copied into the image | exact (the index digest names the tool and the data tested together; the database is not pinned apart) | `tests/unit/test_build_pins.py` reads the Dockerfile (one base, by tag and digest; the download of the database and the check of its status in the build; `GRYPE_DB_CACHE_DIR`; and the three settings that keep it offline, `GRYPE_DB_AUTO_UPDATE`, `GRYPE_DB_VALIDATE_AGE` and `GRYPE_CHECK_FOR_APP_UPDATE`, all `false`), the caller (as the base's) and the smoke script; the smoke runs the image with `--network none` and `--read-only` before the push: the database status is valid, a package with a known fixed vulnerability fails the scan as the gate will (`--only-fixed --fail-on high`) and its fixed version passes. A gate names it: the stage `scanner` of `deployments/docker/gate-images.Dockerfile`, by digest, which `make image-scan` runs on the release image of each platform in every pull request that changes code and in the release | a person, by running `scanner.yml` on `main` when the Grype digest or the database must move; the gate's stage then names the digest it prints, moved by hand in a pull request; Dependabot, `docker`, proposes the Grype digest for `scanner.Dockerfile` and ignores the reference to the built image |
   | Gate images | `deployments/docker/gate-images.Dockerfile`: `linux-gate` (`verify-linux`, `docker-platform-check`, and the container that fills the scan's volume), `buildkit` (the builder), `registry` (the CI rehearsal), `scanner` (`image-scan`: GORA's scanner image, above), `buildx` (the Docker CLI plugin, installed by `scripts/gate/install-tool.sh`) and `crane` (the same), each by digest | exact | read by `scripts/gate/image.sh`, never typed elsewhere | Dependabot, `docker`, for all but `scanner`: only a person moves that one, after running `scanner.yml` |
   | Scan exceptions | `scripts/gate/scan-exceptions.yaml`: Grype's own configuration, a list `ignore` of entries with exactly `vulnerability`, `package.name`, `reason` and `expires`, passed to the scanner as it is; empty unless the maintainer decides otherwise | exact (an ISO date, at most 90 days ahead) | `tests/unit/test_scan_exceptions.py` holds each entry to exactly those keys (Grype ignores a key it does not know), none expired, none expiring more than 90 days after the day the test runs (UTC); `scripts/gate/image-scan.sh` refuses an expired entry (exit 2, naming it) before the scanner starts; `scripts/gate/` is gate-defining by its prefix (ADR-016 rule 7), the file with it | the maintainer's decision, in a pull request that names the advisory; an entry is removed when its fix reaches the image |
   | Actions | each `uses:`, by full commit SHA, version in a comment | exact | — | Dependabot, `github-actions` (workflows and `.github/actions/*`) |
   | Runners | `runs-on`, `ubuntu-24.04` and `ubuntu-24.04-arm`; never `ubuntu-latest` | a label: GitHub updates the image behind the name | the test allows these two names only | by hand |
   | Python packages | `uv.lock`, `--locked` everywhere | exact | every third-party module `src/gora` imports is provided by a dependency `pyproject.toml` declares, not by a dependency of one (`tests/unit/test_declared_dependencies.py`) | Dependabot, `uv`: one group, one pull request a week; `increase` raises each `pyproject.toml` floor with it, because a floor is the lowest version proven: the one `uv.lock` carries and CI runs |
   | Build backend | the group `build` of `pyproject.toml`, `hatchling==X.Y.Z`, locked with hashes in `uv.lock` | exact in the release image; `[build-system] requires` is a floor where a developer builds | every `uv sync` that installs the project (`make sync`, `make sync-test`, `make sync-run`, `scripts/gate/red-first.sh`, the image) installs that group and passes `--no-build-isolation-package gora`; the image then drops the group; `dev-mode-dirs` in `pyproject.toml` keeps the editable install of those syncs free of `editables`, which is no package of the lock; the test reads every one of those syncs and keeps the floor at or below the pin; `make image-smoke` checks that the wheel's `Generator` is that version | Dependabot, `uv`, with the Python packages |
   | Debian packages of the base image | `deployments/docker/debian.sources`: for `trixie` and `trixie-updates`, and for `trixie-security`, an import of `snapshot.debian.org`, replacing the python image's sources, so that it governs every Debian package of the base: `base.Dockerfile` upgrades what the python image carries to the snapshot's versions (`apt-get upgrade`, no new package) and installs git, and nothing else installs; `deployments/docker/debian.lock`: the SHA-256 of each Release file that snapshot serves; neither is an input of the artifact, whose release image installs nothing | exact (the Release files' hashes) | the build of the base compares the Release files apt fetched with the lock and fails on any other set; `apt-get update` fails on any error, so an unreachable snapshot fails that build, as another apt source does, never falling back to the live archive; after the install the build fails if a simulated upgrade lists a package or keeps one back, or if `apt list --installed` marks a package `local` (installed at a version no source serves), so every Debian package of the base is the snapshot's, and a snapshot older than the `python` image fails the build; `tests/unit/test_build_pins.py` holds the form of both files and the codename, and the order of the apt step (update, lock check, an upgrade that takes only `--yes`, `--no-install-recommends` and the install's `-o Acquire::` options, install of git alone, the check with its three detections, removal of the lists) | by hand, with `GIT_VERSION`, in one pull request with the `python` digest and `PYTHON_VERSION`: a security update to a Debian package arrives when the snapshot moves, Python's when the digest does; the updater is decided, not built (ADR-011, release-model section 13) |
   | git, base and release image | the Debian package version: what the next build of the base must contain, `ARG GIT_VERSION` in `deployments/docker/base.Dockerfile`; what the release image ships, `ARG BASE_GIT_VERSION` in the runtime stage of `deployments/docker/Dockerfile`, beside the base digest, and the image's label `tools.gora.git-version` | exact (epoch, upstream version and Debian revision) | the version the snapshot holds, or the install fails; the install, which follows the upgrade of the packages already there, names it alone, with no recommended package, and apt adds only the packages it depends on (`tests/unit/test_build_pins.py` reads the command); the base's apt retries a failed download ten times and times out a connection after 60 seconds, and the release image has no apt step; the base image's smoke (`scripts/gate/own-image-smoke.sh base`, run by `own-image.yml`) checks the installed package and `git --version` before it pushes, and `make image-smoke` compares them in the release image, reading the version from the release Dockerfile's `BASE_GIT_VERSION`; no test holds the two declarations equal | by hand: `GIT_VERSION` with the snapshot, `BASE_GIT_VERSION` with the base digest |
   | buildx, cosign, syft | buildx: the stage `buildx` of `deployments/docker/gate-images.Dockerfile`, installed by `scripts/gate/install-tool.sh`, which fails unless the installed plugin and `docker buildx version` both name the stage's tag; cosign and syft in `build.yml`: the release each action carries, with no version input, each action pinned by commit | exact | buildx is set up in `own-image.yml` and in the actions `assemble-index` and `build-image`: `tests/unit/test_build_pins.py` holds that each setup-buildx step has no `version` input and an earlier step of its job or action runs `install-tool.sh buildx`; `tests/unit/test_build_workflow.py` holds that `build.yml` gives `sigstore/cosign-installer` and `anchore/sbom-action` no version input; the tool a run uses is the one its action's release carries, which the first live run of `build.yml` shows in its log, never recalled | buildx: Dependabot, `docker`, with the gate images; cosign and syft in `build.yml`, Dependabot, with the action |
   | crane | the stage `crane` of `deployments/docker/gate-images.Dockerfile`, installed by `scripts/gate/install-tool.sh crane DIR` and run by its path | exact | `image.sh` refuses a stage without a digest; `tests/unit/test_build_pins.py` holds that every step that runs `"$RUNNER_TEMP/bin/crane"` is preceded by the install | Dependabot, `docker`, with the gate images; its reading of `gcr.io` is not yet observed (the log of its first update job shows it) |

   A Dependabot pull request that moves the Python base digest of `base.Dockerfile` to a new
   patch is not failed by any check of the pull request, which builds no base: the build of the
   base fails on it when a person runs `base.yml`, until `PYTHON_VERSION` names that patch. The
   reviewer sets it in the same pull request. The release image ships the Python of the base
   digest it names, so `BASE_PYTHON_VERSION` moves later, with the release's digest; if the
   pinned uv cannot install that patch for CI, the uv pin moves there too.
4. **Every bug becomes a test or check.** A defect found once gets a regression guard so it
   cannot return.
   The guard comes with its red-first proof (ADR-016 rule 1); a test's is made by `make red-first
   TESTS="<pytest node ids or paths>"` and one of `BASE=<rev> FILES="<paths>"` (each path as
   at `BASE`, removed if `BASE` lacks it) or `PATCH=<file>` (a diff, applied with `git apply`);
   both may be combined. It runs the tests on an export of committed `HEAD`, as `make
   verify-export` does, and first as `HEAD` has them: the baseline. A test already red there
   would "fail" whatever the change did, so a baseline that is not green ends the run, with
   each test that failed or errored as `baseline: <id>` and nothing applied. Only then the
   change is applied, the environment synced again and the tests run again. The working tree
   is only read: it is refused when dirty and never changed. The last `red-first:` line is the verdict:
   `red-first: <n> failed` (exit 0) is the proof; `red-first: GREEN — nothing failed` (exit 1)
   is not one; `red-first: ERROR (...)` (exit 2) is a baseline that is not green, a collection
   error, a test that does not exist, a failed sync or a refusal, none of which is a kill.
   `make` shows any failure as its own exit 2, and the report of the limit (rule 8) ends the
   output, so the last `red-first:` line is what to read. The script
   is `scripts/gate/red-first.sh`, tested by `tests/unit/test_red_first.py`.

   A defect in what the image build reads (the Dockerfile, the base it starts from, the rest of
   the build context) reaches no test, and `make docker-build` builds committed `HEAD`; a
   source check (ruff, the format, mypy, shellcheck, import-linter) is no test either. Both have a mode of
   their own: `make red-first CHECK=docker-smoke EXPECT="<text>"` or `make red-first
   CHECK=check EXPECT="<text>"`, with the same `BASE`/`FILES` or `PATCH`. Exactly one of
   `TESTS` and `CHECK`; `CHECK` accepts `docker-smoke` and `check`; `EXPECT` is required with
   `CHECK` and refused without it; anything else is exit 64. The export of `HEAD` is committed
   (a fixed author, no hook, no signing) and its tree must be `HEAD`'s. The check is the
   export's own `make docker-smoke`, or its own `make check`, under `env -i`, with only
   `PATH`, `HOME`, `TMPDIR`, `LC_ALL` and `XDG_STATE_HOME` when set; the caller's `DOCKER_*`
   variables reach `docker-smoke` only. So no make variable of the caller reaches it, and
   `docker-smoke` builds on the native platform. First as `HEAD` has it: the baseline must
   exit 0 and must not print `EXPECT`, else a failure that printed it would prove nothing, and
   nothing is applied. Then the change is applied, the export is committed again and the check
   runs again; a kill is a second run that exits non-zero and whose output holds `EXPECT` as a
   fixed string.
   `EXPECT` is matched against the output as shown, after `scrub`, so an absolute path in it
   is written `<path>`, and an `EXPECT` that names one is refused (exit 64); how it is
   chosen, and why, is ADR-016 rule 1. The last `red-first:` line: `red-first: docker-smoke failed, as
   EXPECT says` (exit 0), with each shown line holding `EXPECT` above it, is the proof;
   `red-first: GREEN — docker-smoke passed` (exit 1) is not one; `red-first: ERROR (...)`
   (exit 2) is `baseline docker-smoke failed`, `EXPECT is in the green baseline's output` or
   `docker-smoke failed without EXPECT` (a failed pull or a refused network is not the
   defect), each with the last 20 lines above it, or a refusal, an export or a patch that
   failed. The verdict lines of `check` are the same, with `check` in place of
   `docker-smoke`. No verdict prints an exit code: `make` ends every failed recipe with its
   own exit 2, and what failed is in the lines above. The image of a `docker-smoke` run is
   removed on every exit, INT and TERM included; `check` builds none and asks docker nothing.
   red-first syncs nothing itself in either check, and `check` syncs the check group through
   its own `sync` step.
5. **Test the real thing, not a proxy.** Supply chain verified by `cosign verify` /
   attestation checks in CI, never assumed. The release pipeline self-verifies its own
   artifact (signature + SBOM + provenance) before it is trusted: `build.yml`'s temporary job
   `verify` does it from the digests alone, until GORA's own verification at registration
   replaces it. A checker of foreign
   evidence is proven on a statement a foreign producer made, committed as a fixture; its own
   producer's statement is the second fixture, not the first: the provenance of the `linux/amd64`
   manifest of `build.yml`'s first live run, `tests/fixtures/provenance/gora.sigstore.json`, held
   by `tests/unit/test_provenance_own_build.py`. It proves that a real statement of GORA's own
   build passes GORA's form and binding at Build L3, against certificate fields written out as
   literals. The job `verify` verified its signature with `cosign`; GORA's Sigstore adapter now
   verifies it offline and reads those fields from its certificate, in
   `tests/unit/test_sigstore_adapter.py`.
6. **No network and no machine config in automated tests — every layer.** External systems
   are behind bounded adapters (ADR-006) and are **mocked** in unit and integration tests
   alike (`httpx2.MockTransport`, fakes, FastAPI `TestClient` + dependency overrides). Fast,
   deterministic, offline. The Git adapter is tested on the real git instead: it reaches no
   external system, only a local repository, and a fake of git would prove nothing about the
   git that runs (below).

   Enforced by a plugin that `tests/conftest.py` registers. It is active for the whole pytest
   session, from configuration to exit, which covers collection and module imports, fixtures
   of every scope, every thread, and every Python child process:
   - Settings come from code defaults and the test itself. No file is read from the cwd,
     and `GORA_*` variables are removed from the environment.
   - Tests never touch the real home. Each test gets its own `HOME`, `XDG_STATE_HOME`,
     `XDG_CONFIG_HOME` and `GORA_AUDIT_LOG` under its `tmp_path` (the `_isolated_home`
     fixture), in the test's process and in every child, so the audit journal a mutating
     command writes (ADR-017) never lands in `~/.local/state`. `GORA_AUDIT_LOG` is the one
     `GORA_*` variable a test starts with.
   - Outcomes do not depend on the terminal the suite runs in. The variables Rich, Typer,
     Click and pytest read for colour, terminal type and size are removed: `FORCE_COLOR`,
     `NO_COLOR`, `CLICOLOR`, `CLICOLOR_FORCE`, `PY_COLORS`, `GITHUB_ACTIONS`, `TERM`,
     `COLORTERM`, `COLUMNS`, `LINES`, `TERMINAL_WIDTH`, `TTY_COMPATIBLE`, `TTY_INTERACTIVE`,
     `_TYPER_FORCE_DISABLE_TERMINAL`. A test that needs one sets it itself; child processes
     inherit the cleaned environment.
   - `socket.getaddrinfo`, and `connect`, `connect_ex`, `sendto` and `sendmsg` on any
     non-Unix socket, raise `NetworkBlockedError`, and the attempt is recorded, whether or
     not the code under test catches the error. `sendto` and `sendmsg` are blocked because a
     UDP datagram needs no `connect`.
   - Where the attempt is charged:
     - In the main thread, inside a test (its setup, call or teardown): that test fails.
     - Anywhere else, no single test is charged: the session fails (exit 1) under the
       header "network access not charged to any test", and each entry names where the
       attempt happened. This covers collection, the setup of a session-, package-, module-
       or class-scoped fixture, and any other thread, including one that runs while a test
       does (for example asyncio's resolver thread) or after the last test. Threads a test
       leaves behind are joined, with a 5 s grace, before the session is judged.
   - A Python child process (for example the real CLI on a pty) runs under the same block:
     a `sitecustomize` the guard writes leads `PYTHONPATH`, in the session's environment
     and in any `env` passed to `subprocess.Popen`. A sitecustomize it shadows still runs.
     The child's attempt is charged to the test that started it, whatever the child did
     with the error and whatever its exit code; a child started outside any test, or one
     that reaches out after its test has ended, fails the session.
   - There is no API to switch it off. No fixture exposes it, a test's `monkeypatch.undo()`
     does not reach it, and `-p no:gora-hermetic-guard` is a usage error.

   Known limits:
   - The teardown of a broader-scoped fixture runs inside the teardown of the test that
     closes that scope, so it is charged to that test. It is still red.
   - An attempt from a thread that outlives the grace period is still blocked, but it comes
     too late to change the exit code. The same holds for a child process still running
     when the session ends: it is not waited for.
   - A child started from another thread while a test runs is charged to that test.
   - A child gets the network block only. Its settings come from its environment, which
     has no `GORA_*` variable except the test's own `GORA_AUDIT_LOG`, unless the test passed
     one.

   Bypasses that only deliberate sabotage reaches, left to review:
   - patching `socket` back, or calling the `_socket` C module directly;
   - network access outside Python sockets (`subprocess` running a non-Python program,
     `ctypes`);
   - a Python child started with `-I`, `-E` or `-S`, which ignore `PYTHONPATH` or skip
     `sitecustomize`, or a grandchild started with an `env` that leaves the guard out;
   - reaching into the plugin through `config.pluginmanager` and unregistering it or
     editing its state;
   - `Settings(_env_file=...)`, or writing `env_file` back into `Settings.model_config`;
   - running pytest with `--noconftest`.

   A test run needs one program besides Python: **git**.
   `tests/integration/test_identifiers_against_git.py` runs the real `git check-ref-format`
   to show that every identifier GORA accepts is a ref git accepts (ADR-003),
   `tests/integration/test_input_globs_against_git.py` runs `git ls-files` with `glob`
   pathspecs over an index-only repository to show that GORA matches an input glob as git does
   (ADR-026 section 9), and `tests/integration/test_tag_message_against_git.py` runs
   `git tag -a -F` and `git interpret-trailers` to show that git keeps the rc tag's message
   byte for byte and reads the one trailer GORA reads (ADR-027 sections 1 and 4).
   `tests/integration/test_git_adapter.py` runs the Git adapter itself on repositories built
   with git's plumbing, hostile and rewritten ones among them, and compares the history it
   reads with `git log`; on GORA's own `main`, committed as a bundle
   (`tests/fixtures/git/gora-main.bundle`), it compares every first-parent commit's changed
   paths with `git diff-tree` and every tree with `git ls-tree`. Without git
   they fail rather than skip: a differential test that cannot run proves nothing. They run
   git with no user or system configuration (`GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL` set
   to the null device, its own `HOME`), so the machine's git config cannot change a verdict.
   `tests/integration/test_git_added_at.py` runs `added_at`, the commit that added a file, and
   `NotFirstParentError` on real repositories, built by `git fast-import` where a history of
   hundreds of commits is needed: each answer is compared with `git log --diff-filter=A`, on
   GORA's own `main` too, and the git processes it starts are counted, so that a walk that
   reads a commit at a time is red. `tests/integration/test_changes.py` runs `gora changes` on
   repositories built with plumbing and on that bundle, with a fake `CodeHost` and the real
   clone, and holds each threat of the command (the project, the source, the commit, the head,
   the clone, the release tree, the newest rc tag, the first and the later candidate, the body,
   the token, the journal). These six modules also run on the release image's own git, in the
   Dockerfile's stage `test` (ADR-021 section 4); `tests/unit/test_build_pins.py` holds that
   stage's list equal to the modules that run git, and so none of them reads `contracts/`, which
   that stage does not copy.
7. **Fail closed.** On any failure the delegated agent stops and reports — no work-arounds.
8. **A gate ends.** Every gate run ends in bounded time, green or red, and leaves nothing
   running. Incident: on 2026-10-02 two `verify-linux` runs hung on linux/amd64 under Rosetta
   and their containers stayed up for hours. Proven cause: processes started from a thread
   pool deadlock the whole interpreter under that emulation. Over fresh containers the git
   oracle hung 15 of 18 times with 8 threads (vfork), 5 of 18 with fork, 0 of 30 sequential;
   0 of 5 on native arm64 and natively on macOS. In 17 of the 20 hangs nothing inside the
   process ran again: no pytest-timeout timer, no faulthandler dump. Since ADR-021 no gate
   runs under emulation: a green `verify-linux` took about 121 s emulated, and 65 s natively.
   - **Every test has a timeout**: pytest-timeout, 120 s from setup to teardown, over 5x the
     slowest test under amd64 emulation (15.7 s). Method `signal`: it ended 2 of 17 hangs and
     printed the stacks; the `thread` method's timer ran in none of 3. `tests/conftest.py`
     refuses to run without the plugin, with a timeout that is not positive, with another
     method, or with a test that sets its own `timeout` marker.
   - **Tests do not fan subprocesses out over threads.** A child process is started one at a
     time: the conftest `Popen` wrapper raises `ConcurrentSpawnError` for a second one while
     the first is being created, the state every hang above was in.
   - **Every gate run is bounded from outside.** `make full`, `verify-export`, `check`,
     `behaviour` and `red-first` run under `scripts/gate/bounded.sh`: GNU timeout (`timeout` on Linux,
     `gtimeout` on macOS, from Homebrew coreutils), TERM to every process of the run at the
     limit, KILL 10 s later, exit 124. Without it the gate does not start (exit 2): it never
     runs unbounded. `docker-build` is bounded the same way, the tests of its stage `test` inside
     its limit. In CI every job also has
     `timeout-minutes`.
   - **Container gates are bounded, labelled and removed.** Every container `verify-linux`,
     `docker-platform-check`, `image-smoke` and `image-scan` start goes through
     `scripts/gate/run-container.sh`: its image pulled first under `PULL_TIMEOUT` (300 s; an
     image already present for the platform is not pulled), label `gora.gate=<target>`, a
     name unique to the run, `timeout(1)` as its entrypoint (exit 124 at the limit), removed on
     exit, INT and TERM. A run refuses to start (exit 2) while a `gora.gate` container is left,
     and prints the `docker rm -f` that removes it. The limit inside the container is the
     guarantee: it holds when the hung process can run nothing and when `make` itself is
     killed.

     **One kind of image is bounded by the run it is in.** `make image-scan` runs under
     `bounded.sh` with `SCAN_TIMEOUT`, so the whole scan ends at that one limit. GORA's
     scanner image is built from scratch and has no `timeout(1)`: its container runs with
     `run-container.sh --outer-bound`, with no limit inside, and the script removes it on
     TERM. A `make` killed with `-9` can leave it until the next gate run refuses on its
     label. `--stdin` passes the script's standard input to a container, as `--archive`
     passes `git archive`. `tests/unit/test_bounded.py` holds both options.
   - **Every bounded run says how much of its limit it used.** `bounded.sh` and
     `run-container.sh` end each run, green, red or at its limit, with one line on standard
     error, made by `scripts/gate/limit-report.sh`:

         bounded.sh: CHECK_TIMEOUT: 5 s of 180 s (3%), load 4.36 on 10 CPUs

     The name is the limit's variable in the Makefile; the Makefile passes name and value
     together from two macros, `bounded` and `gate_run`, and a call without a name is refused
     (exit 64). The seconds are whole: the difference of two readings of the real clock, `date
     +%s`, at the start and the end, within a second of the run's length; they are `unknown`
     when the clock went back or a reading is not a whole number (the line then reads `unknown s
     of 180 s (unknown%)`). The share is rounded up. The load is the 1-minute average when the
     run started, since a gate loads the machine itself: the first field of `/proc/loadavg` on
     Linux, else `sysctl -n vm.loadavg` on macOS; the CPUs are `getconf _NPROCESSORS_ONLN`; a
     source that cannot be read prints `unknown`. At rest is a load at the start of the run
     under half its CPUs, as the line prints them; `unknown` is not at rest. It is decided
     exactly, in tenths, with no float, by `limit-report.sh`. When a run that started at rest
     took more than a tenth of its limit, the line ends with `; above a tenth of the limit,
     TESTING rule 8 does not hold`: the run has outgrown the margin this rule gives its limit,
     and the limit is measured again, in the pull request that raises it. A run above a tenth
     that did not start at rest ends with `; above a tenth of the limit, not at rest` instead:
     it measures the machine's load, not the gate. The line never changes the exit code, which
     is the command's: a slow machine never turns a correct gate red, only the limit does. A
     container's line is for the `docker run`, not the pull before it, and prints the load and
     CPUs of the machine its script runs on, the Docker host; a `bounded.sh` inside the gate
     container (`verify-linux`'s `make behaviour`) prints the container's. A pull is named
     `PULL_TIMEOUT` and never gets the sentence: the network bounds it, not a run. `make
     red-first`'s output ends with the line, after the verdict. `tests/unit/test_bounded.py`
     runs the scripts, with a fake clock for every duration it asserts: the scripts read only
     the real one and carry no hook for it.
   - **The limits.** Each limit is a constant: `NAME_TIMEOUT ?= N` in the Makefile, or the
     `timeout-minutes` of a job in a workflow. It is at least 10x the slowest run that the pull
     request which sets or changes it shows, rounded up to a whole minute: CI's report lines
     (or job durations) from that pull request's checks, on each platform, and a local run at
     rest where the gate runs locally. The slowest run, as a number with its unit and where it
     was measured, is in the pull request's description as a fact; those lines are in its proof
     comment, as red-first proofs are (ADR-016 rule 1). CI is the gate of record
     (ADR-021): a local run sets a safety margin and is evidence of nothing, and may use a warm
     uv cache, which CI's own runs never have. No file holds the runs. A run that ends at its
     limit (exit 124) is a red gate: a hang is fixed, and a limit the work has outgrown is
     raised in a pull request with its measurement; the sentence of the report line (above) is
     the early sign. An outer limit is above the limits it contains, so that the inner one
     ends a hung run first: `VERIFY_EXPORT_TIMEOUT` above `FULL_TIMEOUT`,
     `VERIFY_LINUX_TIMEOUT` above `BEHAVIOUR_TIMEOUT`, `RED_FIRST_TIMEOUT` above
     `DOCKER_BUILD_TIMEOUT` and `CHECK_TIMEOUT`, and CI's `check` and `test` jobs above
     `CHECK_TIMEOUT` and `BEHAVIOUR_TIMEOUT`. `tests/unit/test_limits.py` reads the Makefile and the workflows and
     holds three things: every job of every workflow has a `timeout-minutes`; each outer limit
     is above the limits it contains; every bounded run of the Makefile is named by its limit
     through the two macros, and every limit of the Makefile bounds a run. Each is shown red on
     a defect of its class.

     `PULL_TIMEOUT` (300 s) has no measurement: a pull is bounded by the network, not by a run.
     Proven red on 2026-10-03: a pull from an unroutable registry ended at a 10 s limit with no
     container started; a test that blocks SIGALRM, so pytest-timeout cannot end it, ran past
     that timeout's 120 s and ended at a 200 s outer limit with nothing left running.
   - **No result cache.** `docker-build` runs `--pull --no-cache`, and CI's image builds, the
     stage `test` and the push, `no-cache` and `pull`: a cached layer skips its `RUN` step, so
     a result is reused instead of produced (ADR-016 rule 4). CI keeps no cache of any kind:
     setup-uv's cache is off (`enable-cache: false`) and setup-buildx downloads nothing (buildx
     is installed from its gate image), so every run fetches its inputs, each checked against a
     pin or a digest. Locally uv's download cache
     is allowed: every artifact it holds is checked against the hashes in `uv.lock`, so it can
     change how fast a step runs, never its result.

## Test layers

- **Unit** — the identifier grammar; versions from Conventional Commits; which commit is a
  candidate; the change log and the rc tag's message, and which rc tag is the newest; the
  release files' loader, writer, models and rules (ADR-026), and the published schemas of the
  release files and of the API's bodies; the evidence rules (`tests/fixtures/`); the audit
  sink; the notifier and the adapters with fake transports.
- **Integration** — CLI end-to-end via the Typer runner; API via FastAPI `TestClient`; the Git
  adapter on real repositories, on the runner's git and on the release image's own (the
  Dockerfile's stage `test`).
  CLI output is held to one class rule: no printed value can change how the terminal renders
  or lays out output. Every character of Unicode general category Cc, Cf, Zl or Zp is shown
  as `\xNN` (below U+0100), `\uNNNN` (up to U+FFFF) or `\UNNNNNNNN`, lowercase hex, and a
  backslash as `\\`. Each hostile value goes through every command path piped, and through
  both on a pty. An argument a command does not take is a usage error, exit 2, the
  argument shown escaped. The printer itself is tested with every hostile value directly
  (`tests/unit/test_cli_print.py`).
- **Build / supply chain** — image builds from a clean tracked-files export; signature, SBOM,
  and provenance verified from the digest.
- **Self-release** — planned, not built: the top-level integration test in which GORA
  registers and promotes itself (the Milestone 3 exit, ADR-009).

## Production-grade requirement

GitHub and Slack are **production requirements** (ADR-014). Their adapters must be prod-grade
tested: narrow, typed, audited, mocked in unit tests, and exercised end-to-end. New adapters
or transports do not merge without tests at every applicable layer above.

## Coverage expectation

Every public behaviour has a test. Prefer a small number of meaningful tests over coverage
theatre — but a code path that can fail silently in a release is a code path that must be
tested. When in doubt, add the test.
