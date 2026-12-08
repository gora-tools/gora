"""Git tool adapter: read-only reads of a local clone's objects (ADR-006)."""

from gora.adapters.git.adapter import Command, GitRepository

__all__ = ["Command", "GitRepository"]
