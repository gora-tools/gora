"""Registration's one write on the code host, through one port (ADR-006)."""

from typing import Protocol

from gora.domain.release.tags import Tag


class TagExistsError(Exception):
    """The tag exists with another commit or message, and a tag never moves (L10)."""


class TagWriter(Protocol):
    """The one write of registration: an annotated version tag on a commit (ADR-006).

    The contract every adapter keeps:

    - **Exactly what it is given.** The name, the commit and the message are the caller's, and
      the adapter writes them as they are; the order of tags and the version are never its own.
    - **Check-then-act, never a move.** It reads the tag first: found with this commit and this
      message, it writes nothing and returns it; found with another, it raises
      ``TagExistsError`` (L10); absent, it writes it. A write is never retried.
    - **Audited.** Every call that passes the caller's checks records its own events, with no
      message and no token in them.
    - **A caller's mistake is a ``ValueError``,** raised before any request.
    """

    def create_tag(self, name: str, commit: str, message: str) -> Tag:
        """The tag ``name`` on ``commit`` with ``message``, made by this call or found made so."""
        ...
