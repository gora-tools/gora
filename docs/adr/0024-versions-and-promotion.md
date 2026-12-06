# ADR-024: Versions and Promotion — One Version per Candidate, Final in `prod`

**Status:** Accepted
**Date:** 2026-10-08

---

## Context

ADR-022 gives every candidate an rc version of a release line, `X.Y.Z-rc.N`, computed from the
newest final version, and makes it final at a sign-off gate set in policy. Because several
candidates of one line exist at once on a moving trunk, an older one that became final would
leave a newer `X.Y.Z-rc.N+k` ordered before it by SemVer. ADR-022 section 8 therefore lets only
the newest non-rejected candidate pass the sign-off gate (L13).

A review of the model on 2026-10-08 found that rule unworkable:

- **It starves.** A candidate passes the sign-off gate only if no newer candidate of its
  artifact is registered between its registration and the merge of its sign-off. With merges
  every 30 minutes and a QA cycle of three hours, no candidate ever passes; the only ways
  through are to stop merging, a freeze that L20 forbids, or to reject the newer candidates.
  A hotfix is superseded by any unrelated merge that lands while it is tested.
- **It races.** The code host merges the sign-off pull request, not GORA, so a registration
  that reads the state just before that merge computes an rc of a version that becomes final a
  moment later.
- **One build has two names** in a stage chosen by policy.

Research behind this ADR (2026-10-07 and 2026-10-08, sources below): continuous delivery and
GitOps tools keep one identifier per build through every environment (Amazon's pipelines,
Netflix's Managed Delivery, Kargo, Octopus Deploy, Jenkins X, the deployment pipeline of Humble
and Farley); none of them renames a version between environments. Renaming an rc to a final
version is release-branch practice (Kubernetes, Kafka). A person's decision is an approval to
enter an environment, bound to one version (Keel's manual judgement, Kargo's approval of Freight
for a Stage, deployment approvals in GitLab and GitHub), and a person may take an older verified
version while newer ones exist (Keel, Kargo). An automatic environment takes the newest verified
build (Amazon, Kargo's default); GitOps Promoter documents that promoting changes one by one
stalls when commits arrive faster than they clear.

The decisions were taken with the maintainer on 2026-10-08.

## Decision

### 1. Every candidate has its own version

- **A candidate's version is computed from the previous candidate's.** Over the first-parent
  commits after the artifact's previous registered candidate, up to and including this one, that
  changed the artifact's inputs, GORA takes the highest bump: a breaking change (`!` after the
  type or scope, or a `BREAKING CHANGE:` or `BREAKING-CHANGE:` footer) is major, and minor while
  the major version is `0`; `feat` is minor; any other type is patch. A change to inputs is at
  least a patch. A revert is bumped by its own message like any commit.
- **The first candidate** of an artifact is the first build GORA registers (ADR-022 section 4). Its
  version is the declaration's `initialVersion`, as `X.Y.Z-rc`, which orders after every version tag
  of the artifact that exists: a code repository that holds `v1.4.0-rc` declares at least
  `1.4.1-rc`. Before the first candidate no change counts in a bump, and its change log is its own
  commit (ADR-027 section 4).
- **Leaving `0`.** The major version leaves `0` once, by a declaration in the artifact's policy, and
  never goes back: the first candidate registered after that declaration is at least `1.0.0-rc`. The
  declaration is `stable: true` in the artifact's `artifact.yaml`, and the initial version is its
  `initialVersion`, which may change until the first candidate is registered and never after. A
  declaration that turns `stable` on before the first candidate, while its `initialVersion` is below
  `1.0.0-rc`, asks the first candidate both to take the initial version and to be at least
  `1.0.0-rc`: registration refuses that candidate (L11) until a person raises `initialVersion`, and
  GORA's required status refuses that change of policy (L23).
- **The version is `X.Y.Z-rc`.** One pre-release identifier, `rc`, says that the version has not
  entered `prod`. There is no counter: a candidate is never rebuilt, so no version is built
  twice. A candidate that fails goes no further, and a person may reject it; the next commit is
  a new candidate with a new version.
- **A version is never reused.** A rejected candidate, or one that never reaches `prod`, keeps
  its number; the next candidate is computed after it. A commit whose build failed, or finished
  after a newer commit was registered, is not a candidate (ADR-022 sections 4 and 6), and its
  changes count in the next candidate's bump.
- **Versions grow with history.** Candidates are registered in the first-parent order of the code
  repository's `main` (ADR-022 section 6), so their versions grow with it, and SemVer precedence is
  the order of the commits: `1.0.2-rc < 1.0.2 < 1.1.0-rc < 1.1.0 < 1.1.1-rc`.
- **Registration is serialised per artifact.** The release pipeline runs one registration of an
  artifact at a time (on GitHub Actions, a concurrency group per artifact). Creating the rc tag
  is the commit point. A request for a commit older than the artifact's newest registered
  candidate is refused: that commit is not a candidate. A request for a commit that already
  carries the artifact's rc tag returns that registration when the digest is the same, and is
  refused when it differs. A registration that finds the tag of its computed version already
  created fails and changes nothing.
- **The message, the grammar and the tag names** are ADR-022's (sections 2 and 6) and ADR-003's: the
  squash commit's subject and body, SemVer 2.0 without build metadata, and a tag prefix per
  artifact. A version does not depend on which candidates reached `prod`: it is known at
  registration, and the final version is the same number without `-rc` (section 2).

### 2. The final version is made by entering `prod`

- **Every stage before `prod` holds `X.Y.Z-rc`.** The promotion into `prod` records `X.Y.Z` for the
  same digest, and its merge makes the final tags and a platform state (ADR-022 sections 6 and 9).
- **A final version is a version that entered `prod`.** Nothing else creates one: no other stage
  changes a version. A version that enters `prod` again after a rollback (section 6) keeps the tags
  it has.
- **Every run completes the tags.** On every run GORA creates any missing `vX.Y.Z`, registry tag
  `X.Y.Z` and state tag of the versions `prod` holds or has held, so a run that stopped after a
  merge is completed by the next.
- **The message of `vX.Y.Z`** carries the change log since the version `prod` held when this one
  entered it (ADR-027 section 4) and ends with the `Gora-final` trailer (ADR-022 section 6).

### 3. What a stage may take

- **Verified in a stage.** A version is verified in a stage when, in the stage's latest holding of
  it, the result of every verification that the policy at the setting commit lists for the artifact
  and stage is green. The setting commit is the newest commit of `main` that changed the entry's
  state file: the commit of the release repository's `main` that set the entry, which the CD system
  deploys. A status counts for a verification only if it is on the setting commit, has the context
  `<stage>/<artifact>/<name>` and is from the reporter the policy at that commit names for it; a
  status on any other commit does not count, and no creation time or order is read. The result of a
  verification is the union of its counted statuses and GORA's attested records of them (ADR-027
  section 2), red over green over neither: it is red when one of them is red, else green when one is
  green, else neither. Here red is failure or error; pending, and no status, are neither green nor
  red. So a result does not depend on where or when GORA looks, and a holding that was finished
  stays finished as statuses are added. Every stage lists at least one verification for every
  artifact. A version stays verified in a stage after the stage has moved on.
- **Finished in a stage.** The version a stage holds has finished its verifications when the
  result of one of them is red, the result of every one is green, or it is rejected. A stage
  that holds nothing for an artifact counts as finished, and as holding a version older than any
  registered candidate. Every entry set before the artifact's first
  registered candidate counts, wherever versions are compared, as older than any registered
  candidate, and a change between two such entries never makes the artifact held (section 6).
- **What every reporter keeps.** The union is safe only because of two rules. A reporter posts
  `failure` or `error` only for a check that ran to its end with a wrong result, and a check
  that did not take place posts nothing or `pending`: without that rule a transient state of a
  CD system (Degraded while it rolls out) would be red for good. And a reporter posts at most
  one final status for each holding and verification: a retry is a fix and a new candidate,
  never a repost that repaints the old result, and without that rule the host deleting statuses
  by age (ADR-027 section 2) would delete a red before a later green and the holding would turn
  verified. `gora-verify` keeps both (`.github/workflows/verify.yml`: `failure` only for a
  check that ran to its end, and a holding checked once), and `gora reconcile` reads "finished"
  by the same counted statuses on the setting commit that `verify.yml` reads.
- **Offered.** A version is offered to a stage when all of these hold:
  - it is not rejected;
  - it is newer, in the order of registration, than the version the stage holds;
  - the stage has held it before, or it is newer than every version the stage has held, so a
    version the stage passed over never enters it later, a rollback included;
  - it is verified in the stage before; for the first stage, it is a registered candidate.
- **Eligible.** An offered version may enter the stage when, in addition, its evidence passes
  the check at promotion (ADR-018 section 4). A check that cannot complete, because a registry
  or a log does not answer, is not a failure: the run opens and closes nothing for the pair and
  reports the error. Versions of different artifacts are independent: GORA has no dependencies
  between artifacts (ADR-025).
- **GORA's status follows eligibility.** GORA's required status on an open promotion is green
  only while its version is eligible and the gate is met, and on an open rollback only while its
  target is valid (ADR-023 section 10); GORA evaluates it again on every run, with or without a
  merge queue.
- **Only forward.** A stage never takes a version older than the one it holds. Moving a stage to
  an older version is a rollback, which a person asks for (ADR-023 section 10).

An entry is the artifact's StageState file in the stage, and its content is its `spec`: an entry is
unchanged while its `spec` is, whatever schema version the file has. The policy at the setting
commit is the policy and the artifact's declaration there, with the reporters they name, so a later
change of policy never alters what was verified.

### 4. The stage loop

- **One version at a time.** The stage loop opens a promotion into a stage only when the version
  the stage holds has finished its verifications. A red version does not block the stage: it is
  not verified there, so it goes no further, and an eligible version may enter. Registration
  does not open a pull request by itself; it starts a run of the loop, which opens the promotion
  into the first stage when that stage allows it.
- **An open promotion stays.** The loop never replaces an open pull request: it opens the next
  promotion of a pair once the open one is merged or closed. GORA closes an open promotion when
  its version is no longer eligible, and the loop proposes again.
- **An `approval` stage is offered every version the stage before verified, in order.** Into a stage
  whose gate is `approval`, the loop proposes the oldest offered version, so the people who approve
  are offered each version in turn: `1.0.2-rc` is offered to `staging` while `dev` already holds
  `1.1.0-rc`, and `prod` receives `1.0.2` and then `1.1.0`. While that version is not eligible, the
  stage is blocked with the reason (section 10); the loop does not pass it by, and a person frees
  the stage by rejecting that version or asking for a newer one.
- **An `auto` stage takes the newest.** Into a stage whose gate is `auto`, the loop proposes the
  newest eligible version. Nobody is offered anything there, and a version it passes over is
  contained in the newer one; taking the oldest would let an automatic stage fall further behind
  `main` with every merge that comes faster than its verifications.
- **A person may ask for any eligible version.** In any stage, a person whom policy allows to ask
  for a promotion into it may ask for any eligible version:
  `gora promote STAGE [ARTIFACT] --version VERSION`. The request replaces the open promotion of
  that artifact and stage (L14), and the versions it passes over never enter that stage
  (section 3). A request is not held to the order or to the wait for the current version's
  verifications, so it also moves a stage whose verification never reports; it is held to
  everything else. In an `approval` stage, only a person skips.
- **Closing a pull request is not a skip.** The loop does not open the same promotion again after
  a person closes it. In an `approval` stage the version waits until a person asks for it or for
  a newer one, or rejects it; in an `auto` stage the loop moves on when a newer version is
  eligible. A pull request GORA closed is not one a person closed.
- **No eligible version waits for a newer one.** A version moves when it is eligible, its turn in
  the stage has come and its gate is met, whatever has been registered since (L13, L20).

### 5. Gates are `auto` and `approval`

- Every stage has a gate, `auto` or `approval` (ADR-023 section 8). There is no other kind of
  gate and no stage with a special role, other than `prod` being the last.
- An approval is a review, on the promotion pull request into a stage, by members of the groups the
  policy names for that stage: a QA team, for example, approves the promotion into `staging`.
- The three stages are fixed (ADR-004); which of them are `approval` and who approves is policy. The
  mechanism is the same for a pipeline with no person in it, every gate `auto`, and for one with QA
  and release owners.

### 6. A rollback holds the stage until a person asks

- A rollback sets an artifact's entry in a stage to an older version (ADR-022 section 10). After
  it, the stage loop opens no promotion into that stage for that artifact until a person asks
  for one with `gora promote`. When that promotion is merged, the loop resumes as usual.
- **Held, from Git alone:** an artifact is held in a stage while the newest change to its entry
  there set an older version than the one before it. "The newest change to its entry" is the newest
  change to the content (`spec`) of its StageState file; a migration of the schema is not one.
- A kind A rollback holds its artifact. A kind B rollback holds every artifact it moves: the
  versions of the artifacts the request names are rejected and never come back; any other may
  be asked for again by a person, as soon as the incident allows. Even in a pipeline whose gates
  are all `auto`, a person acts again after a rollback.
- **What a kind B rollback moves.** Every artifact whose version in the named state differs from the
  one the stage holds returns to its version in that state, a migration like any other (ADR-025
  section 3). The rollback is refused if that would move an artifact to a newer version or to a
  rejected digest (L18). An artifact the named state does not contain keeps its version and is not
  held. A kind B rollback also leaves an artifact retiring or retired since the named state as it
  is.

### 7. A verification is a commit status

- A verification of a stage is a commit status `<stage>/<artifact>/<name>` from the reporter the
  policy names (ADR-023 section 8), and "verified" is computed from the commit statuses while the
  host keeps them and from GORA's attested records of them (ADR-027 section 2), so any run computes
  it again.
- Argo CD reports `deploy` like any reporter: its notifications controller posts the commit status
  on the revision it synced, from a dedicated identity. That status is counted only when the
  revision is the setting commit (section 3); a status on a later revision is not counted, and the
  holding stays `verifying` (it fails closed). The way out is a CD adapter that brings the status to
  the setting commit: it maps the synced revision to its setting commit, checks that the entry there
  equals the entry on the setting commit, and posts the status on the setting commit (ADR-023
  section 8 as amended). It is built when the first project with Argo CD is connected.

### 8. The titles of GORA's pull requests

GORA's pull requests have Conventional Commit titles, so a required title check passes them
like any other:

```text
promote(<stage>): <artifact> <version>
rollback(<stage>): <artifact> <version>
rollback(prod): <platform state>
reject(<artifact>): <version>
retire(<artifact>): artifact
migrate: <from> to <to>
```

GORA's commits are in the release repository, which holds no code, so their type never takes part in
a version. A project's title check accepts any type (a condition of connecting).

### 9. GORA's own stages

GORA's stages and the image its pipeline runs are ADR-011's. A rollback of GORA is an ordinary
rollback (ADR-004).

### 10. The laws and the states of L24

The laws this ADR shapes (L10 to L14, L20 and L24) and the states of L24, with the state retiring
before them, are stated in the map (release-model sections 4 and 10).

## Why not otherwise

- **An rc counter per release line with only the newest passing the sign-off gate** (ADR-022 as
  first written). See Context: it starves on a busy trunk, races the host's merge, and gives one
  build two names in a stage chosen by policy.
- **An rc counter per release line, any candidate passing.** When an older candidate became
  `1.0.1`, a newer `1.0.1-rc.3` would contain more and order before it, and could never become
  final itself without a second name.
- **No pre-release part at all**, every candidate `X.Y.Z`. It loses the one thing the suffix says:
  that a version has not been in `prod`. Whoever pulls `1.0.2-rc` by tag knows it.
- **A sign-off gate set in policy.** A second place where a version changes, chosen per project,
  is a second rule to reason about for no gain: the version that reaches `prod` is the one that
  needs the final name.
- **The newest eligible version into an `approval` stage.** It skips versions silently: what QA
  was asked to test would never be offered to them. For the same reason the loop does not pass
  by an offered version that is not eligible yet; the stage is blocked and shows why.
- **The oldest eligible version into an `auto` stage.** With merges that come faster than the
  stage's verifications, the stage falls behind `main` without limit, and nobody is there to
  skip.
- **A loop that promotes whatever the stage before has verified** (rejected in ADR-023). It would
  undo a rollback at once and could move a stage back. The loop here moves only forward, never
  re-enters a version it passed over, and holds a stage after a rollback.
- **A stage that takes only versions newer than every one it ever held.** After a kind B
  rollback, the artifacts that had nothing to do with the incident could not return until
  someone merged new code.
- **A loop that replaces its open promotion with a newer version.** When versions arrive faster
  than a pull request clears its checks, every pull request is replaced before it merges, and
  the stage never moves.
- **Argo CD's health read by GORA as the `deploy` verification** (ADR-023 section 8 as first
  written). The health of an application is its state now; once the stage moves on, nothing in
  Git or on the host says an older version was healthy, so "verified" could not be computed again.

## Consequences

- A version is known at registration and changes only by losing `-rc` on entering `prod`.
- After a rollback a person acts again, even in a pipeline whose gates are all `auto`.

## Sources

- Amazon Builders' Library, "My CI/CD pipeline is my release captain":
  https://d1.awsstatic.com/builderslibrary/pdfs/ABL-CICD_pipeline_as_release_captain.pdf
- Spinnaker Managed Delivery, environment constraints:
  https://spinnaker.io/docs/guides/user/managed-delivery/environment-constraints/
- Spinnaker Managed Delivery, marking a version as bad:
  https://spinnaker.io/docs/guides/user/managed-delivery/marking-as-bad/
- Kargo, working with Freight (manual approval):
  https://docs.kargo.io/user-guide/how-to-guides/working-with-freight
- Kargo, working with Stages (auto-promotion, holds):
  https://docs.kargo.io/user-guide/how-to-guides/working-with-stages
- Octopus Deploy, releases and deployments:
  https://octopus.com/docs/best-practices/deployments/releases-and-deployments.md
- GitLab, deployment approvals: https://docs.gitlab.com/ee/ci/environments/deployment_approvals.html
- GitOps Promoter, FAQs (promotion when commits arrive faster than they clear):
  https://github.com/argoproj-labs/gitops-promoter/blob/main/docs/faqs.md
- Argo CD Notifications, GitHub commit statuses:
  https://argo-cd.readthedocs.io/en/stable/operator-manual/notifications/services/github/
- Jenkins X, introduction: https://jenkins.io/blog/2018/03/19/introducing-jenkins-x/index.html
- Dave Farley, "The Deployment Pipeline":
  https://continuousdelivery.com/wp-content/uploads/2010/01/The-Deployment-Pipeline-by-Dave-Farley-2007.pdf
- Trunk-based development, release from trunk: https://trunkbaseddevelopment.com/release-from-trunk/
- Kubernetes release manager handbook (rc and official releases from a release branch):
  https://github.com/kubernetes/sig-release/blob/master/release-engineering/handbooks/release-manager.md
- SemVer 2.0.0: https://semver.org/
