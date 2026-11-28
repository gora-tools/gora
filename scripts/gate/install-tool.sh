#!/usr/bin/env bash
# Install a tool CI runs from the gate image that carries it, instead of downloading it from a
# release page. Gate-defining file (ADR-0016 rule 7).
#
#   install-tool.sh buildx        the Docker CLI plugin, in ${DOCKER_CONFIG:-$HOME/.docker}/cli-plugins
#   install-tool.sh crane DIR     the crane binary, as DIR/crane
#
# The image is the stage of the same name in deployments/docker/gate-images.Dockerfile, read
# by image.sh (so by tag and digest, and never unpinned) and made present as registry.sh does:
# pull.sh skips an image already there and bounds a pull by PULL_TIMEOUT (default 120 s: a tool
# image is tens of megabytes); a failed pull exits with pull.sh's own code (124 at the limit). The binary is copied out of a container that is created from the image with a
# word for a command and never started, and the container is removed on every path.
#
# buildx must then name the stage's tag: both the installed plugin's `version` and `docker
# buildx version` print " v<tag> ", the tag read from the stage's line. The second holds that
# the plugin in the user's directory is the one `docker buildx` runs, not the runner's own.
# crane has no such check: its output names a commit, not the release, and every caller runs
# it by the path it installed to.
#
# Exit 64: a usage error. Exit 2: any other failure, with nothing installed (a file already
# copied is removed first).
#
# Written for bash 3.2 (macOS) and later.
set -euo pipefail

usage() {
  echo "usage: install-tool.sh buildx | install-tool.sh crane DIR" >&2
  exit 64
}

if [ $# -lt 1 ]; then
  usage
fi
tool=$1
case "$tool" in
  buildx)
    if [ $# -ne 1 ]; then usage; fi
    source_path=/buildx
    ;;
  crane)
    if [ $# -ne 2 ]; then usage; fi
    source_path=/ko-app/crane
    ;;
  *) usage ;;
esac

here=$(dirname "$0")
cid=
target=
done_ok=0

cleanup() {
  if [ "$done_ok" -ne 1 ] && [ -n "$target" ]; then
    rm -f "$target"
  fi
  if [ -n "$cid" ]; then
    docker rm -f "$cid" > /dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

fail() {
  echo "install-tool.sh: $*" >&2
  exit 2
}

image=$("$here/image.sh" "$tool") || exit 2
platform=$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}') ||
  fail "docker did not answer for its platform"
"$here/pull.sh" "$image" "$platform" "${PULL_TIMEOUT:-120}"

case "$tool" in
  buildx)
    dir="${DOCKER_CONFIG:-$HOME/.docker}/cli-plugins"
    target="$dir/docker-buildx"
    ;;
  crane)
    dir=$2
    target="$dir/crane"
    ;;
esac
mkdir -p "$dir" || fail "cannot make $dir"

cid=$(docker create --platform "$platform" "$image" "$source_path") ||
  fail "cannot create a container from $image"
docker cp "$cid:$source_path" "$target" > /dev/null ||
  fail "cannot copy $source_path out of $image"
chmod 0755 "$target" || fail "cannot make $target executable"

if [ "$tool" = buildx ]; then
  # The tag of the stage's line, never written here: docker/buildx-bin:0.37.2@sha256:...
  ref=${image%@*}
  tag=${ref##*:}
  want=" v$tag "

  rc=0
  plugin=$("$target" version 2>&1) || rc=$?
  plugin=${plugin%%$'\n'*}
  if [ "$rc" -ne 0 ]; then
    plugin="(exit $rc) $plugin"
  fi
  rc=0
  cli=$(docker buildx version 2>&1) || rc=$?
  cli=${cli%%$'\n'*}
  if [ "$rc" -ne 0 ]; then
    cli="(exit $rc) $cli"
  fi

  case " $plugin " in
    *"$want"*) plugin_ok=1 ;;
    *) plugin_ok=0 ;;
  esac
  case " $cli " in
    *"$want"*) cli_ok=1 ;;
    *) cli_ok=0 ;;
  esac
  if [ "$plugin_ok" -ne 1 ] || [ "$cli_ok" -ne 1 ]; then
    fail "buildx must print v$tag: the plugin printed '$plugin', docker buildx printed '$cli'"
  fi
  echo "install-tool.sh: buildx v$tag ($image) in $dir"
else
  echo "install-tool.sh: crane ($image) in $dir"
fi
done_ok=1
