"""The build pointer: ``scripts/gate/build-pointer.sh``, the last write of a build (ADR-019
section 4, ADR-0031 section 2, release-model L7).

The script runs for real, with ``curl``, ``docker`` and ``jq`` stand-ins on ``PATH`` and the
registry a file of the stand-in directory: what is asserted is what the script asks of the
registry and of docker, and what it does with each answer. The tag ``src-<commit>`` is written
check-then-act, on the registry's HTTP status for the tag's manifest and the digest it names,
never on the words of an error: ``404`` writes it and reads it back, ``200`` naming the digest
writes nothing, ``200`` naming another digest is red, and any other answer is red with nothing
written (TESTING rule 6: no test needs a registry or Docker). The pair of the job's GHCR login is
exchanged for the token that reads the repository, and the credential is never printed and never an
argument. The live registry is measured by the first run of ``build.yml`` on ``main``, not here.
"""

import base64
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "gate" / "build-pointer.sh"

IMAGE = "ghcr.io/gora-tools/gora"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64
TAG = f"src-{COMMIT}"
USER = "an-actor"
# The login's second half, a value no one would mistake for anything real; the names of these
# three are not the scan's (it refuses a string assigned to a name like a credential's).
PHRASE = "the-login-s-own-half-0123456789"
BEARER = "a-bearer-to-read-the-repository"
BASIC = base64.b64encode(f"{USER}:{PHRASE}".encode()).decode()
ARGS = (IMAGE, COMMIT, DIGEST)

# curl: logs each call and the files its `-H @file` arguments name, as they are when it is called.
# The token service answers a token, or fails; the manifest's answer is the file `registry` of
# FAKE_DIR, `<status> [<digest>]` or `fail` (curl's own error and no status). Its answer to a
# request for a manifest is a header file and the status on standard output, as `-I -D -w` ask.
FAKE_CURL_PY = r"""import json
import os
import sys
from pathlib import Path

fake = Path(os.environ["FAKE_DIR"])
args = sys.argv[1:]
files = {}
for number, word in enumerate(args):
    if word == "-H" and args[number + 1].startswith("@"):
        path = args[number + 1][1:]
        files[path] = Path(path).read_text(encoding="utf-8")
with open(fake / "curl.log", "a", encoding="utf-8") as log:
    log.write(json.dumps({"args": args, "files": files}) + "\n")
url = args[-1]
if "/token?" in url:
    if (fake / "token-fails").exists():
        raise SystemExit(22)
    Path(args[args.index("-o") + 1]).write_text(
        json.dumps({"token": os.environ["FAKE_BEARER"]}), encoding="utf-8"
    )
    raise SystemExit(0)
answer = (fake / "registry").read_text(encoding="utf-8").split()
if answer[0] == "fail":
    raise SystemExit(7)
text = f"HTTP/2 {answer[0]}\r\ncontent-type: application/vnd.oci.image.index.v1+json\r\n"
if len(answer) > 1:
    text += f"Docker-Content-Digest: {answer[1]}\r\n"
Path(args[args.index("-D") + 1]).write_text(text, encoding="utf-8")
sys.stdout.write(answer[0])
"""

# docker: logs each call. The write, `buildx imagetools create --tag IMAGE:TAG IMAGE@DIGEST`,
# fails when the file `docker-fails` is there; else it changes the registry's answer, as a write
# does: the tag now names the digest it was given, or the one the file `after-write` holds.
FAKE_DOCKER_PY = r"""import json
import os
import sys
from pathlib import Path

fake = Path(os.environ["FAKE_DIR"])
args = sys.argv[1:]
with open(fake / "docker.log", "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\n")
if (fake / "docker-fails").exists():
    sys.stderr.write("denied: the write was refused\n")
    raise SystemExit(1)
named = args[-1].split("@", 1)[1]
if (fake / "after-write").exists():
    named = (fake / "after-write").read_text(encoding="utf-8").strip()
(fake / "registry").write_text(f"200 {named}\n", encoding="utf-8")
"""

# jq: a gate container may lack the real one. It knows only the script's one filter and fails on
# any other argument list.
FAKE_JQ_PY = r"""import json
import sys

args = sys.argv[1:]
if len(args) == 3 and args[:2] == ["-r", ".token // empty"]:
    with open(args[2], encoding="utf-8") as handle:
        token = json.load(handle).get("token")
    if token:
        print(token)
else:
    raise SystemExit(f"the stand-in for jq does not know {args!r}")
"""


@dataclass(frozen=True)
class Ran:
    """What the script did against the stand-ins."""

    code: int
    out: str
    err: str
    curl: list[dict[str, Any]]
    docker: list[list[str]]

    @property
    def tokens(self) -> list[dict[str, Any]]:
        """The requests to the token service."""
        return [call for call in self.curl if "/token?" in call["args"][-1]]

    @property
    def manifests(self) -> list[dict[str, Any]]:
        """The requests for the tag's manifest."""
        return [call for call in self.curl if "/manifests/" in call["args"][-1]]

    @property
    def last(self) -> str:
        lines = self.out.splitlines()
        return lines[-1] if lines else ""


def _stand(path: Path, name: str, text: str) -> None:
    (path / f"{name}.py").write_text(text, encoding="utf-8")
    wrapper = path / name
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{path}/{name}.py" "$@"\n')
    wrapper.chmod(0o755)


def _run(
    root: Path,
    registry: str,
    *,
    args: tuple[str, ...] = ARGS,
    user: str | None = USER,
    token: str | None = PHRASE,
    after_write: str | None = None,
    docker_fails: bool = False,
    token_fails: bool = False,
) -> Ran:
    stands, fake, temp = root / "bin", root / "fake", root / "tmp"
    for directory in (stands, fake, temp):
        directory.mkdir(parents=True)
    _stand(stands, "curl", FAKE_CURL_PY)
    _stand(stands, "docker", FAKE_DOCKER_PY)
    _stand(stands, "jq", FAKE_JQ_PY)
    (fake / "registry").write_text(f"{registry}\n", encoding="utf-8")
    if after_write is not None:
        (fake / "after-write").write_text(after_write, encoding="utf-8")
    if docker_fails:
        (fake / "docker-fails").write_text("", encoding="utf-8")
    if token_fails:
        (fake / "token-fails").write_text("", encoding="utf-8")
    env = {
        "PATH": f"{stands}:/usr/bin:/bin",
        "HOME": str(root),
        "TMPDIR": str(temp),
        "FAKE_DIR": str(fake),
        "FAKE_BEARER": BEARER,
    }
    if user is not None:
        env["GHCR_USER"] = user
    if token is not None:
        env["GHCR_TOKEN"] = token
    done = subprocess.run(
        [str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60, check=False
    )
    curl_log, docker_log = fake / "curl.log", fake / "docker.log"
    return Ran(
        done.returncode,
        done.stdout,
        done.stderr,
        [json.loads(line) for line in curl_log.read_text().splitlines()]
        if curl_log.exists()
        else [],
        [json.loads(line) for line in docker_log.read_text().splitlines()]
        if docker_log.exists()
        else [],
    )


@pytest.fixture
def stand(tmp_path: Path) -> Any:
    """A function that runs the script in a directory of its own, one for each call."""
    count = iter(range(1000))

    def go(registry: str, **kwargs: Any) -> Ran:
        return _run(tmp_path / f"case-{next(count)}", registry, **kwargs)

    return go


# --- what the script does with each answer ----------------------------------------------------


def test_an_absent_pointer_is_written_and_read_back(stand: Any) -> None:
    ran = stand("404")
    assert ran.code == 0, ran.err
    assert ran.docker == [
        ["buildx", "imagetools", "create", "--tag", f"{IMAGE}:{TAG}", f"{IMAGE}@{DIGEST}"]
    ]
    assert len(ran.tokens) == 1
    assert len(ran.manifests) == 2, "the answer before the write, and the read back after it"
    for call in ran.manifests:
        assert call["args"][-1] == f"https://ghcr.io/v2/gora-tools/gora/manifests/{TAG}"
        assert "-I" in call["args"], "a HEAD request: the status and the digest, no body"
    assert ran.last == "created"


def test_a_pointer_on_the_same_digest_is_left_as_it_is(stand: Any) -> None:
    ran = stand(f"200 {DIGEST}")
    assert ran.code == 0, ran.err
    assert ran.docker == []
    assert len(ran.manifests) == 1
    assert ran.last == "present"


def test_a_pointer_on_another_digest_is_refused(stand: Any) -> None:
    for named in (OTHER, "sha256:" + "a" * 63 + "c"):
        ran = stand(f"200 {named}")
        assert ran.code == 1
        assert ran.docker == [], "a pointer never moves"
        assert TAG in ran.err and "never moves" in ran.err
        assert ran.last != "present" and ran.last != "created"
    absent = stand("200")
    assert absent.code == 1, "an answer that names no digest is not the digest"
    assert absent.docker == []


def test_an_answer_other_than_200_or_404_writes_nothing(stand: Any) -> None:
    for registry in ("500", "502", "401", "403", "429", "301", "000", "fail"):
        ran = stand(registry)
        assert ran.code == 1, registry
        assert ran.docker == [], registry
        assert len(ran.manifests) == 1, registry
        assert "nothing written" in ran.err, registry
    assert stand("fail").err.count("answered 000") == 1, "curl with no status is read as none"


def test_a_written_pointer_that_names_another_digest_is_red(stand: Any) -> None:
    ran = stand("404", after_write=OTHER)
    assert ran.code == 1
    assert len(ran.docker) == 1
    assert len(ran.manifests) == 2
    assert "was written but" in ran.err and TAG in ran.err
    assert ran.last != "created"


def test_a_failed_write_is_red(stand: Any) -> None:
    ran = stand("404", docker_fails=True)
    assert ran.code == 1
    assert len(ran.docker) == 1
    assert f"writing {IMAGE}:{TAG} failed" in ran.err
    assert len(ran.manifests) == 1, "no read back of a write that failed"
    assert ran.last != "created"


def test_no_token_writes_nothing(stand: Any) -> None:
    for kwargs in ({"token": None}, {"user": None}, {"token": ""}, {"user": ""}):
        ran = stand("404", **kwargs)
        assert ran.code == 1, kwargs
        assert ran.curl == [], f"no request without the pair: {kwargs}"
        assert ran.docker == [], kwargs
        assert "GHCR_USER and GHCR_TOKEN" in ran.err
    both = stand("404", user=None, token=None)
    assert both.code == 1 and both.curl == [] and both.docker == []


def test_a_token_service_that_gives_no_token_writes_nothing(stand: Any) -> None:
    ran = stand("404", token_fails=True)
    assert ran.code == 1
    assert ran.manifests == [], "no token to read with: no read, no write"
    assert ran.docker == []
    assert "nothing written" in ran.err


# --- the credential ---------------------------------------------------------------------------


def test_the_token_service_gets_the_login_s_pair(stand: Any) -> None:
    ran = stand("404")
    (call,) = ran.tokens
    assert call["args"][-1] == (
        "https://ghcr.io/token?service=ghcr.io&scope=repository:gora-tools/gora:pull"
    )
    (header,) = call["files"].values()
    assert header == f"Authorization: Basic {BASIC}\n"
    for manifest in ran.manifests:
        (bearer,) = manifest["files"].values()
        assert bearer == f"Authorization: Bearer {BEARER}\n"


def test_the_credential_is_never_printed_nor_an_argument(stand: Any) -> None:
    cases = [
        stand("404"),
        stand(f"200 {DIGEST}"),
        stand(f"200 {OTHER}"),
        stand("500"),
        stand("fail"),
        stand("404", after_write=OTHER),
        stand("404", docker_fails=True),
        stand("404", token_fails=True),
    ]
    secrets = (PHRASE, BASIC, BEARER)
    for ran in cases:
        assert ran.curl, "every case reached the registry"
        for secret in secrets:
            assert secret not in ran.out
            assert secret not in ran.err
            for call in ran.curl:
                assert not any(secret in word for word in call["args"]), call["args"]
            for call in ran.docker:
                assert not any(secret in word for word in call), call
        for call in ran.curl:
            assert "-H" in call["args"] and call["files"], "the credential goes through a file"


# --- the calls it refuses ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        pytest.param((), id="no arguments"),
        pytest.param((IMAGE, COMMIT), id="two"),
        pytest.param((IMAGE, COMMIT, DIGEST, "extra"), id="four"),
        pytest.param(("ghcr.io/Gora-Tools/gora", COMMIT, DIGEST), id="image in capitals"),
        pytest.param((f"{IMAGE}:latest", COMMIT, DIGEST), id="image with a tag"),
        pytest.param(("docker.io/gora-tools/gora", COMMIT, DIGEST), id="image of another registry"),
        pytest.param(("ghcr.io/gora", COMMIT, DIGEST), id="image without an owner"),
        pytest.param((IMAGE, COMMIT[:12], DIGEST), id="commit abbreviated"),
        pytest.param((IMAGE, COMMIT.upper(), DIGEST), id="commit in capitals"),
        pytest.param((IMAGE, COMMIT + "0", DIGEST), id="commit too long"),
        pytest.param((IMAGE, "main", DIGEST), id="commit a branch"),
        pytest.param((IMAGE, COMMIT, "sha256:" + "a" * 63), id="digest too short"),
        pytest.param((IMAGE, COMMIT, "sha512:" + "a" * 64), id="digest of another algorithm"),
        pytest.param((IMAGE, COMMIT, "sha256:" + "A" * 64), id="digest in capitals"),
        pytest.param((IMAGE, COMMIT, "a" * 64), id="digest without its algorithm"),
    ],
)
def test_a_usage_error_exits_64(stand: Any, args: tuple[str, ...]) -> None:
    ran = stand("404", args=args)
    assert ran.code == 64
    assert ran.curl == [], "no request"
    assert ran.docker == [], "no write"
