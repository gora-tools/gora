#!/usr/bin/env bash
# doc-lint.sh — the docs checks of this repository: the one command a developer runs on their
# machine and CI (.github/workflows/docs.yml) runs.
#
# Usage: bash .github/doc-lint.sh <base>    every check; adr-guard diffs against <base>
#        bash .github/doc-lint.sh --paths   the checks of form only, printing each path they
#                                           report once per line (how .lint-exceptions is filled)
#
# The checks of form are ls-lint (.ls-lint.yml: the tree and its names) and markdownlint-cli2
# (.markdownlint-cli2.yaml), each run through `npx --yes` at the exact version pinned below:
# nothing is installed globally, so the versions have one home and the host and CI run the
# same ones. Their transitive packages have no lock file; npm_config_before resolves them as
# they stood on the pin date, and npm_config_ignore_scripts keeps every install script from
# running. Both read the paths git tracks or would track, never an ignored one, and neither
# reports a path listed in .lint-exceptions or under one. Then .github/adr-guard.py, which the
# exceptions do not silence.
#
# Exit: 0 clean · 1 a finding · 2 could not run (no npx, no python3, npx could not fetch a
# pinned tool — a cold cache with no registry, or a version the pin date refuses — or no base).
# Never 3. Holds to bash 3.2; nothing reads stdin.
set -uo pipefail

LS_LINT_VERSION=2.3.2
MARKDOWNLINT_CLI2_VERSION=0.24.2
PIN_DATE=2026-12-04

say() { printf 'doc-lint: %s\n' "$*" >&2; }

MODE=check
BASE=""
case "${1:-}" in
  --paths) MODE=paths ;;
  "")      say "no base given — usage: doc-lint.sh <base> | doc-lint.sh --paths"; exit 2 ;;
  -*)      say "unknown flag: $1"; exit 2 ;;
  *)       BASE="$1" ;;
esac
if [ $# -gt 1 ]; then say "too many arguments"; exit 2; fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)" || { say "cannot find the repository"; exit 2; }
cd "$ROOT" || exit 2
if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  say "$ROOT is not a git work tree"; exit 2
fi
if ! command -v npx >/dev/null 2>&1; then
  say "no npx on PATH — node carries it; the checks of form cannot run"; exit 2
fi
if [ "$MODE" = check ] && ! command -v python3 >/dev/null 2>&1; then
  say "no python3 on PATH — adr-guard cannot run"; exit 2
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/doc-lint.XXXXXX")" || { say "mktemp failed"; exit 2; }
trap 'rm -rf "$WORK"' EXIT

pinned() {
  npm_config_before="$PIN_DATE" npm_config_ignore_scripts=true npx --yes "$@" </dev/null
}

# could_not_run <tool> <output> — the cause, from npm's first error line when there is one.
could_not_run() {
  local line
  line="$(printf '%s\n' "$2" | grep -E '^npm (error|ERR!)' | head -1 || true)"
  [ -n "$line" ] || line="$(printf '%s\n' "$2" | head -1)"
  say "npx could not run $1 — a cold cache with no registry, or a version the pin date refuses: $line"
}

# ── the paths: what git tracks or would track, and is there ──
if ! git -c core.quotepath=false ls-files -co --exclude-standard >"$WORK/listed"; then
  say "git ls-files failed"; exit 2
fi
: >"$WORK/paths"
while IFS= read -r p; do
  if [ -e "$p" ] || [ -L "$p" ]; then printf '%s\n' "$p" >>"$WORK/paths"; fi
done <"$WORK/listed"
sort -u -o "$WORK/paths" "$WORK/paths"

# ── ls-lint, on a copy of the names under docs/ and .claude/ ──
mkdir "$WORK/tree"
while IFS= read -r p; do
  case "$p" in docs/*|.claude/*) ;; *) continue ;; esac
  d="${p%/*}"
  [ -d "$WORK/tree/$d" ] || mkdir -p "$WORK/tree/$d"
  : >"$WORK/tree/$p"
done <"$WORK/paths"

: >"$WORK/found"
out="$(pinned "@ls-lint/ls-lint@$LS_LINT_VERSION" --config "$ROOT/.ls-lint.yml" --workdir "$WORK/tree" 2>&1)"
rc=$?
if [ "$rc" != 0 ]; then
  case "$out" in
    *' failed for '*)
      case "$out" in *'npm error'*|*'npm ERR!'*) could_not_run "ls-lint $LS_LINT_VERSION" "$out"; exit 2 ;; esac
      printf '%s\n' "$out" | awk '/ failed for / { p = $0; sub(/ failed for .*$/, "", p); print p "\t" $0 }' >>"$WORK/found" ;;
    *) could_not_run "ls-lint $LS_LINT_VERSION" "$out"; exit 2 ;;
  esac
fi

# What ls-lint cannot say: a skill directory with no SKILL.md, and a file with no extension
# in a directory that allows named files only.
awk '
  /^\.claude\/skills\/[^\/]+\// {
    n = $0; sub(/^\.claude\/skills\//, "", n); sub(/\/.*$/, "", n); skill[n] = 1
    if ($0 == ".claude/skills/" n "/SKILL.md") has[n] = 1
  }
  {
    d = $0; b = $0
    if (sub(/\/[^\/]*$/, "", d) == 0) d = ""
    sub(/^.*\//, "", b)
    if (b !~ /\./ && (d == "docs" || d == "docs/architecture" || d == "docs/adr" || d == ".claude" || d == ".claude/rules" || d == ".claude/agents" || d == ".claude/skills"))
      print $0 "\t" $0 " failed for doc-lint: no file without an extension is allowed in " d "/"
  }
  END { for (n in skill) if (!(n in has)) print ".claude/skills/" n "\t.claude/skills/" n " failed for doc-lint: a skill directory holds a SKILL.md" }
' "$WORK/paths" >>"$WORK/found"

# ── markdownlint-cli2, on the Markdown files by name ──
md=()
while IFS= read -r p; do
  case "$p" in *.md) md[${#md[@]}]=":$p" ;; esac
done <"$WORK/paths"
if [ "${#md[@]}" -gt 0 ]; then
  out="$(pinned "markdownlint-cli2@$MARKDOWNLINT_CLI2_VERSION" --no-globs "${md[@]}" 2>&1)"
  rc=$?
  case "$out" in
    *"markdownlint-cli2 v$MARKDOWNLINT_CLI2_VERSION"*) ;;
    *) could_not_run "markdownlint-cli2 $MARKDOWNLINT_CLI2_VERSION" "$out"; exit 2 ;;
  esac
  case "$rc" in
    0|1) ;;
    *) say "markdownlint-cli2 exited $rc: $(printf '%s\n' "$out" | tail -1)"; exit 2 ;;
  esac
  printf '%s\n' "$out" | awk '
    /:[0-9]+(:[0-9]+)? .*MD[0-9][0-9][0-9]\// { p = $0; sub(/:[0-9]+(:[0-9]+)? .*$/, "", p); print p "\t" $0 }
  ' >>"$WORK/found"
fi

# ── the exceptions: a finding whose path is listed, or under a listed directory, is dropped ──
exceptions=/dev/null
[ -f .lint-exceptions ] && exceptions=.lint-exceptions
awk -F '\t' '
  FILENAME == ARGV[1] {
    sub(/#.*/, ""); gsub(/^[ \t]+|[ \t]+$/, ""); sub(/\/+$/, "")
    if ($0 != "") listed[$0] = 1
    next
  }
  {
    p = $1
    while (p != "") {
      if (p in listed) next
      if (sub(/\/[^\/]*$/, "", p) == 0) p = ""
    }
    print
  }
' "$exceptions" "$WORK/found" >"$WORK/kept"

if [ "$MODE" = paths ]; then
  cut -f1 "$WORK/kept" | sort -u
  exit 0
fi

findings=0
if [ -s "$WORK/kept" ]; then
  cut -f2- "$WORK/kept"
  findings=1
fi

# ── adr-guard, against the base ──
rc=0
python3 "$ROOT/.github/adr-guard.py" "$BASE" || rc=$?
case "$rc" in
  0) ;;
  1) findings=1 ;;
  *) say "adr-guard could not run (exit $rc)"; exit 2 ;;
esac

if [ "$findings" = 1 ]; then
  say "findings above — ls-lint $LS_LINT_VERSION, markdownlint-cli2 $MARKDOWNLINT_CLI2_VERSION, adr-guard against $BASE"
  exit 1
fi
echo "doc-lint: clean — ls-lint $LS_LINT_VERSION, markdownlint-cli2 $MARKDOWNLINT_CLI2_VERSION, adr-guard against $BASE"
