# ADR-016: A Gate Must Prove It Can Fail

**Status:** Accepted
**Date:** 2026-10-01

---

## Context

A green run of GORA's gates was read as evidence that a change is
sound. That reading holds only if each step could have gone red on
the defect it is there to catch. An audit on 2026-10-01 injected
defects one at a time: of 86 probes, 33 passed silently green, among
them a test file renamed out of the pattern, mutants that every step
let through in files covered at 100%, a sync that rewrote its own
lockfile, and a suppression added in the same diff as the defect.
The probe itself read zero twice before it was calibrated: a probe,
too, can be a gate that cannot fail.

## Decision

A check counts as a gate only if it has been shown to go red on a
defect of the class it claims to catch. This covers a CI step, a
`make` target, a test that guards an invariant and an audit probe. A
green result from a check never seen red is not evidence.

1. **Red first.** A new or changed gate step, guard or invariant
   test comes with a demonstration that it fails, made by
   `make red-first`: named tests run on an export of committed
   `HEAD`, green first, then with the defect applied (files from a
   base commit or a patch), and the proof is that they fail. A check
   that is itself a target is shown by that target, with the defect
   in an argument it takes. A defect in what an image build reads is
   shown by `make red-first CHECK=docker-smoke`, whose failure text
   `EXPECT` is measured from the red run and absent from a green
   log. The proof goes in a comment on the pull request, never in
   its description: its first line is the 12-character SHA of the
   head it ran on; then, for each check, what it guards, the
   command, the defect, and the last line `red-first: <n> failed`.
   An earlier comment is never edited, and a comment is not a review
   (L25). TESTING rule 4 holds the interface.
2. **Calibrate before you count zero.** A check that asserts an
   absence first shows that it registers the presence; a zero from
   an uncalibrated probe is recorded as not measured.
   `make red-first` applies no defect unless the named tests are
   green on `HEAD`.
3. **The suite guards its own size.** On a full run every `.py`
   file under `tests/` in the git index is collected, or is listed
   as a non-test module in `tests/conftest.py`. The guard compares
   with the index, never with a remembered number or with a glob.
4. **A gate step does not repair its input.** Steps run in check
   mode on committed inputs: `uv sync --locked`, the formatter
   checks, no cache anywhere (uv, ruff, mypy, pytest, the image
   build), and `make verify-export` runs the gate on committed
   `HEAD` in a fresh export.
5. **A step's scope is what it reads.** mypy reads `src/gora` and
   `tests`. Each exact input is declared once, where it is produced,
   and `tests/unit/test_build_pins.py` fails when one is unpinned,
   typed twice, or two pins disagree. When a scope is narrower than
   its claim, the scope is widened or the claim narrowed in writing.
6. **Every law and invariant has an enforcement class:** `test`,
   `runtime-check`, `CI-step` or `review-only`, stated in the law
   table of the map (release-model section 10), not in an ADR.
   `review-only` is a valid answer when it is written down; an
   invariant with no stated class is unenforced.
7. **Gate-defining files are part of the gate.** The workflows and
   actions, the Makefile, `scripts/gate/`, every configuration a
   gate's tool reads and every file that changes what a gate sees,
   `uv.lock`, the Dockerfiles and their inputs, an inline
   suppression of a gate's tool, and a change that removes a test or
   switches one off. The list is `gate-change.yml`'s, held by
   `tests/unit/test_gate_change.py`. A pull request that touches one
   is a gate change: the commit status `gate-change`, which the
   ruleset of `main` requires, stays red until the owner adds the
   label `gate-change-reviewed` while the event's head is the pull
   request's head. The check is defined on the base branch
   (`pull_request_target`), reads only the changed paths and their
   patches, and runs nothing from the pull request; it runs only
   while the repository's Actions policy allows that event
   (gora-infra ADR-0002).

   Threat model, an accepted risk: in a solo repository the owner is
   the only reviewer. The suite guard of rule 3 and the base-defined
   check back that review; the check makes a gate change visible, it
   does not make it reviewed.

Not decided: whether mutation testing becomes a standing mechanism.
Falsifiability is measured with hand-written mutants and
defect-injection probes, repeated by hand when gate steps change
materially.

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

- A green result carries its falsifier: for each gate step it is
  known which defect class turns it red.
- Each new check costs one red demonstration; this applies to checks
  and gates, not to every change.
- Some invariants end up `review-only`, and that is recorded rather
  than implied.
- Not covered: rule 3 holds on a full run only; the check cannot
  tell who added the label; a run replaced by a newer event leaves
  the head without a passing status, which fails closed.
