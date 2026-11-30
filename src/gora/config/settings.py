"""GORA application settings."""

import os
from functools import lru_cache

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Global application configuration.

    Read from the process environment only (``GORA_`` prefix). No file is read: an
    environment file in the working directory is ignored, so what a command does never
    depends on the directory it was started in (ADR-0017).
    """

    # GitHub
    github_org: str = "gora-tools"

    # The project a command acts on: a release repository, by its full name with its host
    # (github.com/<owner>/<name>). The global option -p wins; no project is guessed from a clone
    # (ADR-023 section 3). Checked where it is used, by gora.adapters.code_hosts.
    project: str = ""

    # Slack (ADR-015) — optional; disabled unless GORA_SLACK_ENABLED=true
    slack_enabled: bool = False
    # The five secrets are SecretStr: their values are not in the text of the settings.
    github_token: SecretStr = SecretStr("")  # the token of GORA's reads on GitHub
    # The token of the registry tag `gora register` writes on ghcr.io: an installation token
    # (ghs_), in CI the run's GITHUB_TOKEN with packages: write (ADR-022 section 14).
    registry_token: SecretStr = SecretStr("")
    slack_bot_token: SecretStr = SecretStr("")  # xoxb-… (post messages + commands)
    slack_app_token: SecretStr = SecretStr("")  # xapp-… (Socket Mode, incoming — later)
    slack_signing_secret: SecretStr = SecretStr("")  # verify HTTP-mode requests
    slack_channel: str = ""  # default notification channel id

    # Logging
    log_level: str = "INFO"

    # git (ADR-006): the program the Git adapter runs, by an absolute name, never looked up
    # on PATH. The release image has it here, from its base (deployments/docker/base.Dockerfile).
    git: str = "/usr/bin/git"

    model_config = {"env_prefix": "GORA_", "extra": "ignore"}

    @field_validator("git")
    @classmethod
    def _git_is_absolute(cls, value: str) -> str:
        if not os.path.isabs(value):
            raise ValueError("GORA_GIT must be an absolute path")
        return value


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance, read once from the environment.

    Cached so a long-running process (the API) does not re-read the environment
    on every request. Tests reset the cache via an autouse fixture (conftest).
    """
    return Settings()
