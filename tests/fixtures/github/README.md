# Recorded answers of the code host

The real answers of GitHub's API that `tests/unit/test_github_reader.py` replays through
`httpx2.MockTransport`, and `tests/unit/test_github_adapter.py` the `sandbox-*` ones (ADR-006, TESTING rule 5: a reader of foreign answers is proven on
answers a foreign producer made). Recorded once, on 2026-11-14, by `record.sh`, and never
re-recorded: a test asserts these values, and a fresh recording would be another set of facts.
The five `ref-tag-*` files were recorded later, on 2026-11-15, by the same script: it keeps a
file that exists, so it read only what was not there yet. `record.sh` keeps a file that exists;
to record one again, delete it by hand and say why in the pull request.

Each `*.http` file is the status line, the headers the tests read (`Content-Type`, `Location`,
`Link`, `X-RateLimit-Reset`, `Retry-After`; the rest are cut), a blank line and the body, as
the host sent them.

## The repositories

| Repository | Id | Why |
| --- | --- | --- |
| `gora-tools/gora-fixtures` | 1457970812 | created by the maintainer on 2026-11-14 as `gora-fixtures-before`, then renamed; public; holds the tags below |
| `gora-tools/gora` | 1205220004 | GORA's own repository: its `v0.2.0-rc.1` to `v0.2.0-rc.6` are lightweight and outside the rc grammar |
| `gora-tools/gora-sandbox` | 1476071550 | created by the maintainer on 2026-11-28, public, with gora's rulesets (gora-infra); holds `v0.0.1-rc`, made by the rehearsal's first run |

## The tags of `gora-fixtures`

Created through the API, as GORA's App creates a candidate's tag: an annotated tag is a
`POST /git/tags` (the tag's name, its message, the object it points at and that object's type)
and then a `POST /git/refs` (`refs/tags/<name>` at the tag object's sha); a lightweight tag is
the `POST /git/refs` alone, at a commit. All point at the one commit of `main`,
`51c9f03ab5fdfb0ddd440eecd0dde61ba5bb7e01`, but `v0.0.3-rc`.

| Tag | Kind | What it is for |
| --- | --- | --- |
| `v0.0.1-rc` | annotated | its message is the one `rc_tag_message` writes, for the artifact `fixture`: `tags.recorded` accepts it |
| `v0.0.2-rc` | annotated | a message with no `Gora-candidate` trailer: `tags.recorded` refuses it |
| `v0.0.3-rc` | annotated | a tag of `v0.0.1-rc`'s tag object, not of a commit: the reader refuses to follow a chain |
| `v0.0.4-rc` | lightweight | a ref that points at a commit |
| `vnext` | lightweight | the prefix is a string prefix: `tags/v` matches it, and it is no rc tag |

## How they were made

The maintainer ran these commands once, on 2026-11-14, and they are kept here as the record of
how the fixture repository was made:

```bash
O=gora-tools
R=$O/gora-fixtures-before
gh repo create "$R" --public --add-readme \
  --description "Recorded code-host answers for GORA's tests; created once, archived after recording"
C=$(gh api "repos/$R/commits/main" -q .sha)
uv run --no-sync python - "$C" > /tmp/v0.0.1-rc.txt <<'PY'
import sys
from gora.domain.release.candidates import Candidate, Commit
from gora.domain.release.tags import rc_tag_message, recorded
from gora.domain.release.versions import Version
c = Commit(sha=sys.argv[1], message="feat: the fixture's first change", changed=frozenset())
m = rc_tag_message(Candidate(commit=c, version=Version.parse("0.0.1-rc"), changes=(c,)),
                   artifact="fixture", image="ghcr.io/gora-tools/fixture",
                   digest="sha256:" + "a" * 64, policy_digest="sha256:" + "b" * 64)
recorded("v0.0.1-rc", m, artifact="fixture", tag_prefix="")
sys.stdout.write(m)
PY
printf 'fixture 0.0.2-rc\n\nAn annotated tag with no trailer.\n' > /tmp/v0.0.2-rc.txt
S1=$(gh api "repos/$R/git/tags" -f tag=v0.0.1-rc -F message=@/tmp/v0.0.1-rc.txt -f object="$C" -f type=commit -q .sha)
gh api "repos/$R/git/refs" -f ref=refs/tags/v0.0.1-rc -f sha="$S1"
S2=$(gh api "repos/$R/git/tags" -f tag=v0.0.2-rc -F message=@/tmp/v0.0.2-rc.txt -f object="$C" -f type=commit -q .sha)
gh api "repos/$R/git/refs" -f ref=refs/tags/v0.0.2-rc -f sha="$S2"
S3=$(gh api "repos/$R/git/tags" -f tag=v0.0.3-rc -f message='A tag of the tag v0.0.1-rc.' -f object="$S1" -f type=tag -q .sha)
gh api "repos/$R/git/refs" -f ref=refs/tags/v0.0.3-rc -f sha="$S3"
gh api "repos/$R/git/refs" -f ref=refs/tags/v0.0.4-rc -f sha="$C"
gh api "repos/$R/git/refs" -f ref=refs/tags/vnext -f sha="$C"
gh repo rename gora-fixtures -R "$R" --yes
```

## The files

| File | Request | What it shows |
| --- | --- | --- |
| `repo.http` | `GET /repos/gora-tools/gora-fixtures` | `id`, and `full_name` as the host spells it |
| `repo-renamed.http` | `GET /repos/gora-tools/gora-fixtures-before` | the old name's real 301, with its `Location`; read with curl, since `gh api` follows a redirect |
| `ref-main.http` | `GET .../git/ref/heads/main` | a branch's ref, its object a commit |
| `tag-refs.http` | `GET .../git/matching-refs/tags/v` | the five refs, in one response, with no `Link` header |
| `tag-refs-none.http` | `GET .../git/matching-refs/tags/fixture/v` | no match: `200 []` |
| `tag-v0.0.1-rc.http`, `tag-v0.0.2-rc.http`, `tag-v0.0.3-rc.http` | `GET .../git/tags/<sha>` | the three annotated tag objects |
| `tag-unknown.http` | `GET .../git/tags/1111111111111111111111111111111111111111` | an unknown tag sha: the real 404 |
| `ref-tag-v0.0.1-rc.http`, `ref-tag-v0.0.3-rc.http` | `GET .../git/ref/tags/<name>` | the ref of an annotated tag: its object has the type `tag` and the sha of the tag object |
| `ref-tag-v0.0.4-rc.http` | `GET .../git/ref/tags/v0.0.4-rc` | the ref of a lightweight tag: its object has the type `commit` |
| `ref-tag-v0.0.1.http` | `GET .../git/ref/tags/v0.0.1` | `v0.0.1` is a prefix of the existing `v0.0.1-rc` and answers the real 404: the endpoint matches a name exactly |
| `ref-tag-unknown.http` | `GET .../git/ref/tags/v9.9.9-rc` | a tag that does not exist: the real 404 |
| `gora-tag-refs.http` | `GET /repos/gora-tools/gora/git/matching-refs/tags/v` | six lightweight refs, `v0.2.0-rc.1` to `v0.2.0-rc.6` |

Tagger names, e-mail addresses and node ids in the bodies are the host's, as it answered.

## The rehearsal of the tag writer

`rehearse_tags.py` rehearses `GitHubAdapter.create_tag` (ADR-006) on `gora-tools/gora-sandbox`,
which holds the same rulesets as `gora`, and records what the host answers. It makes one
annotated tag in the series `v0.0.<n>-rc` (a sandbox tag is as permanent as a real one), asks for
the same tag again and for another message, then tries an update and a deletion of the tag's ref,
which the rulesets must refuse, and reads the tag again. The one repository is a constant of the
script, and its recorder refuses any request outside it. It is not a `gora` command and is not in
the release image; it and its workflow are removed at the Milestone 3 exit.

It runs in CI, as GORA's App: a person starts `.github/workflows/rehearsal.yml` from `main`, in the
environment `gora`, and downloads the artifact `rehearsal-answers`. The token is the App's,
narrowed to the sandbox and to `contents: write`, and reaches the script as `SANDBOX_TOKEN`.
Nothing runs it elsewhere.

What it writes, in the directory it is given:

| File | What it holds |
| --- | --- |
| `<NN>-<method>-<slug>.http` | one answer, in the format above: the status line, the five headers, a blank line and the body as the host sent it |
| `exchanges.txt` | one line per request: its number, the method, the path and the status (`-` when there was no answer) |
| `audit.jsonl` | the audit lines of the three `create_tag` calls, which hold no message |
| `steps.txt` | one line per step: the step, the expected end, the actual end and the status of an error |

No request header and no request body is kept, and no file is written that holds the token or a
string in the shape of a GitHub token. The exit code is 0 when every step ended as expected, 1
when one did not (a successful update or deletion of the ref is a hole in the rulesets), and 2
when the run could not start or a file would have held a token.

The answers are not fixtures until a person makes them so: the `.http` files a test uses are
committed in a pull request that says the run they came from, and `replay()` in
`tests/unit/test_github_reader.py` reads them as it reads the others.

## The sandbox files

The eight `sandbox-*.http` files are the answers of the rehearsal's first run (`Rehearsal`, run
46214006635, 2026-11-28), which made `v0.0.1-rc` in `gora-tools/gora-sandbox` (id 1476071550) as
GORA's App, on the commit `66eb2fb5b7f3b9707e5007eaf4bb6aaf47b3d382`; the tag object is
`64f8732f583b97dcd472a7021461c42949c48d4a`. The bodies show the tagger `gora-release[bot]` (user
id `340846916`) and the tag unsigned. They were copied out of the run's artifact
`rehearsal-answers` byte for byte, with no final newline, and are never re-recorded. Their status
lines say `HTTP/1.1`, since GORA's client speaks HTTP/1.1, where `record.sh` wrote `HTTP/2.0`.
`tests/unit/test_github_adapter.py` replays them.

| File | Request | What it shows |
| --- | --- | --- |
| `sandbox-tag-refs-none.http` | `GET .../git/matching-refs/tags/v` before the tag | `200 []` |
| `sandbox-post-tag.http` | `POST .../git/tags`, as the App | `201`: the object, the message as sent, the tagger `gora-release[bot]` |
| `sandbox-post-ref.http` | `POST .../git/refs` | `201`: `refs/tags/v0.0.1-rc` at the tag object |
| `sandbox-tag-refs.http` | `GET .../git/matching-refs/tags/v` after | the one ref |
| `sandbox-ref-tag-v0.0.1-rc.http` | `GET .../git/ref/tags/v0.0.1-rc` | its object, a tag |
| `sandbox-tag-v0.0.1-rc.http` | `GET .../git/tags/<sha>` | the tag object as stored |
| `sandbox-patch-ref-refused.http` | `PATCH .../git/refs/tags/v0.0.1-rc` with `force` | the ruleset's `422` for an update |
| `sandbox-delete-ref-refused.http` | `DELETE .../git/refs/tags/v0.0.1-rc` | the ruleset's `422` for a deletion |
