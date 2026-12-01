"""Settings read the process environment and nothing else (ADR-0017).

A ``.env`` in the working directory was the root cause of the 2026-10-01 Slack incident.
The regression runs in a child process: the conftest guard neutralises ``env_file`` in-process,
as a belt, so a test in the pytest process could not see it come back.
"""

import re
import subprocess
import sys
from pathlib import Path

import pytest

import gora

SRC = Path(gora.__file__).parent
PRINT_LOG_LEVEL = "from gora.config.settings import Settings; print(Settings().log_level)"


def log_level_in_child(cwd: Path, extra_env: dict[str, str]) -> str:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(cwd), "PYTHONPATH": str(SRC.parent), **extra_env}
    run = subprocess.run(
        [sys.executable, "-c", PRINT_LOG_LEVEL],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return run.stdout.strip()


def test_a_dotenv_file_in_the_working_directory_is_ignored(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("GORA_LOG_LEVEL=DEBUG\n")

    assert log_level_in_child(tmp_path, {}) == "INFO"


def test_the_same_value_from_the_environment_takes_effect(tmp_path: Path) -> None:
    # Calibration: the child does read GORA_LOG_LEVEL, so the INFO above means the file
    # was ignored, not that the setting is unreadable.
    (tmp_path / ".env").write_text("GORA_LOG_LEVEL=DEBUG\n")

    assert log_level_in_child(tmp_path, {"GORA_LOG_LEVEL": "WARNING"}) == "WARNING"


def test_no_other_default_file_is_read(tmp_path: Path) -> None:
    config = tmp_path / ".config" / "gora"
    config.mkdir(parents=True)
    for name in ("config", "config.toml", "config.yaml", "settings.env", ".env"):
        (config / name).write_text("GORA_LOG_LEVEL=DEBUG\n")
    (tmp_path / "gora.env").write_text("GORA_LOG_LEVEL=DEBUG\n")

    extra = {"XDG_CONFIG_HOME": str(tmp_path / ".config")}
    assert log_level_in_child(tmp_path, extra) == "INFO"


PRINT_APP_ID = "from gora.config.settings import Settings; print(Settings().github_app_id)"


def app_id_in_child(cwd: Path, extra_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(cwd), "PYTHONPATH": str(SRC.parent), **extra_env}
    return subprocess.run(
        [sys.executable, "-c", PRINT_APP_ID],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_app_id_is_read_from_the_environment_and_from_no_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("GORA_GITHUB_APP_ID=7\n")

    assert app_id_in_child(tmp_path, {}).stdout.strip() == "None"
    # Calibration: the child does read GORA_GITHUB_APP_ID, so the None above means the file was
    # ignored, not that the setting is unreadable.
    assert app_id_in_child(tmp_path, {"GORA_GITHUB_APP_ID": "123456"}).stdout.strip() == "123456"


def test_an_empty_app_id_is_an_unset_one(tmp_path: Path) -> None:
    assert app_id_in_child(tmp_path, {"GORA_GITHUB_APP_ID": ""}).stdout.strip() == "None"


@pytest.mark.parametrize(
    "value",
    ["0", "-1", "1.5", "abc", " 7", "7 ", "+7", "007", "0x7", "1e3", str(2**63), chr(0x0667)],
)
def test_an_app_id_that_is_not_a_positive_integer_is_refused_without_its_value(
    tmp_path: Path, value: str
) -> None:
    run = app_id_in_child(tmp_path, {"GORA_GITHUB_APP_ID": value})

    assert run.returncode != 0
    assert "GORA_GITHUB_APP_ID must be a positive integer" in run.stderr


def test_the_largest_app_id_is_read(tmp_path: Path) -> None:
    found = app_id_in_child(tmp_path, {"GORA_GITHUB_APP_ID": str(2**63 - 1)})

    assert found.stdout.strip() == str(2**63 - 1)


def test_the_source_names_no_settings_file() -> None:
    offenders = [
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if re.search(r"env_file|dotenv|secrets_dir", path.read_text())
    ]
    assert offenders == []
