---
status: accepted
date: 2026-12-06
decision-makers: the maintainer
---

# A change of documents only inherits its base's source and behaviour checks

## Context and Problem Statement

ADR-021 places the gates by what they read: the source checks run once per commit, the behaviour
checks on every supported platform (section 4), and a commit is green when CI is green (section
5). `ci.yml` runs both on every pull request and every push to `main`, whatever the change. A
change that touches only documents waits for two image builds and the whole suite on two
platforms, though none of them reads what it changed; the documents have had their own check,
`docs.yml`, since the move to the workspace law. A path filter on `ci.yml` is no way out: its
jobs are required checks, and a workflow a path filter skips never reports, so the merge waits
for ever.

## Considered Options

* Inherit: a first job classifies the change; when every path is a document, `check`, `test`,
  `image` and `assemble` report success without doing their work.
* A path filter (`paths-ignore`) on `ci.yml`.
* A third-party action that lists the changed files.
* Keep running every check on every change.

## Decision Outcome

Chosen option: "Inherit", because it is the only one that keeps every required check reporting
while sparing a documents-only change the work. A path filter leaves the required checks
"Expected" and blocks the merge; a third-party action adds a pinned input and a supply-chain
dependency to a gate file for what a short script does; running everything is the cost this
record removes.

A commit whose every changed path is a document changes no input of the source checks or of the
behaviour checks, so their result is the result of its base, where the full CI passed; the
commit's own result is `docs` (doc-lint). ADR-021 section 5 holds: such a commit is green when
its CI is green, and its CI is its base's result and `docs`.

Nor does such a commit reach a release. The list of documents shares no path with the inputs of
the artifact (`artifacts/gora/artifact.yaml`: `src/**`, `pyproject.toml`, `uv.lock`, `LICENSE`,
`NOTICE`, the Dockerfile) or with what the Dockerfile copies (`deployments/docker/Dockerfile`,
its `COPY` lines). `candidate.yml` builds an image only for an artifact `gora changes` names, and
`verify.yml` and `stage-loop.yml` run from `Candidate`, not from `CI`: a documents-only commit on
`main` is never a candidate, and nothing waits for its `CI` result.

* **The list of documents** is a literal in `scripts/gate/scope.sh`, one place: everything under
  `docs/` and under `.claude/` but a shell script, a Markdown file at the root, `.lint-exceptions`,
  `.ls-lint.yml` and `.markdownlint-cli2.yaml`. Everything else is code: a name ending in `.sh`
  wherever it is (the source checks run shellcheck on every tracked `*.sh`), every `.md` below the
  root outside those two directories, and all of `.github/`.
* **No source or behaviour check reads a path of the list**; `docs`, the documents' own check,
  reads them. A source or behaviour check that starts to read one removes that path from the list
  in the same pull request. This is the decision's falsifier: such a check reading a listed path
  makes a documents-only commit's inherited result false. The script and its list
  are gate files (ADR-016 rule 7), so a change to either waits for the maintainer's review.
* **The diff** is the change against its base, a rename listed on both sides: on a pull request,
  the merge commit the run checks out against its first parent, the base it merges into (the
  event's base commit may lag behind it and would add other commits of `main`); on a push, the
  commit before against the commit pushed.
* **It fails closed.** No answer (the classifier failed or was cancelled), an empty diff, a push
  with no commit before it (a new branch) or a diff that fails: the full CI runs.
* **A skipped job reports success** to a required check when its own condition skips it (GitHub
  Docs, "Troubleshooting required status checks"). A matrix job runs and skips its steps
  instead, so that it reports under its expanded name.

### Consequences

* Good, because a documents-only pull request waits for `docs`, the title check and the
  gate-change check, seconds instead of the build and the suite.
* Good, because the classifier is a short shell script, tested offline, with no new pinned input.
* Bad, because the invariant is held by review: a check that starts to read a listed path and
  leaves it on the list makes a documents-only commit green without running. The window is
  bounded: such a commit is never a candidate, and the next change of code runs the full CI over
  the whole tree.
* Bad, because a matrix job still starts a runner to report its success.

### Confirmation

The unit test of the classifier and of `ci.yml`'s conditions, with its red-first proof; and the
first documents-only pull request after the merge, on which the required checks report success
without running and the merge is allowed.
