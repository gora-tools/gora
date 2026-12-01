# ADR-022: Lifecycle on Trunk — Candidates, Promotion, Platform States

**Status:** Accepted (decision); implementation pending
**Date:** 2026-10-03
**Amends:** ADR-003, ADR-004, ADR-008, ADR-011, ADR-013, ADR-018, ADR-019
**Amended:** 2026-10-04 — gates, the stage loop, rollback rejects, any code host (ADR-023)
**Amended:** 2026-10-08 — one version per candidate, final in `prod`, order of promotion (ADR-024)
**Amended:** 2026-10-08 — no dependencies between artifacts (ADR-025)
**Amended:** 2026-10-08 — the ADR-013 Consequences line; settings and rulesets in place (correction)
**Amended:** 2026-10-09 — the rc tags are on `main`; registration alone decides (correction)
**Amended:** 2026-10-09 — the release files, inputs, tag prefix, rejections (ADR-026)
**Amended:** 2026-10-09 — the change log (ADR-027)
**Amended:** 2026-10-10 — no rc tag is pushed by hand any more (ADR-026)
**Amended:** 2026-10-11 — GORA's App and tag creation in place (correction)
**Amended:** 2026-10-11 — the first candidate; a merged promotion (correction)
**Amended:** 2026-10-11 — the rc tag's trailer (ADR-027)
**Amended:** 2026-10-16 — GORA's initial version is written `0.2.1-rc` (correction)
**Amended:** 2026-10-26 — the repository's settings are held as code in gora-infra (gora-infra ADR-0002)
**Amended:** 2026-11-15 — the App's key moves to a signer, and tokens are per operation (ADR-023)
**Amended:** 2026-11-15 — GORA's reads in the pipeline are the App's too, narrowed to read (ADR-026)
**Amended:** 2026-11-18 — GORA never takes a person's token, for a write or a read (L22)
**Amended:** 2026-11-18 — the pull request body is the squash commit's body, and a required
check refuses what a merged body must not hold (ADR-016)
**Amended:** 2026-11-24 — the boundary between GORA's App's token and another is the pipeline
step's, not built (correction)
**Amended:** 2026-11-26 — the pipeline step is the job `changes` of `candidate.yml` (correction)
**Amended:** 2026-11-28 — the tag-started build is removed; build.yml is the only build (ADR-011)
**Amended:** 2026-11-30 — a registry write is the pipeline token's, from `main` only (L22)
**Amended:** 2026-12-01 — the attester's job reads and pushes with the run's own token

---

## Context

The ADR set says what a promoted artifact is (ADR-003, ADR-004), when a digest is trusted
(ADR-018), how a promotion becomes a pull request (ADR-013) and who writes release state
(ADR-019). It leaves the lifecycle around them open:

- When a candidate comes into existence, and who creates its tag. Today the operator pushes
  a hand-pushed tag and the tag starts the build (ADR-011).
- Whether a candidate is written into the manifest. If it is, every merge to `main` needs a
  pull request to the manifest (ADR-019 section 2 left this open).
- How promotion stays linear while `main` keeps moving: which candidate may become final when
  newer ones exist.
- Which commit a version tag names. ADR-018 section 7 says the merge commit of the promotion
  pull request, which in the single-repository shape holds changes the digest was not built
  from.
- What rollback is, what a platform's version is, which branches exist, how GORA acts on
  GitHub, and what GORA demands of a project that connects.

Research behind this ADR (2026-10-03, sources below): trunk-based development (release from
trunk, branch for release), SemVer 2.0, Conventional Commits, the GitHub documentation on merge
queues, auto-merge, `GITHUB_TOKEN` and GitHub App tokens, Kargo (Freight promoted per stage),
the deployment pipeline of Humble and Farley, parallel change (expand and contract) and the Go
module tag convention. The decisions were taken with the maintainer on 2026-10-03.

[`docs/architecture/release-model.md`](../architecture/release-model.md) is the map of this
model: vocabulary, diagrams and every law with its enforcement point. This ADR is the decision
the map follows.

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

- Every commit on `main` is tested as the exact tree it becomes. The mechanism is the merge
  queue: a queued pull request is tested in its merge group and merged in order, and CI runs on
  the `merge_group` event. GitHub offers the merge queue in public repositories of an
  organization and in private repositories on GitHub Enterprise Cloud. Where there is no queue,
  required status checks in strict mode (the branch must be up to date with `main`) give the
  same guarantee, one pull request at a time. GORA's own repository uses strict mode now
  (ruleset `protect-main`) and moves to the queue when it has one.
- Pull requests are squash-merged: one pull request is one commit, and the pull request title
  becomes its subject. The title is a Conventional Commit, checked by a required check
  (section 5).

*Amended 2026-10-04 (ADR-023 section 12):* the mechanism of L3 is required checks in strict mode,
on every host and plan that offers protected branches with required checks. A merge queue keeps
the same guarantee with more throughput and is used where the host offers one; it is not a
condition, and GORA's own repository does not wait for one. GORA reads from the host's rules
whether `main` has a queue and works in either mode (ADR-023 section 12).

*Amended 2026-11-18 (ADR-016 rule 1):* the pull request body becomes the squash commit's body:
gora-infra sets `squash_merge_commit_title = "PR_TITLE"` and `squash_merge_commit_message =
"PR_BODY"` for this repository. It holds the facts of the change: the problem, what changed,
why, a decision and what it costs, and a number that justifies a bound. It is part of what GORA
reads to compute versions (section 5): a breaking-change footer is written there on purpose.
The ban on gate output also keeps a pasted line from becoming one. A merged body cannot change,
since `protect-main` holds linear history and allows no bypass; the bodies had grown from 9.8 KB
(#168) through 24 KB (#173) to 50 KB (#174), mostly gate output and defect patches, with a
token-shaped string in the last. A red-first proof goes in a comment on the pull request, not in
the body (ADR-016 rule 1).
`scripts/gate/pr-body.sh`, a second step of the required job `pr-title`, refuses before the
merge: a body over 4096 bytes; a line that opens a fenced code block or holds an HTML details
element; the prefix of a GitHub or Slack credential and one character of it, an AWS access key
id (its prefix and 16 characters), an Amazon resource name, or a private-key header; a path
under a home, root, private or temporary directory of the machine that wrote it; an IPv4
address (the loopback network and the network 0 are not matched, so a four-part version that
starts with 0 is no address); an IPv6 address, written in full or with at least one group on
each side of one "::" (so "::2", "fe80::" and a slice such as "[::2]" pass); and a control
character other than tab, carriage return and line feed, a C1 control (U+0080 to U+009F), or a
character that hides or reorders text, which is exactly U+00AD, U+200B to U+200F, U+2028 to
U+202E, U+2060 to U+206F, U+FEFF and the tag characters U+E0000 to U+E007F. It names the line
and the rule, never the text. A body written
by Dependabot (by author, so a person's edit of it is not checked either) is GitHub's and is not
checked, and secret scanning covers it.
The check is a required one on the pull request's text, and not a native rule of the host: a
ruleset's commit-metadata rule is Enterprise-only, and "require secret scanning alerts are
resolved" covers a pull request's commits, not its description (checked 2026-11-18).
- Not checked by CI: that the body is facts and holds no rounds (the procedure and the review
  hold this), and a message edited in the merge dialog (the owner does not edit there).
- Real secrets: secret scanning, which is on, scans pull request descriptions and alerts;
  `pr-body` blocks first, because a merged body cannot be changed.

### 3. GORA does not build; the artifact contract

- GORA never compiles or builds (ADR-001). The project's CI builds, in whatever language the
  project uses: Java, Go, .NET, Node, Python or any other. GORA reads only what no language
  changes: commits, changed paths, the digest and its evidence (ADR-018).
- An artifact is an OCI artifact identified by its digest; for GORA itself, an image index
  (ADR-021).
- **The artifact does not carry its version.** One digest is first `X.Y.Z-rc.N` and then
  `X.Y.Z`; a version built into it (a jar manifest, an assembly version, `package.json`) would
  be wrong after the sign-off, or would force a rebuild. The artifact carries its source commit
  as the OCI annotation `org.opencontainers.image.revision`, and GORA refuses a digest whose
  revision is not the commit its provenance names. An application that shows its version reads
  it from its environment at deploy time.

  *Amended 2026-10-08 (ADR-024 section 2):* one digest is first `X.Y.Z-rc` and then `X.Y.Z`,
  once it has entered `prod`; there is no sign-off gate.
- A library published to a package registry (Maven, npm, NuGet, PyPI) is not a deployable
  artifact and is outside this model; it reaches production inside one.

### 4. A candidate per merge

- `release-policy.yaml` declares each artifact and its **inputs** as path globs. Release files
  (the manifest, the policy, any file GORA writes) are never inputs, so a merged promotion
  never creates a candidate.
- A **candidate** is a commit on `main` whose tree differs, in an artifact's inputs, from the
  commit of that artifact's newest registered candidate; an artifact without one takes the first
  commit merged to `main` after it is declared. The rc tags that exist before registration is
  implemented count as registered. Comparing with the newest candidate, not with the parent,
  keeps a change whose own build was never registered: the next commit carries it.
- A candidate is built once, from that commit of `main`. Whether a commit changed an artifact's
  inputs is answered by GORA from the policy in the release repository: the workflow asks GORA
  and does not repeat the globs in its own path filters, so the inputs are declared once.
- **A feature branch produces no artifact.** What CI builds for a pull request is a test: it is
  not pushed where candidates are taken from, not tagged and not promoted. GORA refuses a
  digest whose provenance names a ref other than `main`.
- A build that fails produces no candidate and no tag. `main` is red and is fixed forward.

*Amended 2026-10-08 (ADR-024 section 9):* "The rc tags that exist before registration is
implemented count as registered" is replaced. The hand-pushed tags are not
candidates of the model: GORA registered none. GORA's policy declares the initial version
`0.2.1`, which orders after all of them, and GORA's first candidate is the first commit merged
to `main` after its artifact is declared.

*Amended 2026-10-09 (ADR-026 sections 5 and 9):* each artifact declares its inputs in its own
`artifacts/<artifact>/artifact.yaml`, with the glob grammar of ADR-026 section 9; the release
files are removed from every input set. The workflow asks with `gora changes`, a read command
that lists the artifacts whose inputs changed at a commit. An artifact never registered is listed
for every first-parent commit merged after its declaration that changes more than release files.

*Amended 2026-10-11 (correction, ADR-024 section 1, ADR-026 section 9):* the first candidate is
the first of those commits GORA registers; "takes the first commit merged to `main` after it is
declared" above and "the first commit merged to `main` after its artifact is declared" in the
note of 2026-10-08 read so. "a merged promotion never creates a candidate" above means by its
own change: it changes no input, and is a candidate only when it carries a change of inputs
whose build was never registered.

*Amended 2026-10-16 (correction, ADR-024 section 9, ADR-026 section 5):* GORA's initial version,
"`0.2.1`" in the note of 2026-10-08, is written `0.2.1-rc`, the form of `initialVersion`.

### 5. Versions are computed

GORA computes every version itself, from the commits. No external release tool takes part.

- **Line.** From the newest final version of the artifact on `main`, over the first-parent
  commits since it that changed the artifact's inputs, GORA takes the highest bump: a breaking
  change (`!` after the type or scope, or a `BREAKING CHANGE:` or `BREAKING-CHANGE:` footer) is
  major, and minor while the major version is `0`; `feat` is minor; any other type is patch. A
  change to inputs is at least a patch. Before an artifact's first final version, its line is
  the `initial` version in policy.
- **Source.** GORA reads the commit message on `main`. The repository makes the pull request
  title the squash commit's subject and the pull request body its body (a connect condition), so
  a breaking-change footer written in the body reaches `main`. A subject that is not a
  Conventional Commit counts as a patch, and GORA reports it.
- **Number.** `N` in `X.Y.Z-rc.N` is one more than the highest `N` of that line among the
  existing tags.
- **Grammar and order.** SemVer 2.0 without build metadata (ADR-003). Precedence follows
  SemVer: numeric identifiers compare as numbers (`rc.10` follows `rc.9`), a new line follows
  the old one (`1.1.0-rc.1` follows `1.0.1-rc.3`), and `X.Y.Z-rc.N` precedes `X.Y.Z`.
- **Tag names.** A repository with one artifact tags `vX.Y.Z-rc.N` and `vX.Y.Z`. A repository
  with several prefixes the artifact name, `api/vX.Y.Z`, as Go does for a module in a
  subdirectory. Registry tags carry no `v`. Artifact names and stage names are disjoint, so an
  artifact tag never looks like a state tag (section 9).
- The change log is produced by GORA from the same commits; its form is decided with the
  release record.

*Amended 2026-10-08 (ADR-024 section 1):* "Line" and "Number" are replaced. A candidate's version
is computed from the previous registered candidate's, over the commits since it that changed the
artifact's inputs, with the bumps above. The first candidate takes the initial version, which
orders after every existing version tag of the artifact, and the major version leaves `0` by a
declaration in policy. The version is `X.Y.Z-rc`, without a counter, and becomes `X.Y.Z` when it
enters `prod`; "Grammar and order" and "Tag names" read `X.Y.Z-rc` where they show `X.Y.Z-rc.N`. A
version is never reused, and SemVer precedence follows the history of `main`.

*Amended 2026-10-09 (ADR-026 section 5):* "Tag names" reads by declaration, not by count: the
first artifact ever declared for a code repository has the empty prefix (`vX.Y.Z`) and keeps it
when a second is declared, and every later one prefixes its name (`api/vX.Y.Z`), so adding an
artifact never changes another's tags. The change log is left to ADR-027.

*Amended 2026-10-09 (ADR-027 section 4):* the change log of a range is the first-parent commits
that changed the artifact's inputs, grouped as breaking changes, features, fixes and the rest,
without authors. It is written once into the message of each version tag, shown in the body of
each promotion pull request, and printed by `gora changelog`; there is no `CHANGELOG.md`.

### 6. The candidate record

- **Registration.** When GORA has verified a build's evidence (ADR-018 section 4), it computes
  the version and:
  - creates the annotated git tag `vX.Y.Z-rc.N` on the **source commit**, its message naming
    the artifact, the image, the digest and the policy digest, so Git alone lists every
    candidate;
  - adds the registry tag `X.Y.Z-rc.N` to the digest;

    *Amended 2026-10-08 (ADR-024 section 2):* the tags are `vX.Y.Z-rc` and `X.Y.Z-rc`.
  - attaches the verification summary attestation to the digest (ADR-018 section 4).

    *Amended 2026-10-09 (ADR-027 section 4):* the tag's message also carries the change log since
    the previous registered candidate.

    *Amended 2026-10-11 (ADR-027 sections 1 and 4):* the message ends with the trailer
    `Gora-candidate: <artifact> <version> <digest>`, which GORA reads back to find which digest
    a candidate is.
- **A candidate is not written to the manifest.** A candidate is not the state of any stage;
  recording it there would turn every merge into a pull request to the manifest.
- **Order.** GORA registers candidates in the first-parent order of `main` and never tags an
  older commit after a newer one. A build that finishes after a newer commit of the same
  artifact was registered is not registered: its change is already in the newer candidate.
  Registration and final tagging of one artifact run one at a time, and a merged sign-off counts
  as the artifact's newest final version before its tag exists, so no rc of an older line can
  be registered after it.

  *Amended 2026-10-08 (ADR-024 section 1):* a candidate's version does not depend on any final
  version, so the last two sentences are replaced: registrations of one artifact run one at a
  time, in first-parent order, and nothing waits for a final tag.
- **Tags never move** (ADR-018 section 7). A tag ruleset forbids updating or deleting version
  tags, and only GORA's App may create them (section 14).

### 7. Promotion and gates

- Policy declares the ordered stages, a gate per stage, `auto` or `human`, and the sign-off gate
  (section 8).
- A promotion is a pull request, opened by GORA, that moves into a stage the digest of the stage
  before it; the first stage receives the newest registered candidate. Evidence is verified
  again at each promotion (ADR-018 section 4).
- **At most one open promotion pull request per artifact and stage.** When a newer candidate
  reaches the stage before, GORA closes the older pull request and deletes its branch.
- **Gates.** For `auto`, GORA enables the platform's auto-merge on the pull request in the run
  that opens it, while its checks are still pending, and the platform merges it once the
  required checks pass (through the queue, where there is one). For `human`, a person merges
  it. GORA's adapter has no merge operation (ADR-013): GORA never merges by its own decision.
  An automatic merge is the policy's decision, which is reviewed in Git like any change.
- GORA keeps its open promotion branches current: when `main` moves, it recomputes each one
  against the new base (ADR-013, "computed from the base branch"), so strict required checks do
  not leave a pull request behind.
- GORA posts a required status on every pull request to `main`: success for a pull request that
  promotes nothing, and for a promotion, whether it is still valid. A candidate superseded before
  the sign-off gate, or a rejected one, turns it to failure, and GORA closes the pull request.

*Amended 2026-10-04 (ADR-023 sections 6, 8 and 9):* the gates are `auto` and `approval`;
`human` is replaced. For `approval`, the policy names the groups whose reviews are required and
how many. GORA's required status turns green when the other required checks pass and those
reviews are given, and the code host's auto-merge, enabled when GORA opens the pull request,
merges it. Nobody merges by hand, and GORA still never merges. An approval binds to the
promotion, not to a commit: it survives GORA's recomputation of the branch against a newer
`main`, and counts only while the branch carries exactly the promotion GORA computed. GORA opens
the first stage's promotion at registration, and the promotion into each next stage by itself
once every verification of the stage before is green: the stage loop. The loop moves only
forward, to a candidate registered after the one the stage holds. The branch keys are those of
ADR-023 section 6.

*Amended 2026-10-08 (ADR-024 sections 3, 4 and 6):* a stage takes an eligible version: not
rejected and with evidence that passes, newer than the one it holds, not passed over there before,
and verified in the stage before; the first stage takes registered candidates. Once the version
the stage holds has finished its verifications, the loop proposes into an `approval` stage the
oldest offered version once it is eligible, never skipping one, and into an `auto` stage the
newest eligible version; a person may ask for any eligible version, in any stage, with
`gora promote STAGE [ARTIFACT] --version VERSION`, which replaces the open promotion of the pair;
the loop never replaces one. Registration opens no pull request by itself. "And the sign-off
gate", "the first stage receives the newest registered candidate", "GORA opens the first stage's
promotion at registration", "when a newer candidate reaches the stage before, GORA closes the
older pull request" and "a candidate superseded before the sign-off gate" are replaced. GORA's
status follows eligibility. After a rollback the loop opens nothing for the artifacts it moved
until a person asks.

### 8. The sign-off gate and supersession

- Stages before the sign-off gate carry the rc version; stages after it carry the final version,
  on the same digest. Merging the pull request across the sign-off gate is the sign-off.
- **Only the newest non-rejected candidate of the artifact passes the sign-off gate.** Every
  merge that changes inputs gets an rc version at once, so if an older candidate became final,
  a newer rc of the same line would order before the final version it postdates, and versions
  on `main` would stop growing with its history. An older candidate is superseded and never
  moves forward. This is not a freeze: merging never stops, and QA promotes the newest
  candidate and tests what changed since the last one. Supersession ends at the sign-off gate:
  a final version is never superseded and moves on through the stages after the gate, whatever
  newer candidates exist. ADR-003 already holds one active candidate per line; this section
  makes it the rule of the gate.
- **Rejection** is a person's decision, recorded by GORA in the release repository through a
  pull request (release state, ADR-019 section 2). Its form is decided with the release record.
  A rejected candidate or version never moves forward, is never a rollback target, and drops out
  of "newest".
- When the sign-off pull request is merged, GORA creates the annotated tag `vX.Y.Z` on the same
  source commit and the registry tag `X.Y.Z` on the same digest, and emits the verification
  summary attestation and the notification (ADR-018 section 7).

*Amended 2026-10-04 (ADR-023 sections 8 and 10):* nobody merges by hand. The sign-off is met as
the gate says: at an `approval` gate, the approval on the pull request across the sign-off gate
is the sign-off, and the code host's auto-merge merges it. GORA opens the promotion of the
newest candidate; QA tests what changed and approves. A rejection is asked for by a person whom
policy allows to reject; that request is the decision, and the rejection pull request is merged
by the host's auto-merge once the other required checks pass. A rejection holds the digest: the
rc version and the final version of one digest are rejected together. A rejected final version
drops out of "newest" at this gate but stays in the line, so the next version is computed after
it (section 5).

*Amended 2026-10-08 (ADR-024 sections 1, 2 and 4):* this section is replaced, apart from
rejection. There is no sign-off gate and no supersession: a version becomes final by entering
`prod`, and every eligible version moves on in its turn, whatever has been registered since.
Rejection stands as amended on 2026-10-04: a rejection holds the digest, a rejected version
never moves forward and is never a rollback target, and it keeps its number, so the next
candidate's version is computed after it.

*Amended 2026-10-09 (ADR-026 section 7):* the form of a rejection is decided: one file
`rejections/<artifact>/<X.Y.Z>.yaml` per digest, written only by GORA, whose content never
changes and which is never removed. The rest of the release record is left to ADR-027.

### 9. The manifest and platform states

- The manifest holds, per stage, the digest and version there and a pointer to their
  verification. It changes only through a GORA promotion pull request, rollbacks included. The
  manifest schema version that implements this ADR has no `candidate` block and no `release`
  field, since the line is computed; v0.1 manifests remain readable (ADR-003).
  *Amended 2026-10-08 (ADR-024 section 1):* there is no line; each version is computed from the
  previous candidate's.

  *Amended 2026-10-09 (ADR-026 sections 2, 6 and 16):* the manifest is the `state/` tree, one
  StageState file per artifact and stage; a platform state is a commit that adds, deletes or
  changes the content of an entry under `state/prod/` (L17). v0.1 is retired with GORA's own
  manifest, not kept readable.
- **Platform states.** The last stage of the promotion graph is named `prod` (a connect
  condition). Every merged change of `prod` is tagged `prod/YYYY.MM.DD.N` on the manifest
  commit. `YYYY.MM.DD` is the UTC committer date of that
  commit; `N` is its position among the same day's commits that changed `prod`, in first-parent
  order. The tag is computed from history, so computing it again gives the same tag; there is
  no limit per day; states are ordered by date, then by `N` as a number.
  A state tag never moves and is protected by a tag ruleset like a version tag.
- Platform states are CalVer and artifacts are SemVer. They are separate namespaces and never
  compared: a state says when and what, an artifact version promises compatibility. A platform
  has states, not a version. This replaces the platform version of ADR-003 (`2026.3.0` with an
  rc suffix).
- Artifacts linked by `dependsOn` (ADR-003) are promoted in one group pull request, in
  dependency order: one commit, one state.

  *Amended 2026-10-08 (ADR-025 section 1):* GORA has no dependencies between artifacts and no
  group pull request; each artifact is promoted on its own.

### 10. Rollback

- A rollback is a promotion forward to a digest the stage held before, according to the
  manifest's history, and that is not rejected. It opens a promotion pull request; its merge is
  a new manifest commit and, for `prod`, a new state tag. History is never rewritten.
- **Kind A, one artifact:** the stage's entry for that artifact returns to an earlier version.
- **Kind B, a platform state:** every application artifact of the stage returns to its digest
  in a named state tag.
- Migration artifacts never roll back (section 11). Kind B restores applications only, and GORA
  refuses it if an application of that state does not run on the current schema.
- A rollback rejects nothing. Rejecting the version rolled back from is a separate decision
  (section 8); until it is made, that version may be promoted again.
- GORA computes the target state and opens a promotion pull request; it does not `git revert` the
  manifest. A revert undoes one commit, which can hold more or less than the stage needs, and
  bypasses the checks a promotion runs.
- The command shapes are decided in the command-model ADR (ADR-023).

*Amended 2026-10-04 (ADR-023 section 10):* a rollback is asked for, with a reason, by a person
whom policy allows for that stage; the request is the decision, and the rollback pull request is
merged by the host's auto-merge once the other required checks pass. **A rollback rejects:**
kind A rejects the version it leaves; kind B rejects, for each artifact the request names (at
least one), the version the stage held before the rollback, and a named artifact that the
rollback does not move is refused; every other artifact it moved back is not rejected, and the
loop proposes the version the stage before holds forward again, through the stage's gate. The
rejections are recorded in the rollback's own pull request. "A rollback rejects nothing" and
"may be promoted again" above are replaced: a version rolled back from never comes back, and the
way on is a fix and a new candidate through every stage.

*Amended 2026-10-08 (ADR-024 sections 3 and 6):* "the loop proposes the version the stage before
holds forward again" is replaced: after a rollback the loop opens nothing for the artifacts it
moved until a person asks with `gora promote`; an artifact that kind B moved back and did not
reject returns that way, and a version the stage passed over before never enters it. Kind B is
refused if it would move an artifact to a newer version or to a rejected digest; an artifact the
named state does not contain keeps its version.

*Amended 2026-10-08 (ADR-025 section 3):* kind B returns every artifact of the stage to its
version in the named state, migrations included. "Every application artifact", "migration
artifacts never roll back", "kind B restores applications only" and the refusal of an
application that "does not run on the current schema" above are replaced: GORA does not judge a
schema, and what an older version does is the project's.

### 11. Migrations

- A database migration is its own artifact: an image of the project's migration tool (Flyway,
  Liquibase, Alembic, goose, an EF Core bundle), with its own inputs, SemVer line and stages.
  GORA orders it; the CD system runs it (a Kubernetes Job, an Argo CD PreSync hook, a pipeline
  step).
- **Forward only:** no down migration runs in a stage.
- **Expand, then contract:** schema `N` works with the application version before it, so an
  application can roll back without touching data. A contract step is promoted only when no
  rollback target in that stage needs the old schema.
- **Order:** the application `dependsOn` its migration, and the group promotion applies the
  migration first.
- How a migration artifact declares the oldest application it serves is decided with the
  Release BOM schema (ADR-003 v0.2); GORA uses it to refuse a rollback below it.

*Amended 2026-10-08 (ADR-024 section 1):* a migration has its own SemVer versions; there is no
line.

*Amended 2026-10-08 (ADR-025 sections 1 and 2):* a migration is an artifact like any other, with
no rules of its own in GORA. Forward only, expand before contract and a schema that works with the
application version before it are the project's discipline, held by its CI and review. "GORA
orders it", "a contract step is promoted only when no rollback target in that stage needs the old
schema", "the group promotion applies the migration first" and the declaration "decided with the
Release BOM schema" above are replaced: GORA has no dependency between artifacts, and a migration
rolls back like any artifact (section 10).

### 12. No release train

GORA has no schedules, windows, freezes or batches, and its policy schema refuses fields for
them. A candidate moves when it passes its gates. A person who does not want a change in a stage
does not merge its promotion pull request; GORA neither holds changes back nor groups them,
except the `dependsOn` group of section 9, which is atomicity, not a schedule.

*Amended 2026-10-04 (ADR-023 section 8):* nobody merges by hand. A person who does not want a
change in a stage does not approve its promotion (an `approval` gate); an `auto` stage takes
every candidate that passes its checks. The stage loop's periodic re-check is reconciliation: it
never holds back or batches a candidate, so it is not a schedule.

*Amended 2026-10-08 (ADR-024 sections 4 and 10):* L20 reads "A version moves when it is eligible,
its turn in the stage has come and its gate is met". An `approval` stage is offered every
version the stage before verified, in order, and an `auto` stage takes the newest eligible
version; "an `auto` stage takes every candidate that passes its checks" is replaced. GORA holds
no version back for a newer one. There is no `dependsOn` group (ADR-025 section 1).

### 13. Branch hygiene

- The repository deletes a head branch when its pull request is merged; GORA checks the setting
  when a project connects.
- GORA deletes its own `gora/*` branches when their pull request is merged or closed.
- GORA reports unmerged branches older than the age set in policy. It never deletes them: a
  person's unmerged work is theirs to delete.

### 14. GORA's identity on GitHub

GORA acts on GitHub repositories (branches, tags, pull requests, statuses, auto-merge) as its own
**GitHub App**, never with a person's token, and with `GITHUB_TOKEN` only for the registry writes
and the attester's read below.

- A tag pushed with `GITHUB_TOKEN` starts no workflow, and a pull request opened with it starts
  its workflows only in an approval-required state, so an `auto` gate could not pass without a
  person. A personal access token is a person's identity and lives long.
- The workflow that runs GORA creates an installation token with
  `actions/create-github-app-token`; the token expires after an hour. The App holds the minimal
  permissions its operations need (expected: contents and pull requests read and write, commit
  statuses read and write, metadata read), fixed when the App is built.
- The App's private key is a secret of the release repository only. In the shared shape
  (ADR-019 section 1) the App is also installed on the project repositories, where the version
  tags go.
- A registry write — the registry tag of section 6, and the push of GORA's verification
  summary, which the job of `.github/workflows/attest.yml` makes with `actions/attest` — is made
  with the pipeline token of the release repository (on GitHub, `GITHUB_TOKEN` with
  `packages: write`), in a job that runs from `main` only, for that one operation; never with a
  person's token. A registry write starts nothing GORA depends on. GHCR takes no installation
  token of a custom GitHub App, and a classic personal access token is a person's (GitHub's
  documentation, measured 2026-11-30). The job `register` of
  `.github/workflows/candidate.yml` makes the registry tag with it, as `GORA_REGISTRY_TOKEN`
  in the env of the step that runs `gora register` alone, and a write refuses a token that is
  not an installation token (ADR-006, the Registry Adapter).
- The attester's job reads the release repository and pushes GORA's verification summary with
  the run's own token (maintainer, 2026-11-30): `GITHUB_TOKEN` with `contents: read` for the
  read of `gora summary` (as `GORA_GITHUB_TOKEN`) and `packages: write` for the push, in the job
  of `attest.yml` in the environment `gora-attest`, which runs on `main` only and holds no
  secret. The App's key stays out of the attester's job, as it stays out of `build.yml`'s, and
  the attester's signing identity is the job's OIDC token, not a token anyone holds. The job's
  permissions are exactly `contents: read`, `packages: write`, `id-token: write` and
  `attestations: write`. The amendment of 2026-11-15 below, which makes GORA's reads in the
  pipeline the App's, holds for every job but this one.
- Another platform (Bitbucket) follows the same principle with its own mechanism, decided with
  its connector.
- This replaces the deferral in ADR-013 "Auth".

*Amended 2026-10-04 (ADR-023 sections 7 and 11):* the rule holds on every code host: GORA acts
only as its own machine identity on that host, with the narrowest scope the host allows and a
credential that expires, never with a person's token. On GitLab that is a project or group
access token (a bot user), on Bitbucket Cloud a repository or workspace access token. The secret
lives only where GORA's writes run: the release repository's pipeline, where only the pipeline
definition on `main` can reach it, or GORA's server. On GitHub the App also needs the
organization permission "Members: read", to check who may ask for an action and whose review
counts as an approval.

*Amended 2026-11-15 (ADR-023 section 11):* "The App's private key is a secret of the release
repository only" and the installation token above hold until the signing adapter exists. Once it
does, the key is held by a signer that never releases it, and GORA's workload identity signs
with it; and an installation token is made for one operation, narrowed to the repositories and
the permissions it needs and revoked when the operation ends. Decided, not built (release-model
section 13).

*Amended 2026-11-15 (ADR-026 section 9, ADR-006):* GORA's reads in the pipeline go as its App
too, as `gora changes` reads the code host's state (ADR-006): an installation token narrowed to
read, `permission-contents: read` and `permission-metadata: read`, `repositories:` the release
repository, `skip-token-revoke` not set (ADR-023 section 11), in a job of the environment `gora`
on `main`, and never `${{ github.token }}`. No new App is made for it, and `gora-updater` is not
used for it (ADR-011). Its token is `GORA_GITHUB_TOKEN`. The pipeline step that runs `gora changes`
comes with `build.yml` (release-model section 13).

*Amended 2026-11-18 (L22, ADR-006):* GORA never takes a person's token, for a write or a read. A
token of a user account is refused by the GitHub core before any client is built; any installation
token passes, and so the boundary between GORA's App's token and another's is the pipeline
step's, which comes with build.yml and is not built (ADR-006, the note on the reader's token).
Before a merge the proof of `gora changes` is the
hermetic suite: answers recorded from the real host, and the end-to-end test on GORA's real history
with a fake host. A live run is in CI only, as the App (`workflow_dispatch` on `main`, the
environment `gora`), with the pipeline step of `build.yml`. A write without GORA's App identity
is refused (L22): planned, as L22's row in release-model section 10 says.

*Amended 2026-11-24 (correction):* the boundary between GORA's App's token and another
installation token is the pipeline step's, which comes with `build.yml` and is not built; until
then nothing holds it, and the App's token in CI is the decision, not the state.

*Amended 2026-11-26 (correction):* the step that runs `gora changes` with the App's token,
narrowed to read, is the job `changes` of `.github/workflows/candidate.yml`, and it is built. It
runs on every push to `main` (and by `workflow_dispatch`, which a guard refuses from any other
ref), in the environment `gora`, makes the token with `actions/create-github-app-token` and never
uses `${{ github.token }}`. It is not a job of `build.yml`: that is the reusable workflow a
project calls and the builder identity the policy names, and the App's key stays out of its jobs
(maintainer, 2026-11-26). The decision above is unchanged. What holds the boundary is where the
token comes from, which only the job that makes it can decide, and `tests/unit/test_candidate.py`
holds that in the file; the core still passes any installation token. The risk is accepted as
the maintainer's launch of the change: every step of that job can read the App's key, which ends
when the key moves to a signer (ADR-023 section 11). The job has not run yet: its first live run
is on `main` after the merge, since a token exists only in CI (L22). A second job of the
workflow, which calls `build.yml` for the artifacts the answer names, is the next step.

### 15. Laws and policy

- A **law** is an invariant in GORA's code, the same for every project and not configurable.
  **Policy** is a project's declaration inside the laws: artifacts and inputs, stages, gates,
  the sign-off gate, the initial version, the branch age.

  *Amended 2026-10-04 (ADR-023 sections 7 and 8):* and, per stage, the approvers of an
  `approval` gate and the verifications; per action (and, for `promote` and `rollback`, per
  stage), the groups who may ask for it.

  *Amended 2026-10-08 (ADR-024 section 2):* there is no sign-off gate in policy.

  *Amended 2026-10-09 (ADR-026 sections 4 and 5):* the policy fields live in two kinds of file:
  `release-policy.yaml` holds the stages, gates, approvers, verifications and their reporters,
  builders, requests, the SBOM floor and the branch age; each artifact's declaration holds its
  image, code repository, tag prefix, inputs, builders, initial version, `stable`, and what it adds
  to a stage.
- A policy that would break a law is refused when the project connects. GORA sets the conditions
  and a project meets them (ADR-019 section 3).

  *Amended 2026-10-09 (ADR-026, L23):* and a change of policy that would break one is refused by
  GORA's required status, on every change, not only at connecting.
- The laws, each with its enforcement point and whether it is in force or planned, are listed in
  `docs/architecture/release-model.md` section 10. A law changes only through an ADR.

### 16. Vocabulary

GORA's verb is **promote**. The gate where an rc version becomes final is the **sign-off gate**.
"Release" is not an event or a verb of this model. It remains in names already fixed: the
product, the files `release-manifest.yaml` and `release-policy.yaml`, and nouns of the ADR set
(release repository, release files, release state, release line, Release BOM, release record).
Renaming them is a separate decision.

*Amended 2026-10-08 (ADR-024 section 2):* there is no sign-off gate, and "release line" is no
longer a term of the model: a version becomes final by entering `prod`.

*Amended 2026-10-09 (ADR-026 section 1):* the release files are `release-policy.yaml`,
`artifacts/<artifact>/artifact.yaml`, `state/<stage>/<artifact>.yaml`,
`rejections/<artifact>/<X.Y.Z>.yaml` and `.github/CODEOWNERS`; `release-manifest.yaml` is
retired. To **retire** an artifact or a stage is to remove it in two pull requests, people's and
then GORA's.

## Why not otherwise

- **Release branches with cherry-picks.** A second line of truth, and a cherry-picked fix ships
  as an artifact that never existed on `main`. Trunk-based development keeps branch-for-release
  for teams that ship on a schedule (monthly, for example) and need bug-fix releases between;
  continuous delivery teams roll forward on trunk, and so does GORA.
- **An rc version assigned when a candidate enters QA**, the labelling of a deployment pipeline
  where each stage pulls the latest good build. It avoids supersession at the sign-off, but what
  runs in `dev` would have no version, only a commit, and the version a build receives would
  depend on when QA takes it. The decision is an rc version on every merge, so every stage
  names what it runs; the newest-only rule of section 8 is what keeps that linear.
  *Amended 2026-10-08 (ADR-024 sections 1 and 4):* the version on every merge stays; the
  newest-only rule is replaced by order and by moving only forward.
- **Candidates recorded in the manifest.** Every merge would need a pull request to the
  manifest, and the manifest would become a build log rather than the state of the stages.
- **Version tags on the merge commit of the promotion pull request** (ADR-018 section 7 as first
  written). In the single-repository shape that commit holds later changes than the digest; a
  version tag must name the tree its digest was built from.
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

Amendments, each recorded in the amended ADR:

- **ADR-003:** candidates leave the manifest; the line and the number are computed (no release
  line edited by hand); the platform version and the train wording are replaced by platform
  states; the prior-art hotfix counter and lock are not adopted.
- **ADR-004:** the sign-off gate and supersession; rollback kinds A and B replace the listed
  mechanisms.
- **ADR-008:** `docs/architecture/` holds the release model.
- **ADR-011:** the build runs on a commit to `main`; GORA creates the rc tag after verification.
- **ADR-013:** gates `auto` and `human`; one open promotion pull request per artifact and stage;
  a required status on every pull request to `main`; promotion branches kept current; the key
  gains the artifact; the GitHub App is GORA's identity.

  *Amended 2026-10-08 (correction, ADR-023 section 8):* the gates are `auto` and `approval`.
- **ADR-018:** section 1 (where a candidate is recorded), section 3 (the trusted signer at
  `refs/heads/main`), section 4 (the order of promotion and the sign-off gate), section 7 (build
  trigger, annotated tags on the source commit), Consequences (pointer per stage entry).
- **ADR-019:** section 2 (how a candidate reaches the default branch: it does not; the refs GORA
  creates; an `auto` gate is merged by the platform's auto-merge).

Implementation, in later pull requests:

- The build is `build.yml`, called by `candidate.yml`, on a commit to `main` that changed
  inputs, and no workflow builds on a pushed tag; CI runs on `merge_group` once there is a
  queue.
- The commands for registration, rejection, rollback A and B and the branch report are designed
  once, for CLI, API and Slack alike, in the command-model ADR (ADR-023). The release record
  (rejections, change log, rollback records) has its own ADR.

  *Amended 2026-10-09 (ADR-026 section 7):* the form of a rejection is ADR-026's; the rest of the
  release record is left to ADR-027.

  *Amended 2026-10-09 (ADR-027):* decided there: verification outcomes, the journal, the change
  log and the Release BOM.
- `release-policy.yaml` gains artifacts and inputs, the initial version, stages and gates, the
  sign-off gate and the branch age; the manifest schema drops `candidate` and `release`.
  *Amended 2026-10-08 (ADR-024 section 2):* without a sign-off gate.
  *Amended 2026-10-09 (ADR-026 sections 4 and 5):* the artifacts, their inputs and their initial
  versions are in each artifact's declaration, not in `release-policy.yaml`; the manifest is
  replaced by the `state/` tree.
- The maintainer sets what only a person may set: the GitHub App, the repository settings
  (delete branches after merge, allow auto-merge; squash commits keep taking the PR title and
  body), the tag ruleset for `prod/*`, tag creation restricted to the App, and a required
  PR-title check.

  *Amended 2026-10-08 (correction):* the settings, the `prod/*` ruleset and the PR-title check
  are in place (release-model section 10); the App is not.

  *Amended 2026-10-11 (correction):* the App and tag creation restricted to it are in place too
  (ADR-011, release-model section 10).

  *Amended 2026-10-26 (gora-infra ADR-0002):* the settings, the six rulesets and the environment of
  GORA's App are held as code in the private repository gora-tools/gora-infra, adopted by import
  with no change to the host. The maintainer still decides and applies them, now by a pull
  request there and a plan read before the apply. The App's key stays a person's, set with
  `gh secret set` and never held in code (release-model section 10).

  *Amended 2026-11-15 (ADR-023 section 11):* until the signing adapter exists. Once it does, the
  key is imported into a signer once and the downloaded file destroyed; the signer's key, the
  trust of the workload identity and its role come in gora-infra with the adapter, and no key
  material is held in code.
- Until registration exists, the operator pushes rc tags by hand and the tag starts the build;
  the tags pushed so far stay valid (ADR-011).

  *Amended 2026-10-08 (ADR-024 section 9):* they stay as tags, and are not candidates of the
  model.

  *Amended 2026-10-10 (ADR-026 section 16):* no rc tag is pushed by hand any more: only GORA
  creates version tags (L10), and until registration exists nothing builds or registers a
  candidate of GORA (release-model section 13).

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

## Amendments

### 2026-10-04 — gates, the stage loop, a rollback rejects, identity on any code host

ADR-023 decides the command model and the stage loop. Sections 2, 7, 8, 10, 12, 14 and 15 are
amended in place:

- strict required checks are the mechanism of L3; a merge queue adds throughput (section 2);
- a gate is `auto` or `approval` (reviews by the groups the policy names, bound to the
  promotion, then the host's auto-merge); nobody merges by hand; GORA opens each next
  promotion once the stage before is verified, only forward (sections 7, 8 and 12);
- a rollback or a rejection is merged on the request of a person policy allows; a rollback
  rejects the version it leaves (kind A) or the versions the request names (kind B) (sections 8
  and 10);
- a rejection holds the digest (rc and final together), and a rejected final version stays in
  the line (section 8);
- GORA's machine identity rule holds on every code host, its secret only where its writes run
  (section 14);
- policy gains approvers, verifications and who may ask for what (section 15);
- the Consequences line on ADR-013 reads `auto` and `approval`.

Law L24 (no artifact stalls unseen) is added in release-model.md.

### 2026-10-08 — one version per candidate, final in `prod`, order of promotion

ADR-024 decides the versions and the order of promotion. Sections 3 to 12, 15 and 16, the "Why
not otherwise" entry on rc versions and the Consequences are amended in place:

- a candidate's version is computed from the previous candidate's; it is `X.Y.Z-rc` and becomes
  `X.Y.Z` when it enters `prod`; no line, no counter, no number reused (sections 3, 5, 6, 9 and
  11);
- the tags the operator pushed are not candidates (section 4 and Consequences);
- an `approval` stage takes the oldest offered version once it is eligible, an `auto` stage the
  newest eligible version; a person may ask for any eligible version (section 7);
- the sign-off gate and supersession are replaced; rejection stands (section 8);
- a rollback holds the stage until a person asks; kind B never moves an artifact to a newer version
  or to a rejected digest (section 10);
- L20 reads that a version moves when it is eligible, its turn has come and its gate is met
  (section 12);
- there is no sign-off gate in policy (section 15);
- "sign-off gate" and "release line" leave the vocabulary (section 16).

### 2026-10-08 — no dependencies between artifacts

ADR-025 decides that GORA has no dependencies between artifacts. Sections 9 to 12 are amended in
place: there is no group pull request (sections 9 and 12); kind B returns every artifact of the
state, migrations included, and GORA does not judge a schema (section 10); a migration is an
artifact like any other, with no rules of its own in GORA (section 11).

### 2026-10-08 — the ADR-013 Consequences line; settings and rulesets in place

Two corrections in Consequences: the note on the ADR-013 line carries out the last bullet of the
2026-10-04 entry, which named `auto` and `approval` but left the line unchanged; and a note
records that the repository settings, the `prod/*` ruleset and the PR-title check are in place,
while GORA's App is not.

### 2026-10-09 — the rc tags are on `main`; registration alone decides

A correction: the note of 2026-10-08 in section 4 said that five of the hand-pushed tags
name commits that are not on `main`. All six do, in first-parent order (ADR-024,
amendment of 2026-10-09), and the note now gives the one reason that holds: GORA registered
none of them.

### 2026-10-09 — the release files, inputs, tag prefix, rejections

ADR-026 decides the release files. For this ADR: inputs are declared per artifact and asked for
with `gora changes`, and an artifact never registered is listed after its declaration (section
4); the first artifact of a code repository keeps the empty tag prefix (section 5); the form of a
rejection is ADR-026's and the rest of the release record ADR-027's (section 8, Consequences);
the manifest is the `state/` tree and v0.1 is retired, not kept readable (section 9); where the
policy fields live, and a change of policy that breaks a law is refused on every change (section
15, L23); the release files (section 16).

### 2026-10-09 — the change log

ADR-027 decides the release record. For this ADR: the change log's form and place (section 5),
the rc tag's message carrying it (section 6), and the rest of the release record (Consequences).

### 2026-10-10 — no rc tag is pushed by hand any more

The pull request that adds GORA's release files removes `cut-rc` and `promote` (ADR-026 section
16). For this ADR: the Consequences line that has the operator push rc tags by hand no longer
holds. Only GORA creates version tags (L10), and until registration exists nothing builds or
registers a candidate of GORA (release-model section 13).

### 2026-10-11 — GORA's App and tag creation in place

A correction in Consequences: the note of 2026-10-08 said that GORA's App is not in place. It
is, and the creation of version tags and state tags is restricted to it (ADR-011).

### 2026-10-11 — the first candidate; a merged promotion

Two corrections in section 4 (ADR-024 and ADR-026, amendments of 2026-10-11). The text and the
note of 2026-10-08 named the first commit merged after the declaration as the first candidate;
it is the first that GORA registers of the commits the note of 2026-10-09 lists. And a merged
promotion never creates a candidate by its own change: it is one only when it carries a change
of inputs whose build was never registered. L8 in release-model section 10 is reworded with
the first.

### 2026-10-11 — the rc tag's trailer

ADR-027 (amendment of 2026-10-11): the message of the rc tag of section 6 ends with a trailer
that GORA reads back.

### 2026-10-16 — GORA's initial version is written `0.2.1-rc`

A correction: the note of 2026-10-08 in section 4 wrote the initial version without `-rc`. A
note in place says so (ADR-024, amendment of 2026-10-16).

### 2026-10-26 — the repository's settings are held as code in gora-infra

gora-infra ADR-0002. The settings the maintainer sets (Consequences) — the merge rules, deletion
of a merged branch, auto-merge, the six rulesets, the environment `gora` and its policy for
`main`, the security toggles, Dependabot — were set by hand in the UI. They are now held as code
in gora-tools/gora-infra, a private repository, and were imported without a change. A change to
one is decided here, by the amendment rule where a law depends on it, and made by a pull request
there. Release-model section 10 says so beside "on the host"; no law's status changes, since
nothing in this repository reads the settings yet: `gora connect check` will.

### 2026-11-15 — the App's key moves to a signer, and tokens are per operation

ADR-023 section 11 decides that GORA's signing keys are held by a signer that never releases
them, and that an installation token is made for one operation, narrowed and revoked. Decided,
not built. For this ADR: section 14 gains a note in place, and so does the note of 2026-10-26 in
Consequences, which says the App's key stays a person's and is set with `gh secret set`: both
hold until the signing adapter exists. What section 14 and L22 decide is otherwise unchanged.

### 2026-11-15 — GORA's reads in the pipeline are the App's too, narrowed to read

Section 14 said what GORA does to a repository as its App; it did not say whose token GORA's reads
run on. `gora changes`, the first command that reads the code host (ADR-026 section 9, ADR-006),
decides it: the App's installation token, narrowed to read, in a job of the environment `gora` on
`main`, never `${{ github.token }}`. A note in place says so. Decided, not built in the pipeline:
the step comes with `build.yml`.

### 2026-11-18 — GORA never takes a person's token, for a write or a read

The maintainer decided on 2026-11-16 that GORA receives no person's token for a read either: the
note of section 14 loses its sentence on a person's reading with a token of their own. A token of a user account
is refused by the GitHub core; before a merge the proof is the hermetic suite, and a live run is
in CI only, as the App, with `build.yml`. What the core holds and what is left to the pipeline
step is in ADR-006. L22 keeps its text.

### 2026-11-18 — the pull request body is the squash commit's body, and a check holds it

Section 2 has the squash commit take the pull request title as its subject; its body is the pull
request body too, by the repository's settings in gora-infra, and GORA reads it (section 5). A
merged body cannot change, and the bodies had grown to 50 KB of gate output and defect patches. A
note in section 2 states what a body holds and the rules by which `scripts/gate/pr-body.sh`, in the
required job `pr-title`, refuses before the merge what a merged body must not hold; a body
written by Dependabot is GitHub's and is not checked. What the check does not hold is listed
there: that the body is facts, and a message edited in the merge dialog. A red-first proof moves
to a comment (ADR-016 rule 1).

### 2026-11-24 — the boundary between GORA's App's token and another is left to a step not built

A correction. The note of 2026-11-18 in section 14 and its entry above placed the boundary
between GORA's App's token and another installation token in a workflow, and the README and the
release model stated the App's token in CI as current. The boundary is the pipeline step's, which
comes with `build.yml` and is not built: until then any installation token passes, and the App's
token in CI is the decision, not the state. The decision itself is unchanged.

### 2026-11-26 — the pipeline step is the job `changes` of `candidate.yml`

A correction. The notes of section 14 and the entries above placed the step that runs `gora
changes` with the App's token in `build.yml`. It is the job `changes` of a workflow of its own,
`.github/workflows/candidate.yml`, which asks the question of section 4 on every push to `main`
before anything is built: `build.yml` stays the reusable workflow a project calls, with no key
of the App in its jobs. The job is built and a test holds its shape; it has not run, and its first
live run is on `main` after the merge. The decision of section 14 (the App's token, narrowed to
read, in a job of the environment `gora` on `main`, never `${{ github.token }}`) is unchanged,
and so are the laws.
