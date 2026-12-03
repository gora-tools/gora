# Release model

This is the map of how an artifact travels from a merge on `main` to production, and of the laws
that hold on the way. The decisions behind it are Architecture Decision Records:
[ADR-022](../adr/0022-lifecycle-on-trunk.md) decides the lifecycle on trunk;
[ADR-023](../adr/0023-command-model-and-stage-loop.md) the stage loop and the commands;
[ADR-024](../adr/0024-versions-and-promotion.md) the versions and the order of promotion;
[ADR-025](../adr/0025-dependencies-and-migrations.md) that artifacts have no dependencies;
[ADR-026](../adr/0026-release-repository.md) the files of the release repository, who writes them
and their schema; [ADR-027](../adr/0027-release-record.md) the release record: verification results,
signers, the journal, the change log and the Release BOM. If this map and an ADR disagree, the ADR
is right and the map has a defect.

**The rule for every change.** A change, a recommendation or a plan that contradicts a law
below stops there: it is raised with the maintainer, never worked around and never
reinterpreted. A law changes only through an ADR.

## 1. Vocabulary

GORA's verb is **promote**. In this model an artifact is promoted or it stays where it is; "release"
is not an event and not a verb. The word survives only in names already fixed: the product, the
files `release-policy.yaml` and `release-manifest.yaml` (retired by ADR-026), and nouns the ADRs
use (release repository, release files, release state, Release BOM, release record).

| Term | Meaning |
| --- | --- |
| Project | One release repository: one policy, one manifest, one system whose artifacts are promoted through the same stages and roll back together. The same for one artifact or a hundred; the artifacts may be built in any number of code repositories. A separate system is a separate project. |
| Artifact | One deployable unit, identified by an OCI digest (for GORA itself, an image index). Written in any language: GORA sees the digest and its evidence, never the build. |
| Release files | What a release repository holds for GORA: `release-policy.yaml` and each artifact's declaration `artifacts/<artifact>/artifact.yaml`, which people write; the `state/` and `rejections/` trees, which only GORA writes; `.github/CODEOWNERS`. Nothing else. |
| Manifest | The `state/` tree: one file per artifact and stage, `state/<stage>/<artifact>.yaml`, with the digest the stage holds, its version and the pointer to its evidence. A manifest commit is a commit on `main` that changes it. |
| Owners | The code owners `.github/CODEOWNERS` names: the release owners own the policy and that file, a team owns its artifacts' declarations. Every change of policy is its owners' decision (L25). |
| Inputs | The paths whose change changes an artifact, declared in its declaration as path globs. Release files are never inputs. |
| Candidate | A commit on `main` whose artifact inputs differ from those of the artifact's newest registered candidate or, while it has none, one merged after its declaration that changes more than release files; built once by the project's CI, verified and registered by GORA. |
| Registration | GORA's step that turns a verified build into a candidate: it computes the version and creates the tags. |
| rc version | `X.Y.Z-rc`, a candidate's version in every stage before `prod`. Each candidate has its own. |
| Final version | `X.Y.Z`, the same digest once it has entered `prod`. |
| Stage | An environment of the promotion graph, declared in policy as an ordered list whose last stage is `prod` (`dev`, `qa`, `staging`, `prod` in the examples). |
| Promotion | A pull request, opened by GORA, that moves a digest into a stage. Never a build. |
| Gate | What a promotion PR needs before the code host's auto-merge merges it: `auto`, the other required checks; `approval`, those and the reviews of the groups the policy names. Nobody merges by hand. |
| Verification | A check of a stage after its deployment (`deploy`, `smoke`, `e2e`), reported by the CD or a test system as the commit status `<stage>/<artifact>/<name>` from the reporter the policy names. |
| Verified | A version is verified in a stage when, in the stage's latest holding of it, the result of every verification of that stage, for that artifact, is green from its reporter: a verification's result is red when one of its results is red, else green when one is green, else neither (ADR-024 section 3). Its results are its commit statuses on the setting commit, while the host keeps them, and GORA's signed attestations of each result on the digest, which record it. It stays verified after the stage moves on. |
| Offered | A version is offered to a stage when it is not rejected, newer than the version the stage holds, not passed over there before, and verified in the stage before (for the first stage, registered). |
| Eligible | An offered version whose evidence passes: it may enter the stage. |
| Reject | A recorded decision of a person whom policy allows, that a version is bad (both names of its digest, rc and final): it never moves forward and is never a rollback target. |
| Rollback | A forward promotion to a digest the stage held before, asked for by a person whom policy allows, in an emergency. Kind A: one artifact, whose version left is rejected. Kind B: a whole platform state, rejecting the versions of the artifacts the request names. |
| Held | The state of an artifact in a stage after a rollback: GORA opens nothing for it there until a person asks. |
| Platform state | A manifest commit that changed what `prod` holds, tagged `prod/YYYY.MM.DD.N`. |
| Law | An invariant in GORA's code. The same for every project; not configurable. |
| Policy | A project's declaration inside the laws, in `release-policy.yaml` (stages, gates and their approvers, verifications and their reporters, builders, the attesters of GORA's verification summaries, who may ask for what) and the artifacts' declarations (each artifact, its inputs and builders, and the approvers and verifications it adds). |
| Retire | To remove an artifact or a stage: people remove it from the policy, then a GORA PR deletes its state files. Its name is never used again. |

## 2. The lifecycle

```mermaid
flowchart LR
  PR["pull request<br/>branch from main"] -->|"squash, tested as it lands"| M["commit on main"]
  M -->|"inputs changed"| B["project CI builds once<br/>digest + provenance"]
  B --> V["GORA verifies the evidence"]
  V -->|"tag vX.Y.Z-rc<br/>on the source commit"| C(["candidate"])
  C -->|"gate: auto"| DEV["dev"]
  DEV -->|"gate: approval"| QA["qa"]
  QA -->|"gate: approval"| STG["staging"]
  STG ==>|"gate: approval<br/>final version X.Y.Z, same digest"| PROD["prod"]
  PROD -.->|"tag prod/YYYY.MM.DD.N"| S[("platform state")]
```

1. A developer branches from `main` and works on a short-lived branch, a feature, a fix or a
   hotfix alike. Its CI builds and tests, but nothing it builds is registered, tagged or
   promoted (L5).
2. The pull request is squash-merged; `main` receives exactly the tree that was tested (L2,
   L3). One pull request is one commit on `main`, and its title is a Conventional Commit (L11).
3. If the artifact's inputs at the commit differ from those of its newest registered candidate,
   or, while it has none, the commit changes more than release files (L8), the project's CI
   builds that artifact once and hands GORA the digest with its provenance (L7, L9).
4. GORA verifies the evidence (ADR-018), computes the version from the previous candidate's,
   or takes the initial version for the first (L11), and tags the source commit `vX.Y.Z-rc`
   (L10). The candidate exists.
5. The stage loop opens the promotion PR into the first stage once the version that stage holds
   has finished its verifications. `dev` is `gate: auto`: the code host merges the PR once the
   required checks pass (L15).
6. Each next stage takes an eligible version, one that the stage before has verified, through a
   promotion PR that GORA opens itself and the code host merges when its gate is met (L12, L14,
   L15, L24). Nothing waits for a newer candidate (L13).
7. The promotion into `prod` records the final version `X.Y.Z` of the same digest. When it is
   merged, GORA tags the same source commit `vX.Y.Z` and adds the registry tag `X.Y.Z` to the
   same digest (L10, L13).
8. That merge changes `state/prod/`, what `prod` holds: it is a platform state, tagged
   `prod/YYYY.MM.DD.N` on that commit (L17).
9. The CD system applies what the manifest says (ADR-019 section 6) and reports the result;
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

The stages, their gates and their approvers are policy; the mechanism is the same for every project.
An artifact's declaration may add approvers and verifications to a stage for that artifact, never
remove them (ADR-026 section 5). A pipeline with no person in it has every gate `auto`; one with a
QA team has a `qa` stage whose approvals are QA's:

```text
dev (auto) → qa (approval: team/qa) → staging (approval: team/qa)
    → prod (approval: release-owners)
```

QA approves the promotion into `qa` when it takes a version into testing, and the promotion into
`staging` when it has tested it. Every stage before `prod` holds the rc version; `prod` holds the
final version. The digest never changes on the way (L12).

**The stage loop.** A merged promotion changes only the manifest; this loop moves the artifact
on, the same for every stage (ADR-023 section 8, ADR-024 section 4):

```mermaid
flowchart LR
  P["promotion PR<br/>opened by GORA"] -->|"gate met:<br/>host auto-merge"| M["manifest commit"]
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
  systems run them and report each as the commit status `<stage>/<artifact>/<name>` on the manifest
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
  or the stage has been removed, and GORA opens nothing for it but the PR that deletes its file);
  at the gate (one open
  promotion or rollback PR); held after a rollback; verifying; blocked, with the reason (the version
  the stage's order proposes cannot get a PR: a person closed it, a rejection is open, or its
  evidence fails; in an `auto` stage, also when no offered version is eligible); ready (GORA has not
  opened the PR yet); waiting for a newer version the stage before holds and is still verifying; in
  sync (nothing is offered; a newer version the stage before holds failed or was rejected there, or
  was passed over here, and `gora status` says which). It also shows whether the version the stage
  holds is verified, failed or rejected, and how many offered versions wait.
- **When it runs.** On every event (a registration, a merge, a status, a review) and as a
  periodic reconciliation, so a missed event delays the loop but never strands an artifact. The
  re-check never holds back or batches a version, so it is not a schedule (L20). Each run
  computes from Git, the code host and the registry, and keeps no state of its own.

One artifact, two developers, step by step (the history of section 3):

| Step | Event | dev | qa | staging | prod |
| --- | --- | --- | --- | --- | --- |
| 1 | Start | 1.0.1-rc | 1.0.1-rc | 1.0.1-rc | 1.0.1 |
| 2 | `c11` (`fix`) registered as `1.0.2-rc`; dev is `auto` | 1.0.2-rc | 1.0.1-rc | 1.0.1-rc | 1.0.1 |
| 3 | `c12` (`feat`) registered as `1.1.0-rc`; `1.0.2-rc` verified in dev, so dev takes `1.1.0-rc` and GORA proposes `1.0.2-rc` to qa | 1.1.0-rc | 1.0.1-rc | 1.0.1-rc | 1.0.1 |
| 4 | QA approves `1.0.2-rc` into qa and tests it; `1.1.0-rc` is verified in dev and waits its turn | 1.1.0-rc | 1.0.2-rc | 1.0.1-rc | 1.0.1 |
| 5 | QA approves `1.0.2-rc` into staging; smoke is green | 1.1.0-rc | 1.0.2-rc | 1.0.2-rc | 1.0.1 |
| 6 | Release owners approve `1.0.2` into prod: tags `v1.0.2` and `prod/2026.10.08.1` | 1.1.0-rc | 1.0.2-rc | 1.0.2-rc | 1.0.2 |
| 7 | QA approves `1.1.0-rc` into qa, finds a defect and rejects it | 1.1.0-rc | 1.1.0-rc | 1.0.2-rc | 1.0.2 |
| 8 | `c13` (`docs`) changes no input: no candidate | 1.1.0-rc | 1.1.0-rc | 1.0.2-rc | 1.0.2 |
| 9 | `c14` (`fix`) registered as `1.1.1-rc`; it passes dev, qa and staging | 1.1.1-rc | 1.1.1-rc | 1.1.1-rc | 1.0.2 |
| 10 | Release owners approve `1.1.1` into prod: tags `v1.1.1` and `prod/2026.10.09.1` | 1.1.1-rc | 1.1.1-rc | 1.1.1-rc | 1.1.1 |

## 5. Versions

Two kinds of version, in separate namespaces, never compared with each other:

| Namespace | Example | Points at | Answers |
| --- | --- | --- | --- |
| Artifact version, git tag | `v1.0.2-rc`, `v1.0.2`; `api/v1.0.2` for an artifact declared after the first of its code repository | the source commit | what changed in the artifact (SemVer: a compatibility promise) |
| Artifact version, registry tag | `1.0.2-rc`, `1.0.2` | the digest | the same, for whoever pulls the image |
| Platform state | `prod/2026.10.05.2` | the manifest commit | what `prod` held, and since when (CalVer: no promise) |

How GORA computes an artifact version (L11):

- **From the previous candidate.** Over the first-parent commits after the artifact's previous
  registered candidate, up to and including this one, that changed the artifact's inputs, take
  the highest bump: a breaking change (`!` after the type or scope, or a `BREAKING CHANGE:` or
  `BREAKING-CHANGE:` footer) is major, and minor while the major version is `0`; `feat` is
  minor; anything else is patch, a revert included unless its own message says more. A change
  to inputs is at least a patch.
- **The first candidate** is the first commit GORA registers of those merged after the
  artifact's declaration that change more than release files. It takes the artifact's initial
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

The manifest, the `state/` tree, says which digest each stage holds, one file per artifact and
stage. It changes only through a GORA PR (L16), so every state of a stage is one commit on
`main`. A commit that adds, deletes or changes the content of an entry under `state/prod/`, the
last stage, is tagged `prod/YYYY.MM.DD.N` (L17); a platform state is the `state/prod/` tree at
that commit. With artifacts promoted on their
own, a platform of twenty services has several states a day, each a full picture of every
digest `prod` held at that moment.

- **Computed from history, not counted.** `YYYY.MM.DD` is the UTC committer date of the
  manifest commit; `N` is its position among that day's commits that changed what `prod` holds,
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

The manifest's commits on `main`, each a merged promotion PR:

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
It opens a promotion PR, creates a new manifest commit and, for `prod`, a new state tag. History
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
  A3 --> N["merge: new manifest commit<br/>new tag prod/YYYY.MM.DD.N"]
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
- GORA computes the target and opens a PR; it never `git revert`s a manifest commit, which can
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
section 3, L23).

- `main` protected: pull requests only, squash only, linear history, no force-push, no deletion.
- Every commit tested as it lands: required checks in strict (up-to-date) mode, or a merge
  queue where the host offers one, which adds throughput. GORA reads which from the host's rules
  and works in either mode (ADR-023 section 12).
- Required checks include GORA's status, posted on every pull request to `main` (success when
  nothing is promoted), and a Conventional Commits check of the PR title that accepts any type,
  since GORA's own titles are `promote`, `rollback`, `reject`, `retire` and `migrate` (ADR-024
  section 8, ADR-026 section 8).
- A squash commit takes the PR title as its subject and the PR body as its body.
- The repository deletes head branches after merge, and allows auto-merge.
- Tag rules: version tags and state tags cannot be updated or deleted, and only GORA's machine
  identity creates them.
- GORA's own machine identity on the code host, with its minimal permissions (on GitHub, its
  GitHub App); its secret only where GORA's writes run: the release repository's pipeline,
  reachable only by the pipeline definition on `main` (on GitHub Actions, an environment whose
  deployment branches are `main` only), or GORA's server.
- GORA's required status bound to GORA's identity as its only source (on GitHub, the required
  check's expected source app).
- Only GORA's identity creates, updates or deletes `gora/*` branches (on GitHub, a branch
  ruleset on `gora/**` with GORA's App as its only bypass actor). GORA deletes its own merged
  branches itself (L6).
- The approver groups and the groups who may ask exist on the code host as its teams (a short
  list may name host accounts; an email address is never an identity). The host's own
  required-review rules do not block GORA's PRs: `main` requires no host review, or GORA's
  identity is exempt from that rule alone.
- The CD and test systems report each verification as a commit status, from the identity the
  policy names for it; Argo CD reports `deploy` through its notifications controller.
- The registry keeps every digest a stage holds or may roll back to, with its attestations,
  GORA's verification summaries included (ADR-027 section 2).
- CI builds a candidate only from `main`, once, and hands over a digest with provenance; the
  image carries its source commit, not its version.
- Where GORA reads a repository's history, it reads a full clone of it, neither shallow nor
  partial (in a job on GitHub Actions, `fetch-depth: 0` and no filter), and never fetches
  (ADR-006, Git adapter).
- Every artifact declared in `artifacts/<artifact>/artifact.yaml` with its inputs, migrations
  included; an artifact's initial version, as `X.Y.Z-rc`, orders after every version tag of it
  that exists.
- `.github/CODEOWNERS` the only code-owner file, its patterns anchored: the release owners own
  `/release-policy.yaml` and `/.github/CODEOWNERS`, every directory under `artifacts/` has an
  owner, and `/state/` and `/rejections/` come last with no owner (ADR-026 section 13).
- The last stage of the promotion graph is named `prod`.
- `main` always promotable: unfinished work behind flags.

A host or a plan that lacks one of these (protected branches with required checks, a required
status only GORA's identity can set, reviews that name their commit, protected tags) does not
connect; `gora connect check` names what is missing.

## 10. Laws

Status: "in force", a mechanism in this repository refuses a violation today; "on the host", a
setting of the code host refuses it today, and nothing in this repository reads the setting, so
a change to it turns nothing red here until `gora connect check` (section 11) exists; for GORA's
own repository those settings are held as code in gora-infra (ADR-022, amendment of 2026-10-26): a
change is a pull request there, and a plan a person runs shows a setting changed by hand, while
no plan runs on a schedule;
"by design", GORA has no operation that could break it; "contract", the project commits to it
when it connects; "follows", it is a consequence of other laws, and holds as far as they do;
"planned", the law is decided and binding, and until its mechanism exists the operator and the
review hold it.

| # | Law | Enforced by | Decided in | Now |
| --- | --- | --- | --- | --- |
| L1 | One trunk. `main` is the only long-lived branch: no release, hotfix or develop branches, no cherry-picks. | GORA registers candidates only from `main` | ADR-022 §1 | in force: registration refuses a commit off the first-parent chain of the head of `main` it judges at (`gora.services.candidacy`), and a build whose builder's certificate names a ref other than `refs/heads/main` (L5); `gora register` runs it on every candidate of GORA pushed to `main` (the job `register` of `.github/workflows/candidate.yml`) |
| L2 | Nothing is pushed to `main`. Every change is a pull request, squash-merged; history linear; no force-push, no deletion. | ruleset `protect-main` | ADR-019 §2, ADR-022 §2 | on the host |
| L3 | `main` never receives an untested combination: every commit is tested as the exact tree it lands as. | required checks in strict mode; a merge queue where the host offers one | ADR-022 §2, ADR-023 §12 | on the host |
| L4 | `main` is always promotable: unfinished work is behind flags; a red `main` is fixed forward. | connect contract; review | ADR-022 §1, §4 | contract |
| L5 | A feature branch produces no artifact: nothing built from it is registered, tagged or promoted, or pushed where candidates come from. | GORA refuses a digest whose provenance, or whose builder's certificate, names a ref other than `main` | ADR-022 §4 | in force: registration refuses a digest whose provenance, or whose builder's certificate, names a ref other than `refs/heads/main` (`gora.services.evidence`), on every candidate of GORA pushed to `main` (`gora register`, the job `register` of `candidate.yml`) |
| L6 | A merged branch is deleted. GORA deletes its own `gora/*` branches; unmerged branches past the policy's age are reported, never deleted. | repository setting (connect check); GORA | ADR-022 §13 | on the host: the repository deletes head branches after merge; the connect check, GORA's deletion of its `gora/*` branches and the report of unmerged branches planned |
| L7 | GORA never builds. The project's CI builds each candidate once and hands over a digest with provenance. | GORA has no build operation; evidence check (ADR-018) | ADR-001, ADR-022 §3 | by design; the evidence check is built (`gora.services.evidence`), and `gora register`, `gora summary` and `gora reconcile`, with or without `--dry-run`, call it |
| L8 | A candidate is a commit on `main` whose declared inputs differ from those of the artifact's newest registered candidate or, while it has none, a commit merged after its declaration that changes more than release files. Release files are never inputs. | policy validation; GORA | ADR-022 §4, ADR-026 §9 | in force at registration: `gora register` refuses a commit that is no candidate (`gora.domain.release.candidates`, through `gora.services.candidacy`), on every candidate of GORA pushed to `main`; planned: the policy validation |
| L9 | An artifact does not carry its version; it carries its source commit (`org.opencontainers.image.revision`). | GORA refuses a digest whose revision is not the source commit | ADR-022 §3 | GORA's own image in force (CI `assemble` refuses an index without its revision); in force at registration: `gora register` refuses an index whose revision is missing or is not a source commit, and evidence whose provenance does not name that commit (`gora.services.registration`, `gora.services.evidence`), on every candidate of GORA pushed to `main` |
| L10 | Only GORA creates version tags: `vX.Y.Z-rc` on the source commit when it registers a candidate, in the first-parent order of `main`, never on an older commit after a newer one; and `vX.Y.Z` on the same source commit when that version first enters `prod`. A tag never moves. | tag rulesets `protect-release-tags` (no update, no deletion, no bypass) and `release-tags-creation` (creation, with GORA's machine identity its only bypass); GORA | ADR-018 §7, ADR-022 §6, ADR-024 §2, §10 | on the host: no update or deletion, and no creation by any identity but GORA's; in force: GORA's rc tag, made by `gora register` on every candidate of GORA pushed to `main`, which refuses a commit older than the newest registered candidate, in first-parent order, and a tag of the computed version that exists with another commit or message, and writes through the GitHub writer, which reads first and never moves a tag (`gora.services.registration`, `GitHubAdapter.create_tag`); planned: the final tag `vX.Y.Z` |
| L11 | GORA computes each candidate's version from the previous registered candidate's and the Conventional Commits since it; a change to inputs is at least a patch; a version is never reused. | required PR-title check; GORA | ADR-022 §5, ADR-024 §1 | PR-title check in force, and required in `protect-main` on the host; the computation in force at registration: `gora register` computes each candidate's version from the newest registered candidate's (`gora.domain.release.versions`), on every candidate of GORA pushed to `main` |
| L12 | Promotion moves a digest that is not rejected and that the stage before held and verified (into the first stage, a registered candidate). Nothing is rebuilt; the final version is the rc version without `-rc`, on the same digest. | GORA | ADR-004, ADR-018 §4, ADR-022 §7, ADR-024 §3 | planned |
| L13 | A version becomes final only by entering `prod` through its gate. No eligible version waits for a newer one. | GORA | ADR-024 §2, §4 | planned |
| L14 | At most one open GORA pull request per artifact and stage; a kind B rollback counts for every artifact it moves. The loop opens none while one is open; a person's request replaces an open promotion; while a rollback pull request is open, any other promotion or rollback of its artifacts into its stage is refused. A retirement counts as the open pull request of every pair whose file it deletes; a migration counts for none. | GORA; one branch per key | ADR-022 §7, ADR-023 §6, ADR-024 §4, ADR-026 §8 | planned |
| L15 | GORA never merges by its own decision, and nobody merges its PRs by hand. The code host's auto-merge merges a GORA PR once its gate is met: `auto`, the other required checks; `approval`, those and the reviews the policy names; a rollback, a rejection or a migration, those and the request of a person whom policy allows; a retirement of an artifact or a stage, those, once people have decided it. | GORA's adapter has no merge operation | ADR-013, ADR-022 §7, ADR-023 §8, §10, ADR-026 §8 | no merge operation in force; gates and "nobody by hand" planned (section 13) |
| L16 | The state (`state/`) and the rejections (`rejections/`) change only through a GORA pull request: a promotion, a rollback, a rejection, a retirement of an artifact or a stage, or a migration that changes no content. A rejection's content never changes and it is never removed. | required check refusing a change to those paths from outside `gora/*`, and a migration that changes a `spec` | ADR-019 §2, ADR-022 §9, ADR-026 §1, §8 | planned |
| L17 | Every change to what `prod` holds is one commit on `main` that adds, deletes or changes the content of an entry under `state/prod/`, tagged `prod/YYYY.MM.DD.N`. A state tag never moves. | GORA; tag rulesets `protect-state-tags` (no update, no deletion, no bypass) and `state-tags-creation` (creation, with GORA's machine identity its only bypass) | ADR-022 §9, ADR-026 §8 | on the host: no update or deletion of state tags, and no creation by any identity but GORA's; planned: tagging |
| L18 | A rollback is a forward promotion to a digest the stage held before and that is not rejected: one artifact (A) or a platform state (B). It rejects the version it leaves (A) or the versions the request names (B). History is never rewritten. | GORA refuses any other target | ADR-018 §4, ADR-022 §10, ADR-023 §10, ADR-024 §6, ADR-025 §3 | planned |
| L19 | A hotfix is an ordinary pull request to `main`, promoted through the same stages. | follows from L1 and L12 | ADR-022 §1 | follows; L1 is in force at registration and L12 is planned |
| L20 | No release train: no schedules, windows, freezes or batches. A version moves when it is eligible, its turn in the stage has come and its gate is met. | GORA has no such feature; the policy schema refuses such fields | ADR-022 §12, ADR-024 §10 | by design; the policy schema exists and has no such field (`gora.tools/v1alpha1`, which refuses unknown fields), and only `gora changes`, `gora register`, `gora summary` and `gora reconcile`, with or without `--dry-run`, load it (section 13) |
| L21 | GORA has no dependencies between artifacts and no kinds of artifact: a migration is an artifact like any other. Whether versions work together, and in what order they reach a stage, is the project's. | GORA has no such feature; the policy schema has no field for it | ADR-022 §11, ADR-025 §1, §4 | by design; the policy schema exists and has no field for it (`gora.tools/v1alpha1`), and only `gora changes`, `gora register`, `gora summary` and `gora reconcile`, with or without `--dry-run`, load it (section 13) |
| L22 | GORA acts on a code host only as its own machine identity there (on GitHub, its GitHub App), but for the run's own `GITHUB_TOKEN` in a job of the release repository's pipeline that runs from `main` only, for one operation: the registry writes, and the attester's read with `contents: read`: never a person's token, the narrowest scope the host allows, a credential that expires, the secret only where GORA's writes run (the release repository's pipeline, from `main` only, or GORA's server). A registry write — the registry tag, and the push of GORA's verification summary, which the job of `attest.yml` makes — is made with the pipeline token of the release repository (on GitHub, `GITHUB_TOKEN` with `packages: write`), in a job that runs from `main` only, for that one operation; and the attester's job reads the release repository with the same token, `GITHUB_TOKEN` with `contents: read`, as `GORA_GITHUB_TOKEN` for `gora summary`; never with a person's token. | connect check; a read or a write refuses a token of a user account; a write refuses without that identity | ADR-022 §14, ADR-023 §7, §11 | on the host: GORA's App and its `main`-only environment exist, the secret reaches only `main`, and the ruleset `gora-branches` lets only the App create, update or delete a `gora/**` branch; built: a read or a write refuses a token of a user account, in the GitHub core, and any installation token passes, since GORA does not tell its App's token from another (ADR-022 §14); built: the jobs `changes` and `register` of `.github/workflows/candidate.yml` each make the App's token for `gora` alone, `changes` narrowed to read for `gora changes`, and `register` with `contents: write` and `metadata: read` for `gora register`, which writes the rc tag with it, each revoked when its job ends, and tests of the file hold the token's source and its permissions (`changes` runs on every push to `main`, since the merge of #184; `register` runs after `build`, on each candidate of GORA); built: the job `reconcile` of `.github/workflows/stage-loop.yml` makes the App's token for `gora` alone, with `contents: write`, `pull-requests: write`, `statuses: write` and `metadata: read`, for `gora reconcile`, revoked when its job ends, and a test of the file holds the token's source and its permissions (`tests/unit/test_stage_loop_workflow.py`); built: the job `register` makes the registry tag with the pipeline token of the release repository, its `GITHUB_TOKEN` with `packages: write`, as `GORA_REGISTRY_TOKEN` in the env of the step that runs `gora register` alone, and the registry write refuses a token that is not an installation token (`GhcrTagger`, through the GitHub core's rule); built: the job `attest` of `candidate.yml` calls `attest.yml`, whose one job, in the environment `gora-attest` on `main`, reads the release repository with its `GITHUB_TOKEN` and `contents: read` (as `GORA_GITHUB_TOKEN` for `gora summary`) and pushes GORA's verification summary with the same token and `packages: write`, its other two permissions being `id-token: write` and `attestations: write`; the environment holds no secret, so the App's key never reaches the job, and tests of the files hold it (`tests/unit/test_attest_workflow.py`); planned: the connect check, and a write that refuses without that identity, since any installation token passes |
| L23 | Policy cannot switch a law off; a change of policy that would break one is refused by GORA's required status, and a project whose policy breaks one is not connected. | policy schema validation; GORA's required status | ADR-022 §15, ADR-026 §13 | planned; the policy schema exists (`gora.tools/v1alpha1`), and only `gora changes`, `gora register`, `gora summary` and `gora reconcile`, with or without `--dry-run`, load the tree, and refuse one that does not hold; it enforces nothing on a change of policy (section 13) |
| L24 | No artifact stalls unseen: every artifact in every stage is in exactly one state, the first that applies. GORA opens each next promotion itself: into an `approval` stage the oldest offered version once it is eligible, into an `auto` stage the newest eligible version; a person may ask for any eligible version. After a rollback GORA opens nothing for the artifacts it moved until a person asks. | GORA's stage loop, on events and as a periodic reconciliation; `gora status` | ADR-023 §8, §9, ADR-024 §4, §6, §10, ADR-026 §14 | planned |
| L25 | Every change to policy is its owners' decision. A pull request that changes the policy, the code-owner file or a declaration is decided, path by path, by the owners the base branch names (the release owners for a path with none): an owner reviewed exactly that change, approving it or, as the one who opened it, with an `/approve` review, and no owner asks for changes. | GORA's required status | ADR-026 §13 | planned |

## 11. Commands

One grammar for the CLI, the HTTP API and Slack (ADR-023). Commands that write are named by
their verb; commands that read, by what they show. `-p` selects the project, a release
repository, else `GORA_PROJECT`; none is taken from a clone (ADR-023 section 3). The artifact is
named unless the project has only one.

| Command | Does | API (under `/v1/projects/{p}/` unless absolute) |
| --- | --- | --- |
| `gora status [STAGE] [--artifact PATTERN]` | what each stage holds and its L24 state; `--artifact` filters by a glob on the name, a view and not a group | `GET stages[/{s}]` |
| `gora history STAGE` | the manifest commits that changed the stage; for `prod`, its platform states | `GET stages/{s}/states` |
| `gora digest STAGE [ARTIFACT]` | the digest a stage holds, for deploy-on-merge | `GET stages/{s}/artifacts/{a}` |
| `gora changes [--source REPOSITORY] [--head HEAD] [COMMIT]` | which artifacts' inputs changed at a commit, for the pipeline that builds them | `GET changes` |
| `gora register ARTIFACT --digest D` | CI hands over a build: verify, version, rc tag | `POST artifacts/{a}/candidates` |
| `gora summary ARTIFACT --digest D` | the verification summary of a digest's evidence check, computed again, for the workflow that signs it, or `present` | `GET artifacts/{a}/summary` |
| `gora reconcile [--head COMMIT] [--status-context CONTEXT]` | a write: one run of the stage loop, which opens GORA's promotion PR, keeps it on the head of `main`, posts GORA's status and enables auto-merge, and checks the commit of `main` the pipeline pushed; the pipeline starts it on events and as the periodic reconciliation, never a person's request, and it lifts no hold | none: the pipeline's command, not a person's request |
| `gora promote STAGE [ARTIFACT] [--version VERSION]` | ask for a promotion: the next one the loop would open, or, with `--version`, a skip forward to that eligible version; it also lifts the hold after a rollback | `POST stages/{s}/promotions` |
| `gora reject ARTIFACT VERSION --reason R` | record a rejection | `POST artifacts/{a}/versions/{v}:reject` |
| `gora rollback STAGE ARTIFACT --to VERSION --reason R` | rollback kind A; rejects the version left | `POST stages/{s}:rollback` |
| `gora rollback prod --to STATE --reject A[,A…] --reason R` | rollback kind B; rejects the named versions | `POST stages/{s}:rollback` |
| `gora migrate [--print [--to VERSION]]` | rewrite GORA's files in the policy's schema version through a PR; `--print` writes people's files converted to standard output | `POST state:migrate` |
| `gora branches` | unmerged branches past the policy's age | `GET branches` |
| `gora connect check` | the conditions of section 9 | `GET conditions` |
| `gora changelog ARTIFACT [--from V] [--to V]` | what changed in a range of versions, from the commits that make them | `GET artifacts/{a}/changelog` |
| `gora bom [STAGE] [--at STATE\|COMMIT]` | the composition of a stage, as a CycloneDX document; by default `prod` at its newest platform state | `GET stages/{s}/bom` |
| `gora connections` | adapter health | `GET connections` |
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
- A promotion graph with branches: the stages are an ordered list (ADR-022 section 7).
- Release trains, freezes, windows and schedules.
- Building and deploying: CI builds, CD deploys (ADR-001, ADR-019).
- Feature flags and application-level rollback: the application's concern (ADR-004).
- Dependencies between artifacts and their compatibility, including a migration's: the
  project's (ADR-025).
- A library published to a package registry (Maven, npm, NuGet, PyPI) is not a deployable
  artifact: it reaches production inside one.

## 13. Where GORA is today

The model is decided; the implementation follows ADR-018, ADR-023 and ADR-024. What is not
built yet, and how the gap is held until it is:

- GORA's own release files exist: `release-policy.yaml` (`dev` auto, `staging` and `prod`
  approval, `smoke` in each), `artifacts/gora/artifact.yaml` (initial version `0.2.1-rc`) and
  `.github/CODEOWNERS`; `release-manifest.yaml`, the code of v0.1 and its schema are deleted
  (ADR-026 section 16). The `state/` tree exists since GORA's first promotion (#224), and the
  `rejections/` tree does not yet: it appears with GORA's first write to it (ADR-008). The
  builder the policy names, the reusable workflow
  `build.yml`, exists (below), and so does the attester it names, the reusable workflow
  `attest.yml`, called by the job `attest` of `candidate.yml` (the entry on the release record
  below). The reporter `app/gora-verify` exists, and its key is only in the job `smoke` of
  `verify.yml` (the entry on the reporter below).
- Only `gora changes`, `gora register`, `gora summary` and `gora reconcile`, with or without
  `--dry-run`, read release files (the entry on the CLI below); GORA's required status does not yet. Until GORA's required
  status checks L25, the maintainer decides every change to a path `.github/CODEOWNERS` names
  with an `/approve` review before merging it (ADR-026 section 16). The strict YAML 1.2 loader, the canonical writer and the policy digest
  (ADR-026 sections 10 and 15), the models of `gora.tools/v1alpha1` with the rules each file
  holds on its own and their published schemas (sections 4 to 7 and 11), and the input glob
  matcher, with the removal of the release paths from every input set (section 9), exist in
  `gora.domain.release_repository` and `contracts/schemas/v1alpha1/`, and the rules between the
  policy, the declarations, the state files and the rejections of one commit exist in the same
  package. `gora changes`, `gora register` and `gora summary` load the files of the head they
  judge at (`--head`, else the host's head of `main`; ADR-026 section 9) as one tree with them,
  and refuse a tree that does not hold, and `gora reconcile` loads the host's head of `main` the
  same way, whatever its `--head`, which only names the commit whose merge it checks; no other
  command uses them. The code-owner file's rules, and the
  rules of policy that compare two commits or need history or the host, are not built.
- The computation of a candidate's version from the previous candidate's and the messages of
  the commits since it (ADR-024 section 1) exists in `gora.domain.release.versions`, and which
  commit is a candidate, which commits count and the first candidate's version in
  `gora.domain.release.candidates`. The history is read by the Git adapter below and the tags by
  the GitHub reader after it; `gora changes` uses them to say which artifacts a commit is a
  candidate of, and `gora register` to compute the version of a registration, whose rc tag it
  writes unless it is a dry run (the entry on the CLI below); no other command uses them:
  `gora summary` reads the release files through the Git adapter and computes no version, and
  `gora reconcile` reads the rc tags of an artifact, with the digest each records, to choose the
  candidate a stage takes, and computes no version either.
- The evidence rules exist in `gora.domain.evidence`: provenance in the one form GORA accepts,
  `workflow/v1`, its binding to the declaration, the host's repository identifier and the
  image's revision, and for a Sigstore identity to the builder's certificate, and the build
  level it gives (ADR-018 sections 2 and 3); the binding of a CI signer's certificate to its
  role (ADR-027 section 7). The Sigstore adapter feeds them: `gora.adapters.sigstore` verifies a
  bundle of the public instance offline, from a trusted root GORA pins, and returns its payload
  and its certificate's fields (ADR-005, ADR-006). `gora register` uses the rules and the
  adapter, and writes nothing until the evidence passes; `gora summary` uses them too, and
  writes nothing, and so does `gora reconcile`, through the check `gora summary` runs. The rules also read GORA's own verification summary of the evidence check
  back (`attestations.summary_problems`), and build its predicate
  (`gora.domain.evidence.summary`; ADR-018 section 4, ADR-027 sections 1, 2 and 7). Decided, not
  built: a bundle of GitHub's instance (`sigstore: github`) and
  a signature by a `publicKey`, which the library does not verify (ADR-005).
- The evidence check is built in `gora.services.evidence` (ADR-018 sections 2 and 4, ADR-027
  sections 6 and 7): from a candidate's index digest it reads the index and the bundles of the
  index and of each platform manifest through the port `Registry`, verifies each bundle with the
  artifact's builders as the signers through its own port `BundleVerifier`, which
  `SigstoreVerifier` satisfies, and requires the full set of ADR-018 section 2: a signature and
  provenance for the index, a signature, provenance and one SBOM for each platform manifest, the
  attestation manifests of buildx left out. A bundle that does not verify as a builder's is
  verified with the policy's attesters that are Sigstore identities of the public instance as
  the signers: one that verifies so and is bound to the release repository at `main` is GORA's
  own summary and is left out of the set, neither required nor refused (ADR-018 section 4), and
  one of an attester's identity without that binding is refused. It refuses a bundle that
  verifies as neither, a missing
  piece, a second of one kind and an index whose revision is not the source commit (L9); it
  binds provenance, and a signature and an SBOM, to the builder's certificate; and it reads of
  an SBOM only the form of ADR-027 section 6. Every refusal is an `EvidenceError`, and its one
  result is a `VerifiedCandidate`, which only it makes, with the lowest build level among the
  provenances. A builder that is a `publicKey` is refused by name, an attester that is a
  `publicKey` or of `sigstore: github` is not tried, so its bundle is refused as one that
  verifies as neither, and the time window of ADR-027 section 7 is not checked. `gora register`
  calls it, and writes the rc tag only once it passes; `gora summary` calls it, and computes a
  summary only once it passes; `gora reconcile` calls it as `gora summary` does and opens a
  promotion only for a digest whose summary of the policy's attester it finds (`present`).
- A read-only Git adapter exists in `gora.adapters.git` (ADR-006): a commit with its message
  and changed paths, the first-parent history of a commit after another, each commit the
  same, the paths two commits differ in, a commit's blobs under given paths, and the commit that
  added a file (`added_at`), every object compared with its name. `gora changes`,
  `gora register`, `gora summary` and `gora reconcile` read through it and no other command
  does; the release image carries
  the git it runs (ADR-011).
- A read-only GitHub reader exists in `gora.adapters.github` (ADR-006), serving the port
  `CodeHost` (`gora.services.code_host`): the host's id of a repository, the head of a branch,
  the names of the tags under an artifact's prefix and a version tag's commit and message, each
  answer checked against what was asked, on the bounded request that the writer and the Slack
  adapter share, which bounds every request. Linking what it reads to the rules of
  `gora.domain.release.tags` is built in `gora.services.candidacy` alone, which `gora changes` and
  `gora register` call; those two, `gora summary`, which reads the head of `main` and the
  repository's id, and `gora reconcile`, which reads the head of `main` and the tags of an
  artifact, read through the port with `GORA_GITHUB_TOKEN`, and no other command uses the
  reader. The loop's other reads, the rules of a branch, a comparison, a closed pull request, a
  file and the statuses of a commit, are the writer's, since they are not the repository's
  state the port holds (ADR-006).
- A registry adapter exists in `gora.adapters.ghcr` (ADR-006). Its reader serves the port
  `Registry` (`gora.services.registry`): a manifest by digest, and the Sigstore bundles attached
  to a digest, read from the referrers fallback tag, on GHCR and for a public package only, each
  answer checked against its digest; a blob's one redirect, to GHCR's storage, is followed
  without a token. Its writer, `GhcrTagger`, serves the port `RegistryTagger`: the registry tag
  `X.Y.Z-rc` on a candidate's digest, check-then-act and never a move (a tag on another digest
  is refused, and recorded as a security event), with the pipeline token of the release
  repository (L22), which it refuses unless it is an installation token. `gora register` uses
  both, through the ports, and `gora summary` and `gora reconcile` the reader. The push of GORA's verification
  summary is built, and no adapter of GORA makes it: `actions/attest` does, in `attest.yml`,
  with the pipeline token (L22), behind the same fallback tag (ADR-018 section 4, ADR-027
  sections 2 and 7; the entry on the release record below). Decided, not built: a registry
  other than GHCR, and a credential for a private package.
  Measured: GHCR's token endpoint answers the write's request for a workflow's `GITHUB_TOKEN`;
  the job `register` has written the registry tag of every candidate since `0.2.1-rc`.
- The scan of the release image is built (ADR-011, the entry "the image scan is wired"): every
  pull request and `build.yml` scan the image of each platform with GORA's own
  scanner, offline, and fail on a vulnerability that has a fix and is of high or critical
  severity (`make image-scan`, run by `.github/actions/build-image`; exceptions in
  `scripts/gate/scan-exceptions.yaml`, each expiring within 90 days). The scan of `uv.lock`, the
  scheduled scan and the updater of ADR-011 are decided, not built: no scan of `uv.lock` for
  known vulnerabilities exists, no scheduled scan runs, and nothing proposes newer Debian
  imports or a newer scanner. The scanner is GORA's own image: Grype by digest and its
  vulnerability database downloaded when the image is built, so that a scan needs no network
  and its verdict changes only when a pull request moves the digest, which a gate names
  (`deployments/docker/scanner.Dockerfile`, built by `scanner.yml` on a person's command and
  pushed to GHCR by digest; ADR-011, the entry "the image scan runs from GORA's own scanner
  image, with its database in it"). A security update to a Debian package
  in the image, git included, reaches it only when `deployments/docker/debian.sources`,
  `debian.lock` and `GIT_VERSION` are moved by hand in the base image's pull request, whose build
  upgrades every Debian package of the base to that snapshot and fails on one the snapshot does
  not serve; one to Python, only with the `python` digest and `PYTHON_VERSION`, moved in the same
  pull request. A person has run `base.yml` on `main`, and the digest it printed is moved by hand
  into the release Dockerfile, with `BASE_PYTHON_VERSION` and `BASE_GIT_VERSION` (ADR-011, the
  entries "the release image starts from the base, by digest; the Debian files leave its inputs",
  "the release Dockerfile declares the Python and the git it ships" and "the base takes Debian and
  Python security updates").
- The release record of ADR-027 is built in part. `gora register` writes its journal (ADR-017;
  the sink writes the file and, for `GORA_AUDIT_LOG=-`, standard error, ADR-027 section 3, as
  the job `register` gives it), unless it is a dry run, the rc tag's message and the registry
  tag `X.Y.Z-rc` on the digest. GORA computes the verification summary of a digest's evidence
  check, the predicate its attester signs, and reads one back: `gora summary` (the entry on the
  CLI below; ADR-018 section 4, ADR-027 sections 1 and 2), and the evidence check leaves an
  attester's summary out of the set. The attester that signs it is built: the reusable workflow
  `.github/workflows/attest.yml`, whose identity `attest.yml@refs/heads/main` is the attester
  `gora-attest` of `release-policy.yaml`, called by the job `attest` of `candidate.yml` after
  `register`, with the digest `build` made. Its one job, in the environment `gora-attest`, which
  holds no secret, runs `gora summary` from the image of `v0.6.1-rc` by digest, the pipeline's
  one image (ADR-024 section 9), signs the predicate it prints with `actions/attest` (keyless, the public Sigstore
  instance, its own identity), pushes it to the digest, behind the referrers fallback tag as
  cosign's bundles are, and asks `gora summary` again, which must answer `present`. Its
  `GITHUB_TOKEN` holds `contents: read`, `packages: write`, `id-token: write` and
  `attestations: write` (L22). A test of the files holds its shape
  (`tests/unit/test_attest_workflow.py`). Measured: `attest` has pushed the summary and read it
  back for every candidate since `0.4.0-rc`. Decided, not built: GORA attests no
  stage verification's result yet (ADR-018 section 7, ADR-027 section 2); only `gora reconcile`
  posts to a Slack channel, the promotion PR it opens and the promotion merged on `main`
  (ADR-015), and GORA has no `gora changelog` or `gora bom`. A candidate registered before
  `attest.yml` existed carries no verification summary and never gets one; the first that
  carries one is the first candidate registered after it. What `build.yml` makes is
  the evidence ADR-018 section 2 asks (the next entry). The
  change log and the rc tag's message, with the trailer GORA reads back (ADR-027 sections 1
  and 4), exist in `gora.domain.release.changelog` and `gora.domain.release.tags`;
  `gora changes` reads the trailer back, `gora register` writes the message on the rc tag it
  creates, after reading it back as every later registration will (`--dry-run` shows the
  message it would give the tag), and reads the trailer of the newest candidate's tag, and no
  other command uses them.
- The workflow that builds a candidate exists: the reusable workflow `.github/workflows/build.yml`,
  whose identity `build.yml@refs/heads/main` is the builder `gora-build` of `release-policy.yaml`,
  called by the job `build` of `.github/workflows/candidate.yml` on a push to `main` when the
  answer of `gora changes` names `gora`. It builds exactly the commit that ran it, once, one
  image for each platform on its native runner and the index, and signs and attests it as
  ADR-018 section 2 asks: a signature on the index and on each platform manifest, provenance in
  the form GORA reads, from one generator (`.github/actions/provenance-predicate`), for each
  platform manifest and for the index, and one CycloneDX SBOM for each platform manifest. The
  tools come with their actions, cosign and syft at the release each action carries, and
  Dependabot moves them with it. It holds no GORA identity: no environment, no secret passed.
  It registers nothing itself and pushes by digest: the job `register` of `candidate.yml`
  registers what it builds and adds the registry tag of its version (the entry on the CLI
  below). Its job `verify` is
  temporary: it verified the first live run from the digests and
  uploaded the evidence; GORA's own verification at registration (Milestone 3) replaces it. A
  test of the file holds its shape (`tests/unit/test_build_workflow.py`), and it cannot run in a
  pull request. Its first live run has happened: run 46029301799, the push of the merge of #186,
  all seven jobs green, and its job `verify` passed `cosign verify` and `verify-attestation` on
  the index and on both platform manifests. The evidence is the Sigstore bundles v0.3 that
  `cosign download attestation` returns, and the provenance of the `linux/amd64` manifest is the
  second fixture (`tests/fixtures/provenance/gora.sigstore.json`, held by
  `tests/unit/test_provenance_own_build.py`): GORA's form and binding accept it at Build L3,
  against certificate fields written out as literals, and the Sigstore adapter verifies its
  signature offline and reads those same fields from its certificate
  (`tests/unit/test_sigstore_adapter.py`). The package
  `ghcr.io/gora-tools/gora` is public, since 2026-11-27, so no credential is needed to read the
  image. GHCR keeps each digest's bundles behind the referrers fallback tag `sha256-<digest>` and
  answers `404` to the OCI 1.1 referrers API (measured anonymously on 2026-11-27); the registry
  adapter reads them and the Sigstore adapter verifies them (ADR-006); `gora register` uses
  both. The registration of this build is the end-to-end test
  `tests/integration/test_register.py`: the history up to the commit the run built, its release
  files, the recorded index and bundles and the real Sigstore adapter give, as a dry run, the
  outcome `create` at Build L3, the tag `v<initialVersion>` on that commit and its message, and,
  as a write, a fake writer receives exactly that tag, commit and message, and a fake tagger the
  registry tag `<initialVersion>` on that digest.
- The CLI has `gora version`, `gora changes`, `gora register`, `gora summary` and
  `gora reconcile`, and the HTTP API only `/healthz`; the other commands of section 11 are
  decided, not built. The stage loop is built as `gora reconcile`, which acts in the first stage
  of the policy only, for every later stage reporting `not-built` since reading "verified" is
  not built. `.github/workflows/stage-loop.yml` starts it on `main` at the end of each Candidate
  run (`--head`, the commit that run was for), on a status of a verification the policy names
  (`--status-context`; GORA's own status `gora` starts no job), every 30 minutes and on a
  person's dispatch, one run at a time, from the pipeline's one image by digest, after a guard
  that holds its `GORA_VERSION` to the trailer of that version's rc tag; a review does not start
  it yet. GORA's status is required by no ruleset, so the laws L14, L15, L16 and L24 are as
  their rows say. `gora reconcile [--head COMMIT] [--status-context CONTEXT] [--dry-run]`
  runs once over every declared artifact. Since
  one version at a time is built for the first stage,
  it opens a promotion only when the version the stage holds has finished its
  verifications, read from the statuses of the setting commit (the entry on the reporter below):
  a pair whose holding has not finished and has no promotion PR open is `verifying`, with the
  result of each verification in its reason, and nothing is read of any candidate's tag or
  evidence and nothing is written; an open promotion PR is kept as below, and a stage that holds
  nothing is finished. It opens GORA's promotion PR into the first stage with
  the newest eligible candidate newer than what the stage holds (`auto`), a candidate that is
  not eligible skipped while it is not (an older eligible one is taken, and the pair is blocked
  when none is), and a check that cannot complete trying no older one, or with the oldest
  candidate newer than what the stage holds (`approval`), from the branch
  `gora/promote/<stage>/<artifact>`, checks the evidence again by
  the code `gora summary` runs and finds the VSA of the policy's attester, writes the state file
  with a commit the host verifies, posts GORA's status `gora` as pending, enables the host's
  auto-merge with the squash message GORA sets and reads it back, then posts the status as
  success. It keeps an open PR on the head of `main` (the host's GraphQL `expectedHeadOid`) and
  never replaces one with a newer candidate; a PR a person closed is not opened again; a PR whose
  evidence no longer passes has GORA's status posted as failure and is closed. It opens nothing
  into an `approval` stage while the host does not require GORA's status bound to GORA's App
  (`GORA_GITHUB_APP_ID`), and nothing at all while `main` has a merge queue or the artifact has a
  rejection. With `--head` it checks that the commit is a promotion GORA's trailers agree with,
  or that it changes no `state/` or `rejections/` (L16); a run for the status `gora`, or for a
  status that is no verification of a stage, does nothing. Its exit codes are `gora register`'s,
  with 1 also for a problem it found once its run is done.
  `gora register ARTIFACT --digest D [--dry-run] [--head HEAD]` computes the whole registration,
  the version, the rc tag, its message and the build level of the evidence (ADR-018, ADR-024
  section 1). Without `--dry-run` it attaches the journal before anything else (ADR-017), reads
  the message back as every later registration will (a message that would not record its
  candidate is refused, nothing written), writes the rc tag on the commit with that message
  through the GitHub writer, which never moves a tag (L10), records the event `registration`,
  adds the registry tag `X.Y.Z-rc` to the digest through the GHCR tagger, with
  `GORA_REGISTRY_TOKEN` (L22), which writes it check-then-act and never moves one (ADR-024
  section 2), and answers `registered`; the commit of the newest registered candidate with the
  same digest answers `present`, writes no rc tag and adds the registry tag only when it is
  missing, so a second run neither makes a second tag nor fails on the first, and completes a
  write that stopped between the two tags. A failure after the rc tag is exit 1 with words that
  say the rc tag is made and the registry tag is not; for a registry tag on another digest, a
  person decides, and for any other failure the registration asked again completes it.
  `0.2.1-rc` and `0.2.2-rc` precede the registry tag: their digests carry none, and only a
  registration asked again for the newest registered candidate adds one (deploy is by digest;
  for an rc a registry tag is a convenience). Tags made and a journal that missed events is exit 3, each missed event on standard error. The journal's
  actor is `cli`, or in GitHub Actions `github:` and the login that triggered the run (ADR-023
  section 7). With `--dry-run` it writes nothing: no tag and no journal. Neither form posts or
  writes a verification summary: `gora summary` computes it, and `attest.yml` signs it and
  pushes it. Its `--output json` body has a published schema
  (`contracts/schemas/api/v1/register.json`), and its API route, `POST artifacts/{a}/candidates`
  (with `validate_only` for a dry run), waits for the server's clones as `changes`'s does.
  `gora summary ARTIFACT --digest D [--head HEAD]` checks the evidence of the digest as
  registration does, from the release files of the head, and prints the predicate of the SLSA
  verification summary for the policy's one attester to sign (outcome `attest`), or `present`
  when a summary that attester signed, bound to the release repository at `main`, already
  records this result: the same policy digest, the same level, `PASSED`. It writes nothing,
  attaches no journal and reads the host with `GORA_GITHUB_TOKEN`; a policy whose attester is
  not exactly one Sigstore identity of the public instance is refused by name. Its
  `--output json` body has a published schema (`contracts/schemas/api/v1/summary.json`), and its
  API route, `GET artifacts/{a}/summary`, waits for the server's clones as `changes`'s does. The
  three commands are
  built for a project whose code and release files share one repository (`S == R`). `gora changes`
  reads the clone in the working directory and the code host's state, writes nothing and creates
  no journal, and its `--output json` body has a published schema
  (`contracts/schemas/api/v1/changes.json`). Decided, not built: the separate shape, a source
  repository other than the release repository, which the three commands refuse by name (ADR-026
  section 9); the API route of `gora changes`, since the server holds no clone and the Git
  adapter reads a full local clone only (ADR-006). The job that runs `gora changes` is built: the job
  `changes` of `.github/workflows/candidate.yml` runs on every push to `main`, in the environment
  `gora`, makes the App's installation token narrowed to read (ADR-022 section 14), by the App's
  client ID, and asks `gora changes --output json` from the pipeline's one image, the image of
  `v0.6.1-rc` by digest, with the checkout mounted read-only as data and nothing of the checkout
  run (ADR-024 section 9; the job `register` runs its command the same way),
  with the pushed commit as the head (`--head`): the history and the declarations are those of
  the pushed commit, a merge after the checkout changes nothing, and the tags are read live. The
  L1 check of `gora changes` refuses nothing there, so L1 is held by the job `guard` and, at
  registration, by the builder's certificate (ADR-026 section 9). The job `build` of that
  workflow then calls `build.yml` for the artifact the answer names, on a push, with no App
  token, no environment and no secret of its own. The job `register` then runs `gora register`,
  from that image by digest, with the checkout mounted read-only as data and the runner's
  `GITHUB_ACTIONS` and `GITHUB_TRIGGERING_ACTOR` handed to the container by name for the
  journal's actor,
  on the digest `build` made, at the pushed commit, as the App with a token of its own for
  `gora` alone with `contents: write` and `metadata: read`, and with the run's own token and
  the job's `packages: write` as `GORA_REGISTRY_TOKEN` (L22), each set in the command's step
  alone, in the environment `gora`, one registration at a time (the group `register-gora`,
  which cancels none), with the journal on standard error (`GORA_AUDIT_LOG=-`): it runs on every
  candidate of GORA on `main` (a skipped `build`, a commit that is no candidate, skips it),
  writes the candidate's rc tag and its registry tag, shows the outcome, the version, the tag,
  the registry tag and the message, or the refusal, in the job summary, and fails the run on a
  refusal, on a failure after the rc tag and on exit 3. Its dry run ran live first (Candidate run 46346849158, the
  push of `8d33b76`: `create`, `v0.2.1-rc`, Build L3); the first run that writes is the push of
  the merge that switches the write on, and a person reads it. A live run of `gora changes` is in CI only, as the App: it runs on every push to `main`
  since `5e75da4`, and from the pipeline's image since #222 (run 46827269595). What tests it is
  the hermetic suite, answers recorded from the real host and the end-to-end test on GORA's own
  history with a fake host, and a test of the workflow's file (`tests/unit/test_candidate.py`),
  which runs the command step against a stand-in for `docker`. A change of workflows is no
  input of `gora`, so the merge that moves a workflow to the image is no candidate: its own
  Candidate run runs `changes` from the image, and `build`, `register` and `attest` are
  skipped; the next candidate's run is the first proof of `register` and `attest` on that image,
  and a person reads both. GORA does not tell its App's token from another installation token, by decision (ADR-022
  section 14): the boundary is where the token comes from, which the jobs `changes` and
  `register` of `candidate.yml` and the job `reconcile` of `stage-loop.yml` decide, each for its
  own token, and the tests of their files hold (the token reaches the command from the step that
  makes it); the core still passes any installation token. The
  job of `attest.yml` is the one exception: it passes the run's own `GITHUB_TOKEN`, with
  `contents: read`, for the read of `gora summary` (L22), and the test of that file holds it.
- GORA's GitHub App exists (ADR-011): its key is a secret of the environment `gora`, which only
  `main` reaches (L22), and rulesets let it alone create version tags and state tags and write
  `gora/*` branches (L10, L17, L22). It has written the rc tag of every candidate since
  `v0.2.1-rc`, and the branch `gora/promote/dev/gora`, the pull request, the status and the
  auto-merge of each promotion into `dev`, the first #224; the rehearsal's tag, `v0.0.1-rc`, is
  the sandbox's, in `gora-tools/gora-sandbox`. `gora register` writes to the code host as the
  App: the rc tag of each candidate of GORA pushed to `main`, from the job `register` (the entry
  on the CLI above), and `gora reconcile` writes the commit, the branch, the PR, GORA's status and
  the auto-merge of a promotion into the first stage, from the job `reconcile` of
  `stage-loop.yml`; it, `gora
  changes` and `gora summary` read the host with `GORA_GITHUB_TOKEN`, an installation token (for
  `gora summary` in `attest.yml`, the run's own `GITHUB_TOKEN`); a token of a user account is
  refused. The GitHub writer has `create_tag` (ADR-006): it
  writes exactly the name, commit and message it is given, reads the tag first and never moves
  one; registration calls it, through the port `TagWriter`, and no other command does; the
  writer's other operations, a tree, a commit, a branch under `gora/`, a status, auto-merge and
  a close, are the stage loop's, which `gora reconcile` calls through the port `PromotionHost`
  (ADR-006), and the writer has no merge operation (L15). The
  first tag was rehearsed on a sandbox repository with the same rulesets. The rehearsal's first run
  (`Rehearsal`, run 46214006635, 2026-11-28) measured what a test cannot: GitHub stores the
  message byte for byte; the tagger is the App's bot user, `gora-release[bot]`, and the tag is
  not signed; the rulesets let the App create a tag and refuse it an update and a deletion, each
  with a 422 whose message is "Repository rule violations found" and a reason. Its answers are
  fixtures (`tests/fixtures/github/sandbox-*.http`). The workflow
  `.github/workflows/rehearsal.yml` is that rehearsal of the first tag: a person starts it from
  `main`, it makes its tag in `gora-tools/gora-sandbox` and never in `gora`, and it is removed at
  the Milestone 3 exit (ADR-006). The organization permission "Members: read" (ADR-022 section 14)
  is added with the first check of who may ask or approve. The key moves to a signer when the
  signing adapter exists (next entry); until then it stays that secret.
- The reporter `app/gora-verify` runs the verification `smoke` of each stage that holds a
  version of `gora`: the workflow `.github/workflows/verify.yml`, whose job `smoke` is in the
  environment `gora-verify`, which only `main` reaches and which holds the variable
  `GORA_VERIFY_CLIENT_ID` and the secret `GORA_VERIFY_PRIVATE_KEY`, the App's key, in no other
  job and no other workflow. It starts on the end of each Candidate run on `main`, whatever its
  conclusion (every push to `main` ends in one, the merge of a promotion included), twice an hour
  and on a person's dispatch; no status starts it, since the status it posts would start it
  again. It reads what a stage holds with the runner's git on the clone as data: the commit that
  set `state/<stage>/gora.yaml`, its one trailer `Gora-promotion: <stage> gora <version>
  <digest>`, and the annotated rc tag of that version, whose message ends with
  `Gora-candidate: gora <version> <digest>` and whose commit is the revision the image must print;
  anything else was not set by a promotion of GORA (L16), and the job is red with no status. That
  the trailer agrees with the file's content is `merge_check`'s, on every merge. It pulls the
  digest the stage holds, runs `version` from it read-only and offline, and requires the line
  `revision: <sha>` to be the rc tag's commit; it checks the image the stage holds, not the
  pipeline's, and runs no GORA command and no file of the checkout. It posts the commit status
  `<stage>/gora/smoke` on the setting commit (ADR-023 section 8), once for each holding: it does
  nothing for a stage whose setting commit has a final status of that context from
  `gora-verify[bot]`. `failure` is posted only for a check that ran to its end with a wrong
  result: the image exited non-zero (126 and 127 included) or printed no revision or another one.
  A check that did not take place, in the clone, the pull, `docker run` exiting 125, the token,
  the read of the statuses or the post, is a red job and no status, so the holding stays
  verifying and is never failed by the runner or the host; the stages are handled in turn, and
  the job is red after the last. Its token is the App's, `statuses: write` and
  `metadata: read`, made once, by the client ID. Tests of the file hold all of it, and run its
  steps on real git repositories against stand-ins for `docker` and `gh`
  (`tests/unit/test_verify_workflow.py`). The statuses it reads for the holding are selected
  inside jq by the exact context and the exact creator, and printed one state to a line. `gora
  reconcile` reads "finished" for the first stage from the statuses on the setting commit, the
  same commit `verify.yml` posts on and by the same counted statuses: the exact context, the
  exact creator, and the union of a verification's statuses, red over green over neither
  (ADR-024 section 3). Decided, not built: reading "verified" for a later stage, so the stage
  loop offers nothing to the stage after `dev`. Named gaps of what is built: statuses are the
  only source read, so a holding older than the host's retention of statuses goes back to
  `verifying` (results in GORA's attestations are not built); past 100 statuses on one commit
  the loop fails the run, where `verify.yml` (`--paginate`) still reads them; a migration that
  rewrites a state file with an unchanged `spec` (not built; L16, ADR-024's amendment) would be
  a new setting commit with no `Gora-promotion` trailer, which `verify.yml` does not check, so
  that holding would stay `verifying` (to settle when migrations are built); and a CD reporter
  that posts on the revision it synced (Argo CD's notifications) is counted only when that
  revision is the setting commit, so a holding whose CD synced a later commit stays `verifying`
  until a CD adapter posts the status on the setting commit, mapping the synced revision to it
  after checking that the entry there equals the entry on the setting commit (ADR-023 section 8
  as amended, ADR-024 section 7); it is built when the first project with Argo CD is connected.
  The keyed result of the next entry does not close this: a result is attested only from a
  counted status (ADR-027 section 2), and a status off the setting commit is not counted.
- The target mechanism of a verification's result is decided in direction (consul review of
  2026-12-02) and not built; its ADR is due with the VSA of each verification's result, after the
  Milestone 3 exit and before the first project after GORA itself is connected. Step 4 is built
  on statuses on the setting commit, with the union. The target: each verification's result is a
  signed VSA whose subject is the digest and whose predicate holds the stage, the setting
  commit, the verification, the result and the policy digest, stored beside the artifact's
  attestations in the registry and read by that key, not searched; its signature is checked
  against the reporter's identity the policy at the setting commit names; and the digests of
  the evidence that allowed a promotion are written by the promotion into the next entry. Until
  then the commit status and its `creator.login` are a temporary transport, and who holds a
  reporter's key is not decided.
- The signer and the signing adapter are decided, not built (ADR-023 section 11, ADR-006, ADR-017):
  GORA's signing keys are held by a signer that never releases them, a cloud KMS or a Vault or
  OpenBao Transit engine, AWS KMS first, and reached only through the signing adapter, which
  authenticates as the workload's own identity and nothing else of the environment. Nothing of it
  exists: no adapter, no SDK dependency, no KMS key, trust or role (gora-infra comes with the
  adapter), and the key is still a secret of the environment.
- Tokens per operation are decided, not built (ADR-023 section 11): an installation token is
  made for one operation, narrowed to the repositories and the permissions it needs, held in
  memory and revoked when the operation ends. GORA's writes to the code host, the rc tag of
  `gora register` and the promotion of `gora reconcile`, each take the token its job makes, for
  `gora` alone: `register`'s with `contents: write` and `metadata: read`, and `reconcile`'s with
  `contents: write`, `pull-requests: write`, `statuses: write` and `metadata: read`, each revoked
  by the action when its job ends: a token for the job, held by the runner, not one GORA makes
  for the operation. The workflows of this repository that mint GORA's App token are three:
  `candidate.yml`, once for the whole job `changes`, narrowed to read, and once for the whole
  job `register`, which writes the tag; `stage-loop.yml`, once for the whole job `reconcile`,
  which writes the promotion; and, until the Milestone 3 exit, `rehearsal.yml`, for a write to
  `gora-tools/gora-sandbox` alone, started by a person. Each makes it by the App's client ID
  (`vars.GORA_APP_CLIENT_ID`), never by its numeric id. `verify.yml` mints the token of the
  other App, `gora-verify`, once for the job `smoke`, with `statuses: write` and
  `metadata: read`, by `vars.GORA_VERIFY_CLIENT_ID`, never by its numeric id.
- The server's hardening and its verification of inbound requests are decided, not built (ADR-019
  section 5): a signature checked before a body is parsed, the Pod Security Standard `restricted`
  with a read-only root file system, no Kubernetes API token, a NetworkPolicy that denies by
  default, and incoming Slack with no proxy. There is no server and no chart yet, only
  `/healthz`.
- Until the gates and GORA's required status exist, the maintainer merges this repository's
  pull requests by hand after review, all but GORA's promotions into `dev`; GORA itself still
  has no merge operation (L15). `gora reconcile` enables the host's auto-merge on a promotion PR
  and `stage-loop.yml` runs it, so the host's auto-merge merges a promotion into `dev`, an `auto`
  stage, once the required checks pass, the first #224; no ruleset requires GORA's status yet.
- This repository holds L3 through required checks in strict mode. A merge queue adds
  throughput only, and GitHub offers it to a public repository of an organization, which this
  one is since 2026-10-10. The move to it that ADR-022 section 2 decides is not made yet: CI
  runs on no `merge_group` event and `protect-main` has no queue. GORA works in either mode.
