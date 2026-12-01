"""GitHub tool adapter: a writer for promotion PRs and version tags, and a reader of the
repository's state."""

from gora.adapters.github._http import GITHUB_TOKEN_SHAPES, GitHubError
from gora.adapters.github.adapter import (
    AutoMerge,
    BranchRules,
    ClosedPullRequest,
    CompareCommit,
    Comparison,
    CreatedCommit,
    GitHubAdapter,
    PullRequest,
    Status,
    StatusCheck,
    TagExistsError,
)
from gora.adapters.github.reader import GitHubReader

__all__ = [
    "GITHUB_TOKEN_SHAPES",
    "AutoMerge",
    "BranchRules",
    "ClosedPullRequest",
    "CompareCommit",
    "Comparison",
    "CreatedCommit",
    "GitHubAdapter",
    "GitHubError",
    "GitHubReader",
    "PullRequest",
    "Status",
    "StatusCheck",
    "TagExistsError",
]
