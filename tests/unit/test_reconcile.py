"""``gora reconcile``: one run of the stage loop for the first stage (release-model sections 4 and
11; ADR-023 sections 6 and 8, ADR-024 sections 3 and 4, ADR-026 sections 6 and 8;
``gora.services.reconcile``).

The service runs on a project's history built commit by commit (``tests/unit/test_registration``,
with the policy of ``tests/unit/test_summary``, whose one attester is a Sigstore identity), with
fakes for the code host's reads of ``CodeHost`` (``FakeHost``) and for what the loop reads and
writes (``FakePromotions``, a small model of the host), the registry and the verifier of the
attester's summaries. The evidence check is replaced by ``StubEvidence``, as in the summary's
tests: it is held where it is written, and what is held here is what the loop does with its
answer. No real signed summary exists, so a summary's bundle is served by ``AttesterVerifier``.
The suite is offline (TESTING rule 6).
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from gora.adapters.git import GitRepository
from gora.adapters.github import GitHubError
from gora.domain.evidence import summary as summary_domain
from gora.domain.evidence.provenance import BuildLevel, EvidenceError
from gora.domain.release import promotion
from gora.domain.release.candidates import Candidate, Commit
from gora.domain.release.promotion import Promotion
from gora.domain.release.tags import Tag, rc_tag_message
from gora.domain.release.versions import Version
from gora.services import reconcile as loop
from gora.services import summary as summary_service
from gora.services.candidacy import SEPARATE_SHAPE
from gora.services.notifier import Notifier
from gora.services.ports.bundle_verifier import Signed
from gora.services.ports.promotion_host import AutoMerge, Status
from gora.services.ports.registry import RegistryError
from gora.services.ports.slack_poster import SlackError
from gora.services.reconcile import Reconciliation
from tests.integration.test_changes import PROJECT, History, declaration
from tests.integration.test_git_adapter import GIT
from tests.integration.test_identifiers_against_git import hermetic_git_env
from tests.reconcile_fakes import (
    GORA_APP,
    OTHER_APP,
    WRITES,
    FakePoster,
    FakePromotions,
    rules,
)
from tests.registration_fakes import (
    AttesterVerifier,
    FakeHost,
    FakeRegistry,
    Images,
    Recorder,
    StubEvidence,
    attester_certificate,
    index_bytes,
    summary_statement,
)
from tests.unit.test_registration import made_history, policy_digest_at
from tests.unit.test_summary import (
    ATTESTER,
    IDENTITY_POLICY,
    IMAGE,
    NOW,
    REPOSITORY_ID,
)

DIGEST1 = "sha256:" + "ab" * 32
DIGEST2 = "sha256:" + "5e" * 32
BRANCH = "gora/promote/dev/api"
WRITTEN_BY = "0.5.0"

# The first stage of the policy of the summary's tests is ``auto``; the approval variant is the
# same policy with ``dev`` taking one approval.
APPROVAL_POLICY = IDENTITY_POLICY.replace(
    b"    - name: dev\n      gate: auto\n",
    b"    - name: dev\n      gate: approval\n      approvers: { team/qa: 1 }\n",
)


def candidate_tag(name: str, commit: str, version: str, digest: str) -> Tag:
    """The annotated tag GORA writes for the candidate of ``commit``, recording ``digest``."""
    changed = Commit(commit, "feat: a change", frozenset({b"src/main.py"}))
    message = rc_tag_message(
        Candidate(changed, Version.parse(version), (changed,)),
        artifact="api",
        image=IMAGE,
        digest=digest,
        policy_digest="sha256:" + "cd" * 32,
    )
    return Tag(name, commit, message)


@dataclass
class World:
    """A project, its host and its registry, and a run of the loop on them."""

    history: History
    host: FakeHost
    promotions: FakePromotions
    audit: Recorder
    poster: FakePoster
    indexes: dict[str, bytes] = field(default_factory=dict)
    attached: dict[str, list[bytes]] = field(default_factory=dict)
    summaries: dict[bytes, Signed] = field(default_factory=dict)
    registry_error: Exception | None = None

    @property
    def c(self) -> dict[int, str]:
        return self.history.c

    def add_candidate(
        self, version: str, commit: int, digest: str, *, attested: bool = True
    ) -> None:
        """A registered candidate: its rc tag at ``c[commit]``, its index in the registry and, with
        ``attested``, the verification summary the policy's attester signed for it."""
        self.host.tags[f"v{version}"] = candidate_tag(
            f"v{version}", self.c[commit], version, digest
        )
        self.indexes[digest] = index_bytes(self.c[commit])
        self.attached[digest] = []
        if attested:
            self.attest(digest)

    def attest(self, digest: str) -> None:
        """The attester's summary of ``digest``, for the policy at the head of ``main``."""
        head = self.host.head
        predicate = summary_domain.predicate(
            project=PROJECT,
            attester="gora-attest",
            image=IMAGE,
            digest=digest,
            head=head,
            policy_digest=policy_digest_at(self.history, head),
            level=BuildLevel.L3,
            now=NOW,
        )
        statement = summary_statement(digest, predicate.model_dump(mode="json", by_alias=True))
        bundle = b"a summary bundle of " + digest.encode()
        certificate = attester_certificate(ATTESTER, REPOSITORY_ID)
        self.summaries[bundle] = Signed(payload=statement, certificate=certificate)
        self.attached[digest] = [bundle]

    def payload(self, digest: str) -> bytes:
        """The statement of the summary of ``digest``, which the attester signs it if it has not."""
        if not self.attached.get(digest):
            self.attest(digest)
        (bundle,) = self.attached[digest]
        return self.summaries[bundle].payload

    def advance(
        self,
        message: str,
        put: dict[str, bytes] | None = None,
        *,
        drop: tuple[str, ...] = (),
        finished: bool = False,
    ) -> str:
        """A commit on ``main``, which both hosts then see as its head. With ``finished`` the
        reporters have reported every verification of the stage green on it, as they do for the
        commit that set an entry."""
        sha = self.history.timeline.commit(message, put, drop)
        self.host.head = sha
        self.promotions.move_main(sha)
        if finished:
            self.promotions.finish(sha)
        return sha

    def state_text(self, version: str, digest: str, *, commit: int = 3) -> str:
        """The state file a promotion of ``version`` writes at the head of ``main`` now."""
        return promotion.state_file(
            Promotion("dev", "api", version, digest),
            image=IMAGE,
            source_commit=self.c[commit],
            vsa=summary_service.vsa_digest(self.payload(digest)),
            policy=policy_digest_at(self.history, self.host.head),
            time=NOW,
            written_by=WRITTEN_BY,
        )

    def merge(
        self,
        version: str = "0.1.0-rc",
        digest: str = DIGEST1,
        number: int = 1,
        *,
        finished: bool = True,
    ) -> str:
        """The squash commit of a promotion as the host makes it: GORA's subject and trailer. The
        holding has finished its verifications unless ``finished`` says not."""
        each = Promotion("dev", "api", version, digest)
        message = f"{promotion.squash_headline('dev', 'api', version, number)}\n\n"
        message += promotion.trailer(each)
        return self.advance(
            message,
            {"state/dev/api.yaml": self.state_text(version, digest).encode()},
            finished=finished,
        )

    def run(self, **given: Any) -> Reconciliation:
        asked: dict[str, Any] = {
            "project": PROJECT,
            "head": None,
            "status_context": None,
            "dry_run": False,
            "host": self.host,
            "promotions": self.promotions,
            "open_clone": lambda: GitRepository(self.history.root, git=GIT),
            "registry": self._registry(),
            "verifier": AttesterVerifier(ATTESTER, dict(self.summaries)),
            "clock": lambda: NOW,
            "audit": self.audit,
            "written_by": WRITTEN_BY,
            "app_id": GORA_APP,
            "notifier": Notifier(self.poster, "C1"),
        }
        asked.update(given)
        return loop.reconcile(**asked)

    def _registry(self) -> Callable[[str], Any]:
        if self.registry_error is not None:
            error = self.registry_error

            def failing(image: str) -> Any:
                raise error

            return failing
        return Images(
            FakeRegistry(dict(self.indexes), {d: list(b) for d, b in self.attached.items()})
        )


@pytest.fixture(autouse=True)
def evidence(monkeypatch: pytest.MonkeyPatch) -> StubEvidence:
    """The evidence check replaced by a stand-in, in the module that holds the one check."""
    stub = StubEvidence()
    monkeypatch.setattr(summary_service, "verify_candidate", stub)
    return stub


def build(tmp_path: Path, policy: bytes, *, rule: Any = None) -> World:
    history = made_history(tmp_path, hermetic_git_env(tmp_path / "home"), policy=policy)
    audit = Recorder()
    host = FakeHost(history.c[7], repository_id=REPOSITORY_ID)
    promotions = FakePromotions(
        history.c[7], branch_rules=rule if rule is not None else rules(gora=GORA_APP), audit=audit
    )
    world = World(history, host, promotions, audit, FakePoster())
    world.add_candidate("0.1.0-rc", 3, DIGEST1)
    return world


@pytest.fixture
def world(tmp_path: Path) -> World:
    return build(tmp_path, IDENTITY_POLICY)


@pytest.fixture
def approval(tmp_path: Path) -> World:
    return build(tmp_path, APPROVAL_POLICY)


def first(found: Reconciliation) -> Any:
    return found.pairs[0]


def writes_of(world: World) -> list[str]:
    return world.promotions.writes


# --- 1. a first run -----------------------------------------------------------------------------


def test_a_first_run_opens_the_pull_request_with_its_exact_title_body_state_file_and_squash(
    world: World,
) -> None:
    c = world.c
    found = world.run()

    pair = first(found)
    assert (pair.stage, pair.artifact, pair.outcome) == ("dev", "api", "opened")
    assert (pair.version, pair.digest, pair.reason) == ("0.1.0-rc", DIGEST1, None)
    assert pair.pull_request is not None and pair.pull_request.number == 1
    assert found.head == c[7] and found.merged is None and found.outcome == "reconciled"
    assert found.problems == () and found.warnings == ()

    fake = world.promotions
    each = Promotion("dev", "api", "0.1.0-rc", DIGEST1)
    # The one order of the writes: the commit, the branch, the pull request, GORA's status as
    # pending, auto-merge enabled and read back, then the status as success.
    assert [call for call in fake.calls if call.split(" ")[0] in WRITES | {"auto_merge"}] == [
        "create_tree state/dev/api.yaml",
        f"create_commit {c[7]}",
        f"write_branch {BRANCH}",
        f"create_pull_request {BRANCH}",
        "post_status pending",
        "enable_auto_merge 1",
        "auto_merge 1",
        "post_status success",
    ]
    tip = fake.branches[BRANCH]
    commit = fake.commits[tip]
    assert commit.parent == c[7]
    assert commit.message == f"promote(dev): api 0.1.0-rc\n\n{promotion.trailer(each)}"
    assert commit.path == "state/dev/api.yaml"
    assert commit.content == world.state_text("0.1.0-rc", DIGEST1)
    (opened,) = fake.open.values()
    assert (opened.title, opened.base, opened.head) == (
        "promote(dev): api 0.1.0-rc",
        "main",
        BRANCH,
    )
    assert fake.bodies[1] == promotion.body(each)
    assert fake.auto[1] == AutoMerge(
        merge_method="SQUASH",
        headline="promote(dev): api 0.1.0-rc (#1)",
        body=f"Gora-promotion: dev api 0.1.0-rc {DIGEST1}",
    )
    assert [s.state for s in fake.statuses[tip]] == ["success", "pending"]
    # Slack: the promotion pull request, with the image by digest.
    ((channel, notification),) = world.poster.posted
    assert channel == "C1"
    assert notification.plain() == (
        "Promotion PR for 0.1.0-rc to dev",
        f"Image: {IMAGE}@{DIGEST1}",
    )
    assert notification.link == pair.pull_request.url


def test_every_later_stage_is_not_built_whatever_the_first_does(world: World) -> None:
    found = world.run()

    assert [(p.stage, p.outcome) for p in found.pairs] == [
        ("dev", "opened"),
        ("qa", "not-built"),
        ("staging", "not-built"),
        ("prod", "not-built"),
    ]
    assert all(p.reason == loop.NOT_BUILT for p in found.pairs[1:])
    assert all(p.pull_request is None for p in found.pairs[1:])


def test_a_second_run_with_nothing_changed_is_current_and_writes_no_commit(world: World) -> None:
    world.run()
    fake = world.promotions
    before = len(fake.calls)

    found = world.run(clock=lambda: NOW + timedelta(hours=3))

    assert first(found).outcome == "current"
    assert first(found).pull_request is not None and first(found).pull_request.number == 1
    again = fake.calls[before:]
    made = {"create_tree", "create_commit", "write_branch", "create_pull_request"}
    assert not [call for call in again if call.split(" ")[0] in made]
    # Auto-merge is enabled again and read back, and GORA's status posted again, since the host
    # deletes statuses by age; it was never made pending again.
    assert [c for c in again if c.split(" ")[0] in WRITES | {"auto_merge"}] == [
        "enable_auto_merge 1",
        "auto_merge 1",
        "post_status success",
    ]
    assert len(world.poster.posted) == 1  # a pull request is announced once


def test_the_stage_that_holds_the_newest_candidate_is_in_sync(world: World) -> None:
    world.advance(
        "promote(dev): api 0.1.0-rc (#1)\n",
        {"state/dev/api.yaml": world.state_text("0.1.0-rc", DIGEST1).encode()},
    )

    found = world.run()

    assert (first(found).outcome, first(found).version) == ("in-sync", None)
    assert writes_of(world) == []
    assert world.poster.posted == []


def test_an_auto_stage_takes_the_newest_candidate_and_an_approval_stage_the_oldest_offered(
    world: World, approval: World
) -> None:
    for each in (world, approval):
        each.add_candidate("0.2.0-rc", 5, DIGEST2)

    assert first(world.run()).version == "0.2.0-rc"
    assert first(approval.run()).version == "0.1.0-rc"

    # Once the approval stage holds the oldest, the next one is offered.
    approval.advance(
        "promote(dev): api 0.1.0-rc (#1)\n",
        {"state/dev/api.yaml": approval.state_text("0.1.0-rc", DIGEST1).encode()},
        finished=True,
    )
    approval.promotions.open.clear()
    approval.promotions.closed.clear()
    again = approval.run()
    assert (first(again).outcome, first(again).version) == ("opened", "0.2.0-rc")
    assert first(again).digest == DIGEST2
    # And nothing older than what the stage holds is offered.
    approval.advance(
        "promote(dev): api 0.2.0-rc (#2)\n",
        {"state/dev/api.yaml": approval.state_text("0.2.0-rc", DIGEST2, commit=5).encode()},
    )
    assert first(approval.run()).outcome == "in-sync"


def test_a_stage_with_no_candidate_is_in_sync(world: World) -> None:
    world.host.tags.clear()

    assert first(world.run()).outcome == "in-sync"
    assert writes_of(world) == []


# --- 2. the approval guard ------------------------------------------------------------------------


def test_an_approval_stage_opens_nothing_while_the_host_does_not_require_gora_s_status(
    approval: World,
) -> None:
    """auto-merge would merge it on the other checks alone: ``release-policy.yaml`` gives
    ``staging`` one approval and ``protect-main`` requires no review."""
    fake = approval.promotions
    cases = [
        (rules(gora=None), GORA_APP, loop.NO_REQUIRED_STATUS),
        (rules(gora=OTHER_APP), GORA_APP, loop.NO_REQUIRED_STATUS),
        (rules(gora=GORA_APP), None, loop.NO_APP_ID),
    ]
    for held, app_id, reason in cases:
        fake.branch_rules_held = held
        found = approval.run(app_id=app_id)

        assert (first(found).outcome, first(found).reason) == ("blocked", reason)
        assert fake.writes == []
        assert approval.poster.posted == []

    fake.branch_rules_held = rules(gora=GORA_APP)
    assert first(approval.run()).outcome == "opened"


def test_an_auto_stage_needs_neither_the_required_status_nor_the_app(world: World) -> None:
    world.promotions.branch_rules_held = rules(gora=None)

    assert first(world.run(app_id=None)).outcome == "opened"


# --- 3. the status event --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "context",
    [
        "gora",
        "dev/api/unknown",
        "dev/other/deploy",
        "nostage/api/deploy",
        "qa/api/integration",
        "dev/api",
        "dev/api/deploy/extra",
        "dev//deploy",
        "ci",
        "Dev/api/deploy",
    ],
)
def test_a_status_context_outside_the_policy_s_verifications_is_ignored(
    world: World, context: str
) -> None:
    # GORA's own status is answered before the clone is opened, so a clone that is not there
    # changes nothing.
    nowhere = {"open_clone": lambda: GitRepository("/nonexistent", git=GIT)}
    where = nowhere if context == "gora" else {}

    found = world.run(status_context=context, **where)

    assert (found.outcome, found.pairs, found.merged, found.head) == ("ignored", (), None, None)
    assert writes_of(world) == []
    assert world.audit.events == []
    if context == "gora":
        # Answered before anything is read: no clone, no host.
        assert world.host.calls == [] and world.promotions.calls == []
    else:
        assert world.promotions.calls == []  # the policy is read, the host's rules are not


@pytest.mark.parametrize("context", ["dev/api/deploy", "dev/api/integration", "qa/api/e2e"])
def test_a_status_context_that_is_a_verification_of_a_stage_runs_the_loop(
    world: World, context: str
) -> None:
    found = world.run(status_context=context)

    assert found.outcome == "reconciled"
    assert first(found).outcome == "opened"


@pytest.mark.parametrize("context", ["", "x" * 256, "dev/api/dép", "dev/api/\u0007", "a\nb"])
def test_a_status_context_that_is_not_printable_ascii_of_at_most_255_bytes_is_refused(
    world: World, context: str
) -> None:
    with pytest.raises(ValueError, match="printable ASCII"):
        world.run(status_context=context)

    assert world.host.calls == [] and writes_of(world) == []


# --- 4. an open promotion ---------------------------------------------------------


def test_an_open_promotion_is_recomputed_when_main_moved(world: World) -> None:
    world.run()
    fake = world.promotions
    old_tip = fake.branches[BRANCH]
    moved = world.advance("docs: the readme again", {"README.md": b"readme 3"})
    before = len(fake.calls)

    found = world.run()

    pair = first(found)
    assert (pair.outcome, pair.pull_request.number) == ("recomputed", 1)
    new_tip = fake.branches[BRANCH]
    assert new_tip != old_tip and fake.commits[new_tip].parent == moved
    assert fake.commits[new_tip].content == world.state_text("0.1.0-rc", DIGEST1)
    again = [c for c in fake.calls[before:] if c.split(" ")[0] in WRITES | {"auto_merge"}]
    assert again == [
        "create_tree state/dev/api.yaml",
        f"create_commit {moved}",
        f"write_branch {BRANCH}",
        "post_status pending",
        "enable_auto_merge 1",
        "auto_merge 1",
        "post_status success",
    ]
    assert len(fake.writes_named("create_pull_request")) == 1  # the pull request is the same
    assert [s.state for s in fake.statuses[new_tip]] == ["success", "pending"]
    assert len(world.poster.posted) == 1  # never announced on a recomputation


def test_a_branch_a_person_pushed_to_is_recomputed_and_so_is_one_the_host_does_not_verify(
    world: World,
) -> None:
    world.run()
    fake = world.promotions

    # What the host lists of the commit on the branch: made by a person, not verified, or by no one.
    for change in ({"committer": "someone"}, {"unverified": True}, {"committer": None}):
        tip = fake.branches[BRANCH]
        fake.committer = change.get("committer", "gora-release[bot]")  # type: ignore[assignment]
        fake.commits[tip].verified = not change.get("unverified", False)

        found = world.run()

        assert first(found).outcome == "recomputed", change
        assert fake.branches[BRANCH] != tip, change  # replaced by GORA's own commit
        fake.committer = "gora-release[bot]"


def test_an_open_promotion_is_never_replaced_by_a_newer_candidate(world: World) -> None:
    world.run()
    fake = world.promotions
    world.add_candidate("0.2.0-rc", 5, DIGEST2)
    before = len(fake.calls)

    found = world.run()

    pair = first(found)
    assert (pair.outcome, pair.version, pair.digest) == ("current", "0.1.0-rc", DIGEST1)
    assert len(fake.writes_named("create_pull_request")) == 1
    assert not [c for c in fake.calls[before:] if c.startswith(("create_tree", "write_branch"))]
    assert fake.commits[fake.branches[BRANCH]].content == world.state_text("0.1.0-rc", DIGEST1)
    # Moved forward as well, the same pull request is recomputed on the same candidate.
    world.advance("docs: more", {"README.md": b"readme 4"})
    again = world.run()
    assert (first(again).outcome, first(again).version) == ("recomputed", "0.1.0-rc")


def test_an_open_promotion_whose_branch_holds_no_state_file_is_left_alone(world: World) -> None:
    world.run()
    fake = world.promotions
    fake.commits[fake.branches[BRANCH]].content = "not: [a state file"
    before = len(fake.calls)

    found = world.run()

    assert (first(found).outcome, first(found).reason) == ("blocked", loop.UNREADABLE_BRANCH)
    assert [c for c in fake.calls[before:] if c.split(" ")[0] in WRITES] == []


# --- 5. a promotion a person closed -----------------------------------------------


def test_a_promotion_closed_by_a_person_is_not_opened_again(world: World) -> None:
    world.run()
    fake = world.promotions
    fake.person_closes(BRANCH)
    before = len(fake.calls)

    found = world.run()

    assert (first(found).outcome, first(found).reason) == ("blocked", loop.PERSON_CLOSED)
    assert [c for c in fake.calls[before:] if c.split(" ")[0] in WRITES] == []
    assert len(world.poster.posted) == 1


def test_a_newer_candidate_is_opened_after_a_person_closed_the_older(world: World) -> None:
    world.run()
    world.promotions.person_closes(BRANCH)
    world.add_candidate("0.2.0-rc", 5, DIGEST2)

    found = world.run()

    assert (first(found).outcome, first(found).version) == ("opened", "0.2.0-rc")


def test_a_pull_request_gora_closed_is_not_counted_as_a_person_s(world: World) -> None:
    """The head of a pull request GORA closed carries GORA's own ``failure``: once the evidence
    passes again, the loop proposes the promotion again."""
    world.run()
    saved = dict(world.summaries), dict(world.attached)
    world.attached[DIGEST1] = []
    closed = world.run()
    assert first(closed).outcome == "blocked"
    assert not world.promotions.open
    world.summaries, world.attached = saved

    again = world.run()

    assert (first(again).outcome, first(again).version) == ("opened", "0.1.0-rc")


def test_a_closed_pull_request_that_was_merged_blocks_nothing(world: World) -> None:
    world.run()
    fake = world.promotions
    closed = fake.person_closes(BRANCH)
    fake.closed[BRANCH] = closed.model_copy(update={"merged": True})

    assert first(world.run()).outcome == "opened"


# --- 6. eligibility ---------------------------------------------------------------


def test_no_verification_summary_blocks_the_promotion(world: World) -> None:
    world.attached[DIGEST1] = []  # the attester signed none for this policy digest and level

    found = world.run()

    # An auto stage with no eligible candidate says so, and why the newest is not.
    assert (first(found).outcome, first(found).reason) == (
        "blocked",
        f"{loop.NO_ELIGIBLE}{loop.NO_VSA}",
    )
    assert writes_of(world) == []
    assert world.poster.posted == []


def test_a_summary_of_another_policy_digest_is_the_same_as_none_and_closes_an_open_pull_request(
    world: World,
) -> None:
    """A ``present`` summary becomes ``attest`` when the policy digest changes. An open pull
    request has GORA's status ``failure`` posted on its head, then is closed, so that auto-merge
    cannot merge it; the close is an event with its reason."""
    world.run()
    fake = world.promotions
    tip = fake.branches[BRANCH]
    world.advance(
        "chore: tune the policy",
        {
            "release-policy.yaml": IDENTITY_POLICY.replace(
                b"branchAgeDays: 30", b"branchAgeDays: 32"
            )
        },
    )

    found = world.run()

    assert (first(found).outcome, first(found).reason) == ("blocked", loop.NO_VSA)
    assert not fake.open
    assert fake.statuses[tip][0].state == "failure"
    closing = [c for c in fake.calls if c.startswith("close_pull_request")]
    assert closing == [f"close_pull_request 1 {loop.CLOSED_FOR_ATTEST}"]
    assert fake.calls.index("post_status failure") < fake.calls.index(closing[0])


def test_evidence_that_fails_blocks_the_promotion_and_closes_an_open_one(
    world: World, evidence: StubEvidence, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.run()
    fake = world.promotions

    def refuse(**_: object) -> object:
        raise EvidenceError([("index", "a signature is missing")])

    monkeypatch.setattr(summary_service, "verify_candidate", refuse)

    found = world.run()

    assert first(found).outcome == "blocked"
    assert first(found).reason == "the evidence is refused: index: a signature is missing"
    assert not fake.open
    assert fake.calls[-2:] == [
        "post_status failure",
        f"close_pull_request 1 {loop.CLOSED_FOR_EVIDENCE}",
    ]


def test_evidence_that_cannot_be_checked_is_an_error_and_nothing_is_opened_or_closed(
    world: World,
) -> None:
    world.run()
    fake = world.promotions
    before = len(fake.calls)
    world.registry_error = RegistryError("the registry did not answer")

    with pytest.raises(RegistryError):
        world.run()

    assert [c for c in fake.calls[before:] if c.split(" ")[0] in WRITES] == []
    assert fake.open  # still open


def test_a_digest_the_candidate_tag_does_not_record_is_not_the_one_the_branch_names(
    world: World,
) -> None:
    world.run()
    fake = world.promotions
    world.attest(DIGEST2)
    fake.commits[fake.branches[BRANCH]].content = world.state_text("0.1.0-rc", DIGEST2)

    found = world.run()

    assert (first(found).outcome, first(found).reason) == ("blocked", loop.NOT_REGISTERED)
    assert not fake.open


def test_an_index_revision_that_is_not_the_rc_tag_s_commit_is_not_eligible(world: World) -> None:
    world.indexes[DIGEST1] = index_bytes(world.c[5])

    found = world.run()

    assert (first(found).outcome, first(found).reason) == (
        "blocked",
        f"{loop.NO_ELIGIBLE}{loop.NOT_THE_TAG_COMMIT}",
    )


DIGEST3 = "sha256:" + "7c" * 32


def test_an_auto_stage_skips_a_newer_candidate_that_is_not_eligible(world: World) -> None:
    world.add_candidate("0.2.0-rc", 5, DIGEST2, attested=False)

    found = world.run()

    pair = first(found)
    assert (pair.outcome, pair.version, pair.digest) == ("opened", "0.1.0-rc", DIGEST1)
    fake = world.promotions
    commit = fake.commits[fake.branches[BRANCH]]
    assert commit.content == world.state_text("0.1.0-rc", DIGEST1)
    assert promotion.trailer(Promotion("dev", "api", "0.1.0-rc", DIGEST1)) in commit.message

    # The older one is held now, no pull request is open and the newer one gains its summary:
    # the loop keeps no state, and takes it.
    world.merge()
    fake.open.clear()
    fake.closed.clear()
    world.attest(DIGEST2)

    again = world.run()

    assert (first(again).outcome, first(again).version, first(again).digest) == (
        "opened",
        "0.2.0-rc",
        DIGEST2,
    )


def test_an_auto_stage_with_no_eligible_candidate_is_blocked(world: World) -> None:
    world.add_candidate("0.2.0-rc", 5, DIGEST2)
    world.indexes[DIGEST2] = index_bytes(world.c[3])  # the newest: not its tag's commit
    world.attached[DIGEST1] = []  # the older: no summary

    found = world.run()

    assert (first(found).outcome, first(found).reason) == (
        "blocked",
        "no offered version is eligible: " + loop.NOT_THE_TAG_COMMIT,
    )
    assert writes_of(world) == []
    assert world.poster.posted == []


def test_a_check_that_cannot_complete_tries_no_older_candidate(world: World) -> None:
    world.add_candidate("0.2.0-rc", 5, DIGEST2)
    asked: list[str] = []

    def failing(image: str) -> Any:
        asked.append(image)
        raise RegistryError("the registry did not answer")

    with pytest.raises(RegistryError):
        world.run(registry=failing)

    assert len(asked) == 1  # the newest's evidence was the only one read
    assert writes_of(world) == []
    assert "tag v0.1.0-rc" not in world.host.calls


def test_a_person_closing_the_newest_eligible_promotion_opens_no_older_one(world: World) -> None:
    world.add_candidate("0.2.0-rc", 5, DIGEST2)
    assert first(world.run()).version == "0.2.0-rc"
    fake = world.promotions
    fake.person_closes(BRANCH)
    before = len(fake.calls)

    found = world.run()

    assert (first(found).outcome, first(found).reason) == ("blocked", loop.PERSON_CLOSED)
    assert [c for c in fake.calls[before:] if c.split(" ")[0] in WRITES] == []


def test_an_approval_stage_is_blocked_while_its_oldest_offered_version_is_not_eligible(
    approval: World,
) -> None:
    approval.add_candidate("0.2.0-rc", 5, DIGEST2)
    approval.attached[DIGEST1] = []  # the oldest offered has no summary; the newer has one

    found = approval.run()

    assert (first(found).outcome, first(found).reason) == ("blocked", loop.NO_VSA)
    assert writes_of(approval) == []


def test_an_open_promotion_is_rechecked_without_checking_another_candidate(
    world: World, evidence: StubEvidence
) -> None:
    world.add_candidate("0.2.0-rc", 5, DIGEST2)
    assert first(world.run()).version == "0.2.0-rc"
    world.add_candidate("0.3.0-rc", 7, DIGEST3, attested=False)
    checked = len(evidence.calls)
    read = len(world.host.calls)

    found = world.run()

    assert (first(found).outcome, first(found).version) == ("current", "0.2.0-rc")
    assert [call["digest"] for call in evidence.calls[checked:]] == [DIGEST2]
    assert [c for c in world.host.calls[read:] if c.startswith("tag v")] == ["tag v0.2.0-rc"]


# --- 7. the commit ----------------------------------------------------------------


def test_an_unverified_commit_fails_the_run_after_the_journal(world: World) -> None:
    world.promotions.verified = False

    found = world.run()

    pair = first(found)
    assert (pair.outcome, pair.reason, pair.signature) == ("blocked", loop.UNVERIFIED, "unsigned")
    assert found.problems == (f"dev/api: the commit {pair.commit} is not verified (unsigned)",)
    # The result is in the journal before the run ends, and nothing is moved after it: no branch,
    # no pull request, no status.
    (event,) = [e for e in world.audit.events if e["action"] == "github.create_commit"]
    assert event["details"]["verified"] is False and event["details"]["reason"] == "unsigned"
    fake = world.promotions
    assert fake.writes == ["create_tree state/dev/api.yaml", f"create_commit {world.c[7]}"]
    assert fake.branches == {} and not fake.open
    assert world.poster.posted == []


def test_a_verified_commit_is_recorded_as_such(world: World) -> None:
    found = world.run()

    assert (first(found).signature, first(found).commit) == (
        "verified",
        world.promotions.branches[BRANCH],
    )
    assert [e["details"]["verified"] for e in world.audit.events] == [True]


@pytest.mark.parametrize(
    ("read", "what"),
    [
        (
            AutoMerge(
                merge_method="MERGE",
                headline="promote(dev): api 0.1.0-rc (#1)",
                body=f"Gora-promotion: dev api 0.1.0-rc {DIGEST1}",
            ),
            "method",
        ),
        (
            AutoMerge(
                merge_method="SQUASH",
                headline="promote(dev): api 0.1.0-rc",
                body=f"Gora-promotion: dev api 0.1.0-rc {DIGEST1}",
            ),
            "headline",
        ),
        (
            AutoMerge(
                merge_method="SQUASH",
                headline="promote(dev): api 0.1.0-rc (#1)",
                body="A change log\n\nGora-promotion: x",
            ),
            "body",
        ),
        (
            AutoMerge(merge_method="SQUASH", headline="promote(dev): api 0.1.0-rc (#1)", body=""),
            "empty body",
        ),
    ],
    ids=lambda value: value if isinstance(value, str) else "read",
)
def test_an_auto_merge_that_reads_back_otherwise_fails_the_run(
    world: World, read: AutoMerge, what: str
) -> None:
    world.promotions.reads_back = read

    found = world.run()

    assert len(found.problems) == 1 and "auto-merge reads back otherwise" in found.problems[0]
    tip = world.promotions.branches[BRANCH]
    # The status never turned green.
    assert [s.state for s in world.promotions.statuses[tip]] == ["pending"]
    assert first(found).outcome == "opened"


def test_an_auto_merge_that_reads_back_none_fails_the_run(world: World) -> None:
    world.promotions.reads_back = None
    world.promotions.auto_merge = lambda pull_request: None  # type: ignore[method-assign]

    found = world.run()

    assert len(found.problems) == 1


def test_the_head_oid_of_a_moved_branch_is_the_commit_just_written(world: World) -> None:
    """The host may still show a pull request's old head for a moment after its branch moved:
    auto-merge is enabled on the commit the loop wrote, which is what ``expectedHeadOid`` names."""
    world.run()
    fake = world.promotions
    world.advance("docs: the readme again", {"README.md": b"readme 3"})
    stale = fake.open[BRANCH]
    fake.get_pull_request_status = lambda number: stale  # type: ignore[method-assign]

    found = world.run()

    assert first(found).outcome == "recomputed" and found.problems == ()


# --- 8. what the code host holds --------------------------------------------------


def test_a_merge_queue_blocks_every_pair(tmp_path: Path) -> None:
    world = build(tmp_path, IDENTITY_POLICY, rule=rules(queue=True, gora=GORA_APP))

    found = world.run()

    assert [(p.outcome, p.reason) for p in found.pairs[:1]] == [("blocked", loop.MERGE_QUEUE)]
    assert world.promotions.writes == []
    assert world.poster.posted == []


def test_a_rejection_of_the_artifact_blocks_it(world: World) -> None:
    rejection = (
        b"apiVersion: gora.tools/v1alpha1\nkind: Rejection\nmetadata:\n  artifact: api\n"
        b"  version: 0.1.0\nspec:\n  digest: " + DIGEST1.encode() + b"\n  reason: broken\n"
        b"writtenBy: 0.5.0\n"
    )
    world.advance("reject(api): 0.1.0 broken", {"rejections/api/0.1.0.yaml": rejection})

    found = world.run()

    assert (first(found).outcome, first(found).reason) == ("blocked", loop.REJECTED)
    assert world.promotions.writes == []


def test_the_rules_of_main_are_read_once_for_every_pair(world: World) -> None:
    world.run()

    assert [c for c in world.promotions.calls if c.startswith("branch_rules")] == [
        "branch_rules main"
    ]


def test_an_artifact_of_another_repository_is_blocked_by_name(tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    world = build(other, IDENTITY_POLICY)
    declaration = (
        b"apiVersion: gora.tools/v1alpha1\nkind: Artifact\nmetadata:\n  name: web\nspec:\n"
        b"  image: ghcr.io/acme/web\n  source:\n    repository: github.com/acme/web\n"
        b'    tagPrefix: "web/"\n    inputs: ["src/**"]\n  builders: [cally-ci]\n'
        b"  initialVersion: 0.1.0-rc\n  stable: false\n"
    )
    world.advance("feat: declare web", {"artifacts/web/artifact.yaml": declaration})

    found = world.run()

    web = next(p for p in found.pairs if p.artifact == "web" and p.stage == "dev")
    assert (web.outcome, web.reason) == ("blocked", SEPARATE_SHAPE)
    assert next(p for p in found.pairs if p.artifact == "api").outcome == "opened"


# --- 9. a dry run and Slack -------------------------------------------------------


def test_a_dry_run_writes_nothing_and_says_what_it_would_do(world: World) -> None:
    found = world.run(dry_run=True)

    assert (first(found).outcome, first(found).version) == ("opened", "0.1.0-rc")
    assert first(found).pull_request is None
    assert world.promotions.writes == []
    assert world.poster.posted == []
    assert world.audit.events == []


def test_a_dry_run_of_an_open_promotion_that_main_moved_past_says_recomputed(world: World) -> None:
    world.run()
    world.advance("docs: the readme again", {"README.md": b"readme 3"})
    before = len(world.promotions.calls)

    found = world.run(dry_run=True)

    assert first(found).outcome == "recomputed"
    assert [c for c in world.promotions.calls[before:] if c.split(" ")[0] in WRITES] == []


def test_a_slack_failure_leaves_the_outcome_and_the_problems_unchanged(world: World) -> None:
    world.poster.error = SlackError("channel_not_found")

    found = world.run()

    assert first(found).outcome == "opened"
    assert found.problems == ()
    assert found.warnings == ("(slack notify failed: channel_not_found)",)
    assert found.posted == ()


def test_a_run_without_slack_posts_nothing_and_a_post_is_reported_by_its_channel(
    world: World,
) -> None:
    found = world.run(notifier=None)
    assert found.posted == ()
    other = build(world.history.root.parent / "again", IDENTITY_POLICY)
    assert other.run().posted == ("C1",)


def test_a_host_error_is_an_error_of_the_run(world: World) -> None:
    world.promotions.fails["enable_auto_merge"] = GitHubError("POST /graphql failed: 502")

    with pytest.raises(GitHubError, match="502"):
        world.run()


# --- 10. the merge check ----------------------------------------------------------


def test_a_merged_promotion_with_gora_s_exact_trailers_is_a_promotion_and_is_posted(
    world: World,
) -> None:
    merged = world.merge()

    found = world.run(head=merged)

    assert found.merged is not None
    assert (found.merged.commit, found.merged.outcome) == (merged, "promotion")
    assert [(p.stage, p.artifact, p.version, p.digest) for p in found.merged.promotions] == [
        ("dev", "api", "0.1.0-rc", DIGEST1)
    ]
    assert found.problems == ()
    ((_, notification),) = world.poster.posted
    assert notification.plain() == ("Promoted 0.1.0-rc to dev", f"Image: {IMAGE}@{DIGEST1}")
    (event,) = [e for e in world.audit.events if e["action"] == "merge_check"]
    assert event["details"]["outcome"] == "promotion"
    assert event["details"]["version"] == "0.1.0-rc"


def promotion_commit(
    world: World,
    *,
    message: str | None = None,
    state: dict[str, bytes] | None = None,
) -> str:
    each = Promotion("dev", "api", "0.1.0-rc", DIGEST1)
    text = (
        message
        if message is not None
        else (
            f"{promotion.squash_headline('dev', 'api', '0.1.0-rc', 1)}\n\n{promotion.trailer(each)}"
        )
    )
    put = (
        state
        if state is not None
        else {"state/dev/api.yaml": world.state_text("0.1.0-rc", DIGEST1).encode()}
    )
    return world.advance(text, put)


@pytest.mark.parametrize(
    ("what", "make"),
    [
        (
            "a body that carries more than the trailers",
            lambda w: promotion_commit(
                w,
                message="promote(dev): api 0.1.0-rc (#1)\n\nA change log line\n\n"
                f"Gora-promotion: dev api 0.1.0-rc {DIGEST1}",
            ),
        ),
        (
            "a subject that is not the squash subject",
            lambda w: promotion_commit(
                w, message=f"feat: sneak in\n\nGora-promotion: dev api 0.1.0-rc {DIGEST1}"
            ),
        ),
        (
            "a state file that names another digest",
            lambda w: promotion_commit(
                w, state={"state/dev/api.yaml": w.state_text("0.1.0-rc", DIGEST2).encode()}
            ),
        ),
        (
            "a state file that names another version",
            lambda w: promotion_commit(
                w, state={"state/dev/api.yaml": w.state_text("0.2.0-rc", DIGEST1).encode()}
            ),
        ),
        (
            "another file changed besides the state file",
            lambda w: promotion_commit(
                w,
                state={
                    "state/dev/api.yaml": w.state_text("0.1.0-rc", DIGEST1).encode(),
                    "README.md": b"smuggled",
                },
            ),
        ),
        (
            "a trailer whose state file is not changed",
            lambda w: promotion_commit(w, state={"README.md": b"nothing"}),
        ),
        (
            "a malformed trailer",
            lambda w: promotion_commit(
                w,
                message="promote(dev): api 0.1.0-rc (#1)\n\nGora-promotion: dev api",
                state={"state/dev/api.yaml": w.state_text("0.1.0-rc", DIGEST1).encode()},
            ),
        ),
    ],
)
def test_a_merged_promotion_without_gora_s_exact_trailers_fails_the_run(
    world: World, what: str, make: Callable[[World], str]
) -> None:
    merged = make(world)

    found = world.run(head=merged)

    assert found.merged is not None and found.merged.outcome == "refused", what
    assert found.problems, what
    assert all(problem.startswith(merged) for problem in found.problems)
    # Nothing is announced as promoted.
    assert not [n for _, n in world.poster.posted if n.plain()[0].startswith("Promoted")]
    (event,) = [e for e in world.audit.events if e["action"] == "merge_check"]
    assert event["details"]["outcome"] == "refused"
    # The pass still ran: the problem is raised after it.
    assert len(found.pairs) == 4


def test_a_trailer_in_any_case_is_read_as_one(world: World) -> None:
    each = Promotion("dev", "api", "0.1.0-rc", DIGEST1)
    message = f"{promotion.squash_headline('dev', 'api', '0.1.0-rc', 1)}\n\n"
    message += promotion.trailer(each).replace("Gora-promotion", "GORA-PROMOTION")
    merged = promotion_commit(world, message=message)

    found = world.run(head=merged)

    assert found.merged is not None
    # Read, so it is checked: GORA writes the key in Git's style, and the body is not exactly its
    # trailer, so the commit is refused.
    assert found.merged.outcome == "refused"


def test_a_state_change_without_a_trailer_fails_the_run(world: World) -> None:
    """L16: ``state/`` and ``rejections/`` change only through a GORA pull request."""
    for path, data in (("state/dev/api.yaml", world.state_text("0.1.0-rc", DIGEST1).encode()),):
        changed = world.advance("fix: change the state by hand", {path: data})

        found = world.run(head=changed)

        assert found.merged is not None and found.merged.outcome == "refused"
        assert found.problems == (f"{changed}: {loop.OUTSIDE_GORA}",)
        (event,) = [e for e in world.audit.events if e["action"] == "merge_check"][-1:]
        assert event["details"]["outcome"] == "refused"


def test_a_commit_that_changes_no_state_is_no_promotion_and_no_problem(world: World) -> None:
    changed = world.advance("docs: the readme", {"README.md": b"readme 5"})

    found = world.run(head=changed)

    assert found.merged is not None and found.merged.outcome == "none"
    assert found.problems == ()
    assert [e for e in world.audit.events if e["action"] == "merge_check"] == []


def test_the_merge_check_posts_nothing_on_a_dry_run(world: World) -> None:
    merged = world.merge()

    found = world.run(head=merged, dry_run=True)

    assert found.merged is not None and found.merged.outcome == "promotion"
    assert world.poster.posted == []


def test_a_head_that_is_not_a_commit_name_is_the_caller_s_error(world: World) -> None:
    with pytest.raises(ValueError, match="head must be a git object name"):
        world.run(head="main")

    assert world.host.calls == []


def test_a_version_that_is_not_a_version_is_the_caller_s_error(world: World) -> None:
    with pytest.raises(ValueError, match="written by"):
        world.run(written_by="not set")

    assert world.host.calls == []


# --- 11. one version at a time: the holding -------------------------------------------------------
#
# The test policy lists two verifications for ``dev``: ``deploy``, reported by
# ``app/argocd-notifications``, and ``integration``, by ``app/cally-ci``. A status counts when it
# is on the commit that set the entry, with the context ``dev/api/<name>`` and the login
# ``<slug>[bot]`` of its reporter; ``FakePromotions.report`` and ``finish`` make them.


def holding_events(world: World) -> list[dict[str, Any]]:
    return [e["details"] for e in world.audit.events if e["action"] == "holding"]


def holds_unfinished(world: World, *, newer: bool = True) -> str:
    """The stage holds ``0.1.0-rc``, set by a commit no reporter has reported on; a newer eligible
    candidate is registered unless ``newer`` says not. Returns the setting commit."""
    setting = world.merge(finished=False)
    if newer:
        world.add_candidate("0.2.0-rc", 5, DIGEST2)
    return setting


def test_a_holding_that_has_not_finished_opens_nothing(
    world: World, evidence: StubEvidence
) -> None:
    setting = holds_unfinished(world)

    found = world.run()

    pair = first(found)
    assert (pair.stage, pair.artifact, pair.outcome) == ("dev", "api", "verifying")
    assert pair.reason == (
        "the version dev holds, 0.1.0-rc, has not finished its verifications: "
        "deploy none, integration none"
    )
    assert (pair.version, pair.digest, pair.pull_request, pair.commit) == (None, None, None, None)
    assert found.problems == () and found.warnings == ()
    assert [(p.stage, p.outcome) for p in found.pairs[1:]] == [
        ("qa", "not-built"),
        ("staging", "not-built"),
        ("prod", "not-built"),
    ]
    # Nothing is written, nothing announced, and nothing read of any candidate: the tags are
    # listed (which decides ``in-sync``) and none is read by name; no evidence is checked.
    fake = world.promotions
    assert fake.writes == [] and world.poster.posted == []
    assert [call for call in world.host.calls if call.startswith("tag ")] == []
    assert [call for call in world.host.calls if call.startswith("tag_names")] != []
    assert evidence.calls == []
    # What was read: whether a pull request is open, and the statuses of the setting commit once.
    assert [c for c in fake.calls if c.startswith("commit_statuses")] == [
        f"commit_statuses {setting} complete"
    ]
    assert "closed_pull_request" not in " ".join(fake.calls)
    # The same run, once the holding finishes, opens the newer candidate.
    fake.finish(setting)
    again = first(world.run())
    assert (again.outcome, again.version) == ("opened", "0.2.0-rc")


def test_a_dry_run_of_a_holding_that_has_not_finished_is_verifying_and_journalled(
    world: World,
) -> None:
    holds_unfinished(world)

    found = world.run(dry_run=True)

    assert first(found).outcome == "verifying"
    assert world.promotions.writes == []
    assert len(holding_events(world)) == 1


def test_one_red_verification_finishes_the_holding(world: World) -> None:
    setting = holds_unfinished(world)
    world.promotions.report(setting, "integration", "failure")  # and ``deploy``: no status

    found = world.run()

    pair = first(found)
    assert (pair.outcome, pair.version, pair.digest) == ("opened", "0.2.0-rc", DIGEST2)
    (event,) = holding_events(world)
    assert (event["finished"], event["verified"]) == (True, False)


@pytest.mark.parametrize("states", [("failure", "success"), ("success", "failure")])
def test_a_red_status_beside_a_newer_green_one_is_red(
    world: World, states: tuple[str, str]
) -> None:
    """Whichever the host lists first: the union is red over green, and no order or time is read."""
    setting = holds_unfinished(world)
    fake = world.promotions
    fake.report(setting, "deploy", "success")
    for state in states:  # each one listed before the one before it
        fake.report(setting, "integration", state)

    found = world.run(dry_run=True)

    assert first(found).outcome == "opened"
    (event,) = holding_events(world)
    assert event["results"] == [
        {"verification": "deploy", "result": "green"},
        {"verification": "integration", "result": "red"},
    ]
    assert (event["finished"], event["verified"]) == (True, False)


def test_a_status_from_another_creator_is_not_counted(world: World) -> None:
    setting = holds_unfinished(world)
    fake = world.promotions
    fake.report(setting, "deploy", "success")
    # A person's, the App's own name, another App's, and a status with no creator: none is the
    # reporter's, whatever its state. Not green, and a red from one of them finishes nothing.
    for creator in ("octocat", "cally-ci", "other-ci[bot]"):
        fake.report(setting, "integration", "success", creator=creator)
        fake.report(setting, "integration", "failure", creator=creator)
    fake.statuses[setting].insert(0, Status(context="dev/api/integration", state="failure"))

    found = world.run()

    assert first(found).outcome == "verifying"
    assert first(found).reason is not None
    assert first(found).reason.endswith("deploy green, integration none")
    (event,) = holding_events(world)
    assert (event["finished"], event["verified"]) == (False, False)
    # The reporter's own, once it reports, counts.
    fake.report(setting, "integration", "success")
    assert first(world.run(dry_run=True)).outcome == "opened"


def test_a_status_of_another_context_is_not_counted(world: World) -> None:
    setting = holds_unfinished(world)
    fake = world.promotions
    fake.finish(setting)
    # Reported on the right commit by the right reporters, but for another stage, artifact or
    # name: they are no result of this holding.
    fake.statuses[setting] = [
        Status(context=s.context.replace("dev/api/", "qa/api/"), state=s.state, creator=s.creator)
        for s in fake.statuses[setting]
    ]

    assert first(world.run()).outcome == "verifying"
    fake.statuses[setting] = [
        Status(context=s.context.replace("qa/api/", "dev/web/"), state=s.state, creator=s.creator)
        for s in fake.statuses[setting]
    ]
    assert first(world.run()).outcome == "verifying"


def test_a_status_on_a_commit_before_the_setting_commit_is_not_counted(
    world: World,
) -> None:
    # The verifications reported on earlier commits of ``main``, the one before the setting
    # commit among them.
    world.promotions.finish(world.c[3])
    world.promotions.finish(world.c[7])
    setting = holds_unfinished(world)

    found = world.run()

    assert first(found).outcome == "verifying"
    assert [c for c in world.promotions.calls if c.startswith("commit_statuses")] == [
        f"commit_statuses {setting} complete"
    ]


def test_a_status_on_a_later_commit_is_not_counted(world: World) -> None:
    setting = holds_unfinished(world)
    later = world.advance("docs: the readme again", {"README.md": b"readme 3"})
    world.promotions.finish(later)  # the entry is unchanged on it, and it is the head

    found = world.run()

    assert first(found).outcome == "verifying"
    assert [c for c in world.promotions.calls if c.startswith("commit_statuses")] == [
        f"commit_statuses {setting} complete"
    ]


def test_the_setting_commit_is_the_last_commit_that_changed_the_file(world: World) -> None:
    first_setting = holds_unfinished(world)
    # A later commit rewrites the file with an equal ``spec`` (only ``writtenBy`` differs): a new
    # setting commit, which carries no ``Gora-promotion`` trailer, and nothing here checks that.
    text = promotion.state_file(
        Promotion("dev", "api", "0.1.0-rc", DIGEST1),
        image=IMAGE,
        source_commit=world.c[3],
        vsa=summary_service.vsa_digest(world.payload(DIGEST1)),
        policy=policy_digest_at(world.history, world.host.head),
        time=NOW,
        written_by="0.5.1",
    )
    assert text != world.state_text("0.1.0-rc", DIGEST1)
    rewritten = world.advance("chore: rewrite the entry", {"state/dev/api.yaml": text.encode()})
    world.advance("docs: the readme again", {"README.md": b"readme 3"})
    fake = world.promotions

    fake.finish(first_setting)  # the commit before it: not counted
    assert first(world.run()).outcome == "verifying"
    assert fake.writes == []

    fake.finish(rewritten)  # on it: counted
    assert first(world.run()).outcome == "opened"
    assert holding_events(world)[-1]["commit"] == rewritten


def test_the_policy_at_the_setting_commit_names_the_verifications(
    world: World, tmp_path: Path
) -> None:
    setting = world.merge(finished=False)
    # After the setting commit the policy lists one more verification and names another reporter
    # for ``integration``: neither is what the holding was set under.
    changed = (
        IDENTITY_POLICY.replace(
            b"verify: [deploy, integration]", b"verify: [deploy, integration, contract]"
        )
        .replace(b"integration: app/cally-ci", b"integration: app/other-ci")
        .replace(b"branchAgeDays: 30", b"branchAgeDays: 32")
    )
    assert changed != IDENTITY_POLICY
    world.advance("chore: change the policy", {"release-policy.yaml": changed})
    world.add_candidate("0.2.0-rc", 5, DIGEST2)
    world.promotions.finish(setting)  # ``deploy`` and ``integration``, as the policy at the setting
    # commit names them: ``contract`` is not required, and ``integration`` is cally-ci's

    found = world.run(dry_run=True)

    assert (first(found).outcome, first(found).version) == ("opened", "0.2.0-rc")
    (event,) = holding_events(world)
    assert [r["verification"] for r in event["results"]] == ["deploy", "integration"]
    assert event["commit"] == setting

    # The reporter the head names is not the one counted: its status on the setting commit does
    # not finish a holding that was set under another.
    other = build(tmp_path / "again", IDENTITY_POLICY)
    again = other.merge(finished=False)
    other.advance("chore: change the policy", {"release-policy.yaml": changed})
    other.add_candidate("0.2.0-rc", 5, DIGEST2)
    other.promotions.report(again, "deploy", "success")
    other.promotions.report(again, "integration", "success", creator="other-ci[bot]")
    assert first(other.run(dry_run=True)).outcome == "verifying"


def test_a_setting_commit_whose_release_files_do_not_read_blocks_the_pair(world: World) -> None:
    timeline = world.history.timeline
    state = {"state/dev/api.yaml": world.state_text("0.1.0-rc", DIGEST1).encode()}
    # The commit that set the entry also broke the policy; the next one restored it.
    broken = timeline.commit(
        "promote: break the policy", {**state, "release-policy.yaml": b"x: 1\n"}
    )
    world.promotions.finish(broken)
    fixed = timeline.commit("chore: restore the policy", {"release-policy.yaml": IDENTITY_POLICY})
    world.host.head = fixed
    world.promotions.move_main(fixed)
    world.add_candidate("0.2.0-rc", 5, DIGEST2)

    found = world.run()

    assert (first(found).outcome, first(found).reason) == ("blocked", loop.SETTING_TREE_UNREADABLE)
    assert world.promotions.writes == []
    assert holding_events(world) == []


def test_a_setting_commit_that_does_not_declare_the_artifact_blocks_the_pair(world: World) -> None:
    timeline = world.history.timeline
    state = {"state/dev/api.yaml": world.state_text("0.1.0-rc", DIGEST1).encode()}
    gone = timeline.commit("promote: no declaration", state, drop=("artifacts/api/artifact.yaml",))
    world.promotions.finish(gone)
    declared = timeline.commit(
        "feat: declare api", {"artifacts/api/artifact.yaml": declaration("api")}
    )
    world.host.head = declared
    world.promotions.move_main(declared)
    world.add_candidate("0.2.0-rc", 5, DIGEST2)

    found = world.run()

    assert (first(found).outcome, first(found).reason) == (
        "blocked",
        loop.NOT_DECLARED_AT_SETTING,
    )
    assert world.promotions.writes == []


def test_a_stage_that_holds_nothing_is_finished_and_reads_no_statuses(world: World) -> None:
    found = world.run()

    assert first(found).outcome == "opened"
    assert [c for c in world.promotions.calls if c.startswith("commit_statuses")] == []
    assert holding_events(world) == []


def test_an_open_promotion_is_kept_while_the_holding_is_verifying(world: World) -> None:
    world.add_candidate("0.2.0-rc", 5, DIGEST2)
    opened = first(world.run())
    assert (opened.outcome, opened.version) == ("opened", "0.2.0-rc")
    # A person asked for the older one meanwhile: the stage now holds 0.1.0-rc, set by a commit
    # nothing has reported on. The open pull request stays as it is handled today: its holding is
    # not read, and it is brought to the new head of ``main``.
    world.merge(finished=False)
    fake = world.promotions
    before = len(fake.calls)

    found = world.run()

    pair = first(found)
    assert (pair.outcome, pair.version, pair.digest) == ("recomputed", "0.2.0-rc", DIGEST2)
    assert pair.pull_request is not None and pair.pull_request.number == 1
    assert [c for c in fake.calls[before:] if c.startswith("commit_statuses")] == []
    assert holding_events(world) == []


def test_an_approval_stage_whose_holding_has_not_finished_is_verifying(
    approval: World, evidence: StubEvidence
) -> None:
    approval.merge(finished=False)
    approval.add_candidate("0.2.0-rc", 5, DIGEST2)
    fake = approval.promotions
    # The approval guard is unmet too: GORA's App is unknown and the host requires no status.
    fake.branch_rules_held = rules(gora=None)

    found = approval.run(app_id=None)

    pair = first(found)
    assert (pair.outcome, pair.version) == ("verifying", None)
    assert pair.reason is not None and pair.reason.endswith("deploy none, integration none")
    assert fake.writes == []
    assert [call for call in approval.host.calls if call.startswith("tag ")] == []
    assert evidence.calls == []
    assert len(holding_events(approval)) == 1


def test_an_approval_stage_whose_holding_has_finished_reaches_the_guard(approval: World) -> None:
    approval.merge(finished=True)
    approval.add_candidate("0.2.0-rc", 5, DIGEST2)
    approval.promotions.branch_rules_held = rules(gora=None)

    found = approval.run()

    assert (first(found).outcome, first(found).reason) == ("blocked", loop.NO_REQUIRED_STATUS)


def test_each_holding_read_is_journalled(world: World) -> None:
    setting = holds_unfinished(world)
    fake = world.promotions
    fake.report(setting, "deploy", "success")
    fake.report(setting, "integration", "pending")

    world.run(dry_run=True)

    (event,) = [e for e in world.audit.events if e["action"] == "holding"]
    assert event["details"] == {
        "stage": "dev",
        "artifact": "api",
        "version": "0.1.0-rc",
        "commit": setting,
        "results": [
            {"verification": "deploy", "result": "green"},
            {"verification": "integration", "result": "neither"},
        ],
        "finished": False,
        "verified": False,
    }
    assert [c for c in fake.calls if c.startswith("commit_statuses")] == [
        f"commit_statuses {setting} complete"
    ]
    # One event for each read: a second run reads again, and a run that opens one holds its own.
    fake.report(setting, "integration", "success")
    world.run()
    events = holding_events(world)
    assert [(e["finished"], e["verified"]) for e in events] == [(False, False), (True, True)]
