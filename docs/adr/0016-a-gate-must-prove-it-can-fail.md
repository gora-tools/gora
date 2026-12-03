# ADR-016: A Gate Must Prove It Can Fail

**Status:** Accepted
**Date:** 2026-10-01
**Amended:** 2026-10-01 — rule 7: threat model for gate-defining files decided
**Amended:** 2026-10-02 — rules 3, 4, 5 and 7 enforced; see *Enforcement*. Rule 7: the
signal is the commit status `gate-change`
**Amended:** 2026-10-03 — *Enforcement* follows the gates placed by platform (ADR-021);
rule 7: the status is the only context named `gate-change`
**Amended:** 2026-10-08 — rule 7: `gate-change` is a required check
**Amended:** 2026-10-16 — rule 7: a suppression in any spelling its tool reads; entries for
2026-10-01 to 2026-10-03 (correction)
**Amended:** 2026-10-20 — rule 7: the Debian snapshot of the release image is gate-defining
**Amended:** 2026-10-21 — rule 1: the demonstration is made by `make red-first`
**Amended:** 2026-10-21 — rule 2: `make red-first` shows the tests green on `HEAD` first
**Amended:** 2026-10-21 — rule 7: the files the pinned tools read, and the suppressions
they honour
**Amended:** 2026-10-21 — rule 7: a test removed, no longer collected or switched off is a
gate change
**Amended:** 2026-10-21 — rule 4: every sync builds the project with the locked backend
**Amended:** 2026-10-22 — rule 1: a check that is a target; what the image build reads
**Amended:** 2026-10-22 — rule 1: `make red-first CHECK=docker-smoke` shows a defect in what
the image build reads
**Amended:** 2026-11-05 — rule 7: GORA's base image is gate-defining (ADR-011)
**Amended:** 2026-11-07 — rules 1, 5 and 7: the statements about the release image follow its
base (ADR-011)
**Amended:** 2026-11-07 — rule 7: GORA's scanner image is gate-defining (ADR-011)
**Amended:** 2026-11-09 — rule 5: the Python the release image ships is declared in the release
Dockerfile, beside the base digest (ADR-011)
**Amended:** 2026-11-18 — rule 1: the red-first proof goes in a comment on the pull request, not
in its description (ADR-022)
**Amended:** 2026-11-28 — buildx and crane come from the gate images (TESTING rule 3)
**Amended:** 2026-12-01 — rule 3: the non-test modules are the lists in tests/conftest.py
**Amended:** 2026-12-02 — rule 7: the check runs only under the repository's Actions policy for
`pull_request_target`

---

## Context

GORA's gates are `make verify` locally and the `lint-and-test` job in CI: ruff check, ruff
format --check, mypy, pytest, plus `make docker-smoke` in CI (TESTING rules 1–2). Until now a
green run was read as evidence that the change is sound. That reading is only valid if each
step *could* have gone red on the kind of defect it is there to catch.

On 2026-10-01 the gates were audited at `f3fc325`: defects were injected one at a time into a
throwaway clone and every gate step was run against them. 86 probes: 37 went red as expected,
33 passed **silently green**, 16 could not be measured. Every finding below was then re-run
independently on the same commit, in a different environment (Linux, uv, CPython 3.14.7), one
command per claim, except where a row says otherwise. Anything that did not reproduce is left
out of this record.

| Injected defect or check | Gate result | What it shows |
| --- | --- | --- |
| Rename `tests/unit/test_manifest.py` out of the `test_*` pattern | 59 → **51** tests collected, all steps exit 0 | The suite can shrink without any step noticing |
| 26 hand-written mutants, 1–2 per function in domain/services/CLI (audit figure; the 18 kills were not re-run) | **8 survive** all four steps; all 8 re-run | Tests run the code but do not assert on what changed |
| The 8 survivors: all four digest-regex weakenings (`{64}` → `+`, drop `$`) in `candidate.py` and `manifest.py`; `cut-rc` wipes `stages`; `sort_keys=True` and `exclude_none=False` in manifest serialisation; `partition` → `rpartition` in `_derive_release` | ruff 0 · format 0 · mypy 0 · `59 passed` | Each one changes behaviour, e.g. a regex mutant makes `cut-rc -d sha256:abc` exit 0 where the original exits 1 |
| Line coverage of the three files that carry all 8 survivors | **100% / 100% / 100%** | Coverage cannot see this class of defect |
| A type error already present in `tests/` (`test_promotion_pr.py:77`, `[arg-type]`) | mypy exit 0 | The step reads `src/gora/` only; defects in `tests/` are outside its scope |
| `pyproject.toml` constraint changed without relocking | `uv sync --all-extras` (the CI step) exit 0 and rewrites `uv.lock`; `uv lock --check` exit 1 | The sync step repairs its own input instead of failing on it |
| `.env` with Slack enabled, outbound traffic trapped by a local proxy | **16** CONNECTs to `slack.com`, all from integration tests, 0 from unit tests; no test fails | TESTING rule 6 covers unit tests only, and nothing enforces even that |
| Mutant (rollback skips `audit.record`) **plus** `--deselect` of its test in `pyproject.toml`, in one diff | `1 failed` → `58 passed, 1 deselected`, ruff 0, mypy 0 | A change can weaken the gate that judges it, in the same diff |
| CLI: `promote prod` straight after `cut-rc`; re-`cut-rc` of the same RC version with another digest; `rollback` to a never-seen digest; `rollback` of a stage that does not exist | exit 0 each | ADR-003/004 invariants (linear promotion, RC↔digest 1:1, rollback to a *known* state) have no executable check. TESTING.md lists linear promotion as unit-tested |
| Audit sink: `basicConfig` / `addHandler` / `dictConfig` in `src/` | 0 matches | `audit.record()` is tested, but in the CLI the event reaches no handler |

There was also one failure of the measuring itself. While the network finding was being
reproduced, the proxy trap read **0** twice. The first time the environment's lowercase
`https_proxy` took precedence over the one being set. The second time the trap server was not
running. Both zeros looked exactly like "no network calls". The 16 only became meaningful
after a calibration request, a direct POST, registered as 1. A probe, too, can be a gate that
cannot fail.

## Decision

**A check counts as a gate only if it has been shown to go red on a defect of the class it
claims to catch.** This covers a CI step, a `make` target, a test that guards an invariant and
an audit probe. A green result from a check that has never been seen red is not evidence and is
not reported as evidence.

1. **Red first.** A new gate step, guard or invariant test comes with a demonstration that it
   fails: the test fails on the code without the fix, or the step goes red on an injected
   defect. The demonstration (command and its red output) goes in the PR description
   (superseded 2026-11-18: a comment, below). It extends TESTING rule 4, which says a test
   must exist; this rule says it must be shown to bite.
   *Amended 2026-10-21:* the demonstration is made by `make red-first`, which the repository
   runs and no spec has to spell out: named tests run on an export of committed `HEAD`, with
   named files taken from a base commit or a defect patch applied, and the proof holds only
   when they are green first (rule 2) and fail then. The working tree is only read, so the
   proof restores and checks out nothing. The command and its last line,
   `red-first: <n> failed`, go in the PR description (superseded 2026-11-18: a comment, below).
   TESTING rule 4 holds the interface; the script is `scripts/gate/red-first.sh`, a
   gate-defining file by rule 7. Mutants stay manual (*Not decided here*).
   *Amended 2026-10-22:* `make red-first` runs tests. A check that is itself a target is shown
   by that target, green as it is and red with the defect in an argument it takes
   (`make image-smoke RELEASE_GIT=…`, `make verify-linux LINUX_IMAGE=`); the working tree is
   only read. A defect in what the image build reads (the Dockerfile, `debian.lock`, the rest
   of the build context) reaches no target yet, since `make docker-build` builds committed
   `HEAD`: its demonstration waits for a target that builds the export of `HEAD` with the
   defect applied, and is not made by hand.
   *Amended 2026-10-22:* the target exists, and the note above is the earlier reading.
   `make red-first CHECK=docker-smoke EXPECT="<text>"` runs the export's own `make
   docker-smoke` on committed `HEAD`, then with the defect applied (`PATCH`, or `BASE` and
   `FILES`): the proof is a second run that exits non-zero and prints `EXPECT`, after a first
   run that exited 0 without printing it (rule 2). `EXPECT` is measured, never written from
   the source: a text of the failure's own line that a green log does not hold, because
   BuildKit echoes every `RUN` command, so a message written in the Dockerfile is in a green
   log too. The working tree is only read and the run's image is removed. TESTING rule 4
   holds the interface and the verdicts.
   *Amended 2026-11-07 (ADR-011):* `debian.lock`, named among the inputs above, is read by the
   build of GORA's base image and no longer by the release image's; what that build reads is
   its Dockerfile, the base it starts from (a digest) and the rest of its build context.
   *Amended 2026-11-18 (ADR-022 section 2):* the demonstration goes in a **comment on the pull
   request**, not in its description, which is the body of the squash commit and holds facts.
   Each pushed round that adds or changes a check posts a new comment. Its first line is the
   12-character SHA of the head it was run on. Then, for each check: one line on what it
   guards, the command as it was run, the defect as a diff when the command has a `PATCH`, and
   the last line, `red-first: <n> failed`. The full output stays in the report of the agent
   that ran it. An earlier comment is never edited: `gh pr comment --edit-last` edits the
   account's last comment, which can be the owner's. A comment is not a review (L25). CI does
   not see comments, since the `pull_request` event does not cover them: the review holds this
   rule. The proof is not in Git history by design: the test itself is the artifact that
   lasts. The two sentences above that put it in the description are marked and kept.
2. **Calibrate before you count zero.** A check that asserts an absence (no network, no diff,
   no errors) first shows that it registers the presence. A zero from an uncalibrated probe is
   recorded as *not measured*.
   *Amended 2026-10-21:* the repository calibrates the red-first proof itself. `make red-first`
   first runs the named tests on the export of `HEAD`, unchanged, and a baseline that is not
   green ends the run, with every test that failed or errored named and nothing applied
   (`red-first: ERROR (baseline is not green on HEAD)`, exit 2): a test already red on `HEAD`
   would "fail" whatever the change did, and `<n> failed` after it would be a result of an
   uncalibrated probe. The run stops on a red baseline in the script, not in a spec;
   `tests/unit/test_red_first.py` holds the baseline and the verdict.
3. **The suite guards its own size.** The guard lives inside the suite and compares collected
   test files with the test files tracked in the git index. It does not compare against a
   remembered number, and it does not compare a glob with itself, because renaming a file out
   of the pattern lowers both sides at once.
4. **A gate step does not repair its input.** A step that can rewrite what it checks cannot
   fail on it. Gate steps run in check mode against committed inputs: the lockfile is checked,
   never regenerated, and the formatter checks, never writes.
5. **A step's scope is what it actually reads.** When the scope is narrower than the claim
   made for it (mypy on `src/gora/` only, TESTING rule 6 for the unit layer only), either the
   scope is widened or the claim is narrowed in writing. A gap between the two is a defect.
6. **Every ADR invariant has an enforcement class:** `test`, `runtime-check`, `CI-step` or
   `review-only`. `review-only` is a valid answer, but it has to be written down. An invariant
   with no stated class is treated as unenforced. New and amended ADRs state the class next to
   each invariant. Classifying ADR-001…015 is backlog work.
7. **Gate-defining files are part of the gate.** These are `.github/workflows/ci.yml`,
   `Makefile`, `pyproject.toml` (`[tool.ruff]`, `[tool.mypy]`, `[tool.pytest.ini_options]`,
   dev dependencies), `uv.lock`, `tests/conftest.py`, `deployments/docker/Dockerfile`, and
   inline suppressions (`# type: ignore`, `# noqa`). A diff that touches any of them is a gate
   change and is reviewed as one.
   *Amended 2026-10-20 (ADR-011):* so are `deployments/docker/debian.sources` and
   `deployments/docker/debian.lock`, the Debian snapshot the release image's packages come
   from and the hashes that pin it.
   *Amended 2026-11-05 (ADR-011):* so is `deployments/docker/base.Dockerfile`, GORA's base
   image, which installs that snapshot and which the release image starts from.
   *Amended 2026-11-07 (ADR-011):* the snapshot's packages are the base image's: the release
   image installs none, and starts from the base by digest.
   *Amended 2026-11-07 (ADR-011):* so are `deployments/docker/scanner.Dockerfile` and
   `deployments/docker/scanner-data-sources.md`, GORA's scanner image and the attribution it
   carries: the image holds the vulnerability scanner and the database that a gate will name by
   digest, and what it carries decides which findings a pull request fails on.
   *Amended 2026-10-21:* so is every file that a gate's pinned tool reads as configuration,
   or that changes what a gate sees, each measured on that tool (*Enforcement* holds the
   evidence): `pytest.toml`, `.pytest.toml`, `.pytest.ini`, `uv.toml`, `.gitignore`, `.ignore`,
   `.gitattributes` and the dockerignore files. Inline suppressions include ruff's range and
   line comments and the isort actions that switch a block or a file off.
   *Amended 2026-10-21:* so is a change under `tests/` that removes a test or switches one
   off, which rule 3 does not hold: its guard compares the test modules collected with those
   in the index, so a `git rm`, a move out of `tests/` and a skip all pass it. A PR is a
   gate change when it removes a test module, or renames one so that pytest no longer
   collects it or moves it out of `tests/` (a rename is read under both names); removes a
   test definition, which is a line that defines a test (`def test`, `async def test`,
   `class Test`) whose name the same file does not gain a line defining again, so a
   signature edit keeps its name and a rename or a move to another file does not; or adds a
   line that skips, expects failure, switches a test off or ends the run, in each spelling
   the pinned pytest honours (*Enforcement* holds what was measured). `tests/conftest.py`
   and `pyproject.toml` are gate paths already, so `collect_ignore`, `testpaths`,
   `python_files` and a `--deselect` in `addopts` need no rule of their own. A test whose
   body is emptied, or a `parametrize` case removed, is held by review, not by the
   classifier.

   **Threat model: accepted risk.** This is a solo repository, so its owner is the only
   reviewer and the control is the owner reading the diff. Two compensating measures back that
   review:
   - the suite guard of rule 3, inside the suite: on a full run every test module in the index
     is collected, so a module renamed out of the pattern fails the run;
   - a check defined on the base branch, not taken from the PR, that flags every PR touching a
     gate-defining file and every PR removing or switching off a test, so a gate change is
     never reviewed as an ordinary one. It reads only the list of changed paths and their
     patches and never executes code from the PR.

   The guard alone does not hold: it lives in a gate-defining file, and the same PR can lower
   it; and it counts the modules collected, so it does not see a test removed with `git rm`,
   moved out of `tests/` or skipped (amended 2026-10-21). The base-defined check makes the
   first edit visible and holds the others.

   *Amended 2026-10-01:* the threat model above is decided, and "Not decided here" loses the
   question it answers; it replaces "Today the only control is a human reading the diff".

   The check's signal is the **commit status `gate-change`** on the PR's head commit (amended
   2026-10-02), not the result of its workflow job: a status on the head is what a ruleset can
   require. It becomes a required status in a ruleset after its first live run, and a human
   makes that change. The check runs only while the repository's Actions policy allows
   `gate-change.yml` the event `pull_request_target`; without it GitHub does not start the
   workflow, no status is posted, and the required `gate-change` keeps every pull request from
   merging. The policy is a person's setting, recorded in gora-infra ADR-0002.

The way to measure falsifiability is the one used here: hand-written mutants (1–2 per
function) plus defect-injection probes per gate step, with the numbers recorded. The
measurement is repeated when gate steps or gate-defining files change materially. **Not
decided here:**

- whether mutation testing becomes a standing, automated mechanism.

## Why not otherwise

- **"Every PR comes with tests."** The suite already has 59 tests, and every one of the 8
  surviving mutants sits in a file that has tests. A test count says how many tests run, not
  whether any of them would fail. The count can also drop from 59 to 51 on a green run.
- **"A coverage percentage."** The three files carrying all 8 survivors are covered at 100%
  of lines. Coverage measures execution, not assertion. A coverage target would have been met
  in full while the digest regex could be weakened to accept `sha256:abc` unnoticed. A target on it
  would reward exactly the "coverage theatre" TESTING.md warns against.
- **"CI mirrors `make verify`, so green is green."** Parity shows that two gates agree, not
  that either of them can fail. Both are green on all 8 survivors and on the
  defect-plus-`--deselect` diff.
- **CODEOWNERS or one required approval for gate-defining files.** In a solo repository the
  code owner and the approver are the author of the change, so the rule adds a click, not a
  second pair of eyes. Rule 7 uses a check the PR cannot edit instead.
- **"Review will catch it."** Review stays the control for rule 7 and for `review-only`
  invariants. A reviewer looking at a green check, however, cannot tell which green is
  evidence and which is a step that could not have failed. These rules make that visible.

## Consequences

- A green result carries its falsifier: for each gate step it is known which defect class
  turns it red.
- Each new check costs one red demonstration. This applies to checks and gates, not to every
  code change.
- Some invariants will end up `review-only`. That is recorded rather than implied.
- The audit's findings are not fixed by this ADR. Each becomes a backlog item: a suite-size
  guard, assertions that kill the 8 survivors, the mypy scope, check-mode locking, a network
  guard covering the integration layer, enforcement of the ADR-003/004 invariants above, an
  audit sink in the CLI, and the base-defined gate-file check of rule 7.
- Until the open question on standing mutation testing is answered, re-measurement is manual.

## Enforcement

*Added 2026-10-02.* How rules 3, 4, 5 and 7 are enforced, with the enforcement class of rule 6
for each. Every guard below was shown red before it was trusted (rule 1); the red outputs are
in the PR that added it.

| Rule | Enforced by | Class |
| --- | --- | --- |
| 3. The suite guards its own size | `tests/conftest.py`: on a full run (`pytest` with no path, as `make verify` runs it), every `.py` file under `tests/` in the git index must be collected, or be listed in `NOT_TEST_FILES` or `NOT_TEST_MODULES` in `tests/conftest.py`. An untracked file is collected and not counted. Items count before deselection | `test` |
| 4. A gate step does not repair its input | The checks are `Makefile` targets, and CI runs them: `make check` once, `make behaviour` on native `linux/amd64` and `linux/arm64` (ADR-021). Each first syncs with `uv sync --locked`, which fails on a stale `uv.lock`, and only the dependency group it needs, with the group `build` and `--no-build-isolation-package gora` (2026-10-21 note below); every other step runs with `uv run --no-sync`, ruff with `--no-cache` and `format --check`, shellcheck on every tracked `*.sh` with `--norc`, mypy with no cache, pytest with no cache provider. CI also sets `UV_LOCKED=1` and keeps no cache: setup-uv's is off, setup-buildx downloads nothing: buildx is installed from its gate image. The image builds with `uv sync --locked` (the same group and option for the project), and without a layer cache (`--pull --no-cache` locally, `no-cache` and `pull` in CI): a cached layer skips its `RUN` step. `make verify-export` runs the gate on committed `HEAD` in a fresh export, so neither the working tree nor a cache can make it green | `CI-step` |
| 5. A step's scope is what it actually reads | mypy reads `src/gora` and `tests`. The exact Python and uv are declared once each, where the release image ships them: the Python (`BASE_PYTHON_VERSION`) beside the base digest and the uv in the uv stage of `deployments/docker/Dockerfile`; `image-smoke` compares `python --version` in the release image, and CI runs its checks on both through `scripts/gate/versions.sh`, the `test` job checking the suite's interpreter. The build of the base fails on an image with another interpreter than the `PYTHON_VERSION` of `deployments/docker/base.Dockerfile`, which is the base build's own. Locally `.python-version` names the minor version and `required-version` a uv floor; the suite refuses to run on another minor version. `tests/unit/test_build_pins.py` fails when any build input is unpinned, typed twice or two pins disagree (TESTING rule 3) | `CI-step` (mypy, image, interpreter), `test` (minor version, pins) |
| 7. Gate-defining files are part of the gate | `.github/workflows/gate-change.yml`, on `pull_request_target`: defined on the base branch, reads the PR's file list and patches through the API, runs nothing from the PR. Its job's check run is named `gate-change classifier`, so the commit status is the only context named `gate-change`: an event for another label posts no status and the job still succeeds, and a green check run of the same name could sit on a head whose status is failure (a test fails if a workflow, job or step takes that name). A PR that touches a gate-defining path, adds a line carrying an inline suppression of a gate's tool in any file (the spellings are in the notes of 2026-10-16 and 2026-10-21), or removes or switches off a test under `tests/` (what is matched is in the note of 2026-10-21), is approved only by the event that adds the label `gate-change-reviewed` while the event's head is the PR's head. A label the PR already carries approves nothing: `opened`, `reopened` and `synchronize` remove it and post `failure`; removing the label posts `failure`; an event for any other label posts nothing and leaves the status as it was. The path list is in the workflow, and it adds the files that can override a listed one (`conftest.py` at any depth, `pytest.ini`, `pytest.toml`, `.pytest.ini`, `.pytest.toml`, `tox.ini`, `setup.cfg`, `ruff.toml`, `mypy.ini`, `uv.toml`, a nested `pyproject.toml`, `GNUmakefile`), the files that change what a gate sees (`.gitignore` and `.ignore`, which ruff reads, `.gitattributes`, which `git archive` reads, and `.dockerignore` or `<name>.dockerignore`, which cut the build context), `scripts/gate/`, which starts every gate container and bounds every gate run, `.github/actions/`, the image steps CI and the release workflow share, and `deployments/docker/gate-images.Dockerfile`, the images the gates run. It posts the commit status `gate-change` on the head commit the event names: `pending`, then `success`, `failure`, or `error` when it cannot read the files; a run whose head is no longer the PR's posts nothing. The decision is a pure function, unit-tested from the workflow file | `CI-step`, then `review-only` for what the label attests |

*Amended 2026-10-03 (ADR-021):* the rows of rules 4 and 5 follow the gates placed by platform:
`make check` once, `make behaviour` on each native platform, and the exact Python and uv
declared once in the release Dockerfile. In the row of rule 7, the status is the only context
named `gate-change`.
*Amended 2026-11-07 (ADR-011):* the row of rule 5 says where they are declared now: the Python
in GORA's base image, the uv in the release Dockerfile.
*Amended 2026-11-09 (ADR-011, the entry "the release Dockerfile declares the Python and the git
it ships"):* the row of rule 5 says it as the files stand: the Python the release image ships is
declared in the release Dockerfile again, beside the base digest; the base's own
`PYTHON_VERSION` is for the build of the base.

*Amended 2026-10-16:* a line carries an inline suppression when it holds, in any case and spacing,
what a gate's tool reads as one: ruff's `noqa`, on a line or for a file (`ruff:` or `flake8:`
before it); mypy's `type: ignore` and its inline configuration (`mypy:`); shellcheck's
`disable=` directive; and the formatter's `fmt: off`, `fmt: skip` and `yapf: disable`. The
patterns are wider than what the tools accept, measured with ruff 0.17.1, mypy 2.4.0 and
shellcheck 0.11.0: the three exact spellings let `#noqa`, `# NOQA`, `# type:ignore[x]` and
`# shellcheck  disable=` through. A false match asks for a review; a miss would let a
suppression through unreviewed.

*Amended 2026-10-21:* the list follows what the pinned tools read today, each name and
spelling measured on the tool and none recalled. Files: pytest 9.1.1 reads `pytest.toml`,
`.pytest.toml` and `.pytest.ini` besides the names listed (`_pytest/config/findpaths.py`,
and a run in a directory holding each); uv reads `uv.toml` as it reads `pyproject.toml`
(uv's configuration documentation, and a run of uv 0.13.4, the version of the Dockerfile's
uv stage, that a `required-version` in it stopped); ruff 0.17.1 skips the files a
`.gitignore` or an `.ignore` names, at any depth, so one changes what it checks; BuildKit
(Docker 29.5.2) cuts the build context by the root `.dockerignore` and prefers
`<Dockerfile>.dockerignore` beside the Dockerfile. A `.gitignore` does not change the export
`git archive` makes: it keeps a tracked file the `.gitignore` names. A `.gitattributes` does,
at any depth, and that export is the one `make verify-export`, `make verify-linux`,
`make red-first` and the local image build run on: it drops a tracked file marked
`export-ignore`, rewrites one marked `export-subst`, and gives one the line endings `eol`
sets. Suppressions, measured with ruff 0.17.1 `--isolated` on files outside
the repository: its range and line comments with the keywords `ignore`, `disable` and
`enable` (`ruff:` before the keyword, codes in brackets after it, in lower case; any
spacing around the colon and the bracket, and any text after), and the isort actions
`skip_file`, `skip` and `off`, with `isort:` or `ruff: isort:` before them. The isort
actions `on` and `split` are honoured too and suppress nothing, so they are not matched.
The patterns stay case-insensitive and free of spacing: wider than the tool, never
narrower. The spellings of 2026-10-16 that are ruff's were measured again with 0.17.1, the
version `uv.lock` pins, and all are still read.

*Amended 2026-10-21:* a test removed or switched off is a gate change, each name and
spelling measured on the pinned pytest (9.1.1) and none recalled.
`tests/unit/test_gate_change.py` runs them against pytest in a nested session, so a pytest
that reads another set fails it. Collected: `python_files` defaults to `test_*.py` and
`*_test.py`, case-sensitive (`test_.py` and `_test.py` are collected; `Test_x.py`,
`x_Test.py`, `test.py`, `tests.py`, `testx.py`, `x_tests.py`, `test_x.PY` and `test_x.pyi`
are not), and `norecursedirs` to `*.egg`, `.*`, `_darcs`, `build`, `CVS`, `dist`,
`node_modules`, `venv` and `{arch}`; `pyproject.toml` sets neither, nor `python_functions`
or `python_classes`, and its `testpaths` is `tests` (a test fails if that changes). A
function or method whose name starts with `test` and a class whose name starts with `Test`
are collected (`test`, `testx` and `Testing` are), which is what `def test`, `async def
test` and `class Test` match in a removed line. The name after `def`, `async def` or `class`
is what pytest collects by, so a definition is removed when its name is gone: per file, the
removed lines that define a name, less the added lines that define it, counted: of two
definitions removed and one added, one removal is flagged. A parameter added, a signature
reformatted over lines, a base class added and an `async` added keep the collected tests as
they were, measured by a nested session on each. A rename is removal, and so is a move to
another file (the name added in a second file offsets nothing) and a class removed beside a
method that only repeats its name (`def TestX`, which pytest does not collect). Switched
off, in a line the classifier matches: the markers `skip`, `skipif` and `xfail`, as a
decorator, in `pytest.param(marks=...)` and in `request.applymarker`; `pytestmark` of a
module or a class; `pytest.skip`, `pytest.xfail` and `pytest.importorskip`, in a body, in a
fixture or at module level; `pytest.exit` with `returncode=0`, which ends the run green with
no report of the test; `__test__ = False` on a module, a class or a function; the same names
imported another way (`from pytest import mark as m`, `skip`, `xfail`, `importorskip`,
`exit`, and `import pytest as pt`); and unittest's `skip`, `skipIf`, `skipUnless`,
`SkipTest` and `skipTest`, in a `TestCase` and in a plain function, and `expectedFailure`,
in a `TestCase` only. The classifier is wider than pytest where that is cheap: a
`skipif(False)`, a `pytestmark` that only uses fixtures, an `add_marker` in a body (too late
to skip), an `expectedFailure` on a plain function and any aliased import also ask for a
review. A hook or `collect_ignore` in a test module is not honoured by pytest and is in
`conftest.py`, a gate path. Held by review, because they are not read: a test whose body is
emptied; a test removed from one class while another class of the same file gains one of the
same name; a `parametrize` case removed, or its list emptied (pytest skips a test with no
cases); a name that pytest honours and the line does not spell (`m = pytest.mark`,
`getattr(pytest, name)`, a helper of another module, pytest's private
`_pytest.outcomes.Skipped`); a spelling split over lines.

What is still not covered:

- Rule 3 applies to a full run only. `pytest tests/unit` runs without it, as does a CI that
  passes paths; that edit is in the Makefile or a workflow, which rule 7 flags.
- The rule 7 check cannot judge the PR that introduces it: `pull_request_target` runs the
  workflow from the base branch, where it does not exist yet. Its first live run is the next PR
  that touches a gate-defining file.
- The status is required only once a ruleset requires it, after the check's first live run.
  Until then a red `gate-change` is visible but does not block a merge.

  *Amended 2026-10-08 (correction):* ruleset `protect-main` requires `gate-change`, so a red
  status blocks a merge.
- Approval is the label event on the current head, never the label set. A label carried into
  `opened` or `reopened` (for example `gh pr create --label`) is removed and does not count; an
  event for another label does not change the status.
- Runs are serialised per PR, and a run still pending when a newer event arrives is replaced
  and never judges its event. A replaced `synchronize` run leaves the label in place and the
  new head without a passing status (no status, or a failure) until someone adds the label
  again, removing it first if it is still there. This fails closed.
- The check cannot tell who added the label. It is applied by the same person who wrote the
  change (the accepted risk of rule 7). The check makes a gate change visible; it does not make
  it reviewed.

The 8 mutants of the 2026-10-01 audit that survived every step are closed since #44: six are
killed, and B10 and B12 have become equivalent mutants, since the grammar matches with
`fullmatch`, where a dropped `$` changes nothing. This is the result recorded with #44; it was
not re-measured by the change that added this section.

## Amendments

### 2026-10-01 — rule 7: the threat model for gate-defining files

Rule 7 decides its threat model: an accepted risk for a solo repository, held by the owner's
review and two compensating measures, the floor of rule 3 and a check defined on the base
branch. "Not decided here" loses the question, and "Why not otherwise" gains CODEOWNERS.

### 2026-10-02 — rules 3, 4, 5 and 7 enforced; the signal of rule 7

*Enforcement* is added, with the mechanism and the class of rules 3, 4, 5 and 7. The signal of
rule 7 is the commit status `gate-change` on the pull request's head, which a ruleset can
require.

### 2026-10-03 — *Enforcement* follows the gates placed by platform

ADR-021 places the gates by what they read. The rows of rules 4 and 5 are restated for it, and
the status `gate-change` is the only context of that name.

### 2026-10-08 — `gate-change` is a required check

Rule 7 (*Enforcement*) is amended in place: the ruleset `protect-main` requires `gate-change`,
so a red status blocks a merge.

### 2026-10-16 — rule 7: a suppression in any spelling its tool reads

The check matched three exact spellings, and ruff, mypy and shellcheck accept others (`#noqa`,
`# type:ignore[x]`, `# shellcheck  disable=`), file-level forms (`ruff: noqa`, `mypy:`) and
the formatter's own. It now matches all of them in any case and spacing. A correction with it:
the amendments of 2026-10-01 to 2026-10-03 gain their entries and their notes in place.

### 2026-10-20 — rule 7: the Debian snapshot of the release image

ADR-011 installs the release image's packages from `deployments/docker/debian.sources`,
pinned by `deployments/docker/debian.lock`; they decide what the image carries as the
Dockerfile does, so they are gate-defining, and the classifier's path list holds them.
*Amended 2026-11-07 (ADR-011):* the packages are the base image's now; the release image
installs none. The two files stay gate-defining, since they decide what the base carries.

### 2026-10-21 — rule 1: the demonstration is made by `make red-first`

The red demonstration was a sequence of commands in a spec, run by hand on the working tree. It
is a target of the repository: the tests run on an export of committed `HEAD`, with files from a
base commit or a defect patch, and pass only when they fail (green is exit 1, a collection
error exit 2). TESTING rule 4 states the interface. There is no mutant mode: mutation testing
stays a question *Not decided here*. The tests are first run as `HEAD` has them, and a baseline
that is not green ends the run (the entry below).

### 2026-10-21 — rule 2: `make red-first` shows the tests green on `HEAD` first

The first form of `make red-first` ran the tests only with the change applied, so a test that
was already red on `HEAD` counted as a proof. It runs them first on the export of `HEAD`,
unchanged; a baseline that is not green is an error (exit 2) that names each test that failed
or errored, and nothing is applied. Then it applies the files and the patch, syncs again (a
change may touch `pyproject.toml` or `uv.lock`) and runs the tests again. Rule 2 asked this of
every check that asserts an absence; for this one the script now does it. TESTING rule 4 states
the interface.

### 2026-10-21 — rule 7: the files the pinned tools read, and the suppressions they honour

A pull request that added a root `pytest.toml`, or a range comment of ruff, was classified "no
gate files changed": the classifier knew the names of the configuration files and the
suppressions of 2026-10-16, and the pinned tools read more. It now matches the files pytest and
uv read, those that change what a gate sees (`.gitignore`, `.ignore`, `.gitattributes`, the
dockerignore files), ruff's
`ignore`, `disable` and `enable` comments and the isort actions `skip_file`, `skip` and `off`;
the versions the notes name are the ones `uv.lock` pins. *Enforcement* holds what was measured.

### 2026-10-21 — rule 7: a test removed, no longer collected or switched off

A PR could delete a test or switch one off and be reviewed as an ordinary one: rule 3
compares the test modules collected with those in the index, so a `git rm`, a move out of
`tests/` and a skip all pass it. The classifier now reads such a PR as a gate change, and
names each reason in the step summary: a test module removed, or renamed so that pytest no
longer collects it or moved out of `tests/`; a test definition removed, a name the file no
longer defines (a signature edit keeps its name and is not one; a rename, or a move to
another file, is); a line that skips, expects failure, switches a test off or ends the run
added; lines removed from a file under `tests/` that the API did not send. The threat model
names what rule 3 and rule 7 hold, and what review holds. Rule 3 is not changed.

### 2026-10-21 — rule 4: every sync builds the project with the locked backend

The sync of a gate installed the project through an isolated build, which resolves the build
backend from the index at the version a floor admits, unhashed, while the image built with the
backend `uv.lock` pins. `make sync`, `make sync-test` and `make red-first` now install the group
`build` and pass `--no-build-isolation-package gora`, as the image does, so no step of a gate
resolves an input outside the lock. `tests/unit/test_build_pins.py` reads every one of those
syncs. TESTING rule 3 states the interface.

### 2026-10-22 — rule 1: a check that is a target; what the image build reads

The amendment of 2026-10-21 made `make red-first` the demonstration, and it runs tests. A check
that is itself a target is shown by that target, green as it is and red with the defect in an
argument it takes, as #110 did with `RELEASE_GIT` and #118 with `LINUX_IMAGE`; nothing is
checked out or restored.
A defect in the inputs of the image build reaches no target: `make docker-build` builds
committed `HEAD`, so the only way in is a commit made and undone by hand, which is no
demonstration the repository runs. It waits for a target that builds the export of `HEAD` with
the defect applied and prints a verdict, as `make red-first` does.

### 2026-10-22 — rule 1: `make red-first CHECK=docker-smoke`

The entry above left a defect in the inputs of the image build without a demonstration the
repository runs. `make red-first` has a second mode for it. The export of `HEAD` is committed
under a fixed identity, with its tree checked against `HEAD`'s, and the export's own
`docker-smoke` runs under `env -i` with the few variables it needs, so nothing of the caller
reaches the build. The first run is the baseline (rule 2): it must exit 0 and must not print
`EXPECT`, and a baseline that does either ends the run with nothing applied. A kill needs both
halves of the second run, a non-zero exit and `EXPECT` in its output, because a failed pull or
a refused network exits non-zero too and is not the defect. A first reading of the proof took
the message of the lock check from the Dockerfile as `EXPECT`; the baseline refused it,
rightly, since BuildKit's plain progress prints the `RUN` command whole, so the text is in a
green log. `EXPECT` is therefore chosen from the failure's own line and counted in a green log
and in the red run. No verdict prints an exit code, since `make` ends every failed recipe with
exit 2. `tests/unit/test_red_first.py` holds the mode.

### 2026-11-05 — rule 7: GORA's base image is gate-defining

`deployments/docker/base.Dockerfile` (ADR-011) installs the Debian snapshot and git that the
release image carries, and the release image starts from its digest: a change to it changes
what every build of the release image is made of, as a change to the release Dockerfile does.
It is on the path list of `gate-change.yml` and in `GATE_PATHS` of
`tests/unit/test_gate_change.py`, which fails if the classifier does not list it. The workflow
that builds it, `.github/workflows/base.yml`, was already covered by the path prefix of the
workflows.
*Amended 2026-11-07 (ADR-011):* the entry said the release image "will" carry what the base
installs and "will" start from its digest; it does, since the entry "the release image starts
from the base, by digest; the Debian files leave its inputs".
*Amended 2026-11-07 (ADR-011):* the build is now `.github/workflows/own-image.yml`, which
`base.yml` and `scanner.yml` call; all three are under the path prefix of the workflows.

### 2026-11-07 — the statements about the release image follow its base

ADR-011 (the entry "the release image starts from the base, by digest; the Debian files leave
its inputs") has the release image start from GORA's base image, so it installs no package and
declares no Python. Four statements of this ADR named the release image for what the base does
now: the inputs of the image build (rule 1), the Debian snapshot (rule 7), the Python declared
once (rule 5) and the base the release image "will" start from. Each has a note in place, and
the row of rule 5 reads as the files stand.

### 2026-11-07 — rule 7: GORA's scanner image is gate-defining

`deployments/docker/scanner.Dockerfile` (ADR-011, the entry "the image scan runs from GORA's own
scanner image, with its database in it") builds the image that scans the release image: Grype by
digest, and the vulnerability database downloaded when the image is built. A gate will name its
digest, so a change to the file changes which vulnerabilities fail a pull request, as a change
to the release Dockerfile changes what the image is made of; the file that carries the data
sources and their terms (`deployments/docker/scanner-data-sources.md`) is copied into the image
and is covered with it. Both are on the path list of `gate-change.yml` and in `GATE_PATHS` of
`tests/unit/test_gate_change.py`, as are the smoke script `scripts/gate/own-image-smoke.sh`
(under the prefix `scripts/gate/`) and the workflows that build the image (under the prefix of
the workflows). No scan is wired by this entry; it covers the files from the day they exist.

### 2026-11-09 — rule 5: the release's Python is declared where the release ships it

The row of rule 5 said that the exact Python is declared in `base.Dockerfile` and that CI and
`image-smoke` check the release image against it. That line is what the next build of the base
must contain; the release image ships the Python of the base digest its Dockerfile names, and
the two differ between the pull request that moves the base and the one that moves the digest
(ADR-011, the entry "the release Dockerfile declares the Python and the git it ships"). The
release Dockerfile declares what it ships beside the digest,
`versions.sh` and `image-smoke` read it there, and the row reads as the files stand. Rule 5's
demand is unchanged: each exact input is declared once where it is produced, and a test fails
when one is typed twice for the same fact.

### 2026-11-18 — rule 1: the proof goes in a comment on the pull request

The pull request description is the body of the squash commit (ADR-022, amendment of
2026-11-18), and the proofs had grown it from 9.8 KB (#168) to 50 KB (#174), mostly gate output
and defect patches. Rule 1 places the demonstration in a comment on the pull request, one per pushed round
that adds or changes a check, its first line the 12-character SHA of the head it was run on, its
last the `red-first: <n> failed` line; an earlier comment is never edited, and a comment is not a
review. The two sentences that said "description" are marked and kept. CI cannot see a comment,
so the review holds the rule, and the proof stays out of Git history: the test is what lasts.
