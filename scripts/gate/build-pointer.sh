#!/usr/bin/env bash
# Leave the build pointer: the registry tag src-<commit> on the index a build assembled, the
# build's last write, after the index's signature and provenance, so that its publication means
# the build can be judged (ADR-0031 section 2, ADR-019 section 4). Gate-defining file (ADR-0016
# rule 7).
#
#   build-pointer.sh IMAGE COMMIT DIGEST
#
# IMAGE is a GHCR repository without a tag (ghcr.io/OWNER/NAME), COMMIT the full SHA of the
# commit built, DIGEST the digest of the index. GHCR_USER and GHCR_TOKEN in the environment are
# the run's actor and its own token, the pair the job's docker login already gave ghcr.io: the
# read exchanges them for a token to read the repository, and the write goes through that
# login. Nothing is read from docker's own store of credentials. A pointer never moves (L7,
# ADR-022 section 6), so the write is check-then-act on the registry's answer to the request for
# the tag's manifest, its HTTP status and the digest it names, never on the words of an error:
#
#   404                       no such tag: it is written, then read back, and must name DIGEST;
#   200, naming DIGEST        nothing is written: the same build, run again;
#   200, naming another one   red, nothing written: another build of this commit holds it;
#   anything else             red, nothing written: the answer could not be read.
#
# The caller runs one build of a repository at a time (candidate.yml's group candidate-build),
# so nothing writes the tag between the read and the write. Exit 0 when the tag names DIGEST,
# 1 when it does not or could not be read, 64 on a usage error. Prints `created` or `present`
# last. The credential is never printed and never on a command line: curl reads it from a file
# only this process can read.
#
# Written for bash 3.2 (macOS) and later.
set -euo pipefail

ACCEPT='Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json'

if [ $# -ne 3 ]; then
  echo "usage: build-pointer.sh IMAGE COMMIT DIGEST" >&2
  exit 64
fi
image=$1
commit=$2
digest=$3

if ! [[ $image =~ ^ghcr\.io/[a-z0-9._-]+/[a-z0-9._/-]+$ ]]; then
  echo "build-pointer.sh: IMAGE must be a GHCR repository without a tag (ghcr.io/OWNER/NAME)" >&2
  exit 64
fi
if ! [[ $commit =~ ^[0-9a-f]{40}$ ]]; then
  echo "build-pointer.sh: COMMIT must be the full SHA of a commit, 40 lowercase hex digits" >&2
  exit 64
fi
if ! [[ $digest =~ ^sha256:[0-9a-f]{64}$ ]]; then
  echo "build-pointer.sh: DIGEST must be sha256: and 64 lowercase hex digits" >&2
  exit 64
fi

repository=${image#ghcr.io/}
tag="src-$commit"
work=$(mktemp -d "${TMPDIR:-/tmp}/build-pointer.XXXXXX")
trap 'rm -rf "$work"' EXIT
umask 077

# The run's own token and its actor, the pair the job's docker login gives ghcr.io, exchanged
# for a token to read the repository by the request docker login makes: HTTP Basic, user:token.
if [ -z "${GHCR_USER:-}" ] || [ -z "${GHCR_TOKEN:-}" ]; then
  echo "build-pointer.sh: GHCR_USER and GHCR_TOKEN must be set; the registry cannot be read" >&2
  exit 1
fi
basic=$(printf '%s:%s' "$GHCR_USER" "$GHCR_TOKEN" | base64 | tr -d '\n')
printf 'Authorization: Basic %s\n' "$basic" > "$work/basic"
if ! curl -sS --fail --max-time 30 -H @"$work/basic" -o "$work/token.json" \
  "https://ghcr.io/token?service=ghcr.io&scope=repository:$repository:pull"; then
  echo "build-pointer.sh: GHCR gave no token to read $image; nothing written" >&2
  exit 1
fi
bearer=$(jq -r '.token // empty' "$work/token.json") || bearer=
if [ -z "$bearer" ]; then
  echo "build-pointer.sh: GHCR's token service answered without a token; nothing written" >&2
  exit 1
fi
printf 'Authorization: Bearer %s\n' "$bearer" > "$work/bearer"

# The registry's answer for the tag: `code`, its HTTP status (000 when there was none), and
# `named`, the digest its Docker-Content-Digest header names (empty when there is none).
answer() {
  : > "$work/headers"
  code=$(curl -sS --max-time 30 -I -o /dev/null -D "$work/headers" -w '%{http_code}' \
    -H @"$work/bearer" -H "$ACCEPT" "https://ghcr.io/v2/$repository/manifests/$tag") || code=000
  # A digest holds a colon itself, so the header's name ends at the first colon only.
  named=$(tr -d '\r' < "$work/headers" | awk '{
      at = index($0, ":")
      if (at > 0 && tolower(substr($0, 1, at - 1)) == "docker-content-digest") {
        value = substr($0, at + 1)
        sub(/^[ \t]+/, "", value)
        found = value
      }
    } END { print found }')
}

answer
case $code in
  404)
    if ! docker buildx imagetools create --tag "$image:$tag" "$image@$digest"; then
      echo "build-pointer.sh: writing $image:$tag failed" >&2
      exit 1
    fi
    answer
    if [ "$code" != 200 ] || [ "$named" != "$digest" ]; then
      echo "build-pointer.sh: $image:$tag was written but GHCR answers $code naming" \
        "${named:-no digest}, not $digest" >&2
      exit 1
    fi
    echo "build-pointer.sh: $image:$tag now names $digest"
    echo created
    ;;
  200)
    if [ "$named" != "$digest" ]; then
      echo "build-pointer.sh: $image:$tag names ${named:-no digest}, not $digest: another build" \
        "of this commit holds the pointer, and a pointer never moves (L7, ADR-022 section 6)" >&2
      exit 1
    fi
    echo "build-pointer.sh: $image:$tag already names $digest"
    echo present
    ;;
  *)
    echo "build-pointer.sh: GHCR answered $code for $image:$tag; nothing written" >&2
    exit 1
    ;;
esac
