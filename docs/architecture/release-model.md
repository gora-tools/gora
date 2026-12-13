# Release model

This is the map of how an artifact travels from a merge on `main` to production, and of the laws
that hold on the way. The decisions behind it are Architecture Decision Records:
[ADR-022](../adr/0022-lifecycle-on-trunk.md) decides the lifecycle on trunk;
[ADR-023](../adr/0023-command-model-and-stage-loop.md) the stage loop and the commands;
[ADR-024](../adr/0024-versions-and-promotion.md) the versions and the order of promotion;
[ADR-025](../adr/0025-dependencies-and-migrations.md) that artifacts have no dependencies;
[ADR-026](../adr/0026-release-repository.md) the files of the release repository, who writes them
and their schema; [ADR-027](../adr/0027-release-record.md) the release record: verification
results, signers, the journal, the change log and the Release BOM.

This map holds what is in force now. An ADR holds a decision and its reasons as of its date:
where this map and an ADR's decision disagree, the map has a defect. An ADR's context and
consequences describe its date (ADR-021's consequences still say that `make verify` runs both
kinds of check, which #251 changed); the present is this map, `AGENTS.md` and `TESTING.md`.

**The rule for every change.** A change, a recommendation or a plan that contradicts a law
below stops there: it is raised with the maintainer, never worked around and never
reinterpreted. A law changes only through an ADR.

## 1. Vocabulary

GORA's verb is **promote**. In this model an artifact is promoted or it stays where it is; "release"
is not an event and not a verb. The word survives only in names already fixed: the product, the
file `release-policy.yaml`, and nouns the ADRs use (release repository, release files, release
state, Release BOM, release record).

| Term | Meaning |
| --- | --- |
| Project | One release repository: one policy, one `state/` tree, one system whose artifacts are promoted through the same stages and roll back together. The same for one artifact or a hundred; the artifacts may be built in any number of code repositories. A separate system is a separate project. |
| Artifact | One deployable unit, identified by an OCI digest (for GORA itself, an image index). Written in any language: GORA sees the digest and its evidence, never the build. |
| Release files | What a release repository holds for GORA: `release-policy.yaml` and each artifact's declaration `artifacts/<artifact>/artifact.yaml`, which people write; the `state/` and `rejections/` trees, which only GORA writes; `.github/CODEOWNERS`. Nothing else. |
| Release repository | The repository of a project's release files and of GORA's pipeline, always separate from every code repository (ADR-019 section 1). |
| Code repository | A repository an artifact is built in; GORA tags its source commits `vX.Y.Z-rc` and `vX.Y.Z` there (ADR-022 section 6). |
| State | The `state/` tree: one file per artifact and stage, `state/<stage>/<artifact>.yaml`, with the digest the stage holds, its version and the pointer to its evidence. A state commit is a commit on the release repository's `main` that changes it. |
| Owners | The code owners `.github/CODEOWNERS` names: the release owners own the policy and that file, a team owns its artifacts' declarations. Every change of policy is its owners' decision (L25). |
| Inputs | The paths whose change changes an artifact, declared in its declaration as path globs. Release files are never inputs. |
| Candidate | A commit on the code repository's `main` whose artifact inputs differ from those of the artifact's newest registered candidate; an artifact with none takes the first build GORA registers. Built once by the code repository's CI, verified and registered by GORA. |
| Build pointer | The registry tag `src-<commit>` a build leaves on its digest, by which GORA finds the build; it carries no trust (ADR-022 section 6, ADR-026 section 9). |
| Registration | GORA's step that turns a verified build into a candidate: it computes the version and creates the tags. |
| rc version | `X.Y.Z-rc`, a candidate's version in every stage before `prod`. Each candidate has its own. |
| Final version | `X.Y.Z`, the same digest once it has entered `prod`. |
| Stage | One of exactly three environments, `dev`, `staging` and `prod`, in that order (ADR-004). |
| Promotion | A pull request, opened by GORA, that moves a digest into a stage. Never a build. |
| Gate | What a promotion PR needs before the code host's auto-merge merges it: `auto`, the other required checks; `approval`, those and the reviews of the groups the policy names. Nobody merges by hand. |
| Verification | A check of a stage after its deployment (`deploy`, `smoke`, `e2e`), reported by the CD or a test system as the commit status `<stage>/<artifact>/<name>` from the reporter the policy names. |
| Verified | A version is verified in a stage when, in the stage's latest holding of it, the result of every verification of that stage, for that artifact, is green from its reporter: a verification's result is red when one of its results is red, else green when one is green, else neither (ADR-024 section 3). Its results are its commit statuses on the setting commit, while the host keeps them, and GORA's signed attestations of each result on the digest, which record it. It stays verified after the stage moves on. |
| Offered | A version is offered to a stage when it is not rejected, newer than the version the stage holds, not passed over there before, and verified in the stage before (for the first stage, registered). |
| Eligible | An offered version whose evidence passes: it may enter the stage. |
| Reject | A recorded decision of a person whom policy allows, that a version is bad (both names of its digest, rc and final): it never moves forward and is never a rollback target. |
| Rollback | A forward promotion to a digest the stage held before, asked for by a person whom policy allows, in an emergency. Kind A: one artifact, whose version left is rejected. Kind B: a whole platform state, rejecting the versions of the artifacts the request names. |
| Held | The state of an artifact in a stage after a rollback: GORA opens nothing for it there until a person asks. |
| Platform state | A state commit that changed what `prod` holds, tagged `prod/YYYY.MM.DD.N` in the release repository. |
| Law | A rule of the model, the same for every project, not configurable; section 10 says what holds each. |
| Policy | A project's declaration inside the laws, in `release-policy.yaml` (stages, gates and their approvers, verifications and their reporters, builders, the attesters of GORA's verification summaries, who may ask for what) and the artifacts' declarations (each artifact, its inputs and builders, and the approvers and verifications it adds). |
| Retire | To remove an artifact: people delete its declaration, then a GORA PR deletes its state files. Its name is never used again (ADR-026 section 14). |

## 2. The lifecycle

A project's repositories, and who writes what in each (ADR-019 sections 1 to 4, ADR-022
section 6). A solid arrow is a write, labelled with its writer; the dotted one is a read.

```mermaid
flowchart LR
  subgraph CR["code repository"]
    CI["CI on main"]
    SC["source<br/>commit"]
  end
  subgraph REG["registry"]
    D[("digest<br/>src-commit<br/>X.Y.Z-rc<br/>X.Y.Z<br/>attestations")]
  end
  subgraph RR["release repository"]
    P["GORA's<br/>pipeline:<br/>reconcile;<br/>App's secret,<br/>main only"]
    AT["GORA's<br/>attester"]
    S[("state/<br/>rejections/<br/>tags prod/*")]
  end
  H["people:<br/>owners"]
  CDS["CD and<br/>test systems"]
  H -->|"people: pull requests"| CR
  H -->|"people: policy,<br/>declarations,<br/>CODEOWNERS,<br/>reviews, requests"| RR
  CI -->|"CI: digest,<br/>provenance,<br/>src-commit"| D
  P -->|"GORA: X.Y.Z-rc, X.Y.Z"| D
  AT -->|"GORA's attester:<br/>summaries"| D
  P -->|"GORA's App: tags v*"| SC
  P -->|"GORA: its PRs,<br/>its status,<br/>prod/*"| S
  S -.->|"CD reads state/,<br/>deploys"| CDS
  CDS -->|"reporters:<br/>statuses"| S
```

The lifecycle of one change, from a branch to `prod`:

```mermaid
flowchart LR
  PR["pull<br/>request"] -->|"squash, tested<br/>as it lands"| M["commit<br/>on main"]
  M --> B["CI builds<br/>once: digest,<br/>provenance,<br/>src-commit"]
  B --> V["GORA's<br/>pipeline finds<br/>the build,<br/>decides,<br/>verifies"]
  V -->|"tag vX.Y.Z-rc<br/>on the source<br/>commit"| C(["candidate"])
  C -->|"gate: auto"| DEV["dev"]
  DEV -->|"gate: approval"| STG["staging"]
  STG ==>|"gate: approval<br/>final X.Y.Z,<br/>same digest"| PROD["prod"]
  PROD -.->|"tag prod/<br/>YYYY.MM.DD.N<br/>in the release<br/>repository"| S[("platform<br/>state")]
```

1. A developer branches from `main` and works on a short-lived branch, a feature, a fix or a
   hotfix alike. Its CI builds and tests, but nothing it builds is registered, tagged or
   promoted (L5).
2. The pull request is squash-merged; `main` receives exactly the tree that was tested (L2,
   L3). One pull request is one commit on `main`, and its title is a Conventional Commit (L11).
3. The code repository's CI builds the commit on `main`, once, and leaves the digest with its
   provenance under the build pointer `src-<commit>` (L7, L9). A build filter in CI saves work
   and decides nothing (ADR-019 section 3).
4. GORA's pipeline in the release repository finds the build by its pointer, decides from the
   artifact's inputs whether the commit is a candidate (L8), verifies the evidence (ADR-018),
   computes the version from the previous candidate's, or takes the initial version for the
   first (L11), and tags the source commit `vX.Y.Z-rc` in the code repository and the digest
   `X.Y.Z-rc` in the registry (L10; ADR-023 section 2). The candidate exists.
5. The stage loop opens the promotion PR into the first stage once the version that stage holds
   has finished its verifications. `dev` is `gate: auto`: the code host merges the PR once the
   required checks pass (L15).
6. Each next stage takes an eligible version, one that the stage before has verified, through a
   promotion PR that GORA opens itself and the code host merges when its gate is met (L12, L14,
   L15, L24). Nothing waits for a newer candidate (L13).
7. The promotion into `prod` records the final version `X.Y.Z` of the same digest. When it is
   merged, GORA tags the same source commit `vX.Y.Z`, its message ending with the trailer
   `Gora-final`, and adds the registry tag `X.Y.Z` to the same digest (L10, L13).
8. That merge changes `state/prod/`, what `prod` holds: it is a platform state, tagged
   `prod/YYYY.MM.DD.N` on that commit in the release repository (L17).
9. The CD system applies what `state/` says (ADR-019 section 6) and reports the result;
   the stage's verifications report theirs. GORA never deploys and never tests.

## 3. Branches and candidates

```mermaid
gitGraph
  commit id: "c10" tag: "v1.0.1-rc + v1.0.1"
  commit id: "c11 fix" tag: "v1.0.2-rc + v1.0.2"
  branch feature-a
  checkout feature-a
  commit id: "a1"
  commit id: "a2"
  checkout main
  commit id: "c12 feat" tag: "v1.1.0-rc"
  commit id: "c13 docs"
  commit id: "c14 fix" tag: "v1.1.1-rc + v1.1.1"
```

- `main` is the only long-lived branch (L1). Every branch starts from `main` and ends in one
  squash commit on it (`c12` is `feature-a`), and is deleted when it is merged (L6); `a1` and
  `a2` never become artifacts (L5). No branch starts from a version tag.
- `c13` changed no input of the artifact, so it is not a candidate (L8).
- Every version tag sits on the source commit its digest was built from: `v1.0.2-rc` and the
  final `v1.0.2` share `c11` (L10).
- `1.1.0-rc` was rejected in a stage and never entered `prod`, so `v1.1.0` does not exist. The
  fix is `c14`, a new commit on top of `main`, promoted through every stage. It carries `c12`'s
  feature with it, so an unfinished feature stays behind a flag: `main` is always promotable
  (L4).
- A hotfix is the same: an ordinary pull request to `main`, promoted through the same stages
  (L19).

## 4. Stages, gates and the order of promotion

The three stages are fixed (ADR-004); their gates and their approvers are policy, and the
mechanism is the same for every project. An artifact's declaration may add approvers and
verifications to a stage for that artifact, never remove them (ADR-026 section 5). A pipeline with
no person in it has every gate `auto`; one with a QA team gives `staging` QA's approvals:

```text
dev (auto) → staging (approval: team/qa) → prod (approval: release-owners)
```

QA approves the promotion into `staging` when it takes a version into testing, and tests it
there; the release owners approve the promotion into `prod`. Every stage before `prod` holds the
rc version; `prod` holds the final version. The digest never changes on the way (L12).

**The stage loop.** A merged promotion changes only `state/`; this loop moves the artifact
on, the same for every stage (ADR-023 section 8, ADR-024 section 4):

```mermaid
flowchart LR
  P["promotion PR<br/>opened by GORA"] -->|"gate met:<br/>host auto-merge"| M["state commit"]
  M --> D["CD deploys the stage's digest"]
  D --> V["verifications report<br/>deploy, smoke, e2e"]
  V -->|"all green: verified"| N["offered to the next stage"]
  V -->|"one red: failed"| F["goes no further;<br/>reject it, fix forward"]
  N --> P
```

- **Offered and eligible.** A version is offered to a stage when it is not rejected, it is newer
  than the version the stage holds, the stage has not passed it over before, and the stage
  before has verified it. It is eligible when, in addition, its evidence passes; a check that
  cannot complete is not a failure, and the run opens and closes nothing for it.
- **One at a time.** The loop opens a promotion into a stage only when the version the stage
  holds has finished its verifications: one red, or all green. A failed version does not block
  the stage; it goes no further. The loop never replaces an open PR; GORA closes one whose
  version is no longer eligible, and the loop proposes again.
- **An `approval` stage is offered every version the stage before verified, in order.** The
  loop proposes the oldest offered version, so QA is offered `1.0.2-rc` while `dev` already
  holds `1.1.0-rc`, and, if both pass, `prod` receives `1.0.2` and then `1.1.0`. GORA never
  skips a version there: while the oldest offered version is not eligible, the stage is blocked
  and shows why, until a person rejects that version or asks for a newer one.
- **An `auto` stage takes the newest eligible version.** Nobody is offered anything there, and a
  version it passes over is contained in the newer one; taking the oldest would let it fall behind
  `main` without limit.
- **A person may ask for any eligible version**, in any stage:
  `gora promote STAGE [ARTIFACT] --version VERSION`. The versions it passes over never enter that
  stage. Closing a PR is not a skip: in an `approval` stage the version waits for a person; in an
  `auto` stage the loop moves on when a newer version is eligible.
- **Nothing waits for a newer candidate.** A version moves when it is eligible, its turn has come
  and its gate is met, whatever has been registered since (L13, L20).
- **Gate.** `auto`: the other required checks pass. `approval`: they pass and the groups the
  policy names have approved the PR. GORA's required status turns green, and the code host's
  auto-merge, enabled when GORA opened the PR, merges it. GORA's status stays green only while
  the version is eligible. Approvals are reviews, never labels.
- **An approval binds to the promotion.** GORA recomputes its branch whenever `main` moves; an
  approval given on GORA's commit for that promotion stays while the branch carries exactly
  that promotion. A commit anyone else pushes to it turns GORA's status red. Only GORA's
  identity can set GORA's status.
- **Verifications.** The policy lists at least one per stage for every artifact. The CD and the test
  systems run them and report each as the commit status `<stage>/<artifact>/<name>` on the state
  commit that last changed the artifact's entry in the stage; GORA counts a status only on that
  commit and only from the reporter the policy names. A reporter posts red only for a check that
  ran to its end, and at most one final status for each holding and verification (ADR-024
  section 3). Argo CD reports `deploy` through its notifications controller, like any reporter
  (a status on another revision is not counted: section 13). The code host deletes commit statuses
  by age, so GORA attests each result it counts on the digest as a signed verification summary,
  and reads those once the statuses are gone (ADR-027 section 2).
- **Only forward.** A stage never takes a version older than the one it holds. Moving a stage
  back is a rollback, which a person asks for and which rejects (section 7).
- **No artifact stalls unseen (L24).** Every artifact in every stage is in exactly one state, the
  first that applies, shown by `gora status` with the time spent in it: retiring (its declaration
  has been removed, and GORA opens nothing for it but the PR that deletes its file);
  at the gate (one open
  promotion or rollback PR); held after a rollback; verifying; blocked, with the reason (the version
  the stage's order proposes cannot get a PR: a person closed it, a rejection is open, or its
  evidence fails; in an `auto` stage, also when no offered version is eligible); ready (GORA has not
  opened the PR yet); waiting for a newer version the stage before holds and is still verifying; in
  sync (nothing is offered; a newer version the stage before holds failed or was rejected there, or
  was passed over here, and `gora status` says which). It also shows whether the version the stage
  holds is verified, failed or rejected, and how many offered versions wait.
- **When it runs.** On a registration, a merge and a status, and as a periodic reconciliation,
  so a missed event delays the loop but never strands an artifact; a review does not start it
  yet (§13 #46). The re-check never holds back or batches a version, so it is not a schedule
  (L20). Each run computes from Git, the code host and the registry, and keeps no state of its
  own. Decided, not built (§13 #44, ADR-0031): GORA's server wakes the release repository's
  pipeline on a build's event in a code repository and on its own timer, with a published bound
  on the delay and its conditions.

One artifact, two developers, step by step (the history of section 3):

| Step | Event | dev | staging | prod |
| --- | --- | --- | --- | --- |
| 1 | Start | 1.0.1-rc | 1.0.1-rc | 1.0.1 |
| 2 | `c11` (`fix`) registered as `1.0.2-rc`; dev is `auto` | 1.0.2-rc | 1.0.1-rc | 1.0.1 |
| 3 | `c12` (`feat`) registered as `1.1.0-rc`; `1.0.2-rc` verified in dev, so dev takes `1.1.0-rc` and GORA proposes `1.0.2-rc` to staging | 1.1.0-rc | 1.0.1-rc | 1.0.1 |
| 4 | QA approves `1.0.2-rc` into staging and tests it there; its verifications are green; `1.1.0-rc` is verified in dev and waits its turn | 1.1.0-rc | 1.0.2-rc | 1.0.1 |
| 5 | Release owners approve `1.0.2` into prod: tags `v1.0.2` and `prod/2026.10.08.1` | 1.1.0-rc | 1.0.2-rc | 1.0.2 |
| 6 | QA approves `1.1.0-rc` into staging, finds a defect and rejects it | 1.1.0-rc | 1.1.0-rc | 1.0.2 |
| 7 | `c13` (`docs`) changes no input: no candidate | 1.1.0-rc | 1.1.0-rc | 1.0.2 |
| 8 | `c14` (`fix`) registered as `1.1.1-rc`; it passes dev and staging | 1.1.1-rc | 1.1.1-rc | 1.0.2 |
| 9 | Release owners approve `1.1.1` into prod: tags `v1.1.1` and `prod/2026.10.09.1` | 1.1.1-rc | 1.1.1-rc | 1.1.1 |

## 5. Versions

Two kinds of version, in separate namespaces, never compared with each other:

| Namespace | Example | Points at | Answers |
| --- | --- | --- | --- |
| Artifact version, git tag | `v1.0.2-rc`, `v1.0.2`; `api/v1.0.2` for an artifact declared after the first of its code repository | the source commit | what changed in the artifact (SemVer: a compatibility promise) |
| Artifact version, registry tag | `1.0.2-rc`, `1.0.2` | the digest | the same, for whoever pulls the image |
| Platform state | `prod/2026.10.05.2` | the state commit | what `prod` held, and since when (CalVer: no promise) |

How GORA computes an artifact version (L11):

- **From the previous candidate.** Over the first-parent commits after the artifact's previous
  registered candidate, up to and including this one, that changed the artifact's inputs, take
  the highest bump: a breaking change (`!` after the type or scope, or a `BREAKING CHANGE:` or
  `BREAKING-CHANGE:` footer) is major, and minor while the major version is `0`; `feat` is
  minor; anything else is patch, a revert included unless its own message says more. A change
  to inputs is at least a patch.
- **The first candidate** of an artifact is the first build GORA registers (ADR-024 section 1).
  It takes the artifact's initial
  version, declared in its declaration (a connect condition, section 9), whatever the commits
  before it say. The major version leaves `0` once, by `stable: true` in the declaration: the
  next candidate is at least `1.0.0-rc`. While a declaration made stable before its first
  candidate has an initial version below `1.0.0-rc`, registration refuses its first candidate
  (L11), and GORA's required status refuses the change of policy that makes it so (L23).
- **Tag prefix.** The first artifact ever declared for a code repository tags `vX.Y.Z` and keeps
  it when a second is declared; every later one prefixes its name, `api/vX.Y.Z`. Adding an
  artifact never changes another's tags (ADR-026 section 5).
- **Source.** GORA reads the commit message on `main`: the pull request title is its subject and
  the pull request body its body (repository settings, section 9). A subject that is not a
  Conventional Commit counts as a patch and is reported.
- **Never reused.** A rejected candidate, or one that never reaches `prod`, keeps its number; the
  next candidate is computed after it. `prod` may go from `1.0.2` to `1.1.1`: the number grew by
  at least the largest change it carries, which is the promise SemVer makes.
- **Order.** SemVer 2.0 precedence follows the history of `main`:
  `1.0.2-rc < 1.0.2 < 1.1.0-rc < 1.1.1-rc < 1.1.1`.
- **No build metadata, nothing inside the artifact.** A version is SemVer without `+…`
  (ADR-003). The artifact does not carry its version (jar manifest, assembly version,
  `package.json`); it carries its source commit as `org.opencontainers.image.revision` (L9),
  because one digest is first `X.Y.Z-rc` and then `X.Y.Z`. An application that shows its
  version reads it from its environment at deploy time.

```mermaid
flowchart LR
  SC["source commit c11 on main"]
  T1["git tag v1.0.2-rc<br/>at registration"] --> SC
  T2["git tag v1.0.2<br/>on entering prod"] --> SC
  R1["registry tag 1.0.2-rc"] --> D[("one digest<br/>sha256:...")]
  R2["registry tag 1.0.2"] --> D
  SC -. "built once into" .-> D
```

## 6. Platform states

The `state/` tree says which digest each stage holds, one file per artifact and
stage. It changes only through a GORA PR (L16), so every state of a stage is one commit on
`main`. A commit that adds, deletes or changes the content of an entry under `state/prod/`, the
last stage, is tagged `prod/YYYY.MM.DD.N` (L17); a platform state is the `state/prod/` tree at
that commit. With artifacts promoted on their
own, a platform of twenty services has several states a day, each a full picture of every
digest `prod` held at that moment.

- **Computed from history, not counted.** `YYYY.MM.DD` is the UTC committer date of the
  state commit; `N` is its position among that day's commits that changed what `prod` holds,
  in first-parent order. Running the computation again gives the same tag. A promotion every day
  of a month gives `prod/2026.10.01.1` to `prod/2026.10.31.1`; five in one day give `.1` to
  `.5`. There is no limit.
- **Ordered as numbers.** GORA orders states by the date, then by `N` as a number: `.10`
  follows `.9`.
- **A label of a state, not a promise.** CalVer has no major or minor; it says when, which is
  what audit and rollback need. Compatibility is the artifacts' SemVer.
- **Each artifact moves on its own.** A promotion PR moves one artifact; GORA has no
  dependencies between artifacts (L21). Whether versions of different artifacts work together,
  and in what order they reach a stage, is the project's.

The commits of `state/` on the release repository's `main`, each a merged promotion PR:

```mermaid
gitGraph
  commit id: "prod api 1.4.0" tag: "prod/2026.10.05.1"
  commit id: "dev api 1.5.0-rc"
  commit id: "prod db 7.1.0" tag: "prod/2026.10.05.2"
  commit id: "prod api 1.5.0" tag: "prod/2026.10.05.3"
  commit id: "dev api 1.5.1-rc"
  commit id: "rollback prod api 1.4.0" tag: "prod/2026.10.06.1"
```

`db 7.1.0` and `api 1.5.0` are two artifacts, each promoted on its own; the order is the
project's. The rollback in the last commit returns `api` alone; `api 1.4.0` runs on the schema
that `db 7.1.0` left because the project expands before it contracts (section 8).

## 7. Rollback

A rollback is a promotion forward to a digest the stage held before and that is not rejected.
It opens a promotion PR, creates a new state commit and, for `prod`, a new state tag. History
is never rewritten (L18).

```mermaid
flowchart TB
  subgraph KA["Kind A: one artifact"]
    A1["gora rollback prod api --to 1.4.0"] --> A2{"held by prod before<br/>and not rejected?"}
    A2 -->|"yes"| A3["PR: api to that digest,<br/>the version left rejected"]
    A2 -->|"no"| A4["refused"]
  end
  subgraph KB["Kind B: a platform state"]
    B1["gora rollback prod --to prod/2026.10.05.1<br/>--reject api"] --> B2{"no artifact forward,<br/>none to a rejected digest?"}
    B2 -->|"yes"| B3["PR: that state's digests,<br/>named versions rejected"]
    B2 -->|"no"| B4["refused"]
  end
  A3 --> N["merge: new state commit<br/>new tag prod/YYYY.MM.DD.N"]
  B3 --> N
  N --> H["held: GORA opens nothing for the<br/>moved artifacts until a person asks"]
```

- The commands in the diagram are those of ADR-023 section 2 (section 11 here).
- A rollback is an emergency, asked for with a reason by a person whom policy allows for that
  stage. The request is the decision: the rollback PR merges once the other required checks
  pass (ADR-023 section 10).
- Kind A returns one artifact, when the culprit is known. Kind B returns every artifact of
  `prod` to a named platform state in one PR, when several promotions came after the last good
  state, or as a recovery point.
- A rollback rejects. Kind A rejects the version it leaves. Kind B rejects, for each artifact
  the request names (at least one), the version the stage held before the rollback; a named
  artifact the rollback does not move is refused. A rejected version never comes back: the way
  on is a fix, a new candidate and every stage.
- **A rollback holds the stage.** Afterwards GORA opens no promotion into that stage for the
  artifacts the rollback moved until a person asks with `gora promote`; then the stage moves
  forward as usual (ADR-024 section 6). An artifact that had nothing to do with the incident is
  brought back that way, as soon as the incident allows; automation never undoes a rollback, and
  a version the stage passed over before never enters it.
- GORA computes the target and opens a PR; it never `git revert`s a state commit, which can
  hold the promotions of other artifacts made since (ADR-022 section 10).
- Kind B moves every artifact whose version in the named state differs from the one `prod`
  holds, a migration like any other; it is refused if that would move one to a newer version or
  to a rejected digest. An artifact the state does not contain, or one retiring or retired since,
  keeps its version.
- A rollback returns a stage to what it held before; it does not restore data. What an older
  version does when it runs again, including a migration's, is the project's (section 8).

## 8. Migrations

A database migration is an artifact like any other (L21): an image of the project's migration
tool (Flyway, Liquibase, Alembic, goose, an EF Core bundle), its own inputs (`db/**`), its own
SemVer versions, the same stages, the same loop and the same rollbacks. GORA promotes it; the
CD system runs it (a Kubernetes Job, an Argo CD PreSync hook, a pipeline step).

- **GORA has no rules of its own for migrations**, and no dependencies between artifacts: a
  migration and the services that use its database are separate artifacts, each promoted on
  its own (ADR-025).
- **The project owns compatibility.** Forward only, expand before contract, a schema that works
  with the service version before it, and the order in which a migration and a service reach a
  stage are the project's discipline, held by its CI and review, and by the people who approve
  at an `approval` gate. GORA does not read what a migration does.

## 9. What a project meets to connect

GORA sets the conditions; a project that does not meet them is not connected (ADR-019
section 3, L23). A project has one release repository and any number of code repositories
(ADR-019 section 1), and each kind has its own conditions.

### A code repository

- `main` protected: pull requests only, squash only, linear history, no force-push, no deletion.
- Every commit tested as it lands: required checks in strict (up-to-date) mode, or a merge
  queue where the host offers one, which adds throughput. GORA reads which from the host's rules
  and works in either mode (ADR-023 section 12).
- A required Conventional Commits check of the PR title; a squash commit takes the PR title as
  its subject and the PR body as its body.
- The repository deletes head branches after merge.
- GORA's App installed, its `contents: write` for its version tags alone (ADR-019 section 4);
  with GORA's server, Packages: read as well, for the build's event (ADR-0031).
- Tag rules: only GORA's identity creates a `v*` tag, and nobody updates or deletes one; nobody
  creates a `prod/*` tag (ADR-022 section 6).
- CI builds a candidate only from `main`, once, and leaves the digest with its provenance under
  the build pointer `src-<commit>`, its last write, after the signature and the provenance
  (ADR-0031); the image carries its source commit, not its version. A build filter in CI saves
  work and decides nothing (ADR-019 section 3).
- `main` always promotable: unfinished work behind flags.

### The release repository

- `main` protected: pull requests only, squash only, linear history, no force-push, no deletion;
  its squash commits take the PR title and body. It deletes head branches after merge and allows
  auto-merge.
- Every commit tested as it lands, promotions included: required checks in strict (up-to-date)
  mode, or a merge queue where the host offers one (ADR-023 section 12).
- Required checks include GORA's status, posted on every pull request to `main` (success when
  nothing is promoted) and bound to GORA's identity as its only source (on GitHub, the required
  check's expected source app), and a Conventional Commits check of the PR title that accepts any
  type, since GORA's own titles are `promote`, `rollback`, `reject`, `retire` and `migrate`
  (ADR-024 section 8, ADR-026 section 8).
- Only GORA's identity creates, updates or deletes `gora/*` branches (on GitHub, a branch
  ruleset on `gora/**` with GORA's App as its only bypass actor). GORA deletes its own merged
  branches itself (L6).
- Tag rules: only GORA's identity creates a `prod/*` tag, and nobody updates or deletes one;
  nobody creates a `v*` tag (ADR-022 section 6).
- GORA's own machine identity on the code host, with its minimal permissions (on GitHub, its
  GitHub App); its secret only where GORA's writes run: the release repository's pipeline,
  reachable only by the pipeline definition on `main` (on GitHub Actions, an environment whose
  deployment branches are `main` only), or GORA's server.
- The pipeline runs no code of a pull request: a workflow that can reach GORA's secret reads a
  pull request through the host's API. A public release repository keeps the host's default ban
  of `pull_request_target` and allows the event only to the workflow files a policy names, one by
  one (ADR-0029).
- Write access to the package of each artifact (on GHCR, the package's Manage Actions access): a
  setting a person makes, which `gora check` names, as does a registry write it refuses (ADR-023
  section 2).
- `.github/CODEOWNERS` the only code-owner file, its patterns anchored: the release owners own
  `/release-policy.yaml` and `/.github/CODEOWNERS`, every directory under `artifacts/` has an
  owner, and `/state/` and `/rejections/` come last with no owner (ADR-026 section 13).
- The approver groups and the groups who may ask exist on the code host as its teams (a short
  list may name host accounts; an email address is never an identity). The host's own
  required-review rules do not block GORA's PRs: `main` requires no host review, or GORA's
  identity is exempt from that rule alone.
- Every artifact declared in `artifacts/<artifact>/artifact.yaml` with its inputs, migrations
  included; an artifact's initial version, as `X.Y.Z-rc`, orders after every version tag of it
  that exists.
- The CD and test systems report each verification as a commit status, from the identity the
  policy names for it; Argo CD reports `deploy` through its notifications controller.
- The registry keeps every digest a stage holds or may roll back to, with its attestations,
  GORA's verification summaries included (ADR-027 section 2).
- Where GORA reads a repository's history, it reads a full clone of it, neither shallow nor
  partial (in a job on GitHub Actions, `fetch-depth: 0` and no filter), and never fetches
  (ADR-006, Git adapter).

A host or a plan that lacks one of these (protected branches with required checks, a required
status only GORA's identity can set, reviews that name their commit, protected tags) does not
connect; `gora check` names what is missing.

## 10. Laws

A law is held by one of four classes (ADR-016 rule 6), the one that holds it today: `test`, a
test in this repository's suite turns red on a violation; `runtime-check`, GORA's code refuses
it when it runs; `CI-step`, a CI job of this repository refuses it; `review-only`, a person's
review holds it. A law that is decided and not built is `review-only` until its mechanism exists,
and so is a setting of the code host, which nothing in this repository reads until `gora check`
(section 11) exists; for GORA's own repository those settings are code in gora-infra (ADR-022).
*Held by* names the mechanism or the setting. *Now* is one word, with the row of section 13
that says what is built: `built`, every mechanism the law names exists; `part`, some does;
`planned`, none does; `host`, a setting of the code host holds it; `contract`, the project
commits to it when it connects; `follows`, it holds as far as the laws it follows from do.

| # | Law | Decided in | Class | Held by | Now |
| --- | --- | --- | --- | --- | --- |
| L1 | One trunk. `main` is the only long-lived branch: no release, hotfix or develop branches, no cherry-picks. | ADR-022 §1 | `runtime-check` | registration refuses a commit off the first-parent chain of `main` and a build whose certificate names another ref | built (§13 #6) |
| L2 | Nothing is pushed to `main`. Every change is a pull request, squash-merged; history linear; no force-push, no deletion. | ADR-019 §2, ADR-022 §2 | `review-only` | ruleset `protect-main` | host |
| L3 | `main` never receives an untested combination: every commit is tested as the exact tree it lands as. | ADR-022 §2, ADR-023 §12 | `review-only` | required checks in strict mode; a merge queue where the host offers one | host (§13 #40) |
| L4 | `main` is always promotable: unfinished work is behind flags; a red `main` is fixed forward. | ADR-022 §1, §4 | `review-only` | the connect contract; review | contract |
| L5 | A feature branch produces no artifact: nothing built from it is registered, tagged or promoted, or pushed where candidates come from. | ADR-022 §4 | `runtime-check` | registration refuses a digest whose provenance or builder's certificate names a ref other than `main` | built (§13 #8) |
| L6 | A merged branch is deleted. GORA deletes its own `gora/*` branches; unmerged branches past the policy's age are reported, never deleted. | ADR-022 §13 | `review-only` | the repository setting that deletes head branches after merge | part (§13 #24) |
| L7 | GORA never builds. A code repository's CI builds each candidate once, with provenance, and leaves the build pointer `src-<commit>`, by which GORA finds the build and which it never trusts. | ADR-001, ADR-022 §3, §6, ADR-026 §9 | `runtime-check` | GORA has no build operation; the evidence check refuses a digest without its provenance | built (§13 #8) |
| L8 | A candidate is a commit on the code repository's `main` whose declared inputs differ from those of the artifact's newest registered candidate; an artifact with none takes the first build GORA registers. Release files are never inputs. | ADR-022 §4, ADR-026 §9 | `runtime-check` | registration refuses a commit that is no candidate, today only where the code repository is the release repository itself (§13 #2); the first build as the first candidate is not built | part (§13 #2, #6) |
| L9 | An artifact does not carry its version; it carries its source commit (`org.opencontainers.image.revision`). | ADR-022 §3 | `runtime-check`, `CI-step` | registration refuses an index whose revision is not a source commit; CI `assemble` refuses GORA's index without it | built (§13 #8) |
| L10 | Only GORA creates version tags: `vX.Y.Z-rc` on the source commit when it registers a candidate, in the first-parent order of `main`, never on an older commit after a newer one; and `vX.Y.Z` on the same source commit when that version first enters `prod`. A tag never moves. | ADR-018 §7, ADR-022 §6, ADR-024 §2, §10 | `runtime-check`, `review-only` | registration and the GitHub writer, which never moves a tag; tag rulesets `protect-release-tags` and `release-tags-creation` | part (§13 #37) |
| L11 | GORA computes each candidate's version from the previous registered candidate's and the Conventional Commits since it; a change to inputs is at least a patch; a version is never reused. | ADR-022 §5, ADR-024 §1 | `runtime-check`, `CI-step` | registration computes the version; the PR-title check, required in `protect-main` | built (§13 #6) |
| L12 | Promotion moves a digest that is not rejected and that the stage before held and verified (into the first stage, a registered candidate). Nothing is rebuilt; the final version is the rc version without `-rc`, on the same digest. | ADR-004, ADR-018 §4, ADR-024 §3 | `runtime-check`, `test` | the stage loop refuses a rejected candidate and one whose evidence fails, for the first stage only (`tests/unit/test_reconcile.py`) | part (§13 #21, #22) |
| L13 | A version becomes final only by entering `prod` through its gate. No eligible version waits for a newer one. | ADR-024 §2, §4 | `review-only` | GORA | planned (§13 #22) |
| L14 | At most one open GORA pull request per artifact and stage; a kind B rollback counts for every artifact it moves. The loop opens none while one is open; a person's request replaces an open promotion; while a rollback pull request is open, any other promotion or rollback of its artifacts into its stage is refused. A retirement counts as the open pull request of every pair whose file it deletes; a migration counts for none. | ADR-023 §6, ADR-024 §4, ADR-026 §8 | `runtime-check`, `test` | the stage loop keeps one promotion PR per pair, one branch per key, and never replaces it, for the first stage only (`tests/unit/test_reconcile.py`) | part (§13 #21, #22) |
| L15 | GORA never merges by its own decision, and nobody merges its PRs by hand. The code host's auto-merge merges a GORA PR once its gate is met: `auto`, the other required checks; `approval`, those and the reviews the policy names; a rollback, a rejection or a migration, those and the request of a person whom policy allows; a retirement of an artifact, those, once people have decided it. | ADR-013, ADR-023 §8, §10, ADR-026 §8, §14 | `test`, `review-only` | GORA's adapter has no merge operation; the gates are not built | part (§13 #39) |
| L16 | The state (`state/`) and the rejections (`rejections/`) change only through a GORA pull request: a promotion, a rollback, a rejection, the retirement of an artifact, or a migration that changes no content. A rejection's content never changes and it is never removed. | ADR-019 §2, ADR-026 §1, §7, §8 | `review-only` | a required check refusing a change to those paths from outside `gora/*`, and a migration that changes a `spec` | planned (§13 #41) |
| L17 | Every change to what `prod` holds is one commit on `main` that adds, deletes or changes the content of an entry under `state/prod/`, tagged `prod/YYYY.MM.DD.N`. A state tag never moves. | ADR-022 §9, ADR-026 §8 | `review-only` | tag rulesets `protect-state-tags` and `state-tags-creation`; GORA's tagging is not built | part (§13 #37) |
| L18 | A rollback is a forward promotion to a digest the stage held before and that is not rejected: one artifact (A) or a platform state (B). It rejects the version it leaves (A) or the versions the request names (B). History is never rewritten. | ADR-018 §4, ADR-022 §10, ADR-023 §10, ADR-024 §6, ADR-025 §3 | `review-only` | GORA refuses any other target | planned (§13 #22) |
| L19 | A hotfix is an ordinary pull request to `main`, promoted through the same stages. | ADR-022 §1 | `review-only` | follows from L1 and L12 | follows |
| L20 | No release train: no schedules, windows, freezes or batches. A version moves when it is eligible, its turn in the stage has come and its gate is met. | ADR-022 §12, ADR-024 §4 | `runtime-check` | GORA has no such feature; the policy schema refuses unknown fields | built (§13 #4) |
| L21 | GORA has no dependencies between artifacts and no kinds of artifact: a migration is an artifact like any other. Whether versions work together, and in what order they reach a stage, is the project's. | ADR-022 §11, ADR-025 §1, §2 | `runtime-check` | GORA has no such feature; the policy schema has no field for it | built (§13 #4) |
| L22 | GORA acts on a code host only as its own machine identity there (on GitHub, its GitHub App), never with a person's token, with the narrowest scope the host allows, a credential that expires, and its secret only where GORA's writes run (the release repository's pipeline, from `main` only, or GORA's server). The one exception is a job of that pipeline from `main`, which uses the run's own token: with `packages: write` for a registry write (the registry tag, or the push of GORA's verification summary) and with `contents: read` for the attester's read. | ADR-022 §14, ADR-023 §7, §11 | `runtime-check`, `test`, `review-only` | a read or a write refuses a token of a user account; tests of the workflows hold each token's source and permissions; the App's `main`-only environment and the ruleset `gora-branches` | part (§13 #33) |
| L23 | Policy cannot switch a law off; a change of policy that would break one is refused by GORA's required status, and a project whose policy breaks one is not connected. | ADR-022 §15, ADR-026 §13 | `review-only` | GORA's required status; the schema is loaded only by the commands that read release files | planned (§13 #41) |
| L24 | No artifact stalls unseen: every artifact in every stage is in exactly one state, the first that applies. GORA opens each next promotion itself: into an `approval` stage the oldest offered version once it is eligible, into an `auto` stage the newest eligible version; a person may ask for any eligible version. After a rollback GORA opens nothing for the artifacts it moved until a person asks. The state *retiring* is an artifact's only (section 4). | ADR-023 §8, §9, ADR-024 §4, §6, §10, ADR-026 §14 | `review-only` | GORA's stage loop, on events and as a periodic reconciliation; `gora status` | planned (§13 #22) |
| L25 | Every change to policy is its owners' decision. A pull request that changes the policy, the code-owner file or a declaration is decided, path by path, by the owners the base branch names (the release owners for a path with none): an owner reviewed exactly that change, approving it or, as the one who opened it, with an `/approve` review, and no owner asks for changes. | ADR-026 §13 | `review-only` | GORA's required status; until it exists, the maintainer's `/approve` review | planned (§13 #41) |

### Invariants

The invariants of the decisions, each with its class today, by the same rule as the laws.

| # | Invariant | Decided in | Class | Held by | Now |
| --- | --- | --- | --- | --- | --- |
| I1 | The loader's refusals; core-schema types only, no timestamp | ADR-026 §10 | `runtime-check`, `test` | the loader and the models, at every command that reads release files | built (§13 #4) |
| I2 | Path and content agree; no other file under `artifacts/`, `state/`, `rejections/`; a release file is a regular file; grammars; one namespace of names, never reused | ADR-026 §3, §14 | `runtime-check`, `test` | the loader; GORA's required status is not built | part (§13 #4) |
| I3 | Policy limits (every stage names who may ask for `promote` and `rollback`); declaration limits (adds only; approvers only on `approval` stages; a non-empty set of approver groups per artifact and `approval` stage; numbers within a group's members) | ADR-026 §4, §5 | `runtime-check`, `test` | the rules between the files of one commit; the members' count is not built | part (§13 #4) |
| I4 | Tag prefix rule; prefix fixed once tagged; repository and image changed only to ones that hold the artifact's tags and digests; `initialVersion` fixed once a candidate is registered; `stable` never back to `false`; builder switch | ADR-026 §5 | `review-only` | policy validation across commits, not built | planned (§13 #5) |
| I5 | Inputs are paths of the code repository, so no release file is ever an input | ADR-026 §1, §9 | `runtime-check`, `test` | input matching removes the release paths from every input set, today only where the code repository is the release repository itself (§13 #2) | built (§13 #4) |
| I6 | A new declaration with `stable: true` has an `initialVersion` of at least `1.0.0-rc`; the first candidate of one turned `stable` before it is at least `1.0.0-rc`: registration refuses it, and GORA's required status refuses the change, until `initialVersion` is raised | ADR-024 §1, ADR-026 §5 | `runtime-check`, `test` | registration; GORA's required status is not built | part (§13 #6) |
| I7 | Canonical bytes; every file GORA writes is in the policy's schema version; that version supported by the running GORA and the one before; versions of the policy and the declarations in order; conversions lose nothing both ways | ADR-026 §10, §12 | `runtime-check`, `test` | the canonical writer; conversions and GORA's required status are not built | part (§13 #4) |
| I8 | A migration changes no content | ADR-026 §8 | `review-only` | `gora migrate` and the required check of L16, not built | planned (§13 #20) |
| I9 | Committed schemas equal the generated ones | ADR-026 §11 | `test` | the drift test | built (§13 #4) |
| I10 | The policy digest is stable for the same documents | ADR-026 §15 | `test` | RFC 8785 serialisation | built (§13 #4) |
| I11 | Retiring an artifact (two pull requests, its name never used again), declarations first, what a tightening narrows | ADR-026 §14 | `review-only` | GORA's required status on policy changes | planned (§13 #41) |
| I12 | The code-owner file of ADR-026 section 13 | ADR-026 §13 | `review-only` | `gora check`; GORA's required status | planned (§13 #5) |
| I13 | A user approves once; `reject` and `migrate` name someone; no signer is both a builder and an attester; a reason is one line; a public key has a supported form, on its curve, not of small order | ADR-026 §3, §4, §7, ADR-027 §7 | `runtime-check`, `test` | the models of `gora.tools/v1alpha1` | built (§13 #4) |
| I14 | An input glob matches the paths git's `glob` pathspec matches | ADR-026 §9 | `test` | input matching, against the real git binary | built (§13 #4) |
| I15 | Every counted result in a final state has an attestation; a newer one adds one | ADR-027 §2 | `review-only` | the stage loop, not built | planned (§13 #16) |
| I16 | Only a run with GORA's write identity attests; a read or a dry run writes nothing | ADR-027 §2 | `review-only` | the stage loop, not built | planned (§13 #16) |
| I17 | An attestation counts only when signed by a named attester and bound to the holding's digest, stage, artifact, setting commit and policy digest | ADR-027 §2, §7 | `runtime-check`, `test` | the evidence check, for GORA's summary of it; a stage result's attestation is not built | part (§13 #15) |
| I18 | For each verification, the union of its counted results decides: red over green over neither | ADR-024 §3, ADR-027 §2 | `test` | the eligibility computation of the first stage | part (§13 #21) |
| I19 | A signer is a Sigstore identity with its instance, or a public key; a key signature needs no log | ADR-027 §7 | `runtime-check`, `test` | signature verification, the public instance only | part (§13 #9) |
| I20 | A record's times are within the bounds of ADR-027 section 7 | ADR-027 §7 | `runtime-check`, `test` | GORA's summary: its `timeVerified` within five minutes of the reading | part (§13 #15) |
| I21 | An attester's key is reachable only by the attesting job | ADR-027 §7 | `review-only` | the reference workflow; review; no attester is a key yet | planned (§13 #9) |
| I22 | A CI identity counts only from a certificate whose source repository identifier, source ref and, for a builder, source commit are the ones its role requires | ADR-027 §7 | `runtime-check`, `test` | the binding of a certificate to its role, in the evidence check | built (§13 #7) |
| I23 | An attester that is a Sigstore identity is a reusable workflow at `main`, called only from the release repository; its jobs run in a `main`-only environment, run a GORA image by digest and attest only results they read from the host; what a run in another repository signs with that identity is refused | ADR-027 §7 | `test`, `review-only` | `.github/workflows/attest.yml`, held by its test; review | built (§13 #15) |
| I24 | No signer is both a builder and an attester | ADR-026 §4 | `runtime-check`, `test` | the policy model | built (§13 #4) |
| I25 | An attester is removed only when no holding a stage holds or may roll back to depends on it alone | ADR-027 §7 | `review-only` | GORA's required status | planned (§13 #41) |
| I26 | An expired required check of an open GORA pull request runs again | ADR-023 §8, ADR-027 §1 | `review-only` | the stage loop | planned (§13 #22) |
| I27 | A process without a person writes its journal to the stream; a person's command to the file | ADR-017, ADR-027 §3 | `test` | the sink | built (§13 #14) |
| I28 | The change log of a range is the commits that compute the version, in the stated form and order | ADR-027 §4 | `test` | the change log computation | built (§13 #17) |
| I29 | A version tag's message carries its change log, written once; no change log enters `main` | ADR-027 §4 | `runtime-check`, `test` | registration, for the rc tag; final tagging is not built | part (§13 #17) |
| I30 | An rc tag's message ends with its trailer, read back only when it agrees with the tag's name; whoever reads it checks the digest again | ADR-027 §1 | `runtime-check`, `test` | registration and `gora changes`; the stage loop | built (§13 #17) |
| I31 | The same stage at the same commit gives the same Release BOM bytes | ADR-027 §5 | `review-only` | the BOM computation, not built | planned (§13 #20) |
| I32 | An SBOM's form is checked, never its content | ADR-027 §6 | `runtime-check`, `test` | the evidence check | built (§13 #8) |
| I33 | No secret is read from a file: settings come from the environment only, and a `.env` in the working directory is ignored | ADR-017 | `test` | the settings, shown in a child process | built (§13 #14) |
| I34 | The journal's path, its sink, its files, one write per event, a torn line never merging with the next event, the failure policy and its exit codes | ADR-017 | `test` | the sink and the CLI | built (§13 #14) |
| I35 | No secret in an event, by name and by value | ADR-017 | `test` | `tests/integration/test_audit_secrets.py` | built (§13 #14) |
| I36 | No rotation of the journal, until something automatic appends to its file | ADR-017 | `review-only` | a run without a person writes to the stream (I27), so nothing automatic appends to the file | follows |
| I37 | Tests never touch the real home | ADR-017 | `test` | the conftest fixture | built (§13 #14) |
| I38 | The server verifies what comes in before it reads it; its pod, its network and its secrets are hardened | ADR-019 §5 | `review-only` | there is no server | planned (§13 #34) |
| I39 | GORA's signing keys are held by a signer that never releases them; a JWT only creates installation tokens; a token serves one operation and is revoked when it ends | ADR-023 §11 | `review-only` | there is no signing adapter; a token serves a job | planned (§13 #32) |
| I40 | Exactly three stages: `dev`, `staging`, `prod`, in that order | ADR-004 | `review-only` | the schema requires only a list that ends with `prod` and names no stage twice | planned (§13 #42) |
| I41 | A version maps to one digest, for all history | ADR-003 | `runtime-check`, `test` | `create_tag` never moves a tag; the GHCR tagger refuses a tag on another digest | built (§13 #12, #31) |
| I42 | A release repository's pipeline runs no code of a pull request; a public one keeps the host's default ban of `pull_request_target` but for the workflow files a policy names | ADR-0029 | `review-only` | review of the workflows, which are gate files; the host's ban on a public release repository | planned (§13 #43) |
| I43 | `domain` imports nothing of GORA outside `domain/`; services import no adapter; in `services/`, every module is a scenario or in `ports/`; a port imports of GORA only `domain/`, and no other port; adapters import no scenario, and of GORA's modules only `transport/`, `api/` and `main` reach an adapter; every directory of code under `src/gora/` is a package | ADR-008, ADR-0030 | `CI-step`, `test` | `lint-imports pyproject.toml` and ruff's `INP001` in `make check`; `tests/unit/test_layers.py` (the contracts are complete, every directory of code is a package, `lint` reads `pyproject.toml`) | built (§13 #36) |
| I44 | A package exists when it holds code | ADR-008 | `test` | `tests/unit/test_packages.py` | built (§13 #36) |

## 11. Commands

One grammar for the CLI, the HTTP API and Slack (ADR-023). Commands that write are named by
their verb; commands that read, by what they show. `-p` selects the project, a release
repository, else `GORA_PROJECT`; none is taken from a clone (ADR-023 section 3). The artifact is
named unless the project has only one. The help shows the commands in three groups (ADR-023
section 2); the API routes are under `/v1/projects/{p}/` unless absolute (ADR-023 section 4).
What is built today differs: section 13, rows 20 and 21.

**Daily, for people.**

| Command | Does | API |
| --- | --- | --- |
| `gora status [STAGE] [--artifact PATTERN]` | what each stage holds and its L24 state; `--artifact` filters by a glob on the name, a view and not a group | `GET stages[/{s}]` |
| `gora history STAGE` | the commits of the release repository that changed the stage; for `prod`, its platform states | `GET stages/{s}/states` |
| `gora changelog ARTIFACT [--from V] [--to V]` | what changed in a range of versions, from the commits that make them | `GET artifacts/{a}/changelog` |
| `gora check` | whether GORA is configured and every adapter answers, and whether the project meets the conditions of section 9, the release repository's access to each artifact's package included | `GET check` |
| `gora promote STAGE [ARTIFACT] [--version VERSION]` | ask for a promotion: the next one the loop would open, or, with `--version`, a skip forward to that eligible version; it also lifts the hold after a rollback | `POST stages/{s}/promotions` |
| `gora reject ARTIFACT VERSION --reason R` | record a rejection | `POST artifacts/{a}/versions/{v}:reject` |
| `gora rollback STAGE ARTIFACT --to VERSION --reason R` | rollback kind A; rejects the version left | `POST stages/{s}:rollback` |
| `gora rollback prod --to STATE --reject A[,A…] --reason R` | rollback kind B; rejects the named versions | `POST stages/{s}:rollback` |

**For pipelines.**

| Command | Does | API |
| --- | --- | --- |
| `gora reconcile [--head COMMIT] [--status-context CONTEXT]` | one run of the stage loop, the one command the release repository's pipeline runs: it registers every new build it finds through its pointer, as `register` does, then moves every artifact and stage; with `--head`, it checks that the commit of the release repository's `main` it was started for is a promotion GORA's trailers agree with; never a person's request, and it lifts no hold | none: the pipeline's command |
| `gora summary ARTIFACT --digest D` | the verification summary of a digest's evidence check, computed again, for the policy's attester to sign, or `present` | `GET artifacts/{a}/summary` |
| `gora digest STAGE [ARTIFACT]` | the digest a stage holds, for deploy-on-merge | `GET stages/{s}/artifacts/{a}` |

**Setup, diagnosis and rare.**

| Command | Does | API |
| --- | --- | --- |
| `gora register ARTIFACT [COMMIT]` | registration of one commit by hand, by default the newest first-parent commit of the code repository's `main`: finds its build through its pointer, verifies its evidence, computes the version and creates the rc tag and the registry tag | `POST artifacts/{a}/candidates` |
| `gora changes [--source REPOSITORY] [COMMIT]` | which artifacts' inputs changed at a commit | `GET changes` |
| `gora migrate [--print [--to VERSION]]` | rewrite GORA's files in the policy's schema version through a PR; `--print` writes people's files converted to standard output | `POST state:migrate` |
| `gora bom [STAGE] [--at STATE\|COMMIT]` | the composition of a stage, as a CycloneDX document; by default `prod` at its newest platform state | `GET stages/{s}/bom` |
| `gora branches` | unmerged branches past the policy's age | `GET branches` |
| `gora version` | revision and version | `GET /v1/version` |

- No `approve`, `merge` or `signoff` command: an approval is a review on the code host (L15).
- A write runs only with GORA's machine identity (L22); elsewhere only `--dry-run`, which
  prints the plan. Every write is idempotent; `--output json` prints the API's body; a refusal
  names the law.
- `/gora` in Slack takes the same words: `/gora -p cally status prod`.
- GORA's PR titles are Conventional Commits (ADR-024 section 8), and its promotion and rollback
  PRs end with a Git trailer, one line per artifact (ADR-023 section 6):
  `Gora-promotion: <stage> <artifact> <version> <digest>`.
- GORA writes no personal data into Git; who asked and who approved stay in the host's records
  and the audit journal (ADR-017).

## 12. Outside the model

- Release branches, cherry-picks and backports.
- Two major lines in production at once (for example `v10` and `v11`, each maintained). Not
  in GORA's core; it would need its own ADR.
- A fourth stage, or stages chosen per project: the stages are exactly three (ADR-004), and a
  fourth would be a new schema version (ADR-026).
- Release trains, freezes, windows and schedules.
- Building and deploying: CI builds, CD deploys (ADR-001, ADR-019).
- Feature flags and application-level rollback: the application's concern (ADR-004).
- Dependencies between artifacts and their compatibility, including a migration's: the
  project's (ADR-025).
- A library published to a package registry (Maven, npm, NuGet, PyPI) is not a deployable
  artifact: it reaches production inside one.

## 13. Where GORA is today

What is built and what is not, one row each. A `built` row names the path or the test that holds
it, and a person reads that it exists in every pull request that changes this table; a
`not built` row becomes an item of the backlog. How a workflow does what a row says is in that
workflow and its header, not here.

| # | What | Now | Where | Decided in |
| --- | --- | --- | --- | --- |
| 1 | GORA's own release files: the policy, the declaration of `gora` (initial version `0.2.1-rc`), the code-owner file and `state/` (since #224); `rejections/` appears with GORA's first write to it | built | `release-policy.yaml`, `artifacts/gora/artifact.yaml`, `.github/CODEOWNERS`, `state/` | ADR-026 §16 |
| 2 | One form: GORA's release files, `state/` and its pipeline in `gora-tools/gora-release`, not in `gora`; the commands accept a source repository other than the release repository, which they refuse by name today | not built | — | ADR-019 §1, ADR-026 §9, §16 |
| 3 | GORA's policy: `staging` is `approval` with `smoke` (`release-policy.yaml:8-11`); decided: `auto` with `e2e`, `register` and `reconcile` as a dry run on `gora-release`; the check `e2e` and its reporter are not built | not built | `release-policy.yaml` | ADR-011 |
| 4 | The strict YAML 1.2 loader, the canonical writer, the policy digest, the models of `gora.tools/v1alpha1` and their published schemas, the input glob matcher and the rules between the files of one commit; `gora changes`, `gora register`, `gora summary` and `gora reconcile` load the release files of the head as one tree and refuse one that does not hold, and no other command reads them | built | `gora.domain.release_repository`, `contracts/schemas/v1alpha1/`, `tests/unit/test_release_*.py` | ADR-026 §4-7, §9-11, §15 |
| 5 | The code-owner file's rules, and the rules of policy that compare two commits or need history or the host | not built | — | ADR-026 §5, §13, §14 |
| 6 | A candidate's version from the previous candidate's and the commits since it; which commit is a candidate; the first candidate's version | built | `gora.domain.release.versions`, `gora.domain.release.candidates`, `gora.services.candidacy` | ADR-022 §4, ADR-024 §1 |
| 7 | The evidence rules: provenance in `workflow/v1`, its bindings, the build level, a CI signer's certificate bound to its role; the Sigstore adapter verifies a bundle of the public instance offline, from a pinned trusted root | built | `gora.domain.evidence`, `gora.adapters.sigstore`, `tests/unit/test_sigstore_adapter.py` | ADR-018 §2, §3, ADR-027 §7 |
| 8 | The evidence check: the full set of ADR-018 section 2 for an index and each platform manifest, verified against the artifact's builders; GORA's own summary left out of the set | built | `gora.services.evidence`, `tests/unit/test_evidence.py` | ADR-018 §2, §4, ADR-027 §6, §7 |
| 9 | A signer that is a key (`publicKey`), for a builder and an attester: a builder that is a key is refused by name, an attester that is a key is not tried | not built | — | ADR-027 §7 |
| 10 | The read-only Git adapter | built | `gora.adapters.git`, `tests/integration/test_git_adapter.py` | ADR-006 |
| 11 | The read-only GitHub reader, serving the port `CodeHost` | built | `gora.adapters.github`, `gora.services.ports.code_host`, `tests/unit/test_github_reader.py` | ADR-006 |
| 12 | The GHCR reader (`Registry`, a public package only) and tagger (`RegistryTagger`, the registry tag `X.Y.Z-rc`, check-then-act, never moved) | built | `gora.adapters.ghcr`, `tests/unit/test_registry.py` | ADR-006, ADR-024 §2 |
| 13 | A registry other than GHCR, and a credential for a private package | not built | — | ADR-006 |
| 14 | The audit journal: its sink, the stream for a run without a person, settings from the environment only, no secret in an event | built | `gora.audit`, `tests/unit/test_audit_sink.py`, `tests/unit/test_settings_environment_only.py`, `tests/integration/test_audit_secrets.py` | ADR-017, ADR-027 §3 |
| 15 | GORA's verification summary of the evidence check: `gora summary` computes it and reads it back; the attester `attest.yml`, called by `candidate.yml` after `register`, signs it with `actions/attest` (keyless, the public instance) and pushes it to the digest | built | `gora.services.summary`, `.github/workflows/attest.yml`, `tests/unit/test_attest_workflow.py`, `tests/integration/test_summary.py` | ADR-018 §4, ADR-027 §1, §2, §7, §8 |
| 16 | A signed result of each stage verification (a VSA on the digest, read by key), and its reading in the union of a verification's results; the ADR of its mechanism is due before the first project after GORA | not built | — | ADR-024 §3, ADR-027 §2 |
| 17 | The change log, the rc tag's message and its trailer, written by `gora register` and read back by `gora changes` and `gora register` | built | `gora.domain.release.changelog`, `gora.domain.release.tags`, `tests/unit/test_changelog.py`, `tests/unit/test_tags.py` | ADR-027 §1, §4 |
| 18 | The builder: the reusable workflow `build.yml`, its identity the builder `gora-build`; one image per platform on its native runner and the index, signed, with provenance and an SBOM per platform manifest; the build pointer `src-<commit>`, its last write, check-then-act and never moved | built | `.github/workflows/build.yml`, `.github/actions/provenance-predicate`, `scripts/gate/build-pointer.sh`, `tests/unit/test_build_workflow.py`, `tests/unit/test_build_pointer.py` | ADR-011, ADR-018 §2 |
| 19 | Temporary, removed at the Milestone 3 exit: the job `verify` of `build.yml` (`build.yml:34-37`), replaced by GORA's verification at registration; `rehearsal.yml`, the rehearsal of the first tag in `gora-tools/gora-sandbox` | built | `.github/workflows/build.yml`, `.github/workflows/rehearsal.yml`, `tests/unit/test_tag_rehearsal.py` | ADR-006, ADR-011 |
| 20 | The commands of ADR-023 section 2 beyond `version`, `changes`, `register`, `summary` and `reconcile`: `reconcile` registering new builds by `src-<commit>` and acting in every stage, `register ARTIFACT [COMMIT]`, `gora check`, groups in the help, `promote`, `reject`, `rollback`, `migrate`, `changelog`, `bom`, `branches`, `history`, `digest`; the HTTP API beyond `/healthz` | not built | — | ADR-023 §2 |
| 21 | The stage loop for the first stage: `gora reconcile` opens and keeps GORA's promotion PR, posts GORA's status and enables auto-merge, one version at a time from the statuses on the setting commit; `stage-loop.yml` starts it after Candidate, on a status of a verification, on the periodic reconciliation and on a person's dispatch | built | `gora.services.reconcile`, `.github/workflows/stage-loop.yml`, `tests/unit/test_stage_loop_workflow.py`, `tests/integration/test_reconcile.py` | ADR-023 §8, ADR-024 §3, §4 |
| 22 | Every stage after the first: "verified" read for a later stage, so nothing is offered past `dev`; the order of stages and the final version only from a verified digest beyond `dev`; rollback to a digest the stage held; the states of L24 for every stage; an expired required check run again | not built | — | ADR-024 §3, §4, §6, §10 |
| 23 | The periodic reconciliation: `stage-loop.yml` is scheduled 48 times a day (`17,47 * * * *`); measured 2026-12-03 to 08, 12 of 253 slots, 2.3 a day; the cause is not established; decided: the host's scheduler is an optional layer and the server's timer the guarantee (#44) | part | `.github/workflows/stage-loop.yml` | ADR-023 §8, ADR-0031 |
| 24 | GORA deletes its own merged `gora/*` branches; unmerged branches past the policy's age are reported | not built | — | ADR-022 §13 |
| 25 | The pipeline of a candidate: `candidate.yml` runs `guard` and `changes` on every push to `main`, then `build`, `register` and `attest` for the artifact `gora changes` names, each GORA command from the pipeline's one image by digest | built | `.github/workflows/candidate.yml`, `tests/unit/test_candidate.py`, `tests/unit/test_candidate_register.py` | ADR-011, ADR-026 §9 |
| 26 | The pipeline's digest: until `prod` holds a version of GORA, a registered candidate that is not rejected; then the digest `prod` holds; nothing checks either | not built | — | ADR-011, ADR-024 §9 |
| 27 | The scan of the release image, offline, from GORA's own scanner image, in every pull request that changes code and in `build.yml` | built | `make image-scan`, `.github/actions/build-image`, `deployments/docker/scanner.Dockerfile`, `scripts/gate/scan-exceptions.yaml`, `tests/unit/test_image_scan.py` | ADR-011 |
| 28 | The scan of `uv.lock`, the scheduled scan, and the updater of the base and the scanner | not built | — | ADR-011 |
| 29 | The reporter `app/gora-verify`: `verify.yml` runs the verification `smoke` of each stage that holds `gora` and posts its status on the setting commit | built | `.github/workflows/verify.yml`, `tests/unit/test_verify_workflow.py` | ADR-023 §8, ADR-024 §3 |
| 30 | The named gaps of reading a verification: a holding older than the host keeps statuses goes back to `verifying`; past 100 statuses on one commit the loop fails; a migration with an unchanged `spec` would leave no trailer; a CD reporter that posts on the revision it synced is counted only on the setting commit, until a CD adapter maps it | not built | — | ADR-023 §8, ADR-024 §7 |
| 31 | The GitHub writer: `create_tag`, which never moves a tag, and the stage loop's tree, commit, `gora/` branch, status, auto-merge and close, through the port `PromotionHost`; no merge operation | built | `gora.adapters.github`, `tests/unit/test_github_adapter.py::test_the_adapter_has_exactly_these_public_methods` | ADR-006 |
| 32 | The signer and the signing adapter: GORA's keys in a signer that never releases them (AWS KMS first), reached only through the adapter; tokens made for one operation and revoked when it ends | not built | — | ADR-006, ADR-017, ADR-023 §11 |
| 33 | GORA's App: its key a secret of the environment `gora`, which only `main` reaches; rulesets let it alone create version and state tags and write `gora/*` branches; each job that needs it makes its token, narrowed to its permissions and revoked when the job ends; a read or a write refuses a token of a user account | part | gora-infra; `.github/workflows/candidate.yml`, `.github/workflows/stage-loop.yml`, `tests/unit/test_github_token.py` | ADR-022 §14, ADR-023 §11 |
| 34 | The server beyond its first slice (#44), and its hardening, the agent, Slack commands and the UI | not built | — | ADR-010, ADR-014, ADR-019 §5 |
| 35 | Slack: `gora reconcile` posts the promotion PR it opens and the promotion merged on `main`; decided: no message for an opened PR, one message per fact, keyed by its commit, a message for a rejection, and a request for review to the approvers of an `approval` stage | part | `gora.services.notifier`, `gora.adapters.slack`, `tests/unit/test_notifier.py` | ADR-013, ADR-015 |
| 36 | Ports that declare their errors, in `services/ports/` below the scenarios: `PromotionHost`, `TagWriter`, `BundleVerifier` and `SlackPoster` leave their services, `CodeHost`, `Registry` and `RegistryTagger` move there, and the port `GitHistory` replaces `GitRepository` in services; services that import no adapter, ports that import nothing of GORA but `domain/`, adapters that import no scenario, ports that import no other port, adapters wired only by the driving side; import-linter contracts | built | `gora.services.ports` (`git_history`, `promotion_host`, `tag_writer`, `bundle_verifier`, `slack_poster`, `code_host`, `registry`), `pyproject.toml` (`[tool.importlinter]`), `tests/unit/test_layers.py`, `tests/unit/test_packages.py` | ADR-006, ADR-008, ADR-0030 |
| 37 | The final tag `vX.Y.Z` with its trailer `Gora-final`, the registry tag `X.Y.Z`, the state tag `prod/YYYY.MM.DD.N`, and the tag rulesets of ADR-022 section 6 in `gora` and `gora-release` | not built | — | ADR-022 §6, ADR-024 §2 |
| 38 | The organization permission "Members: read", with the first check of who may ask or approve | not built | — | ADR-022 §14 |
| 39 | Until the gates and GORA's required status exist, the maintainer merges this repository's pull requests by hand after review; the host's auto-merge merges GORA's promotions into `dev` | part | ruleset `protect-main` | ADR-013, ADR-022 §7 |
| 40 | L3 of this repository: required checks in strict mode; a commit whose every changed path is a document inherits its base's checks; no merge queue yet, though the host offers one to this public repository | part | `.github/workflows/ci.yml`, `scripts/gate/scope.sh`, `tests/unit/test_ci_scope.py` | ADR-022 §2, ADR-0028 |
| 41 | GORA's required status, bound to its App and required by a ruleset, and what it checks: L16, L23, L25, the retirements of ADR-026 section 14 and the removal of an attester | not built | — | ADR-022 §15, ADR-026 §13, §14, ADR-027 §7 |
| 42 | The schema refuses a policy whose stages are not `dev`, `staging` and `prod`, in that order | not built | — | ADR-004 |
| 43 | `gora check` reads a release repository's workflows, its event policy and its approval of outside contributors | not built | — | ADR-0029 |
| 44 | GORA's server, first slice: the receiver of a build's `registry_package` event, its timer, redelivery, the heartbeat from the host's history of runs (Actions: read), and the wake-up of the release repository's pipeline by `repository_dispatch` with a token narrowed to `contents: write` on that repository; it starts only with the signing adapter (#32), and an external check with a known period watches it | not built | — | ADR-019 §5, ADR-0031 |
| 45 | One writer per release repository. Built: the loop's one concurrency group (`stage-loop.yml`); `register` and `attest.yml` write once, outside it. Decided: a `gora/*` branch moved with `updateRefs` and `beforeOid` instead of read-then-force (`write_branch`), and every write conditional where the host allows | part | `.github/workflows/stage-loop.yml` | ADR-0031 |
| 46 | A review starts the loop: a workflow on `pull_request_review` with no secret, then the loop on `workflow_run` from `main`; until then a person runs the pipeline after an approval | not built | — | ADR-0029, ADR-0031 |
