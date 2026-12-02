"""A promotion's names: its branch, its title, its body, its trailer and the state file it writes
(ADR-023 section 6, ADR-024 section 8, ADR-026 sections 6 and 8; L14, L16).

Pure: no I/O. The stage loop (``gora.services.reconcile``) decides what to promote; this module
says how a promotion is written and how it is read back, so the pull request GORA opens and the
commit that lands on ``main`` are checked against one definition.

- ``branch``. ``gora/promote/<stage>/<artifact>``: one key holds at most one open pull request
  (L14).
- ``title``. ``promote(<stage>): <artifact> <version>``, a Conventional Commit whose type is
  ``promote`` (ADR-024 section 8). ``squash_headline`` adds the number of the pull request, as the
  host's squash does: ``promote(<stage>): <artifact> <version> (#<number>)``.
- ``trailer``. ``Gora-promotion: <stage> <artifact> <version> <digest>``, one line for each
  artifact. GORA writes the key in Git's style and reads it in any case, as ``tags.recorded``
  reads ``Gora-candidate``. ``read`` returns the promotions a message's last paragraph names, and
  refuses a line whose key is the trailer's and whose fields are not.
- ``body``. What the pull request is described by: one line naming the artifact, the version, the
  digest and the stage, a blank line and the trailer. It is at most ``MAX_BODY`` bytes, the limit
  ``scripts/gate/pr-body.sh`` holds. ``squash_body`` is what the squash commit's body is: the
  trailer alone, set when auto-merge is enabled, so nothing else enters ``main``.
- ``state_file``. The StageState of ADR-026 section 6, written canonically.

A caller's error, a value outside its grammar, is a ``ValueError`` whose message is value-free.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from gora.domain.release.identifiers import (
    DIGEST,
    IMAGE,
    NAME,
    SOURCE_COMMIT,
    STAGE,
    VERSION,
    Grammar,
)
from gora.domain.release_repository import canonical, v1alpha1

BRANCH_PREFIX = "gora/promote/"
TRAILER = "Gora-promotion"
# The commit status GORA posts on a promotion's head (ADR-023 section 8).
STATUS_CONTEXT = "gora"
# The limit scripts/gate/pr-body.sh holds a pull request's body to.
MAX_BODY = 4096

NOT_A_TRAILER = "a Gora-promotion trailer holds a stage, an artifact, a version and a digest"
NOT_A_SUBJECT = "the subject is promote(STAGE): ARTIFACT VERSION (#NUMBER)"
NUMBER = "the number of a pull request is a positive integer"


class TrailerError(ValueError):
    """A line whose key is ``Gora-promotion`` and whose fields are not a promotion's."""


@dataclass(frozen=True)
class Promotion:
    """What a promotion trailer names: the entry it sets."""

    stage: str
    artifact: str
    version: str
    digest: str

    def __post_init__(self) -> None:
        for grammar, what, value in (
            (STAGE, "stage", self.stage),
            (NAME, "artifact", self.artifact),
            (VERSION, "version", self.version),
            (DIGEST, "digest", self.digest),
        ):
            _check(grammar, what, value)

    @property
    def path(self) -> str:
        """The state file the promotion writes (ADR-026 section 2)."""
        return state_path(self.stage, self.artifact)


def state_path(stage: str, artifact: str) -> str:
    _check(STAGE, "stage", stage)
    _check(NAME, "artifact", artifact)
    return f"state/{stage}/{artifact}.yaml"


def branch(stage: str, artifact: str) -> str:
    """The branch of the promotion of ``artifact`` into ``stage`` (ADR-023 section 6)."""
    _check(STAGE, "stage", stage)
    _check(NAME, "artifact", artifact)
    return f"{BRANCH_PREFIX}{stage}/{artifact}"


def title(stage: str, artifact: str, version: str) -> str:
    """The title of the pull request, and the subject of its commit (ADR-024 section 8)."""
    _check(STAGE, "stage", stage)
    _check(NAME, "artifact", artifact)
    _check(VERSION, "version", version)
    return f"promote({stage}): {artifact} {version}"


def squash_headline(stage: str, artifact: str, version: str, number: int) -> str:
    """The subject of the squash commit: the title and the number of the pull request."""
    if type(number) is not int or number < 1:
        raise ValueError(NUMBER)
    return f"{title(stage, artifact, version)} (#{number})"


def trailer(promotion: Promotion) -> str:
    """The trailer line of ``promotion``, without a newline."""
    return (
        f"{TRAILER}: {promotion.stage} {promotion.artifact} {promotion.version} {promotion.digest}"
    )


def body(promotion: Promotion) -> str:
    """The body of the pull request: a line naming the promotion, a blank line, the trailer."""
    text = (
        f"Promote {promotion.artifact} {promotion.version} ({promotion.digest}) "
        f"into {promotion.stage}.\n\n{trailer(promotion)}"
    )
    if len(text.encode("utf-8")) > MAX_BODY:
        raise ValueError(f"the body is at most {MAX_BODY} bytes")
    return text


def squash_body(promotion: Promotion) -> str:
    """The body of the squash commit: GORA's trailer alone."""
    return trailer(promotion)


def read(message: str) -> tuple[Promotion, ...]:
    """The promotions the last paragraph of ``message`` names, in its order; none when it has no
    line whose key is ``Gora-promotion``, in any case. A line with that key and other fields than
    a promotion's is a ``TrailerError``."""
    paragraph = message.removesuffix("\n").split("\n\n")[-1]
    found: list[Promotion] = []
    for line in paragraph.split("\n"):
        key, separator, value = line.partition(": ")
        if not separator or key.lower() != TRAILER.lower():
            continue
        fields = value.split(" ")
        if len(fields) != 4:
            raise TrailerError(NOT_A_TRAILER)
        try:
            found.append(Promotion(*fields))
        except ValueError:
            raise TrailerError(NOT_A_TRAILER) from None
    return tuple(found)


def subject_number(subject: str, promotion: Promotion) -> int | None:
    """The number of the pull request in ``subject`` when it is the squash subject of
    ``promotion``, else None."""
    prefix = f"{title(promotion.stage, promotion.artifact, promotion.version)} (#"
    if not (subject.startswith(prefix) and subject.endswith(")")):
        return None
    digits = subject[len(prefix) : -1]
    if not digits.isascii() or not digits.isdigit() or digits.startswith("0"):
        return None
    return int(digits)


def squash_problems(message: str, promotions: tuple[Promotion, ...]) -> list[str]:
    """What is wrong with the message of a merged promotion: its subject is not the squash
    subject of the one promotion it names, or its body is not exactly the trailers. A list of
    constant reasons, empty when the message is GORA's."""
    problems: list[str] = []
    subject, _, rest = message.removesuffix("\n").partition("\n")
    if len(promotions) != 1:
        problems.append("the commit names more than one promotion, and a promotion is one entry")
    elif subject_number(subject, promotions[0]) is None:
        problems.append(NOT_A_SUBJECT)
    expected = "\n".join(trailer(promotion) for promotion in promotions)
    if rest != f"\n{expected}":
        problems.append("the body is not exactly GORA's trailers")
    return problems


def state_file(
    promotion: Promotion,
    *,
    image: str,
    source_commit: str,
    vsa: str,
    policy: str,
    time: datetime,
    written_by: str,
) -> str:
    """The StageState of ADR-026 section 6 that ``promotion`` writes, canonically.

    ``vsa`` is the digest of the verification summary that records the evidence check, ``policy``
    the policy digest of that check, ``time`` its time (aware; written in UTC with whole seconds).
    """
    _check(IMAGE, "image", image)
    _check(SOURCE_COMMIT, "source commit", source_commit)
    _check(DIGEST, "vsa", vsa)
    _check(DIGEST, "policy", policy)
    _check(VERSION, "written by", written_by)
    if time.tzinfo is None or time.utcoffset() is None:
        raise ValueError("time is aware of its zone")
    stamp = time.astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
    model = v1alpha1.StageState.model_validate(
        {
            "apiVersion": v1alpha1.API_VERSION,
            "kind": "StageState",
            "metadata": {"stage": promotion.stage, "artifact": promotion.artifact},
            "spec": {
                "image": image,
                "digest": promotion.digest,
                "version": promotion.version,
                "sourceCommit": source_commit,
                "evidence": {"vsa": vsa, "policy": policy, "result": "passed", "time": stamp},
            },
            "writtenBy": written_by,
        }
    )
    return canonical.dump(model.to_document(), modeline=v1alpha1.StageState.MODELINE)


def _check(grammar: Grammar, what: str, value: str) -> None:
    if not isinstance(value, str) or not grammar.is_valid(value):
        raise ValueError(f"{what} {grammar.rule}")
