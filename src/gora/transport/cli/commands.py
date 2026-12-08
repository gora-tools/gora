"""The GORA command line: ``gora version``, ``gora changes``, ``gora register``, ``gora summary``
and ``gora reconcile``.

The other commands of release-model section 11 are decided, not built. ``gora reconcile`` is one
run of the stage loop, for the first stage: it opens GORA's promotion pull request, keeps it on the
head of ``main``, posts GORA's status and enables the host's auto-merge, and checks the commit of
``main`` a pipeline pushed. It attaches the journal as ``gora register`` does, unless it is a dry
run or a run for GORA's own status, which does nothing; its exit codes are ``register``'s, with 1
also for a problem found after the run is done. ``gora register`` writes
the rc tag of a verified candidate, then its registry tag; with ``--dry-run`` it computes the
registration and writes nothing. It is GORA's first command that writes, and the journal is
attached before anything else it does (ADR-017, failure policy rule 1): right after the parser,
before its own values are checked, a setting is read, a request is made or a clone is opened. It
is detached when the command ends, however it ends. Exit 3 is a registration made whose audit is
incomplete (ADR-017, failure policy rule 2). The asker, the journal's actor, is the transport's
(ADR-023 section 7): ``cli``, or in GitHub Actions ``github:`` and the login that triggered the
run.
``gora summary`` computes the verification summary of a digest's evidence check again and
prints the predicate the policy's attester signs, or ``present``; it is a read, like
``gora changes`` and ``gora register --dry-run``: it writes nothing and attaches no journal.
``gora changes``, ``gora register`` and ``gora summary`` are built for a project whose code and
release files share one repository (``S == R``).
"""

import json
import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from difflib import get_close_matches
from enum import StrEnum
from typing import Annotated, Any

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.text import Text

# TyperGroup's signatures take the vendored click Context; typer.Context only subclasses it.
from typer import _click

# The vendored click's usage errors; Typer exports neither of them.
from typer._click.exceptions import NoSuchOption, UsageError
from typer.core import TyperCommand, TyperGroup

from gora.adapters.code_hosts import check_repository, code_host, promotion_host, tag_writer
from gora.adapters.git import GitRepository
from gora.adapters.github import GitHubError
from gora.adapters.registries import registry, registry_tagger
from gora.adapters.sigstore import SigstoreVerifier
from gora.adapters.slack import SlackAdapter
from gora.audit.logger import AuditLogger
from gora.audit.sink import Attached, JournalPathError, attach, resolve_journal
from gora.build_info import build_info
from gora.config.settings import Settings, get_settings
from gora.domain.evidence.provenance import EvidenceError
from gora.domain.release.candidates import RefusedError
from gora.domain.release.identifiers import DIGEST, NAME, SOURCE_COMMIT, VERSION
from gora.domain.release_repository.tree import InvalidReleaseTreeError
from gora.services import changes as service
from gora.services import reconcile as loop
from gora.services import registration, summary
from gora.services.notifier import build_notifier
from gora.services.ports.git_history import GitError
from gora.services.ports.registry import RegistryError
from gora.text import visible

NO_PROJECT = "no project: pass -p/--project, or set GORA_PROJECT"
NO_OUTPUT = "--output is text or json"

# Who asked, as GitHub Actions gives it (ADR-023 section 7): not a setting of GORA's, but the
# platform's account of the run, read only inside a run of Actions.
ACTIONS_VAR = "GITHUB_ACTIONS"
ACTOR_VAR = "GITHUB_TRIGGERING_ACTOR"
CLI_ACTOR = "cli"
# A GitHub login: letters, digits and single inner hyphens, at most 39, then an App's ``[bot]``.
LOGIN = re.compile(
    r"(?=[A-Za-z0-9-]{1,39}(?:\[bot\])?\Z)"  # the length, before the suffix
    r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*(?:\[bot\])?"
)
NOT_A_LOGIN = (
    f"{ACTOR_VAR} is not a GitHub login (letters, digits and single inner hyphens, at most 39, "
    "and an optional [bot]): the registration does not know who asked, and writes nothing"
)


def actor(environ: Mapping[str, str]) -> str:
    """The journal's actor: ``cli``, or in GitHub Actions ``github:`` and the login that
    triggered the run; ``ValueError`` (value-free) for a triggering actor that is no login."""
    if environ.get(ACTIONS_VAR) != "true":
        return CLI_ACTOR
    login = environ.get(ACTOR_VAR, "")
    if not LOGIN.fullmatch(login):
        raise ValueError(NOT_A_LOGIN)
    return f"github:{login}"


class _ShownUsageError(UsageError):
    """A usage error whose message is already shown; ``_visible_errors`` leaves it alone."""


@contextmanager
def _visible_errors() -> Iterator[None]:
    """A click error raised inside is shown escaped, wherever its message quotes input.

    Typer vendors click; ``TyperException`` is the public base of its click errors.

    From Typer 0.27.3 two of those messages arrive escaped already, as ``\\xNN`` with no
    escape for a backslash, and escaping them again would show an ESC and the text ``\\x1b``
    alike: an escape would no longer read back to one character (``gora.text.visible``).
    GORA builds both from the raw values, so what is shown does not depend on the Typer
    installed: leftover arguments are refused by ``_Command``, and an unknown option is
    rebuilt here from the exception's ``option_name``, which stays raw. The name of an
    unknown command reaches the message through ``repr`` on every version, and is built
    from the raw value the same way, by ``_Group.resolve_command``.
    """
    try:
        yield
    except _ShownUsageError:
        raise
    except NoSuchOption as exc:
        exc.message = f"No such option: {visible(exc.option_name)}"
        raise
    except typer.TyperException as exc:
        exc.message = visible(exc.message)
        raise


class _Command(TyperCommand):
    """A command that refuses its own leftover arguments, so their message is built here.

    Click builds "Got unexpected extra argument(s)" inside ``parse_args`` and, from Typer
    0.27.3, escapes it there. The check is the same one, run on the raw values after click
    has handled every parameter: its callbacks still report first.
    """

    def parse_args(self, ctx: _click.Context, args: list[str]) -> list[str]:
        allowed = ctx.allow_extra_args
        ctx.allow_extra_args = True
        try:
            rest = super().parse_args(ctx, args)
        finally:
            ctx.allow_extra_args = allowed
        if rest and not allowed and not ctx.resilient_parsing:
            shown = " ".join(visible(str(arg)) for arg in rest)
            raise _ShownUsageError(f"Got unexpected extra argument(s) ({shown})", ctx)
        return rest


class _Group(TyperGroup):
    """Usage errors quote the arguments that caused them; those are shown escaped too."""

    def resolve_command(
        self, ctx: _click.Context, args: list[str]
    ) -> tuple[str | None, _click.Command | None, list[str]]:
        """An unknown command is refused here, so its name is shown once, from the raw value.

        Typer formats the name with ``!r``, which escapes it, and ``_visible_errors`` would
        escape that again: an ESC and the text ``\\x1b`` would not read back as themselves.
        What the parser reads as an option, a dash and something after it, stays with Typer,
        which parses it as one; so does every other case, completion included.
        """
        name = args[0] if args else None
        if (
            name is not None
            and not ctx.resilient_parsing
            and not (name.startswith("-") and len(name) > 1)
            and not self._names_a_command(ctx, name)
        ):
            raise _ShownUsageError(self._no_such_command(name), ctx)
        return super().resolve_command(ctx, args)

    def _names_a_command(self, ctx: _click.Context, name: str) -> bool:
        """Whether ``name`` is a command of the group, looked up as click does."""
        command = self.get_command(ctx, name)
        if command is None and ctx.token_normalize_func is not None:
            command = self.get_command(ctx, ctx.token_normalize_func(name))
        return command is not None

    def _no_such_command(self, name: str) -> str:
        """The message Typer builds, from the raw name: quoted as ``repr`` quotes it, and with
        the close matches among the group's commands when the group suggests them."""
        shown = visible(name)
        quote = '"' if "'" in shown and '"' not in shown else "'"
        message = f"No such command {quote}{shown}{quote}"
        matches = get_close_matches(name, list(self.commands)) if self.suggest_commands else []
        if matches:
            return f"{message}. Did you mean {', '.join(repr(m) for m in matches)}?"
        return f"{message}."

    def make_context(
        self,
        info_name: str | None,
        args: list[str],
        parent: _click.Context | None = None,
        **extra: Any,
    ) -> _click.Context:
        with _visible_errors():
            name = None if info_name is None else visible(info_name)
            return super().make_context(name, args, parent, **extra)

    def invoke(self, ctx: _click.Context) -> Any:
        with _visible_errors():
            return super().invoke(ctx)


app = typer.Typer(name="gora", no_args_is_help=True, cls=_Group)


@app.callback()
def _gora(
    ctx: typer.Context,
    project: Annotated[
        str | None,
        typer.Option(
            "-p",
            "--project",
            metavar="PROJECT",
            help=(
                "The project a command acts on: its release repository, by its full name with "
                "its host (github.com/OWNER/NAME). Else GORA_PROJECT; none is guessed from a clone."
            ),
        ),
    ] = None,
) -> None:
    """GORA - Deterministic GitOps Release Engine"""
    # Its being here keeps the app a group: Typer collapses an app with one command and no
    # callback into that command, and ``gora version`` would be an unexpected argument. It only
    # carries the project to the commands that act on one, which resolve it themselves, so that
    # a command with no project (``version``) never asks for one.
    ctx.obj = project


# Plain text: no markup, emoji codes or highlighting is read from what is printed, and
# no line is wrapped. Style is applied only through _print, never parsed from a value.
console = Console(soft_wrap=True, markup=False, emoji=False, highlight=False)
err_console = Console(stderr=True, soft_wrap=True, markup=False, emoji=False, highlight=False)


def _print(*parts: str | tuple[str, str], style: str = "", err: bool = False) -> None:
    """Print one line built from literal parts, a part optionally ``(text, style)``.

    Every part goes through ``visible``, so nothing in it can move the cursor, break
    the line, or change how the terminal renders; GORA's own text contains no control.
    Results go to stdout; ``err=True`` sends the line to stderr.
    """
    shown = [
        visible(part) if isinstance(part, str) else (visible(part[0]), part[1]) for part in parts
    ]
    (err_console if err else console).print(Text.assemble(*shown, style=style))


@app.command(cls=_Command)
def version() -> None:
    """Show the source commit GORA was built from, and the version it runs as."""
    info = build_info()
    _print(f"revision: {info.revision}")
    _print(f"version:  {info.version}")


class Output(StrEnum):
    TEXT = "text"
    JSON = "json"


def _settings(ctx: typer.Context) -> Settings:
    """The settings, or a usage error with one line for each that is invalid: its variable and
    the rule it breaks, never its value (pydantic's own text shows the input)."""
    try:
        return get_settings()
    except ValidationError as error:
        prefix = Settings.model_config.get("env_prefix", "")
        lines = []
        for problem in error.errors():
            name = f"{prefix}{str(problem['loc'][0]).upper()}" if problem["loc"] else "settings"
            rule = problem["msg"].removeprefix("Value error, ").removeprefix(f"{name} ")
            lines.append(f"{name}: {rule}")
        raise _ShownUsageError("\n".join(lines), ctx) from None


@app.command("changes", cls=_Command)
def changes_command(
    ctx: typer.Context,
    commit: Annotated[
        str | None,
        typer.Argument(
            metavar="COMMIT",
            help="A full object name of a commit of main. Default: the head.",
        ),
    ] = None,
    head: Annotated[
        str | None,
        typer.Option(
            metavar="HEAD",
            help=(
                "The head of main to judge at: a full object name the caller has from the code "
                "host (in CI, the pushed commit). Default: the head of main as the code host "
                "gives it."
            ),
        ),
    ] = None,
    source: Annotated[
        str | None,
        typer.Option(
            metavar="REPOSITORY",
            help=(
                "The repository the artifacts are built from. Default: the project. Another "
                "repository is decided and not built."
            ),
        ),
    ] = None,
    output: Annotated[
        str,
        typer.Option(
            metavar="text|json",
            help="text: one line per artifact; json: the body of the API, on one line.",
        ),
    ] = Output.TEXT,
) -> None:
    """List the artifacts whose inputs changed at a commit of main.

    Those the commit is a candidate of, with the version it takes, read from the clone in the
    current directory. Nothing is fetched and nothing is written.
    """
    # Not a Typer choice: click would quote the value it refuses, and a value shown twice escaped
    # does not read back as itself. The refusal is value-free.
    if output not in set(Output):
        raise _ShownUsageError(NO_OUTPUT, ctx)
    settings = _settings(ctx)
    given: str | None = ctx.obj
    if given is None and not settings.project:
        raise _ShownUsageError(NO_PROJECT, ctx)
    project = given if given is not None else settings.project
    if commit is not None and SOURCE_COMMIT.problem(commit) is not None:
        raise _ShownUsageError(f"COMMIT {SOURCE_COMMIT.rule}", ctx)
    if head is not None and SOURCE_COMMIT.problem(head) is not None:
        raise _ShownUsageError(f"--head {SOURCE_COMMIT.rule}", ctx)
    if source is not None:
        try:
            check_repository(source)
        except ValueError as error:
            raise _ShownUsageError(f"--source: {error}", ctx) from None
    try:
        host = code_host(project, settings)
    except ValueError as error:
        # code_host's message is value-free but for a host it has already made visible.
        raise _ShownUsageError(str(error), ctx) from None
    root = os.getcwd()
    try:
        found = service.changes(
            project=project,
            source=project if source is None else source,
            commit=commit,
            head=head,
            host=host,
            open_clone=lambda: GitRepository(root, git=settings.git),
        )
    except InvalidReleaseTreeError as error:
        for problem in error.problems:
            _print(str(problem), err=True)
        raise typer.Exit(1) from None
    except (RefusedError, service.ChangesError, GitError, GitHubError) as error:
        _print(str(error), err=True)
        raise typer.Exit(1) from None
    if output == Output.JSON:
        # ASCII JSON as it is: every control and non-ASCII character is escaped by JSON itself,
        # and ``visible`` would double a backslash and make a value with one invalid JSON.
        typer.echo(
            json.dumps(found.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"))
        )
    else:
        for artifact in found.artifacts:
            _print(f"{artifact.name} {artifact.version}")


@app.command("register", cls=_Command)
def register_command(
    ctx: typer.Context,
    artifact: Annotated[
        str,
        typer.Argument(metavar="ARTIFACT", help="The name of a declared artifact."),
    ],
    digest: Annotated[
        str,
        typer.Option(
            metavar="DIGEST",
            help="The digest of the image index CI built: sha256: and 64 lower-case hex digits.",
        ),
    ],
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Compute the registration and write nothing: no tag and no journal.",
        ),
    ] = False,
    head: Annotated[
        str | None,
        typer.Option(
            metavar="HEAD",
            help=(
                "The head of main to judge at: a full object name the caller has from the code "
                "host (in CI, the pushed commit). Default: the head of main as the code host "
                "gives it."
            ),
        ),
    ] = None,
    output: Annotated[
        str,
        typer.Option(
            metavar="text|json",
            help="text: the registration, then its tag message; json: the body of the API.",
        ),
    ] = Output.TEXT,
) -> None:
    """Register a build: verify its evidence, compute its version, and write its tags.

    Verifies the evidence of the digest and computes the registration from the clone in the
    current directory, the code host and the registry, then writes the rc tag on the commit
    with its message, through the code host, records it in the audit journal, and adds the
    registry tag of the version to the digest, with GORA_REGISTRY_TOKEN. With --dry-run nothing
    is written: no tag and no journal. Nothing is fetched. Exit 0 for a registration made,
    already made or, with --dry-run, that would be made; 1 for a refusal or a failure, nothing
    written, or a failure after the rc tag, which says so; 2 for a usage error; 3 for a
    registration made whose events the journal could not all record, each printed on standard
    error.
    """
    # The journal first (ADR-017, failure policy rule 1): before a value is checked, a setting
    # read, a request made or a clone opened. A dry run writes nothing and attaches none.
    journal = None if dry_run else _attach_journal(ctx)
    try:
        _register(ctx, artifact=artifact, digest=digest, head=head, output=output, journal=journal)
    finally:
        if journal is not None:
            journal.detach()


def _attach_journal(ctx: typer.Context) -> Attached:
    """The journal attached to ``gora.audit``: a location the environment gives wrongly is a
    usage error, one that cannot be opened, or a stream that is not usable, is exit 1."""
    try:
        target = resolve_journal(os.environ)
    except JournalPathError as error:
        raise _ShownUsageError(visible(str(error)), ctx) from None
    try:
        return attach(target)
    except OSError as error:
        _print(f"the audit journal cannot be used, and nothing is written: {error}", err=True)
        raise typer.Exit(1) from None


def _register(
    ctx: typer.Context,
    *,
    artifact: str,
    digest: str,
    head: str | None,
    output: str,
    journal: Attached | None,
) -> None:
    """The registration, with the journal attached unless it is a dry run (``journal`` None)."""
    if output not in set(Output):
        raise _ShownUsageError(NO_OUTPUT, ctx)
    # Every value is checked before a setting is read, a request made or a clone opened.
    if NAME.problem(artifact) is not None:
        raise _ShownUsageError(f"ARTIFACT {NAME.rule}", ctx)
    if DIGEST.problem(digest) is not None:
        raise _ShownUsageError(f"--digest {DIGEST.rule}", ctx)
    if head is not None and SOURCE_COMMIT.problem(head) is not None:
        raise _ShownUsageError(f"--head {SOURCE_COMMIT.rule}", ctx)
    settings = _settings(ctx)
    given: str | None = ctx.obj
    if given is None and not settings.project:
        raise _ShownUsageError(NO_PROJECT, ctx)
    project = given if given is not None else settings.project
    audit = None
    if journal is not None:
        try:
            audit = AuditLogger(actor(os.environ))
        except ValueError as error:
            _print(str(error), err=True)
            raise typer.Exit(1) from None
    try:
        host = code_host(project, settings)
        writer = None if audit is None else tag_writer(project, settings, audit=audit)
        tagger = None if audit is None else registry_tagger(settings, audit=audit)
    except ValueError as error:
        # The factories' messages are value-free but for a host they have already made visible.
        raise _ShownUsageError(str(error), ctx) from None
    root = os.getcwd()
    try:
        found = registration.register(
            project=project,
            artifact=artifact,
            digest=digest,
            head=head,
            host=host,
            open_clone=lambda: GitRepository(root, git=settings.git),
            registry=registry,
            verifier=SigstoreVerifier(),
            writer=writer,
            audit=audit,
            tagger=tagger,
        )
    except InvalidReleaseTreeError as error:
        for problem in error.problems:
            _print(str(problem), err=True)
        _report_unrecorded(journal, completed=False)
        raise typer.Exit(1) from None
    except EvidenceError as error:
        for path, reason in error.problems:
            _print(f"{path}: {reason}", err=True)
        _report_unrecorded(journal, completed=False)
        raise typer.Exit(1) from None
    except registration.RegistryTagError as error:
        # The rc tag is made and the registry tag is not: never "did not complete".
        _print(str(error), err=True)
        _report_unrecorded(journal, completed=False, rc_tag_made=True)
        raise typer.Exit(1) from None
    except (
        RefusedError,
        registration.RegistrationError,
        GitError,
        GitHubError,
        RegistryError,
    ) as error:
        _print(str(error), err=True)
        _report_unrecorded(journal, completed=False)
        raise typer.Exit(1) from None
    _show(found, output)
    # ADR-017, failure policy rule 2: the registration is made, and its answer is printed as on
    # exit 0; the events the journal missed follow it on standard error, and the exit is 3.
    if journal is not None and journal.journal.unrecorded:
        _report_unrecorded(journal, completed=True)
        raise typer.Exit(3)


def _report_unrecorded(
    journal: Attached | None,
    *,
    completed: bool,
    rc_tag_made: bool = False,
    what: str = "registration",
) -> None:
    """The events the journal could not record, after a statement of whether the registration
    (or, for ``what``, the run) completed (ADR-017, failure policy rules 2 and 3), or, when it
    stopped after the rc tag, that the rc tag is made and the registry tag is not: one JSON line
    each, in order."""
    if journal is None or not journal.journal.unrecorded:
        return
    missed = journal.journal.unrecorded
    if rc_tag_made:
        state = "the rc tag is made and the registry tag is not"
    elif completed:
        state = f"the {what} completed"
    else:
        state = f"the {what} did not complete"
    _print(
        f"{state}; {len(missed)} events were not recorded in the audit journal",
        err=True,
    )
    for line in missed:
        # An event is printable ASCII as AuditLogger writes it; ``visible`` would double each
        # backslash of its JSON, so it is applied only to a line that is not.
        typer.echo(line if line.isascii() and line.isprintable() else visible(line), err=True)


def _show(found: registration.Registration, output: str) -> None:
    """The answer on standard output: the API's body, or the registration and its message."""
    if output == Output.JSON:
        # ASCII JSON as it is, as in ``gora changes``.
        typer.echo(
            json.dumps(found.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"))
        )
    else:
        _print(f"{found.artifact} {found.version}")
        _print(f"tag:     {found.tag} at {found.commit} ({found.outcome})")
        _print(f"level:   {found.level.value if found.level is not None else 'none'}")
        _print("message:")
        # The message is the tag's text as it is; each line is shown indented, so no line of it
        # can pass for one of the lines above, and ``_print`` escapes what a line holds.
        for line in found.message.removesuffix("\n").split("\n"):
            _print(f"  {line}" if line else "")


def clock() -> datetime:
    """The time of a summary's computation: now, in UTC."""
    return datetime.now(UTC)


@app.command("summary", cls=_Command)
def summary_command(
    ctx: typer.Context,
    artifact: Annotated[
        str,
        typer.Argument(metavar="ARTIFACT", help="The name of a declared artifact."),
    ],
    digest: Annotated[
        str,
        typer.Option(
            metavar="DIGEST",
            help="The digest of the image index: sha256: and 64 lower-case hex digits.",
        ),
    ],
    head: Annotated[
        str | None,
        typer.Option(
            metavar="HEAD",
            help=(
                "The head of main whose release files are read: a full object name the caller "
                "has from the code host. Default: the head of main as the code host gives it."
            ),
        ),
    ] = None,
    output: Annotated[
        str,
        typer.Option(
            metavar="text|json",
            help="text: the outcome, then the predicate to sign; json: the body of the API.",
        ),
    ] = Output.TEXT,
) -> None:
    """Show the verification summary of a digest's evidence check, computed again.

    Verifies the evidence of the digest from the clone in the current directory, the code host
    and the registry, and prints the predicate of the SLSA verification summary for the
    policy's attester to sign (attest), or present when a summary it signed already records
    this result. Nothing is fetched and nothing is written: no attestation and no journal. Exit
    0 for attest and present; 1 for a refusal or a failure; 2 for a usage error.
    """
    if output not in set(Output):
        raise _ShownUsageError(NO_OUTPUT, ctx)
    # Every value is checked before a setting is read, a request made or a clone opened.
    if NAME.problem(artifact) is not None:
        raise _ShownUsageError(f"ARTIFACT {NAME.rule}", ctx)
    if DIGEST.problem(digest) is not None:
        raise _ShownUsageError(f"--digest {DIGEST.rule}", ctx)
    if head is not None and SOURCE_COMMIT.problem(head) is not None:
        raise _ShownUsageError(f"--head {SOURCE_COMMIT.rule}", ctx)
    settings = _settings(ctx)
    given: str | None = ctx.obj
    if given is None and not settings.project:
        raise _ShownUsageError(NO_PROJECT, ctx)
    project = given if given is not None else settings.project
    try:
        host = code_host(project, settings)
    except ValueError as error:
        # code_host's message is value-free but for a host it has already made visible.
        raise _ShownUsageError(str(error), ctx) from None
    root = os.getcwd()
    try:
        found = summary.summarize(
            project=project,
            artifact=artifact,
            digest=digest,
            head=head,
            host=host,
            open_clone=lambda: GitRepository(root, git=settings.git),
            registry=registry,
            verifier=SigstoreVerifier(),
            clock=clock,
        )
    except InvalidReleaseTreeError as error:
        for problem in error.problems:
            _print(str(problem), err=True)
        raise typer.Exit(1) from None
    except EvidenceError as error:
        for path, reason in error.problems:
            _print(f"{path}: {reason}", err=True)
        raise typer.Exit(1) from None
    except (
        RefusedError,
        registration.RegistrationError,
        summary.SummaryError,
        GitError,
        GitHubError,
        RegistryError,
    ) as error:
        _print(str(error), err=True)
        raise typer.Exit(1) from None
    if output == Output.JSON:
        # ASCII JSON as it is, as in ``gora changes``.
        body = found.model_dump(mode="json", by_alias=True)
        typer.echo(json.dumps(body, ensure_ascii=True, separators=(",", ":")))
        return
    _print(f"{found.artifact} {found.digest}")
    _print(f"outcome: {found.outcome}")
    if found.predicate is not None:
        _print("predicate:")
        # Indented JSON, each line shown as it is and indented, as a tag message is.
        predicate = found.predicate.model_dump(mode="json", by_alias=True)
        for line in json.dumps(predicate, ensure_ascii=True, indent=2).split("\n"):
            _print(f"  {line}")


NO_VERSION = (
    "GORA_VERSION is not a version: a state file records the GORA that wrote it, so nothing is "
    "written"
)
# What a dry run writes into no file: the version a promotion would record, when none is set.
DRY_RUN_VERSION = "0.0.0"


@app.command("reconcile", cls=_Command)
def reconcile_command(
    ctx: typer.Context,
    head: Annotated[
        str | None,
        typer.Option(
            metavar="COMMIT",
            help=(
                "The commit of main whose merge is checked: a full object name the caller has "
                "(in CI, the pushed commit). The release files are read at the head of main as "
                "the code host gives it."
            ),
        ),
    ] = None,
    status_context: Annotated[
        str | None,
        typer.Option(
            metavar="CONTEXT",
            help=(
                "The context of the status event that started the run: the run acts only for a "
                "verification of a stage that the policy names, as STAGE/ARTIFACT/NAME, and "
                "never for gora, GORA's own status."
            ),
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Compute the run and write nothing: no commit, no pull request, no journal.",
        ),
    ] = False,
    output: Annotated[
        str,
        typer.Option(
            metavar="text|json",
            help="text: one line for each artifact and stage; json: the body of the API.",
        ),
    ] = Output.TEXT,
) -> None:
    """Run the stage loop once: open, keep current and check GORA's promotion pull requests.

    For each artifact, in the first stage of the policy, opens the promotion pull request of the
    candidate the stage takes once the version the stage holds has finished its verifications
    (a pair whose holding has not is verifying, and nothing is opened), keeps an open one on the
    head of main, posts GORA's status gora and enables the code host's auto-merge, which merges;
    a later stage is not built. With --head, checks that the commit of main is a promotion
    GORA's trailers agree with. Writes only as GORA's App, with GORA_GITHUB_TOKEN; with
    --dry-run nothing is written. A status event that is not a verification of a stage, and
    gora, are ignored. Exit 0 for a run done, blocked, in-sync and verifying pairs included; 1
    for a refusal, a failure or a problem found; 2 for a usage error; 3 for a run done whose
    events the journal could not all record.
    """
    if output not in set(Output):
        raise _ShownUsageError(NO_OUTPUT, ctx)
    # GORA's own status starts a run (its token starts workflows), which does nothing: no read,
    # no write and no journal.
    if status_context is not None and loop.ignored_context(status_context):
        _show_reconciliation(
            loop.Reconciliation(outcome="ignored", head=None, merged=None, pairs=()), output
        )
        return
    journal = None if dry_run else _attach_journal(ctx)
    try:
        _reconcile(
            ctx,
            head=head,
            status_context=status_context,
            dry_run=dry_run,
            output=output,
            journal=journal,
        )
    finally:
        if journal is not None:
            journal.detach()


def _reconcile(
    ctx: typer.Context,
    *,
    head: str | None,
    status_context: str | None,
    dry_run: bool,
    output: str,
    journal: Attached | None,
) -> None:
    """The run, with the journal attached unless it is a dry run (``journal`` None)."""
    if head is not None and SOURCE_COMMIT.problem(head) is not None:
        raise _ShownUsageError(f"--head {SOURCE_COMMIT.rule}", ctx)
    if status_context is not None:
        try:
            loop.check_context(status_context)
        except ValueError as error:
            raise _ShownUsageError(f"--status-context: {error}", ctx) from None
    settings = _settings(ctx)
    given: str | None = ctx.obj
    if given is None and not settings.project:
        raise _ShownUsageError(NO_PROJECT, ctx)
    project = given if given is not None else settings.project
    written_by = build_info().version
    if not VERSION.is_valid(written_by):
        if not dry_run:
            _print(NO_VERSION, err=True)
            raise typer.Exit(1)
        written_by = DRY_RUN_VERSION
    try:
        audit = AuditLogger(CLI_ACTOR if journal is None else actor(os.environ))
    except ValueError as error:
        _print(str(error), err=True)
        raise typer.Exit(1) from None
    try:
        host = code_host(project, settings)
        promotions = promotion_host(project, settings, audit=audit)
    except ValueError as error:
        # The factories' messages are value-free but for a host they have already made visible.
        raise _ShownUsageError(str(error), ctx) from None
    notifier = None if dry_run else build_notifier(settings, SlackAdapter)
    root = os.getcwd()
    try:
        found = loop.reconcile(
            project=project,
            head=head,
            status_context=status_context,
            dry_run=dry_run,
            host=host,
            promotions=promotions,
            open_clone=lambda: GitRepository(root, git=settings.git),
            registry=registry,
            verifier=SigstoreVerifier(),
            clock=clock,
            audit=audit,
            written_by=written_by,
            app_id=settings.github_app_id,
            notifier=notifier,
        )
    except InvalidReleaseTreeError as error:
        for problem in error.problems:
            _print(str(problem), err=True)
        _report_unrecorded(journal, completed=False, what="run")
        raise typer.Exit(1) from None
    except (
        RefusedError,
        registration.RegistrationError,
        summary.SummaryError,
        GitError,
        GitHubError,
        RegistryError,
    ) as error:
        _print(str(error), err=True)
        _report_unrecorded(journal, completed=False, what="run")
        raise typer.Exit(1) from None
    _show_reconciliation(found, output)
    for channel in found.posted:
        _print(f"slack: posted to {channel}", err=output == Output.JSON)
    if notifier is not None and notifier.skipped is not None:
        _print(notifier.skipped, err=True)
    for warning in found.warnings:
        _print(warning, err=True)
    for issue in found.problems:
        _print(issue, err=True)
    unrecorded = journal is not None and journal.journal.unrecorded
    if unrecorded:
        _report_unrecorded(journal, completed=True, what="run")
    if found.problems:
        raise typer.Exit(1)
    if unrecorded:
        raise typer.Exit(3)


def _show_reconciliation(found: loop.Reconciliation, output: str) -> None:
    """The answer on standard output: the API's body, or one line for each pair."""
    if output == Output.JSON:
        # ASCII JSON as it is, as in ``gora changes``.
        typer.echo(
            json.dumps(found.model_dump(mode="json"), ensure_ascii=True, separators=(",", ":"))
        )
        return
    if found.outcome == "ignored":
        _print("ignored")
        return
    _print(f"head: {found.head}")
    if found.merged is not None:
        _print(f"merged: {found.merged.commit} ({found.merged.outcome})")
    for pair in found.pairs:
        line = f"{pair.stage}/{pair.artifact}: {pair.outcome}"
        if pair.version is not None:
            line += f" {pair.version} {pair.digest}"
        if pair.pull_request is not None:
            line += f" #{pair.pull_request.number} {pair.pull_request.url}"
        if pair.signature is not None:
            line += f" ({pair.signature})"
        if pair.reason is not None:
            line += f": {pair.reason}"
        _print(line)


if __name__ == "__main__":
    app()
