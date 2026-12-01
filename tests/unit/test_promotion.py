"""A promotion's names: its branch, its title, its body, its trailer and its state file
(ADR-023 section 6, ADR-024 section 8, ADR-026 sections 6 and 8; ``gora.domain.release.promotion``).

Pure, so each is held on values: the exact strings GORA writes, the trailer read in any case as
Git reads a key, and the state file read back by the loader that reads every release file.
"""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from gora.domain.release import promotion
from gora.domain.release.promotion import Promotion, TrailerError
from gora.domain.release_repository import files, v1alpha1

DIGEST = "sha256:" + "ab" * 32
POLICY = "sha256:" + "cd" * 32
VSA = "sha256:" + "ef" * 32
COMMIT = "1f" * 20
IMAGE = "ghcr.io/gora-tools/gora"
NOW = datetime(2026, 12, 1, 12, 30, 45, tzinfo=UTC)
DEV = Promotion("dev", "gora", "0.5.0-rc", DIGEST)
TRAILER = f"Gora-promotion: dev gora 0.5.0-rc {DIGEST}"


def test_the_branch_is_the_key_of_the_pair() -> None:
    assert promotion.branch("dev", "gora") == "gora/promote/dev/gora"
    assert promotion.state_path("dev", "gora") == "state/dev/gora.yaml"
    assert DEV.path == "state/dev/gora.yaml"


def test_the_title_is_a_conventional_commit_of_type_promote() -> None:
    assert promotion.title("dev", "gora", "0.5.0-rc") == "promote(dev): gora 0.5.0-rc"
    assert (
        promotion.squash_headline("dev", "gora", "0.5.0-rc", 12)
        == "promote(dev): gora 0.5.0-rc (#12)"
    )


def test_the_trailer_is_one_line_with_its_four_fields() -> None:
    assert promotion.trailer(DEV) == TRAILER
    assert promotion.squash_body(DEV) == TRAILER


def test_the_body_names_the_promotion_above_its_trailer_and_fits_the_gate() -> None:
    text = promotion.body(DEV)

    assert text == f"Promote gora 0.5.0-rc ({DIGEST}) into dev.\n\n{TRAILER}"
    assert text.endswith(TRAILER)
    assert len(text.encode()) <= promotion.MAX_BODY == 4096


def test_the_longest_names_still_fit_the_limit_of_the_body() -> None:
    longest = Promotion("a" * 63, "b" * 63, "1.2.3-rc", DIGEST)

    assert len(promotion.body(longest).encode()) <= promotion.MAX_BODY


@pytest.mark.parametrize("key", ["Gora-promotion", "gora-promotion", "GORA-PROMOTION"])
def test_the_trailer_is_read_whatever_the_case_of_its_key(key: str) -> None:
    message = f"promote(dev): gora 0.5.0-rc (#12)\n\n{key}: dev gora 0.5.0-rc {DIGEST}\n"

    assert promotion.read(message) == (DEV,)


def test_a_message_reads_one_promotion_for_each_line_of_its_last_paragraph() -> None:
    other = Promotion("dev", "api", "1.0.0-rc", "sha256:" + "11" * 32)
    message = f"s\n\n{TRAILER}\n{promotion.trailer(other)}\n"

    assert promotion.read(message) == (DEV, other)


@pytest.mark.parametrize(
    "message",
    ["", "subject only\n", "subject\n\nbody\n", "subject\n\nSigned-off-by: someone\n"],
)
def test_a_message_without_the_key_names_no_promotion(message: str) -> None:
    assert promotion.read(message) == ()


def test_a_trailer_earlier_than_the_last_paragraph_is_not_read() -> None:
    assert promotion.read(f"s\n\n{TRAILER}\n\nclosing words\n") == ()


@pytest.mark.parametrize(
    "line",
    [
        "Gora-promotion: dev gora 0.5.0-rc",
        f"Gora-promotion: dev gora 0.5.0-rc {DIGEST} more",
        f"Gora-promotion: DEV gora 0.5.0-rc {DIGEST}",
        "Gora-promotion: dev gora 0.5.0-rc sha256:abc",
        f"Gora-promotion: dev gora latest {DIGEST}",
        f"Gora-promotion:  dev gora 0.5.0-rc {DIGEST}",
    ],
)
def test_a_line_with_the_key_and_other_fields_than_a_promotion_s_is_refused(line: str) -> None:
    with pytest.raises(TrailerError, match="a Gora-promotion trailer holds"):
        promotion.read(f"s\n\n{line}\n")


def test_the_number_of_the_squash_subject_is_read_back() -> None:
    assert promotion.subject_number("promote(dev): gora 0.5.0-rc (#12)", DEV) == 12
    for subject in (
        "promote(dev): gora 0.5.0-rc",
        "promote(dev): gora 0.5.0-rc (#0)",
        "promote(dev): gora 0.5.0-rc (#012)",
        "promote(dev): gora 0.5.0-rc (#1x)",
        "promote(staging): gora 0.5.0-rc (#12)",
        "promote(dev): gora 0.5.1-rc (#12)",
        "feat: gora (#12)",
    ):
        assert promotion.subject_number(subject, DEV) is None, subject


def test_a_squash_message_that_is_gora_s_has_no_problem() -> None:
    message = f"promote(dev): gora 0.5.0-rc (#12)\n\n{TRAILER}\n"

    assert promotion.squash_problems(message, promotion.read(message)) == []
    # A message that Git stored with no final newline reads the same.
    assert promotion.squash_problems(message.rstrip("\n"), (DEV,)) == []


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        (f"promote(dev): gora 0.5.0-rc\n\n{TRAILER}\n", promotion.NOT_A_SUBJECT),
        (f"promote(dev): gora 0.5.0-rc (#12)\n\nA change log\n\n{TRAILER}\n", "not exactly"),
        (f"promote(dev): gora 0.5.0-rc (#12)\n\n{TRAILER}\nand more\n", "not exactly"),
        (f"promote(dev): gora 0.5.0-rc (#12)\n{TRAILER}\n", "not exactly"),
        (f"promote(dev): gora 0.5.0-rc (#12)\n\n{TRAILER.lower()}\n", "not exactly"),
        (f"promote(dev): gora 0.5.0-rc (#12)\n\n{TRAILER}\n\n", "not exactly"),
    ],
)
def test_a_squash_message_that_carries_more_or_less_than_the_trailers_has_a_problem(
    message: str, reason: str
) -> None:
    problems = promotion.squash_problems(message, (DEV,))

    assert problems
    assert any(reason in problem for problem in problems)


def test_more_than_one_promotion_in_a_squash_commit_is_a_problem() -> None:
    other = Promotion("dev", "api", "1.0.0-rc", "sha256:" + "11" * 32)
    message = f"promote(dev): gora 0.5.0-rc (#12)\n\n{TRAILER}\n{promotion.trailer(other)}\n"

    problems = promotion.squash_problems(message, (DEV, other))

    assert problems == ["the commit names more than one promotion, and a promotion is one entry"]


def state(**changes: object) -> str:
    given: dict[str, object] = {
        "image": IMAGE,
        "source_commit": COMMIT,
        "vsa": VSA,
        "policy": POLICY,
        "time": NOW,
        "written_by": "0.5.0",
    }
    given.update(changes)
    return promotion.state_file(DEV, **given)  # type: ignore[arg-type]


def test_the_state_file_is_the_stage_state_of_adr_026_written_canonically() -> None:
    assert state() == (
        "# yaml-language-server: $schema=https://gora.tools/schemas/v1alpha1/stage-state.json\n"
        "apiVersion: gora.tools/v1alpha1\n"
        "kind: StageState\n"
        "metadata:\n"
        "  stage: dev\n"
        "  artifact: gora\n"
        "spec:\n"
        f"  image: {IMAGE}\n"
        f"  digest: {DIGEST}\n"
        "  version: 0.5.0-rc\n"
        f"  sourceCommit: {COMMIT}\n"
        "  evidence:\n"
        f"    vsa: {VSA}\n"
        f"    policy: {POLICY}\n"
        "    result: passed\n"
        '    time: "2026-12-01T12:30:45Z"\n'
        "writtenBy: 0.5.0\n"
    )


def test_the_loader_reads_the_state_file_back_as_the_model_it_was_made_from() -> None:
    found = files.parse("state/dev/gora.yaml", state().encode())

    model = found.model
    assert isinstance(model, v1alpha1.StageState)
    assert (model.metadata.stage, model.metadata.artifact) == ("dev", "gora")
    assert (model.spec.version, model.spec.digest) == ("0.5.0-rc", DIGEST)
    assert (model.spec.evidence.vsa, model.spec.evidence.policy) == (VSA, POLICY)


def test_the_same_content_is_the_same_bytes() -> None:
    assert state() == state()


def test_the_time_is_in_utc_with_whole_seconds_whatever_the_zone_it_is_given_in() -> None:
    later = datetime(2026, 12, 1, 14, 30, 45, 999999, tzinfo=timezone(timedelta(hours=2)))

    assert state(time=later) == state()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"time": datetime(2026, 12, 1)}, "aware of its zone"),
        ({"image": "Not An Image"}, "image must be"),
        ({"source_commit": "main"}, "source commit must be"),
        ({"vsa": "ef" * 32}, "vsa must be"),
        ({"policy": "sha256:abc"}, "policy must be"),
        ({"written_by": "not set"}, "written by must be"),
    ],
)
def test_a_value_outside_its_grammar_is_the_caller_s_error(
    changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        state(**changes)


@pytest.mark.parametrize(
    "call",
    [
        lambda: promotion.branch("Dev", "gora"),
        lambda: promotion.branch("dev", "gora/x"),
        lambda: promotion.title("dev", "gora", "latest"),
        lambda: promotion.squash_headline("dev", "gora", "0.5.0-rc", 0),
        lambda: promotion.squash_headline("dev", "gora", "0.5.0-rc", True),
        lambda: Promotion("dev", "gora", "0.5.0-rc", "sha256:abc"),
    ],
)
def test_a_name_outside_its_grammar_is_the_caller_s_error(call: object) -> None:
    with pytest.raises(ValueError):
        call()  # type: ignore[operator]
