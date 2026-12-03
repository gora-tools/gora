"""Whether the version a stage holds has finished its verifications (release-model sections 1 and 4;
ADR-024 sections 3 and 4, ADR-027 section 2).

Pure: no I/O. The stage loop (``gora.services.reconcile``) reads the statuses of the setting
commit, the policy at that commit and the reporters it names, and this module decides from them.

A status counts for the verification ``name`` only when its context is exactly
``<stage>/<artifact>/<name>`` and its creator's login is exactly ``<slug>[bot]`` for the reporter
``app/<slug>`` of the verification: the host names the creator of a status an App posted so, and
a person's login cannot hold brackets. The result of a verification is the union of its counted
statuses, red over green over neither: red when one of them is ``failure`` or ``error``, else
green when one is ``success``, else neither (``pending`` only, or none). No creation time, id or
order is read, so any set of statuses, in any order, gives one answer.

Finished: one result is red, or every result is green. Verified: every result is green. Finished,
once true for a set of statuses, stays true as statuses are added (a red stays red, and a green
stays green). The definition's "or it is rejected" is not read here: the stage loop blocks an
artifact with any rejection before it reads a holding.

A verification list that is empty is never finished: a policy lists at least one verification for
a stage, and a holding that nothing was asked of has not been checked.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

RED_STATES = frozenset({"failure", "error"})
GREEN_STATES = frozenset({"success"})
APP = "app/"
BOT = "[bot]"

Result = Literal["red", "green", "neither"]


@dataclass(frozen=True)
class CommitStatus:
    """A commit status as the holding reads it: its context, its state and the login that created
    it, or None when the host names no creator."""

    context: str
    state: str
    creator: str | None


@dataclass(frozen=True)
class Holding:
    """What the counted statuses say of a holding: the result of each verification, in the order
    the policy lists them, and whether it is finished and verified."""

    results: tuple[tuple[str, Result], ...]
    finished: bool
    verified: bool

    def describe(self) -> str:
        """Each verification and its result, for a reason: ``smoke none``, ``smoke red``."""
        return ", ".join(f"{name} {'none' if r == 'neither' else r}" for name, r in self.results)


def creator_of(reporter: str) -> str | None:
    """The login the host gives a status the App ``reporter`` (``app/<slug>``) posted, or None for
    a reporter that is no App."""
    if not reporter.startswith(APP) or len(reporter) == len(APP):
        return None
    return f"{reporter.removeprefix(APP)}{BOT}"


def read(
    *,
    stage: str,
    artifact: str,
    verify: Sequence[str],
    reporters: Mapping[str, str],
    statuses: Iterable[CommitStatus],
) -> Holding:
    """The holding of ``artifact`` in ``stage``: ``verify`` are the verifications the policy lists
    for it, ``reporters`` each one's reporter, both from the policy at the setting commit, and
    ``statuses`` every status of the setting commit."""
    counted: dict[str, set[str]] = {name: set() for name in verify}
    wanted = {
        name: (f"{stage}/{artifact}/{name}", creator_of(reporters.get(name, ""))) for name in verify
    }
    for status in statuses:
        for name, (context, login) in wanted.items():
            if login is not None and status.context == context and status.creator == login:
                counted[name].add(status.state)
    results: list[tuple[str, Result]] = []
    for name in verify:
        states = counted[name]
        if states & RED_STATES:
            results.append((name, "red"))
        elif states & GREEN_STATES:
            results.append((name, "green"))
        else:
            results.append((name, "neither"))
    verified = bool(results) and all(result == "green" for _, result in results)
    finished = verified or any(result == "red" for _, result in results)
    return Holding(results=tuple(results), finished=finished, verified=verified)
