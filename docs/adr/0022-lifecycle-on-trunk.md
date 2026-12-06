# ADR-022: Lifecycle on Trunk — Candidates, Promotion, Platform States

**Status:** Accepted
**Date:** 2026-10-03

---

## Context

The ADR set says what a promoted artifact is (ADR-003, ADR-004), when a digest is trusted
(ADR-018), how a promotion becomes a pull request (ADR-013) and who writes release state
(ADR-019). This ADR decides the lifecycle around them: one trunk, how `main` is tested, when a
candidate exists, how versions and tags are made, what a platform state is, which branches exist
and how GORA acts on a code host.

Research behind this ADR (2026-10-03, sources below): trunk-based development (release from
trunk, branch for release), SemVer 2.0, Conventional Commits, the GitHub documentation on merge
queues, auto-merge, `GITHUB_TOKEN` and GitHub App tokens, Kargo (Freight promoted per stage),
the deployment pipeline of Humble and Farley, parallel change (expand and contract) and the Go
module tag convention. The decisions were taken with the maintainer on 2026-10-03.

## Decision

### 1. One trunk, fixed forward

- `main` is the only long-lived branch. There are no release, hotfix or develop branches, no
  cherry-picks and no backports.
- A fix is a pull request to `main` and a candidate like any other. It is promoted through the
  same stages, quickly, and none is skipped. A defect in a stage is contained by a rollback
  (section 10) and cured forward.
- `main` is always promotable: unfinished work is behind feature flags. Flags stay the
  application's concern (ADR-004); GORA requires them only as a condition of connecting.
- **Not in GORA's core:** two major lines maintained in production at once (for example `v10`
  and `v11`). That is two trunks; if it is ever needed, it is decided in its own ADR.

### 2. `main` is tested as it lands

- Every commit on `main` is tested as the exact tree it becomes: required checks in strict mode
  (the branch up to date with `main`) on every host and plan that offer them (L3). A merge queue
  gives the same guarantee with more throughput and is used where the host offers one; GORA reads
  from the host's rules which mode `main` uses.
- Pull requests are squash-merged: the title becomes the commit's subject, a Conventional Commit
  checked by a required check, and the body becomes its body, which GORA reads to compute versions
  (ADR-024).
- In GORA's own repositories the body holds the facts of the change. `scripts/gate/pr-body.sh`, in
  the required job `pr-title`, refuses before the merge a body over 4096 bytes, a fenced code block
  or a details element, the shape of a credential, a private path or an IP address, and a control
  or hidden character; it names the line and the rule, never the text. A body Dependabot wrote is
  not checked, and secret scanning covers real secrets. Not checked: that the body holds facts, and
  a message edited in the merge dialog. A merged body cannot change.

### 3. GORA does not build; the artifact contract

- GORA never compiles or builds (ADR-001). The project's CI builds, in whatever language the
  project uses: Java, Go, .NET, Node, Python or any other. GORA reads only what no language
  changes: commits, changed paths, the digest and its evidence (ADR-018).
- An artifact is an OCI artifact identified by its digest; for GORA itself, an image index
  (ADR-021).
- **The artifact does not carry its version.** One digest is first `X.Y.Z-rc` and then `X.Y.Z`; a
  version built into it (a jar manifest, an assembly version, `package.json`) would be wrong once
  it enters `prod`, or would force a rebuild. The artifact carries its source commit as the OCI
  annotation `org.opencontainers.image.revision`, and GORA refuses a digest whose revision is not
  the commit its provenance names. An application that shows its version reads it from its
  environment at deploy time.
- A library published to a package registry (Maven, npm, NuGet, PyPI) is not a deployable
  artifact and is outside this model; it reaches production inside one.

### 4. A candidate per merge

- Each artifact declares its inputs, as path globs of its code repository, in its declaration in
  the release repository (ADR-026).
- A **candidate** is a commit on the code repository's `main` whose tree differs, in the
  artifact's inputs, from the commit of the artifact's newest registered candidate; an artifact
  with none takes the first build GORA registers. Comparing with the newest candidate, not with
  the parent, keeps a change whose own build was never registered: the next commit carries it.
- A candidate is built once, from that commit, by the code repository's CI. Which commit is a
  candidate is GORA's decision at registration, from the declaration (ADR-019 section 3, ADR-026
  section 9).
- **A feature branch produces no artifact.** What CI builds for a pull request is a test: it is
  not pushed where candidates are taken from, not tagged and not promoted. GORA refuses a
  digest whose provenance names a ref other than `main`.
- A build that fails produces no candidate and no tag. `main` is red and is fixed forward.

### 5. Versions are computed

GORA computes every version itself, from the commits of the code repository's `main`, by the
rules of ADR-024; no external release tool takes part. A subject that is not a Conventional
Commit counts as a patch, and GORA reports it.

### 6. Tags

Version tags live in the code repository and state tags in the release repository. Only GORA
creates either, from the release repository's pipeline.

- **Registration.** When GORA has verified a build's evidence (ADR-018), it computes the version
  and creates the annotated tag `vX.Y.Z-rc` on the source commit. Its message carries the change
  log since the previous registered candidate (ADR-027) and ends with the trailer
  `Gora-candidate: <artifact> <X.Y.Z-rc> <digest>`. GORA adds the registry tag `X.Y.Z-rc` to the
  digest and attaches the verification summary (ADR-018). A candidate is not written to
  `state/`: it is the state of no stage.
- **Final.** When the promotion into `prod` merges, GORA creates the annotated tag `vX.Y.Z` on
  the same source commit, its message ending with the trailer
  `Gora-final: <artifact> <X.Y.Z> <digest> <release repository commit>`, and the registry tag
  `X.Y.Z` on the same digest (ADR-018 section 7).
- **Names.** The first artifact declared for a code repository tags `vX.Y.Z-rc` and `vX.Y.Z`;
  every later one prefixes its name, `api/vX.Y.Z`, so adding an artifact never changes another's
  tags (ADR-026 section 5). Registry tags carry no `v`.
- **The build's pointer.** A build leaves the registry tag `src-<commit>`, which GORA reads to
  find the digest and never trusts (ADR-026 section 9).
- **Order.** Registrations of one artifact run one at a time, in the first-parent order of the
  code repository's `main`. GORA never tags an older commit after a newer one, and a build that
  finishes after a newer commit of the same artifact was registered is not registered.
- **No tag moves, and no tag collides.** Every write is check-then-act: a tag that exists with the
  same commit and message, or on the same digest, is left as it is; one that differs is a refusal
  (L10). Version tags exist only in code repositories and state tags only in release
  repositories; an artifact never shares a name with a stage; registry version tags start with a
  digit, and every other registry tag (`src-`, `sha256-`) with a letter. The host's rulesets let
  only GORA's App create `v*` tags in a code repository and `prod/*` tags in the release
  repository, let nobody update or delete either, and let nobody create `prod/*` in a code
  repository or `v*` in a release repository.

### 7. Promotion and gates

A promotion, its gate and its order are ADR-004's, ADR-013's and ADR-024's.

### 8. Rejection

A rejection is a person's decision, recorded by GORA in the release repository (ADR-026 section
7). It holds the digest, the rc and the final version together; a rejected version never moves
forward, is never a rollback target and keeps its number (ADR-004, ADR-024).

### 9. Platform states

- The state of `prod` is the `state/prod/` tree of the release repository (ADR-026). Every merged
  change of it is tagged `prod/YYYY.MM.DD.N` on that commit: `YYYY.MM.DD` is the commit's
  committer date in UTC, set by the host; `N` is its position among the same day's commits that
  changed `prod`, in first-parent order. The tag is computed from history, so computing it again
  gives the same tag; there is no limit per day; states are ordered by date, then by `N` as a
  number.
- Platform states are CalVer and artifacts are SemVer. They are separate namespaces and never
  compared: a state says when and what, an artifact version promises compatibility. A platform
  has states, not a version.

### 10. Rollback

Rollback is ADR-004's. GORA computes the target and opens a promotion pull request; it never
`git revert`s the state: a revert undoes one commit, which can hold more or less than the stage
needs, and bypasses the checks a promotion runs.

### 11. Migrations

A database migration is an artifact like any other (ADR-025).

### 12. No release train

GORA has no schedules, windows, freezes or batches, and its policy refuses fields for them. A
version moves when it is eligible, its turn in the stage has come and its gate is met (L20). A
person who does not want a change in a stage does not approve its promotion. The periodic
reconciliation never holds back or batches a version, so it is not a schedule.

### 13. Branch hygiene

- The repository deletes a head branch when its pull request is merged; GORA checks the setting
  when a project connects.
- GORA deletes its own `gora/*` branches when their pull request is merged or closed.
- GORA reports unmerged branches older than the age set in policy. It never deletes them: a
  person's unmerged work is theirs to delete.

### 14. GORA's identity on a code host

GORA acts on a code host only as its own machine identity, never with a person's token, for a
write or a read (L22): on GitHub its App; on GitLab a project or group access token; on
Bitbucket Cloud a repository or workspace access token.

- The App is installed on the release repository and on each code repository, where it reads the
  code and creates the version tags (ADR-019 section 4). It needs the organization permission
  "Members: read" to check who may ask for an action and whose review counts.
- Its key is a secret of the release repository's pipeline only, reachable only by the pipeline
  definition on `main`. A run makes an installation token with `actions/create-github-app-token`,
  narrowed to the repositories and permissions its job needs, reads included; it expires within
  an hour. GORA's own acts never use `${{ github.token }}`: a tag pushed with it starts no
  workflow, and a pull request opened with it waits for a person. Once the signing adapter
  exists, the key is held by a signer and a token is made for one operation (ADR-023).
- A registry write, a registry tag or the push of GORA's verification summary, uses the release
  repository's pipeline token (`GITHUB_TOKEN` with `packages: write`) in a job from `main`, since
  GHCR takes no installation token of a custom App; the release repository is granted write
  access to each artifact's package.
- The attester's job reads with the run's own token (`contents: read`), pushes with
  `packages: write`, signs with its OIDC identity and holds no secret.

### 15. Laws and policy

- A **law** is an invariant in GORA's code, the same for every project and not configurable.
  **Policy** is a project's declaration inside the laws: `release-policy.yaml` (stages, gates,
  approvers, verifications and their reporters, builders, attesters, requests, the SBOM floor,
  the branch age) and each artifact's declaration (image, code repository, tag prefix, inputs,
  builders, initial version, `stable`, what it adds to a stage) (ADR-026).
- A policy that would break a law is refused when the project connects, and a change of policy
  that would break one is refused by GORA's required status (L23).
- The laws, each with its enforcement point and class, are listed in the map (release-model
  section 10). A law changes only through an ADR.

### 16. Vocabulary

GORA's verb is **promote**. "Release" is not an event or a verb of this model; it remains in
names already fixed: the product, `release-policy.yaml`, and the nouns release repository,
release files, release state, Release BOM and release record. To **retire** an artifact is to
remove it in two pull requests, people's and then GORA's.

## Why not otherwise

- **Release branches with cherry-picks.** A second line of truth, and a cherry-picked fix ships
  as an artifact that never existed on `main`. Trunk-based development keeps branch-for-release
  for teams that ship on a schedule (monthly, for example) and need bug-fix releases between;
  continuous delivery teams roll forward on trunk, and so does GORA.
- **An rc version assigned when a candidate enters QA**, the labelling of a deployment pipeline
  where each stage pulls the latest good build. What runs in `dev` would have no version, only a
  commit, and the version a build receives would depend on when QA takes it. The decision is an
  rc version on every merge, so every stage names what it runs; order and moving only forward
  keep it linear (ADR-024).
- **Candidates recorded in the state.** Every merge would need a pull request to the release
  repository, and the state would become a build log rather than the state of the stages.
- **Version tags on the merge commit of the promotion pull request.** That commit is in the
  release repository and holds no code; a version tag must name the tree its digest was built
  from.
- **A release train or a freeze.** Batching makes every change wait for the slowest one, and a
  freeze is a train with a calendar. Promotion happens when a candidate is ready.
- **One version scheme for artifacts and states.** SemVer on a platform state would promise a
  compatibility that a set of services cannot; CalVer on an artifact tells its consumers
  nothing.
- **A counter for state tags.** A counter depends on what was tagged before and on concurrent
  runs; a position derived from history gives the same answer every time.
- **An external release tool (git-cliff, semantic-release) for versions.** The version is part
  of GORA's contract; computing it from the same commits needs no further dependency and no
  second configuration.
- **`GITHUB_TOKEN` or a personal access token.** See section 14.
- **Deleting stale branches automatically.** It destroys unmerged work that is not GORA's.
- **`git revert` of the manifest as rollback.** See section 10.

## Consequences

- The settings, rulesets and App installations of GORA's repositories are code in gora-infra; a
  person applies them.
- The laws of the lifecycle are stated in the law table of the map (release-model section 10).

## Sources

- Trunk-based development, release from trunk: https://trunkbaseddevelopment.com/release-from-trunk/
- Trunk-based development, branch for release: https://trunkbaseddevelopment.com/branch-for-release/
- Semantic Versioning 2.0.0 (precedence, rule 11; major version zero, rule 4): https://semver.org/
- Conventional Commits 1.0.0: https://www.conventionalcommits.org/en/v1.0.0/
- GitHub, managing a merge queue (availability, `merge_group`):
  https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue
- GitHub, `GITHUB_TOKEN` (events it triggers, approval-required runs):
  https://docs.github.com/en/actions/concepts/security/github_token
- GitHub, automatically merging a pull request:
  https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/incorporating-changes-from-a-pull-request/automatically-merging-a-pull-request
- `actions/create-github-app-token`: https://github.com/actions/create-github-app-token
- Kargo, Freight: https://docs.kargo.io/user-guide/how-to-guides/working-with-freight
- J. Humble, D. Farley, *Continuous Delivery* (2010), chapter 5, the deployment pipeline.
- M. Fowler, Parallel Change (expand and contract): https://martinfowler.com/bliki/ParallelChange.html
- Go modules, version tags of a module in a subdirectory: https://go.dev/ref/mod#vcs-version
- OCI image annotations (`org.opencontainers.image.revision`):
  https://github.com/opencontainers/image-spec/blob/main/annotations.md
