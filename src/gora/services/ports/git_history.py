"""A repository's history and content, read through one port (ADR-006).

``GitHistory`` is what the services need of the adapter that reads a clone: commits, trees and
blobs addressed by object name. The state of a repository, the head of a branch and its tags, is
``CodeHost``'s.
"""

from collections.abc import Sequence
from typing import Protocol

from gora.domain.release.candidates import Commit
from gora.domain.release_repository.tree import TreeEntry


class GitError(RuntimeError):
    """A read of a local repository failed or was refused, with the reason."""


class NotFirstParentError(GitError):
    """A commit given as ``after`` is not a first-parent commit of the head: the one refusal a
    caller tells from a failed read. Its message is that of the ``GitError`` it replaces."""


class GitHistory(Protocol):
    """The reads of a clone's history, and no write.

    The contract every adapter keeps:

    - **No write and no fetch.**
    - **Every object an answer rests on is verified against its name.**
    - **A failed or refused read is a ``GitError``,** and a caller's mistake a ``ValueError``.
    """

    def commit(self, sha: str) -> Commit:
        """The commit ``sha`` with its message and the paths it changed against its first
        parent, or against nothing for a root commit."""
        ...

    def first_parent(self, head: str, *, after: str) -> tuple[Commit, ...]:
        """The first-parent commits of ``head`` after ``after``, oldest first; ``head`` itself
        gives nothing. An ``after`` that is no first-parent commit of ``head`` is a
        ``NotFirstParentError``."""
        ...

    def differ(self, a: str, b: str) -> frozenset[bytes]:
        """The paths in which the trees of the commits ``a`` and ``b`` differ."""
        ...

    def entries(self, commit: str, paths: Sequence[str]) -> tuple[TreeEntry, ...]:
        """The blobs and gitlinks of ``commit`` at or under ``paths``, in path order."""
        ...

    def added_at(self, head: str, path: str) -> str:
        """The newest first-parent commit of ``head`` that added the file ``path``, which names
        a file at ``head``."""
        ...
