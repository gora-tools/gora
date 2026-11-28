"""The installer of the tools CI takes from their gate images: ``scripts/gate/install-tool.sh``.

The script runs for real, offline (TESTING rule 6), with ``docker`` a shim on ``PATH`` that logs
each call, so that what is asserted is what the installer asks Docker to do: a container made
from the stage's image with a word for a command, the binary copied out of it, the container
removed on every path, and, for buildx, both the plugin and ``docker buildx`` naming the tag of
the stage's line. The shim answers ``docker version`` and ``docker image inspect`` with the
platform, so no pull runs. That the runners pull both images, and that ``docker buildx version``
names the tag there, is what the first CI run shows: no test needs Docker.
"""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GATE = ROOT / "scripts" / "gate"
INSTALL = GATE / "install-tool.sh"
PLATFORM = "linux/arm64"
CONTAINER = "fake-container"

# docker: logs every call. The platform is always linux/arm64, and an image is always present
# for it, so pull.sh pulls nothing. `create` prints the container's name, and exits
# FAKE_CREATE_EXIT. `cp` writes a stand-in binary to its destination, which prints
# FAKE_PLUGIN_OUT when run, then exits FAKE_CP_EXIT (so that a failed copy can leave a file
# behind). `buildx version` prints FAKE_CLI_OUT.
DOCKER_SHIM = r"""#!/bin/sh
echo "$*" >> "$FAKE_DIR/docker.log"
case "$1" in
  version | image) echo linux/arm64; exit 0 ;;
  create) echo fake-container; exit "${FAKE_CREATE_EXIT:-0}" ;;
  cp)
    printf '#!/bin/sh\necho "%s"\n' "$FAKE_PLUGIN_OUT" > "$3"
    chmod 755 "$3"
    exit "${FAKE_CP_EXIT:-0}"
    ;;
  rm) exit 0 ;;
  buildx) echo "$FAKE_CLI_OUT"; exit 0 ;;
esac
exit 64
"""


def _image(stage: str) -> str:
    done = subprocess.run(
        [str(GATE / "image.sh"), stage], capture_output=True, text=True, check=True, timeout=60
    )
    return done.stdout.strip()


BUILDX_IMAGE = _image("buildx")
CRANE_IMAGE = _image("crane")
# The tag of the stage's line, `docker/buildx-bin:<tag>@sha256:...`: what the plugin must print.
TAG = BUILDX_IMAGE.split("@")[0].rsplit(":", 1)[1]
VERSION_LINE = f"github.com/docker/buildx v{TAG} 0123456789abcdef"
# The two calls that make an image present for the platform: pull.sh pulls nothing.
PLATFORM_CALL = "version --format {{.Server.Os}}/{{.Server.Arch}}"
INSPECT = f"image inspect --platform {PLATFORM} --format {{{{.Os}}}}/{{{{.Architecture}}}}"


@dataclass
class Install:
    code: int
    out: str
    err: str
    root: Path

    @property
    def calls(self) -> list[str]:
        log = self.root / "fake" / "docker.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    @property
    def plugin(self) -> Path:
        return self.root / "docker-config" / "cli-plugins" / "docker-buildx"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "docker"
    shim.write_text(DOCKER_SHIM, encoding="utf-8")
    shim.chmod(0o755)
    (tmp_path / "fake").mkdir()
    return tmp_path


def install(
    root: Path, *args: str, config: bool = True, env: dict[str, str] | None = None
) -> Install:
    full = {
        **os.environ,
        "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "FAKE_DIR": str(root / "fake"),
        "FAKE_PLUGIN_OUT": VERSION_LINE,
        "FAKE_CLI_OUT": VERSION_LINE,
        "HOME": str(root / "home"),
        **(env or {}),
    }
    full.pop("DOCKER_CONFIG", None)
    if config:
        full["DOCKER_CONFIG"] = str(root / "docker-config")
    done = subprocess.run(
        [str(INSTALL), *args], env=full, capture_output=True, text=True, timeout=60, check=False
    )
    return Install(done.returncode, done.stdout, done.stderr, root)


def test_the_installer_is_executable_and_its_stages_are_pinned() -> None:
    assert os.access(INSTALL, os.X_OK)
    assert BUILDX_IMAGE.startswith("docker/buildx-bin:") and "@sha256:" in BUILDX_IMAGE
    assert CRANE_IMAGE.startswith("gcr.io/go-containerregistry/crane:")
    assert "@sha256:" in CRANE_IMAGE


def test_buildx_is_copied_out_of_a_container_that_is_never_started_and_removed(
    root: Path,
) -> None:
    run = install(root, "buildx")
    assert run.code == 0, run.err
    assert run.calls == [
        PLATFORM_CALL,
        f"{INSPECT} {BUILDX_IMAGE}",
        f"create --platform {PLATFORM} {BUILDX_IMAGE} /buildx",
        f"cp {CONTAINER}:/buildx {run.plugin}",
        "buildx version",
        f"rm -f {CONTAINER}",
    ]
    assert os.access(run.plugin, os.X_OK)
    assert f"v{TAG}" in run.out


def test_the_plugin_goes_to_the_users_docker_directory_when_no_config_is_set(root: Path) -> None:
    run = install(root, "buildx", config=False)
    assert run.code == 0, run.err
    assert (root / "home" / ".docker" / "cli-plugins" / "docker-buildx").is_file()
    assert f"cp {CONTAINER}:/buildx {root / 'home' / '.docker' / 'cli-plugins'}" in run.calls[3]


@pytest.mark.parametrize(
    ("env", "named"),
    [
        ({"FAKE_PLUGIN_OUT": "github.com/docker/buildx v0.0.1 abc"}, "the plugin printed"),
        ({"FAKE_CLI_OUT": "github.com/docker/buildx v0.0.1 abc"}, "docker buildx printed"),
        # A longer version that starts with the tag is another version.
        ({"FAKE_PLUGIN_OUT": f"github.com/docker/buildx v{TAG}0 abc"}, "the plugin printed"),
        ({"FAKE_CLI_OUT": f"github.com/docker/buildx {TAG} abc"}, "docker buildx printed"),
    ],
    ids=["plugin", "docker-buildx", "longer-version", "no-v"],
)
def test_a_buildx_that_does_not_name_the_tag_is_removed_and_ends_the_install(
    root: Path, env: dict[str, str], named: str
) -> None:
    run = install(root, "buildx", env=env)
    assert run.code == 2
    assert not run.plugin.exists()
    assert f"v{TAG}" in run.err
    assert named in run.err
    assert run.calls[-1] == f"rm -f {CONTAINER}"


def test_a_failed_check_names_what_each_printed(root: Path) -> None:
    run = install(
        root,
        "buildx",
        env={"FAKE_PLUGIN_OUT": "plugin-says-one", "FAKE_CLI_OUT": "cli-says-two"},
    )
    assert run.code == 2
    assert "plugin-says-one" in run.err
    assert "cli-says-two" in run.err


def test_crane_is_copied_from_its_entrypoint_into_the_directory_it_is_given(root: Path) -> None:
    target = root / "tools" / "bin"
    run = install(root, "crane", str(target))
    assert run.code == 0, run.err
    assert run.calls == [
        PLATFORM_CALL,
        f"{INSPECT} {CRANE_IMAGE}",
        f"create --platform {PLATFORM} {CRANE_IMAGE} /ko-app/crane",
        f"cp {CONTAINER}:/ko-app/crane {target / 'crane'}",
        f"rm -f {CONTAINER}",
    ]
    assert os.access(target / "crane", os.X_OK)
    assert not (root / "docker-config").exists()


@pytest.mark.parametrize(
    "args",
    [[], ["unknown"], ["buildx", "extra"], ["crane"], ["crane", "one", "two"], ["Buildx"]],
    ids=["none", "unknown", "buildx-extra", "crane-no-dir", "crane-extra", "case"],
)
def test_a_wrong_call_is_a_usage_error_before_docker_is_called(root: Path, args: list[str]) -> None:
    run = install(root, *args)
    assert run.code == 64
    assert "usage: install-tool.sh" in run.err
    assert run.calls == []


@pytest.mark.parametrize("tool", ["buildx", "crane"])
def test_a_failed_copy_leaves_nothing_installed_and_the_container_removed(
    root: Path, tool: str
) -> None:
    """The shim writes the file, then fails: what was copied is removed before the exit."""
    target = root / "tools"
    args = ["buildx"] if tool == "buildx" else ["crane", str(target)]
    run = install(root, *args, env={"FAKE_CP_EXIT": "1"})
    assert run.code == 2
    assert not run.plugin.exists()
    assert not (target / "crane").exists()
    assert f"rm -f {CONTAINER}" in run.calls
    assert not any(call == "buildx version" for call in run.calls)


def test_a_container_that_cannot_be_created_installs_nothing_and_ends_with_2(root: Path) -> None:
    run = install(root, "buildx", env={"FAKE_CREATE_EXIT": "1"})
    assert run.code == 2
    assert not run.plugin.exists()
    assert not any(call.startswith("cp ") for call in run.calls)
