"""``gora.domain.release.holding``: whether the version a stage holds has finished its
verifications, from the statuses of its setting commit (ADR-024 section 3).

Pure: statuses in, an answer out. Each test is a rule of the module, and the union is shown for
every order of the statuses, since the answer must not depend on it.
"""

import itertools

import pytest

from gora.domain.release import holding
from gora.domain.release.holding import CommitStatus, Holding

REPORTERS = {"deploy": "app/argocd-notifications", "smoke": "app/cally-ci"}
VERIFY = ("deploy", "smoke")
DEPLOY = "argocd-notifications[bot]"
SMOKE = "cally-ci[bot]"


def deploy(state: str, creator: str | None = DEPLOY) -> CommitStatus:
    return CommitStatus("dev/api/deploy", state, creator)


def smoke(state: str, creator: str | None = SMOKE) -> CommitStatus:
    return CommitStatus("dev/api/smoke", state, creator)


def read(*statuses: CommitStatus, verify: tuple[str, ...] = VERIFY) -> Holding:
    return holding.read(
        stage="dev", artifact="api", verify=verify, reporters=REPORTERS, statuses=statuses
    )


def results(found: Holding) -> dict[str, str]:
    return dict(found.results)


# --- the counting rule -------------------------------------------------------------------------


def test_a_status_counts_for_the_exact_context_and_the_reporter_s_bot_login() -> None:
    found = read(deploy("success"), smoke("success"))

    assert results(found) == {"deploy": "green", "smoke": "green"}
    assert (found.finished, found.verified) == (True, True)


@pytest.mark.parametrize(
    "other",
    [
        CommitStatus("dev/api/smoke", "success", "octocat"),
        CommitStatus("dev/api/smoke", "success", "cally-ci"),  # the App's name, not its bot's
        CommitStatus("dev/api/smoke", "success", "CALLY-CI[bot]"),
        CommitStatus("dev/api/smoke", "success", "cally-ci[bot] "),
        CommitStatus("dev/api/smoke", "success", "other-ci[bot]"),
        CommitStatus("dev/api/smoke", "success", None),
        CommitStatus("qa/api/smoke", "success", SMOKE),
        CommitStatus("dev/other/smoke", "success", SMOKE),
        CommitStatus("dev/api/smoke ", "success", SMOKE),
        CommitStatus("dev/api/smoke/more", "success", SMOKE),
        CommitStatus("dev/api/Smoke", "success", SMOKE),
        CommitStatus("dev/api/e2e", "success", SMOKE),
        CommitStatus("gora", "success", SMOKE),
    ],
)
def test_a_status_that_is_not_the_reporter_s_for_the_context_is_not_counted(
    other: CommitStatus,
) -> None:
    found = read(deploy("success"), other)

    assert results(found) == {"deploy": "green", "smoke": "neither"}
    assert (found.finished, found.verified) == (False, False)


def test_the_creator_of_a_reporter_is_its_slug_and_bot() -> None:
    assert holding.creator_of("app/gora-verify") == "gora-verify[bot]"
    # A reporter that is no App is no creator the host names: nothing is counted for it.
    assert holding.creator_of("team/qa") is None
    assert holding.creator_of("app/") is None
    only = holding.read(
        stage="dev",
        artifact="api",
        verify=("smoke",),
        reporters={"smoke": "team/qa"},
        statuses=[smoke("success", "team/qa")],
    )
    assert results(only) == {"smoke": "neither"}
    unnamed = holding.read(
        stage="dev", artifact="api", verify=("smoke",), reporters={}, statuses=[smoke("success")]
    )
    assert results(unnamed) == {"smoke": "neither"}


# --- the union ---------------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["failure", "error"])
def test_failure_and_error_are_red(state: str) -> None:
    assert results(read(smoke(state))) == {"deploy": "neither", "smoke": "red"}


def test_a_red_beside_a_green_is_red_in_every_order() -> None:
    both = [smoke("success"), smoke("failure"), smoke("pending")]
    for order in itertools.permutations(both):
        found = read(deploy("success"), *order)
        assert results(found)["smoke"] == "red"
        assert (found.finished, found.verified) == (True, False)


def test_a_pending_status_adds_nothing_beside_a_green_or_alone() -> None:
    assert results(read(smoke("pending"), smoke("success")))["smoke"] == "green"
    assert results(read(smoke("success"), smoke("pending")))["smoke"] == "green"
    assert results(read(smoke("pending")))["smoke"] == "neither"
    assert results(read())["smoke"] == "neither"


def test_a_state_the_host_does_not_define_is_neither() -> None:
    assert results(read(smoke("passed")))["smoke"] == "neither"


# --- finished and verified ---------------------------------------------------------------------


def test_one_red_finishes_the_holding_whatever_the_others_are() -> None:
    for other in ([], [deploy("pending")], [deploy("success")]):
        found = read(smoke("failure"), *other)
        assert (found.finished, found.verified) == (True, False)


def test_every_result_green_finishes_and_verifies_the_holding() -> None:
    found = read(smoke("success"), deploy("success"))

    assert (found.finished, found.verified) == (True, True)


def test_one_green_and_one_absent_has_not_finished() -> None:
    for statuses in (
        [smoke("success")],
        [deploy("success")],
        [smoke("success"), deploy("pending")],
    ):
        found = read(*statuses)
        assert (found.finished, found.verified) == (False, False)


def test_a_holding_nothing_was_asked_of_has_not_finished() -> None:
    found = read(smoke("success"), verify=())

    assert found.results == ()
    assert (found.finished, found.verified) == (False, False)


def test_finished_stays_true_as_statuses_are_added() -> None:
    every = [
        deploy("success"),
        deploy("pending"),
        deploy("failure"),
        smoke("success"),
        smoke("pending"),
        smoke("error"),
        CommitStatus("dev/api/smoke", "success", "octocat"),
        CommitStatus("qa/api/smoke", "failure", SMOKE),
    ]
    for size in range(len(every) + 1):
        for chosen in itertools.combinations(every, size):
            before = read(*chosen)
            if not before.finished:
                continue
            for extra in every:
                after = read(*chosen, extra)
                assert after.finished
                # a red stays red, a green stays green or turns red, and only a result that is
                # neither yet can become either
                for (name, was), (_, now) in zip(before.results, after.results, strict=True):
                    assert was == "neither" or now == was or (was == "green" and now == "red"), name


def test_the_answer_names_each_verification_in_the_policy_s_order() -> None:
    found = read(smoke("failure"), deploy("pending"))

    assert found.results == (("deploy", "neither"), ("smoke", "red"))
    assert found.describe() == "deploy none, smoke red"
    assert read(deploy("success"), smoke("success"), verify=("smoke", "deploy")).results == (
        ("smoke", "green"),
        ("deploy", "green"),
    )
