#!/usr/bin/env bash
# Say whether a change touches code, for the `scope` job of ci.yml (ADR-0028). Gate-defining
# file (ADR-0016 rule 7).
#
#   scope.sh < PATHS
#
# Reads repository paths on standard input, one per line, and prints exactly one line, in the
# form GITHUB_OUTPUT takes:
#   code=false   every path is a document: the change inherits the source and behaviour checks
#                of its base (ADR-0028), and `docs` is its own result
#   code=true    any other change, and no path at all (an empty diff runs every check)
# It exits 0 in both cases.
#
# The list of documents is the case below, its one place (ADR-0028). A check that starts to
# read a listed path removes it from the list in the same pull request: such a check reading a
# listed path makes a documents-only change inherit a result that is false.
#   - a name ending in .sh is code wherever it is: `make check` runs shellcheck on every
#     tracked *.sh, under docs/ and .claude/ too;
#   - under docs/ or .claude/, at any depth;
#   - a name ending in .md with no / in it (a Markdown file at the root);
#   - .lint-exceptions, .ls-lint.yml and .markdownlint-cli2.yaml.
# Everything else is code: every .md below the root outside those two directories, and all of
# .github/.
#
# Written for bash 3.2 (macOS) and later, and for BSD and GNU tools alike.
set -eu

code=false
seen=false
while IFS= read -r path || [ -n "$path" ]; do
  if [ -z "$path" ]; then
    continue
  fi
  seen=true
  case $path in
    *.sh) code=true ;;
    docs/* | .claude/*) ;;
    */*) code=true ;;
    *.md | .lint-exceptions | .ls-lint.yml | .markdownlint-cli2.yaml) ;;
    *) code=true ;;
  esac
done

if [ "$seen" = false ]; then
  code=true
fi
printf 'code=%s\n' "$code"
