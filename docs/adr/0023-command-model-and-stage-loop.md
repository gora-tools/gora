# ADR-023: Command Model and the Stage Loop

**Status:** Accepted
**Date:** 2026-10-04

Amended by ADR 0031: a person, GORA's server or the scheduler may wake `gora reconcile`, and a wake-up is no request; every write about a promotion runs in one concurrency group per release repository, conditional where the host allows; the server's timer is the periodic reconciliation, with a published bound (sections 2, 6, 8, 12).

---

## Context

ADR-022 decided the lifecycle on trunk and named its operations: register a candidate, reject, roll
back one artifact or a platform state, report branches. This ADR decides their shape. Three
questions were open:

- How one operation looks the same to a person at a terminal, to a pipeline, to the HTTP API
  and to Slack, without logic in any transport (ADR-014, ADR-019 section 5).
- What moves an artifact from one stage to the next once a promotion is merged. A merged
  promotion only changes the state; the CD system deploys it, tests run, and someone must
  open the next promotion. A step that waits for a person to remember it is a place where an
  artifact stalls unseen.
- How GORA acts on code hosts other than GitHub (GitLab, Bitbucket), where ADR-022 section 14
  decided only the GitHub App.

Research behind this ADR (2026-10-04, sources below): Google API Improvement Proposals for
resource-oriented design, custom methods, request identification, change validation and errors;
the CLI conventions of `git`, `kubectl` and `gh`; GitHub, GitLab and Bitbucket documentation on
auto-merge, merge queues, merge trains, protected tags and machine credentials. The decisions
were taken with the maintainer on 2026-10-04.

## Decision

### 1. One grammar, three transports

Every operation is one service operation with a typed input and a typed output. The CLI, the
HTTP API and Slack are transports over it and hold no logic (ADR-014, ADR-019 section 5). The
same words mean the same operation everywhere:

- **CLI:** `gora [-p PROJECT] <command> [arguments] [options]`.
- **HTTP API:** the resource method that the command maps to (section 4).
- **Slack:** one slash command, `/gora`, followed by the same words as the CLI. A button in a
  Slack message calls the API, never a private path.

### 2. The commands

Commands that write are named by their verb; commands that read are named by what they show.

**Daily, for people.**

| Command | What it does | Writes |
| --- | --- | --- |
| `gora status [STAGE] [--artifact PATTERN]` | What each stage holds, the state of each artifact in each stage (L24) with its reason and how long it has been in it | nothing |
| `gora history STAGE` | The commits of the release repository that changed the stage: what changed, when, through which pull request; for `prod`, its platform states | nothing |
| `gora changelog ARTIFACT [--from VERSION] [--to VERSION]` | What changed in a range of versions (ADR-027 section 4) | nothing |
| `gora check` | Whether GORA is configured and every adapter answers, and whether the project meets the conditions to connect (release-model section 9), the release repository's access to each artifact's package included | nothing |
| `gora promote STAGE [ARTIFACT] [--version VERSION]` | A person's request: opens the promotion into STAGE, or finds the open one; with `--version`, any eligible version, which also lifts the hold after a rollback (ADR-024) | pull request |
| `gora reject ARTIFACT VERSION --reason TEXT` | Records a person's rejection (section 10) | pull request |
| `gora rollback STAGE ARTIFACT --to VERSION --reason TEXT` | Rollback kind A (ADR-004); the version it leaves is rejected | pull request |
| `gora rollback STAGE --to STATE --reject ARTIFACT[,ARTIFACT...] --reason TEXT` | Rollback kind B to a platform state; STAGE is `prod` (L17); for each named artifact the version the stage held before is rejected | pull request |

**For pipelines.**

| Command | What it does | Writes |
| --- | --- | --- |
| `gora reconcile [--head COMMIT] [--status-context CONTEXT]` | One run of the loop (section 8), the one command the release repository's pipeline runs: it registers every new build it finds through its pointer, as `register` does, then moves every artifact and stage. With `--head`, it checks that the commit of the release repository's `main` it was started for is a promotion GORA's trailers agree with. It runs on events and as the periodic reconciliation, never on a person's request, and it lifts no hold. A run for a status acts only for a verification the policy names, never for `gora` | tags, pull requests, statuses, auto-merge |
| `gora summary ARTIFACT --digest DIGEST` | The verification summary of a digest's evidence check, computed again (ADR-018, ADR-027 section 2): the predicate for the policy's attester to sign, or `present` when it signed one that records this result | nothing |
| `gora digest STAGE [ARTIFACT]` | The digest a stage holds, one line, for a pipeline that deploys on merge (ADR-019 section 6) | nothing |

**Setup, diagnosis and rare.**

| Command | What it does | Writes |
| --- | --- | --- |
| `gora register ARTIFACT [COMMIT]` | Registration of one commit by hand (by default the newest first-parent commit of the code repository's `main`): finds its build through its pointer, verifies its evidence (ADR-018), computes the version and creates the rc tag and the registry tag (ADR-022 section 6); with `--dry-run`, shows what GORA would do with that commit | tags |
| `gora changes [--source REPOSITORY] [COMMIT]` | The artifacts whose inputs changed at a commit (ADR-026 section 9) | nothing |
| `gora migrate [--print [--to VERSION]]` | Rewrites GORA's files in the policy's schema version through a pull request; with `--print`, writes the people's files converted to standard output (ADR-026 section 12) | pull request, or nothing |
| `gora bom [STAGE] [--at STATE \| COMMIT]` | The composition of a stage as a CycloneDX document (ADR-027 section 5) | nothing |
| `gora branches` | Unmerged branches older than the policy's age (ADR-022 section 13) | nothing |
| `gora version` | The revision GORA was built from and the version it runs as | nothing |

The help shows the commands in these groups, so the daily set stays short: to read, `status`,
`history`, `changelog` and `check`; to act, `promote`, `reject` and `rollback`.

- There is no `approve`, `merge` or `signoff` command anywhere. An approval is a review on the
  promotion pull request, on the code host (section 8). GORA never merges (L15).
- A rollback target is a version or a platform state; GORA reads its digest from the state's history
  (L18).
- A person rarely types `promote`: the stage loop opens promotion pull requests by itself
  (section 8). The command is a request, for example to reopen a pull request someone closed.
  `promote` builds nothing and creates no version: it moves forward a digest the stage before
  has verified, never a rejected one. Moving a stage to an older digest is a rollback; a new
  version comes only from a new commit on `main` (L8).

### 3. Addressing

- **Project.** A project is one release repository (ADR-019 section 1): one system whose artifacts
  are promoted through the same three stages and roll back together (kind B), built in any number of
  code repositories. Its declarations are in the release repository, one directory per artifact
  (ADR-026). What keeps a CI from registering into another artifact is the whole check of ADR-018
  section 3 and ADR-026 section 5. A separate system is a separate project. A project is selected
  with `-p, --project`, else the setting `GORA_PROJECT`, else a usage error that names both; GORA
  guesses no project from a clone, a remote or the working directory (ADR-017). Its name is the path
  of its release repository on its host (`github.com/acme/cally-release`).
- **Artifact.** Named in every command that acts on one, unless the project declares exactly one. A
  promotion carries one artifact; a migration is an artifact like any other.
- **Versions and states.** A version is written as GORA prints it, `1.4.0` or `1.4.0-rc`, always for
  one artifact. A platform state is its tag, `prod/2026.10.05.1`.
- **Digests.** A person never types a digest. Registration reads it from the build's pointer
  (ADR-026 section 9); `summary` takes one from the attesting workflow (ADR-027 section 7).

Examples:

```bash
export GORA_PROJECT=github.com/acme/cally-release
gora status prod
gora promote staging api
gora reject api 1.4.0-rc --reason "login fails on Safari"
gora rollback prod api --to 1.3.2 --reason "checkout errors after 1.4.0"
gora rollback prod --to prod/2026.10.05.1 --reject api --reason "incident 412"
gora digest prod api
gora -p github.com/gora-tools/gora-release promote staging  # one artifact
```

### 4. The HTTP API is resource-oriented

The API follows resource-oriented design (AIP-121): resources with standard methods, and a
custom method `:verb` over `POST` for an action that is not a standard method (AIP-136). Each
CLI command maps to the methods of one resource:

| CLI | API (`/v1` prefix) |
| --- | --- |
| `status` | `GET projects/{p}/stages` (list, filter `artifact`), `GET projects/{p}/stages/{s}` (get) |
| `history STAGE` | `GET projects/{p}/stages/{s}/states` |
| `digest STAGE ARTIFACT` | `GET projects/{p}/stages/{s}/artifacts/{a}` |
| `register ARTIFACT` | `POST projects/{p}/artifacts/{a}/candidates` |
| `summary ARTIFACT` | `GET projects/{p}/artifacts/{a}/summary` |
| `promote STAGE ARTIFACT` | `POST projects/{p}/stages/{s}/promotions` (optional `version`) |
| `reject ARTIFACT VERSION` | `POST projects/{p}/artifacts/{a}/versions/{v}:reject` |
| `rollback STAGE ...` | `POST projects/{p}/stages/{s}:rollback` |
| `branches` | `GET projects/{p}/branches` |
| `check` | `GET projects/{p}/check` |
| `changes` | `GET projects/{p}/changes?source={repository}&commit={sha}` |
| `migrate` | `POST projects/{p}/state:migrate` |
| `changelog ARTIFACT` | `GET projects/{p}/artifacts/{a}/changelog?from=&to=` |
| `bom STAGE` | `GET projects/{p}/stages/{s}/bom?at=` |
| `version` | `GET version` |

The route of `changes` is served once the server holds clones; its body is the one `gora changes
--output json` prints (`contracts/schemas/api/v1/changes.json`).

- A write accepts a `request_id`; the same request sent again returns the first result instead
  of acting twice (AIP-155).
- A write accepts `validate_only`: it checks everything and returns the plan without acting
  (AIP-163). It is the API form of `--dry-run`.
- Errors follow AIP-193. A refusal by a law names the law and the reason, for example `L12: 1.4.2-rc
  is not verified in staging`.
- The API is versioned in its path. A change that breaks a client is a new version. The
  liveness probe `GET /healthz` stays outside `/v1`; it is not part of the API's contract.

### 5. Output and exit codes

- The CLI prints text for a person by default. `--output json` prints exactly the body the API
  returns for the same operation. One JSON Schema per result describes both; the schemas are
  generated from the models and published under `contracts/schemas/`, like the release files'
  (ADR-003).
- The exit codes stay: `0` done, `1` refused or failed, `2` usage, `3` done with an incomplete
  audit (ADR-017). A refusal by a law exits `1` and prints the law, as the API error does.

### 6. Dry run, idempotency and branch keys

- Every command that writes has `--dry-run`: it computes and prints the plan (the state
  diff, the tags, the pull request) and changes nothing.
- Every write is idempotent by its key (ADR-013): running it again finds the pull request or
  the tag it made and reports it; nothing is created twice.
- A GORA pull request comes from the branch its key names, with the trailers of ADR-013; one key
  holds at most one open pull request, and a request with the same key and new content replaces it,
  except that a promotion or a rollback is refused while a rollback of that artifact into that stage
  is open (ADR-013). The stage loop never replaces an open pull request. A rollback also closes
  every other open promotion of the artifacts it carries into that stage, and adds only the
  rejections not recorded yet (ADR-026 section 7).
- The body of a promotion carries, above its trailers, the change log from the version the stage
  holds to the version it promotes, or, when that would not fit the host's limit, its count per
  group and the command that prints it. The squash commit's body is GORA's trailers alone, set when
  GORA enables auto-merge, so no change log enters `main` (ADR-027 section 4).
- A trailer is trusted only where nobody else can change it. GORA's status is red while the pull
  request's body does not end with exactly the trailers GORA wrote; where the host lets the
  merge message be set when auto-merge is enabled (on GitHub, the commit body of the auto-merge
  request), GORA sets it. On `main`, GORA reads a trailer only when it agrees with the commit's
  diff. Only GORA's identity creates, updates or deletes `gora/*` branches.
- GORA writes no personal data into Git: no name, email or account of a person in a file, a
  commit message or a trailer. Its commits are authored by its own identity. Who asked for an
  action and who approved it stay where they can be managed: the code host's own record (reviews,
  and a comment GORA adds to its pull request) and GORA's audit journal (ADR-017), which records
  the host account's identifier.

### 7. Where a write runs, and who may ask for it

- A command that writes runs only where GORA's own machine identity on the code host is
  available (section 11): the release repository's pipeline, and later the server. The pipeline
  is GitHub Actions for the MVP; a Tekton task is the same call, later (ADR-019 section 4).
  Without that identity a write refuses, unless it is a dry run. A person never lends GORA
  their token.
- A person asks for a write through a channel that reaches that identity: a manual run of the
  release repository's pipeline whose input is the same command line, the HTTP API, or Slack.
- **Who asks.** The service takes the asker from the transport, never from the request's
  content:
  - the pipeline: the person who started the run (on GitHub Actions, the run's triggering
    actor);
  - the HTTP API: the subject of the caller's sign-in on the server (ADR-019 section 5);
  - Slack: the Slack user, mapped to the code-host account that the user links once through
    the server's sign-in; a user without a link may only read.
- **Who may ask.** Policy names, per action and, for `promote` and `rollback`, per stage, the groups
  allowed to ask (for example, `rollback prod` by `release-owners`), and, per stage, the approvers.
  Groups are the code host's teams (GitHub teams, GitLab groups, Bitbucket groups), so membership is
  kept on the host, where it is already managed; a short list may name host accounts instead, as the
  project's own choice in its policy. An email address is never an identity: in a commit anyone can
  set it. On GitHub, reading teams needs the App's organization permission "Members: read". The
  service checks it, not the transport, and the audit journal records the account that asked and the
  identity that acted (ADR-017). `requests.migrate` names who may ask for a migration of GORA's
  files. Every stage names who may ask for `promote` and for `rollback`, so a stage held after a
  rollback always has someone who may lift the hold. An App of the code host is a principal only as
  a reporter, never an approver or one who may ask.
- Reads need read access to what they show: the release repository, and for `branches` and `check`,
  the project's code repositories and their settings.

### 8. The stage loop

A merged promotion changes only the state. The loop below is the contract that moves an
artifact from there, the same for every stage:

1. **Promotion.** GORA opens the promotion pull request into the stage, posts its required status as
   pending, then enables the code host's auto-merge on it (on GitHub, auto-merge cannot be enabled
   on a pull request that is already mergeable), then evaluates the gate. The loop proposes into
   each stage in the order of ADR-024 section 4, once the version the stage holds has finished its
   verifications.
2. **Gate.** The stage's gate decides when the pull request may merge:
   - `auto`: when the other required checks pass;
   - `approval`: when the other required checks pass and the approvals the policy names are
     given, for example `approvers: { team/qa: 1, team/release-owners: 1 }`. Approvals are
     reviews on the pull request by members of the named groups, given by distinct people: one
     review counts toward one group.

   GORA's required status, the commit status with the context `gora`, turns green when its gate is
   met, and the host's auto-merge merges the pull request. The required status is bound to GORA's
   identity as its only source (on GitHub, the required check's expected source app), so nobody else
   can turn it green. Nobody clicks merge after approving, and GORA still never merges (L15).
   Approvals of a promotion are reviews, never labels: a label is not bound to a person's decision
   on a pull request. The approvers of a stage for an artifact are the policy's for the stage
   together with those the artifact's declaration adds; for a group both name, the higher number
   counts. A number is at least 1 and at most the group's members, and a gate is met when one review
   can be assigned to each required place.
3. **Deployment.** The merge is a commit on the release repository's `main`; the CD system deploys
   the stage's digest (ADR-019 section 6).
4. **Verification.** The policy lists the stage's verifications, for example `verify: [deploy,
   smoke, e2e]`. GORA runs none of them. The CD system and the test systems report each result as a
   commit status named `<stage>/<artifact>/<verification>` (for example `staging/api/e2e`) on the
   setting commit: the commit that last changed the artifact's state file in the stage, which is the
   change the CD system deploys. GORA counts a status only on that commit, and only from the
   identity the policy names for the verification. A reporter posts on the setting commit, so a CD
   system that synced a later revision reports on the setting commit. The result of a verification
   is the union of what counts for it (ADR-024 section 3).
5. **Next promotion.** A version verified in the stage becomes offered to the next one, which takes
   it in its own order (ADR-024 section 4). A version whose verification is red goes no further; the
   way on is a fix forward, a new candidate through every stage; a rollback contains the defect
   meanwhile, and a rejection records it.

**An approval binds to the promotion, not to a commit.** GORA keeps its promotion branches
current with `main` (ADR-013), so the head of an open promotion pull request changes whenever
`main` moves. An approval counts while the pull request promotes the same digests into the same
stage, on whatever head GORA recomputed:

- A review counts only if the commit it was given on is GORA's commit for exactly that promotion:
  made by GORA's identity (on GitHub, created through the API by the App, which the host attributes
  and signs), with a diff against its base that is exactly the promotion its trailer names (section
  6). A review given on a head with any other change never counts, even after GORA recomputes the
  branch. GitHub signs a commit that an App creates through the API only when the request names no
  author, committer or signature of its own (GitHub, "Signature verification for bots"). GORA's
  adapter sends none of them when it creates a commit (`commit_file` today; to verify with the
  adapter when its write of a promotion is built).
- The head must carry exactly the promotion GORA computed: a commit anyone else pushes to the
  branch turns GORA's status red.
- A promotion of another digest is another pull request (L14) and needs its own approvals.
- GORA reads the reviews itself. A review that the host marks stale because GORA recomputed the
  branch still counts; a review that a person dismissed does not (to verify with the adapter:
  on GitHub both leave the review `DISMISSED`).
- The host's own required-review and code-owner rules do not block GORA's pull requests: the
  release repository requires no host review on `main`, or GORA's identity is exempt from the
  rule that requires reviews and from no other (on GitHub, a bypass actor of a ruleset that
  holds only that rule; to verify with the adapter).

**The loop moves only forward.** It never re-enters a version a stage passed over and never moves a
stage back: that is a rollback, which only a person asks for (ADR-024 section 3, section 10).

**When the loop runs.** On every event that can move it, a merge to the release repository's `main`,
a status, a review, and as a periodic reconciliation, which also finds the builds pushed since the
last run: a re-check at a fixed interval, so a missed event delays the loop but never strands an
artifact. The re-check never holds back or batches a version; it is not a schedule in the sense of
L20. The loop is level-triggered: each run computes what to do from Git, the code host and the
registry alone, keeps no state of its own between runs and completes in seconds. A wait for an
approval is the open pull request on the host, not a wait inside GORA, so the loop needs no
orchestration engine (ADR-002). A required check of an open GORA pull request that has expired runs
again: GORA recreates its commit on the branch with the same change, and the approvals stay.

### 9. No artifact stalls unseen (law L24)

Every artifact in every stage is in exactly one state, the first that applies, which `gora status`
shows with its reason and the time spent in it. The states are ADR-024's (section 10), stated in the
map. A pair that meets none of them is a defect: GORA reports it and fails its own run, and never
shows it as in sync.

### 10. Rollbacks and rejections

- **The request is the decision.** A rollback or a rejection is asked for by a person whom
  policy allows for that action (and, for a rollback, that stage; section 7), with a reason.
  GORA's required status turns green once the other required checks pass, without the stage's
  approvers, and the host's auto-merge merges the pull request. A rollback is an emergency that
  contains a defect; a second approval would hold the defect in the stage.
- **A rollback rejects.** Kind A rejects the version it leaves. Kind B rejects, for each artifact
  the request names (at least one), the version the stage held before the rollback; a named artifact
  the rollback does not move is refused. Every other artifact it moved back is held until a person
  asks with `gora promote` (ADR-024 section 6). The rejections are recorded in the rollback's own
  pull request (ADR-026 section 7). A rejected version never moves forward again and is never a
  rollback target (L12, L18); the way on is a fix, a new candidate, every stage.
- **A rejection holds the digest.** The rc and the final version of one digest are one build:
  rejecting either rejects both, and GORA refuses to promote or roll back to that digest. A rejected
  version keeps its number, and the next candidate's version is computed after it (ADR-024 section
  1).
- **Rejection on its own.** A person whom policy allows rejects a candidate or a version that
  fails its tests, for example QA rejecting an rc version, without a rollback.
- **From the request.** GORA's status is red on every open promotion of a digest being
  rejected, and the loop opens none. While a rollback pull request is open, a promotion or
  another rollback of its artifacts into its stage is refused (section 6). Once the pull request
  is merged, GORA closes every open promotion of the rejected digests, in every stage.

### 11. GORA's identity on any code host (law L22, generalised)

GORA acts on a code host only as its own machine identity on that host, never with a person's
token, with the narrowest scope the host allows and a credential that expires. Its secret lives
only where GORA's writes run: the release repository's pipeline or GORA's server. In the
pipeline, the secret is available only to the pipeline definition on `main` (on GitHub Actions,
an environment whose deployment branches are `main` only), so a run from any other ref holds no
GORA identity and cannot name an asker. ADR-022 section 14 decided it for GitHub; the same rule
holds for every host, each through its own adapter (ADR-006):

| | GitHub | GitLab | Bitbucket Cloud |
| --- | --- | --- | --- |
| GORA's identity | GitHub App; installation tokens expire after an hour | project or group access token, a bot user; an expiry is required (365 days at most by default); on GitLab.com, Premium or Ultimate | repository or workspace access token; the workspace can require an expiry |
| Auto-merge | yes | auto-merge when the pipeline succeeds | merge when builds pass |
| Protected branches with required checks | yes; for private repositories, on paid plans | "pipelines must succeed" on every tier | merge checks enforced on Premium: to verify with the connector |
| A required status only GORA's identity can set | yes (the required check's expected source app) | external status checks, on Ultimate: to verify with the connector | to verify with the connector |
| Protected tags (L10, L17) | tag rulesets, on the same plans as protected branches | protected tags | none found in its documentation: to verify with the connector |
| A review names the commit it was given on | yes | to verify with the connector | to verify with the connector |
| A stale dismissal is told apart from a person's | to verify with the adapter | to verify with the connector | to verify with the connector |
| Merge queue | free for public repositories of an organization; private repositories on Enterprise Cloud (docs/reference/github-plans.md, read 2026-10-24) | merge trains, Premium | in open beta when read, 2026-04, on Standard and Premium: to verify with the connector |

Each cell states what the host offered when it was read.

The model needs only these: pull requests (merge requests on GitLab), commit statuses, a
required status that only GORA's identity can set, reviews that name the commit they were given
on, auto-merge, protected branches with required checks, and protected tags. A host or a plan
that lacks one of them does not meet the conditions to connect, and `gora check` names
what is missing (L23). GitHub is the first adapter; the others come with their connectors, which
settle each "to verify" above.

The model also needs a registry that keeps the attestations of every digest a stage holds or may
roll back to, and a signer for GORA's verification summaries, a key or a Sigstore identity; a commit
status is an input that may expire, never a record. No plan-specific feature is a condition: on
GitHub, a private repository has what the model needs from GitHub Team.

How GORA holds the secret, decided and not yet built:

- **Custody.** GORA's signing keys, its GitHub App's private key and an attester key when one is
  a key, are held by a signer that never releases them: a cloud KMS, or a Vault or OpenBao
  Transit engine. GitHub generates an App's key, so it is imported once, never generated in the
  signer, and the downloaded file is destroyed. The signer's policy lets GORA's workload
  identity sign with the key and read its public key, nothing else, and each signature is in the
  signer's own audit log. GORA reaches the signer only through the signing adapter (ADR-006).
  This holds where GORA's writes run: on the server, and in the release repository's pipeline,
  which signs as the run's OIDC identity under the same condition as the rule above, the
  pipeline definition on `main`. Until the signing adapter exists, the key stays the secret of
  the environment that only `main` reaches (ADR-011, ADR-022 section 14). A host whose identity
  is a token, not a key (GitLab, Bitbucket), keeps it as a secret the process is given
  (ADR-017), with an expiry.
- **The JWT.** RS256, signed by the signer, `iat` 60 seconds in the past, `exp` within GitHub's
  10 minutes, `iss` the App's client ID. It serves only to create installation tokens.
- **Tokens per operation.** An installation token is created for one operation, a command or
  one step of the stage loop, restricted to the repositories that operation acts on and to the
  permissions it needs, held in memory only (never in the journal, a log, a file or a message)
  and revoked when the operation ends, whatever its outcome. In the pipeline,
  `actions/create-github-app-token` is given `repositories` and the `permission-<name>` inputs
  of the job, and `skip-token-revoke` is never set.

### 12. The merge queue adds throughput; it is not a condition

L3 (every commit on `main` tested as it lands) holds through required checks in strict mode on
every plan that offers protected branches with required checks. A merge queue, where the host
and the plan offer one, keeps the same guarantee while merging many pull requests in a row. L3
needs no plan beyond one that offers protected branches with required checks.

GORA works with and without a queue, and reads which applies from the host's rules for `main`
(`gora check` shows it). Policy does not set it, so the two can never disagree:

- **Without a queue:** required checks in strict mode. GORA keeps its open pull requests current
  with `main` (ADR-013), and the host merges a pull request once it is up to date and its gate
  is met.
- **With a queue:** the queue tests each pull request together with those ahead of it before they
  land, so a branch need not be up to date, and GORA recomputes its branch only when the promotion
  itself changes or the branch no longer merges cleanly onto `main`. Auto-merge puts a pull request
  into the queue once its gate is met. GORA posts its required status on the queue's merge group as
  well (on GitHub, the `merge_group` event) and checks there that every promotion in the group is
  still valid; one that a group ahead of it made invalid (rejected, a second promotion of the same
  artifact and stage) fails and leaves the queue. A promotion is invalid when its version is
  rejected or no longer eligible.
- **In both:** the squash commit takes the pull request's title and body, so the trailer reaches
  `main`; `gora check` verifies it for the mode in use. How a queued pull request is merged and with
  which message is to verify with the adapter on each host.

On a release repository with many artifacts, many promotion pull requests are open at once.
Without a queue every merge makes the others out of date and GORA updates them; the release
repository's checks are fast, so this costs seconds per merge. A queue removes that work.

## Why not otherwise

- **Verbs as API paths (`POST /promote`).** It works, but every new operation becomes a new
  path with its own conventions. Resources with standard and custom methods give one pattern
  for all of them, and a client knows from the path what it acts on.
- **Noun-first commands (`gora candidate register`).** The model's vocabulary is verbs:
  promote, reject, roll back. A verb first reads as the action it is.
- **An `approve` or `merge` command.** It would put a merge, or a decision that stands for one,
  in GORA's hands or in a transport. The code host already records who approved what.
- **Labels for approvals or test results.** A label is not bound to a person's decision or to a
  result, and anyone who can label can set it (ADR-016's gate-change check accepts a label only
  as the event that adds it, for that reason).
- **An approval bound to the head commit.** GORA recomputes its branch whenever `main` moves,
  so on a busy trunk an `approval` gate would ask again after every unrelated merge and might
  never pass.
- **A loop that promotes whatever the stage before has verified.** It would undo a rollback at once
  and could move a later stage back to an older version. The loop of ADR-024 promotes verified
  versions only forward, never re-enters a version a stage passed over, and holds a stage after a
  rollback, which answers both.
- **A rollback that rejects nothing** (ADR-022 section 10 as first written). The version rolled
  back from could come back through the loop or a `promote`, and holding it out would need a
  separate state for the loop to keep. A rollback is an emergency: the way on is a fix and a new
  candidate.
- **A kind B rollback that rejects every version it moves back.** An artifact that had nothing
  to do with the incident could not return without a new commit, since a candidate needs a
  change to its inputs (L8).
- **Code owners as the approval gate.** On GitHub an approval from any one code owner of a
  file is enough, so a gate that needs two groups cannot be expressed, and the rule belongs to
  the host's required review, which also covers every other pull request. Code owners decide
  who may change an artifact's declaration in the release repository; policy approvers decide
  its promotions.
- **An email address as identity.** A commit's author email is whatever its author configured.
  The code host's account is what the host authenticates.
- **The queue as a policy setting.** The host's rules already say whether `main` has a queue;
  a second statement of the same fact could contradict it.
- **Promotions opened only on request.** A step that waits for a person to remember it is where
  an artifact stalls; the loop opens every next promotion itself.
- **A durable workflow engine for the loop.** Git and the code host already hold every state the
  loop needs; a second store of in-flight state would be a second source of truth (ADR-002).
- **Writes from a person's machine with their own token.** It would make that person GORA on
  the code host, against L22.

## Consequences

- The current CLI is replaced by the commands of sections 2 to 6 as they are built (release-model
  section 13).
- GORA's pull requests are merged by the host once their gate is met; nobody merges by hand (L15).

## Sources

- AIP-121, resource-oriented design: https://google.aip.dev/121
- AIP-136, custom methods: https://google.aip.dev/136
- AIP-155, request identification: https://google.aip.dev/155
- AIP-163, change validation: https://google.aip.dev/163
- AIP-193, errors: https://google.aip.dev/193
- GitHub, managing a merge queue:
  https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue
- GitHub, automatically merging a pull request:
  https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/incorporating-changes-from-a-pull-request/automatically-merging-a-pull-request
- GitHub, about code owners:
  https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners
- GitHub, about rulesets:
  https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets
- Kargo, patterns (Freight of several artifacts promoted together, or independent Warehouses):
  https://docs.kargo.io/user-guide/patterns
- Akuity, GitOps best practices (environments as folders; structure follows the organisation):
  https://akuity.io/blog/gitops-best-practices-whitepaper
- GitLab, project access tokens: https://docs.gitlab.com/user/project/settings/project_access_tokens/
- GitLab, merge trains API: https://docs.gitlab.com/api/merge_trains/
- Bitbucket, require access token expiry:
  https://support.atlassian.com/bitbucket-cloud/docs/require-access-token-expiry/
- Bitbucket, automatic merging when builds pass:
  https://www.atlassian.com/blog/bitbucket/automatic-merging-when-builds-pass
- Bitbucket, merge queues open beta: https://www.atlassian.com/blog/bitbucket/merge-queues-open-beta
- GitHub, generating a JSON Web Token (JWT) for a GitHub App (read 2026-11-15):
  https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-json-web-token-jwt-for-a-github-app
- GitHub, generating an installation access token for a GitHub App (read 2026-11-15):
  https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app
- GitHub, REST API endpoints for GitHub App installations, "Revoke an installation access token"
  (read 2026-11-15): https://docs.github.com/en/rest/apps/installations
- actions/create-github-app-token, README (read 2026-11-15):
  https://github.com/actions/create-github-app-token
