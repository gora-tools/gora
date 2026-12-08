"""A notification posted to Slack, through one port (ADR-006, ADR-015)."""

from typing import Protocol

from pydantic import BaseModel

from gora.domain.notification import Notification


class SlackMessage(BaseModel):
    """A posted Slack message (channel + timestamp id)."""

    channel: str
    ts: str


class SlackError(RuntimeError):
    """A Slack API call failed: a refused request or answer, or a 200 that is not ``ok: true``."""


class SlackPoster(Protocol):
    """The one operation the notifier needs from the Slack adapter."""

    def post_message(self, channel: str, notification: Notification) -> SlackMessage: ...
