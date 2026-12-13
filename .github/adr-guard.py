"""adr-guard: hold the decision records of a repository against a base.

Usage: python3 .github/adr-guard.py <base>

Run from the top of the repository. It compares the working tree (what git tracks, and what it
would track) with the commit <base>, and reports one line per finding:

- a change to the body of an accepted ADR other than its status, or one added header line
  "Amended by ADR NNNN: <what>" (read up to the next blank line, since it may wrap) naming an
  ADR that exists; an accepted ADR removed;
- a supersede recorded on one side only: the old side is its status "superseded by NNNN", the
  new side a "Supersedes: NNNN" line (also inside "Date: ... - Status: ...") or a front-matter
  "supersedes:" key;
- a status outside the set, or none, on an ADR that is new or changed;
- an entry of .lint-exceptions that the base did not have: the list only shrinks. When the base
  has no such file, creating it sets the list only in the change that first lays the template;
  where the base has .github/doc-lint.sh, the file was removed and is coming back, and that is
  a finding. Removing the file is allowed.

The status is read from front matter (status:), from **Status:** and from Status:, also inside
the Date line; a reference is written ADR-NNNN, ADR NNNN or a bare NNNN, with three digits or
four, and compared by value: ADR-001 names docs/adr/0001-*.md. The statuses are
MADR's (proposed, rejected, accepted, deprecated, superseded by ADR-NNNN) and withdrawn, for a
repository whose records have not moved to MADR yet. docs/adr/0000-template.md is not a
decision and is skipped. The exceptions file does not silence this guard: every accepted ADR
and both sides of every supersede are checked, listed or not.

Exit 0 clean, 1 on any finding, 2 when it could not run. Standard library only; git calls are
argument lists and none reads stdin.
"""

import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ADR_PATH = re.compile(r"^docs/adr/(\d{4})-[^/]+\.md$")
TEMPLATE = "docs/adr/0000-template.md"
EXCEPTIONS = ".lint-exceptions"
STATUSES = ("proposed", "rejected", "accepted", "deprecated", "withdrawn")
DOT = "·"

LAID = ".github/doc-lint.sh"

# A reference takes three or four digits (ADR-007 and ADR-0007 both name 0007) and is compared
# by value.
NUMBER = re.compile(r"(?:ADR[- ]?)?(?<!\d)(\d{3,4})(?!\d)", re.IGNORECASE)
SUPERSEDED = re.compile(r"^superseded by\s+\[?(?:ADR[- ]?)?(\d{3,4})(?!\d)", re.IGNORECASE)
AMENDED = re.compile(r"^\s*Amended by\s+(?:ADR[- ]?)?(\d{3,4})(?!\d)", re.IGNORECASE)
FRONT_KEY = re.compile(r"^([A-Za-z_-]+):\s*(.*)$")
BOLD_STATUS = re.compile(r"(\*\*Status:\*\*\s*)([^" + DOT + r"]*?)(\s*(?:" + DOT + r"|$))")
PLAIN_STATUS = re.compile(
    r"((?:^|" + DOT + r")\s*Status:\s*)([^" + DOT + r"]*?)(\s*(?:" + DOT + r"|$))"
)
SUPERSEDES = re.compile(r"(?:^|" + DOT + r")\s*\**Supersedes:\**\s*([^" + DOT + r"]*)")


@dataclass
class Record:
    number: str
    status: str | None = None
    superseded_by: str | None = None
    supersedes: set[str] = field(default_factory=set)


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=False,
    )


def by_value(digits: str) -> str:
    """A reference's number as a file name writes it: four digits, so ADR-001 names 0001."""
    return f"{int(digits):04d}"


def split_front(text: str) -> tuple[list[str], list[str]]:
    """The front-matter lines (without the fences) and the lines after them."""
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                return lines[1:i], lines[i + 1 :]
    return [], lines


def header(body: list[str]) -> list[str]:
    """The lines before the first second-level heading."""
    out: list[str] = []
    for line in body:
        if line.startswith("## "):
            break
        out.append(line)
    return out


def clean_value(value: str) -> str:
    return value.strip().strip("*").strip().strip("\"'").strip().rstrip(".").lower()


def front_values(front: list[str], key: str) -> str | None:
    """The text of a front-matter key, with the list items under it when its value is empty."""
    for i, line in enumerate(front):
        found = FRONT_KEY.match(line)
        if not found or found.group(1).lower() != key:
            continue
        value = found.group(2)
        for item in front[i + 1 :]:
            if FRONT_KEY.match(item):
                break
            value += " " + item.strip()
        return value
    return None


def read_record(number: str, text: str) -> Record:
    record = Record(number)
    front, body = split_front(text)
    head = header(body)

    status = front_values(front, "status")
    if status is None:
        for line in head:
            found = BOLD_STATUS.search(line) or PLAIN_STATUS.search(line)
            if found:
                status = found.group(2)
                break
    if status is not None:
        record.status = clean_value(status)
        superseded = SUPERSEDED.match(record.status)
        if superseded:
            record.superseded_by = by_value(superseded.group(1))

    pointers = front_values(front, "supersedes")
    if pointers is not None:
        record.supersedes.update(by_value(n) for n in NUMBER.findall(pointers))
    for line in head:
        found = SUPERSEDES.search(line)
        if found:
            record.supersedes.update(by_value(n) for n in NUMBER.findall(found.group(1)))
    return record


def status_is_known(status: str) -> bool:
    return status in STATUSES or SUPERSEDED.match(status) is not None


def blank_status(line: str) -> str:
    line = BOLD_STATUS.sub(r"\1<status>\3", line)
    return PLAIN_STATUS.sub(r"\1<status>\3", line)


def squeeze(lines: list[str]) -> list[str]:
    """Trailing spaces dropped and runs of blank lines folded into one."""
    out: list[str] = []
    for line in lines:
        line = line.rstrip()
        if line or (out and out[-1]):
            out.append(line)
    while out and not out[-1]:
        out.pop()
    return out


def comparable(text: str) -> tuple[list[str], list[tuple[str, str]]]:
    """The text with its status blanked and its header Amended-by blocks taken out; and those
    blocks, as (the number they name, their words on one line)."""
    front, body = split_front(text)
    front = ["status: <status>" if line.lower().startswith("status:") else line for line in front]
    out: list[str] = []
    blocks: list[tuple[str, str]] = []
    in_header = True
    i = 0
    while i < len(body):
        line = body[i]
        if line.startswith("## "):
            in_header = False
        amended = AMENDED.match(line) if in_header else None
        if amended:
            block = [line.strip()]
            i += 1
            while i < len(body) and body[i].strip() and not body[i].startswith("#"):
                block.append(body[i].strip())
                i += 1
            blocks.append((by_value(amended.group(1)), " ".join(" ".join(block).split())))
            continue
        out.append(blank_status(line) if in_header else line)
        i += 1
    return squeeze([*front, "---", *out]), blocks


def exception_entries(text: str) -> list[str]:
    entries: list[str] = []
    for line in text.splitlines():
        entry = line.split("#", 1)[0].strip().rstrip("/")
        if entry:
            entries.append(entry)
    return entries


def adr_paths(paths: list[str]) -> dict[str, str]:
    """Path to number, for the decision records among the paths."""
    out: dict[str, str] = {}
    for path in paths:
        found = ADR_PATH.match(path)
        if found and path != TEMPLATE:
            out[path] = found.group(1)
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not argv[1]:
        print("adr-guard: no base given - usage: adr-guard.py <base>", file=sys.stderr)
        return 2
    base = argv[1]
    if git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").returncode != 0:
        print(f"adr-guard: {base} is not a commit here - could not run", file=sys.stderr)
        return 2

    listed = git("ls-tree", "-r", "--name-only", base, "--", "docs/adr")
    present = git("ls-files", "-co", "--exclude-standard", "--", "docs/adr")
    if listed.returncode != 0 or present.returncode != 0:
        print("adr-guard: git could not list docs/adr - could not run", file=sys.stderr)
        return 2
    before = adr_paths(listed.stdout.splitlines())
    now = adr_paths([p for p in present.stdout.splitlines() if Path(p).is_file()])

    old_text = {path: git("show", f"{base}:{path}").stdout for path in before}
    new_text = {path: Path(path).read_text(encoding="utf-8", errors="replace") for path in now}
    records = {path: read_record(number, new_text[path]) for path, number in now.items()}
    by_number = {number: path for path, number in sorted(now.items(), reverse=True)}

    findings: list[str] = []
    changed: set[str] = set()
    for path in sorted(set(before) | set(now)):
        old, new = old_text.get(path), new_text.get(path)
        if old == new:
            continue
        changed.add(path)
        if old is None or read_record(before[path], old).status != "accepted":
            continue
        if new is None:
            findings.append(f"{path}: an accepted ADR was removed")
            continue
        old_body, old_blocks = comparable(old)
        new_body, new_blocks = comparable(new)
        if old_body != new_body:
            findings.append(
                f"{path}: the body of an accepted ADR changed - only its status and an added"
                " 'Amended by ADR NNNN:' header line may change; a changed decision is a new ADR"
            )
        for block in old_blocks:
            if block not in new_blocks:
                findings.append(f"{path}: an 'Amended by' line of an accepted ADR changed")
        for number, words in new_blocks:
            if (number, words) not in old_blocks and number not in by_number:
                findings.append(f"{path}: 'Amended by ADR {number}' names no ADR in docs/adr")
    changed_numbers = {before.get(path) or now.get(path) for path in changed}

    for path in sorted(changed & set(now)):
        status = records[path].status
        if status is None:
            findings.append(f"{path}: no status")
        elif not status_is_known(status):
            findings.append(f"{path}: status '{status}' is not one of {', '.join(STATUSES)}")

    for path in sorted(now):
        record = records[path]
        targets = [record.superseded_by] if record.superseded_by else []
        for number in sorted(record.supersedes | set(targets)):
            if path not in changed and number not in changed_numbers:
                continue
            other = by_number.get(number)
            if other is None:
                findings.append(f"{path}: names ADR {number} as its supersede, and none exists")
            elif number == record.superseded_by and record.number not in records[other].supersedes:
                findings.append(
                    f"{path}: superseded by {number}, and {other} records no"
                    f" 'Supersedes: {record.number}' - a supersede is recorded on both sides"
                )
            elif number in record.supersedes and records[other].superseded_by != record.number:
                findings.append(
                    f"{path}: supersedes {number}, and the status of {other} is not"
                    f" 'superseded by {record.number}' - a supersede is recorded on both sides"
                )

    if git("cat-file", "-e", f"{base}:{EXCEPTIONS}").returncode == 0:
        kept = set(exception_entries(git("show", f"{base}:{EXCEPTIONS}").stdout))
        current = Path(EXCEPTIONS)
        text = current.read_text(encoding="utf-8", errors="replace") if current.is_file() else ""
        for entry in exception_entries(text):
            if entry not in kept:
                findings.append(
                    f"{EXCEPTIONS}: {entry} is not in the base - the list of exceptions only"
                    " shrinks"
                )
    elif Path(EXCEPTIONS).is_file() and git("cat-file", "-e", f"{base}:{LAID}").returncode == 0:
        findings.append(
            f"{EXCEPTIONS}: created where the base has {LAID} and no list - the template was"
            " laid before, so the list was removed and comes back with entries of its own;"
            " the list of exceptions only shrinks"
        )

    for finding in findings:
        print(finding)
    if findings:
        print(f"adr-guard: {len(findings)} findings against {base}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
