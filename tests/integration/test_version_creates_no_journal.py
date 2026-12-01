"""``gora version`` and ``gora summary`` never create the audit journal (ADR-0017; README,
"Audit").

The journal exists because a mutating command ran. A command that only reads must leave no
trace: no state directory under HOME, and not the directory GORA_AUDIT_LOG names.
"""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from gora.transport.cli.commands import app
from tests.integration.test_register import BUILT, OWN_INDEX, own_clone, recorded
from tests.integration.test_summary import REPOSITORY_ID, Gora, args
from tests.registration_fakes import FakeHost, Images

runner = CliRunner()


def test_version_creates_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "fresh"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.delenv("GORA_AUDIT_LOG")

    assert runner.invoke(app, ["version"]).exit_code == 0

    assert list(home.iterdir()) == []


@pytest.fixture(scope="module")
def own(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return own_clone(tmp_path_factory.mktemp("own"))


def test_summary_creates_no_journal(
    own: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``gora summary`` is a read: a summary computed and one refused, as
    ``tests/integration/test_summary.py`` runs them on GORA's own build, leave no state
    directory and not the directory GORA_AUDIT_LOG names."""
    home = tmp_path / "fresh"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setenv("GORA_AUDIT_LOG", str(tmp_path / "never" / "j.jsonl"))
    gora = Gora(monkeypatch)
    host = FakeHost(BUILT, repository_id=REPOSITORY_ID)

    answered = gora(*args(), host=host, images=Images(recorded()), cwd=own)
    refused = gora("web", "--digest", OWN_INDEX, host=host, images=Images(recorded()), cwd=own)

    assert (answered.code, refused.code) == (0, 1), answered.err
    assert list(home.iterdir()) == []
    assert not (tmp_path / "never").exists()


def test_version_does_not_create_the_override_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GORA_AUDIT_LOG", str(tmp_path / "never" / "j.jsonl"))

    assert runner.invoke(app, ["version"]).exit_code == 0

    assert not (tmp_path / "never").exists()
