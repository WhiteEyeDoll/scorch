"""What a cleanup command was asked, and the checks made before signing in."""

from datetime import UTC, datetime

import typer
from pydantic import ValidationError

from scorch.application.config import WorkspaceAlias
from scorch.cleanup import TimeBounds
from scorch.cli.console import interactive
from scorch.cli.failures import report_error
from scorch.cli.invocation import CliOptions, OutputFormat
from scorch.cli.parsers import Duration, option_references
from scorch.cli.reports import RunMode
from scorch.cli.subjects import DiscoveryRequest, Subject, SubjectOptions
from scorch.models import ReadOnlyMap, Record
from scorch.providers.models import ChannelReference, OpaqueId, UtcTimestamp


class ChannelOptions(Record):
    """The run's ``--include`` override and its added ``--exclude`` references,
    as ``option_references`` checked them: stripped, nonblank, without repeats.
    """

    include: tuple[ChannelReference, ...] | None = None
    exclude: tuple[ChannelReference, ...] = ()


class DateOptions(Record):
    """The date-limit options as given, checked together by ``time_bounds()``.

    ``before`` is the excluded end the option names, and ``after`` the first
    instant after the date or time it names.
    """

    before: UtcTimestamp | None = None
    after: UtcTimestamp | None = None
    older_than: Duration | None = None
    # --all-dates: no limit, chosen explicitly.
    all_dates: bool = False

    @property
    def limited(self) -> bool:
        """Whether any date limit was given."""
        return any(
            limit is not None for limit in (self.before, self.after, self.older_than)
        )


class CleanupOptions(Record):
    """The options of one cleanup command, as given on its command line.

    ``own`` holds the options only one subject has.
    """

    channels: ChannelOptions = ChannelOptions()
    dates: DateOptions = DateOptions()
    cap: int | None = None
    mode: RunMode = "preview"
    skip_confirmation: bool = False
    verbose: bool = False
    own: SubjectOptions = SubjectOptions()
    # A preview's own command line without --preview, which makes its change;
    # None when the line cannot be told apart, such as with --preview twice.
    change_command: tuple[str, ...] | None = None


def _change_command(ctx: typer.Context) -> tuple[str, ...] | None:
    """The command line as typed, without its one ``--preview``."""
    arguments: tuple[str, ...] = ctx.meta.get("arguments", ())
    if arguments.count("--preview") != 1:
        return None
    return ("scorch", *(argument for argument in arguments if argument != "--preview"))


_PREVIEW_AND_NO_CONFIRM = (
    "--preview shows the plan and changes nothing, and --no-confirm makes the "
    "change without asking; choose one."
)


def cleanup_options(
    ctx: typer.Context, own: SubjectOptions | None = None
) -> CleanupOptions:
    """The options of one cleanup subcommand: those every one declares alike,
    read from what Click parsed, and the subject's own.

    The shared options are declared once in ``commands.options`` and named
    the same in every cleanup subcommand, so their values are read here
    instead of being handed on one by one. ``--preview`` makes the run a
    preview; it contradicts ``--no-confirm``, which is refused here, before
    anything else is checked.
    """
    given = ctx.params
    invocation: CliOptions = ctx.obj
    if given["preview"] and given["skip_confirmation"]:
        report_error(
            invocation.output_format, "invalid_options", _PREVIEW_AND_NO_CONFIRM
        )
    # Click holds a repeatable option that was not given as an empty tuple.
    include = given["include"] or None
    return CleanupOptions(
        channels=ChannelOptions(
            include=None
            if include is None
            else option_references(include, flag="--include"),
            exclude=option_references(given["exclude"], flag="--exclude"),
        ),
        dates=DateOptions(
            before=given["before"],
            after=given["after"],
            older_than=given["older_than"],
            all_dates=given["all_dates"],
        ),
        cap=given["cap"],
        mode="preview" if given["preview"] else "apply",
        skip_confirmation=given["skip_confirmation"],
        verbose=given["verbose"],
        own=own or SubjectOptions(),
        change_command=_change_command(ctx) if given["preview"] else None,
    )


class RunRequest(Record):
    """Everything one cleanup run does, decided before entering asyncio."""

    options: CleanupOptions
    output_format: OutputFormat
    workspace: WorkspaceAlias
    # The scope as sent to the provider: pinned references as their IDs.
    discovery: DiscoveryRequest
    # The saved reference that pinned each conversation ID.
    pinned_by: ReadOnlyMap[OpaqueId, ChannelReference]
    # Whether pins.yaml has a record for this workspace, even an empty one.
    pinned: bool
    # With a record: saved names sent as written, saved after ``pin`` ran, and
    # the --include override, never pinned.
    unpinned: tuple[ChannelReference, ...] = ()
    typed: tuple[ChannelReference, ...] = ()


_NO_TIME_BETWEEN = (
    "--after and the --before or --older-than limit leave no time between them; "
    "a date excludes its whole day, a time only itself."
)


def _end(invocation: CliOptions, dates: DateOptions) -> datetime | None:
    if dates.before is not None:
        return dates.before
    if dates.older_than is None:
        return None
    try:
        return dates.older_than.before(datetime.now(UTC))
    except OverflowError:
        report_error(
            invocation.output_format,
            "invalid_dates",
            "Older-than cutoff is outside the supported date range.",
        )


_DATES_REQUIRED = (
    "Choose the dates: give --older-than, --before, or --after, or --all-dates "
    "to cover every date."
)


def time_bounds(invocation: CliOptions, dates: DateOptions) -> TimeBounds:
    """Check the date options together and fix the rolling cutoff once.

    Every run, a preview too, names its dates: a limit, or --all-dates, which
    no environment variable can give, so an unattended run whose limit went
    missing stops instead of covering every date.
    """
    if dates.all_dates == dates.limited:
        report_error(
            invocation.output_format,
            "invalid_dates",
            "--all-dates cannot be combined with a date limit."
            if dates.all_dates
            else _DATES_REQUIRED,
        )
    if dates.before is not None and dates.older_than is not None:
        report_error(
            invocation.output_format,
            "invalid_dates",
            "--before and --older-than are mutually exclusive.",
        )
    try:
        return TimeBounds(start=dates.after, end=_end(invocation, dates))
    except ValidationError as error:
        # The parsers give aware instants, so the one refusal the options can
        # cause is limits that leave no time between them; anything else is a
        # defect, which the command's error boundary reports as one.
        if error.errors()[0]["type"] != "no_time_between":
            raise
        report_error(invocation.output_format, "invalid_dates", _NO_TIME_BETWEEN)


def require_confirmable(
    invocation: CliOptions, subject: Subject, options: CleanupOptions
) -> None:
    """A change that cannot ask for its confirmation word needs --no-confirm.

    That is a change in JSON mode, or one without a terminal on standard input;
    every later step can then rely on being able to prompt when it must.
    """
    if (
        options.mode == "apply"
        and not options.skip_confirmation
        and (invocation.output_format == "json" or not interactive())
    ):
        report_error(
            invocation.output_format,
            "confirmation_required",
            f"{subject.label} cannot ask you to type "
            f"{subject.words(options.own.action).confirm} in JSON mode or without "
            "a terminal; review a preview, then add --no-confirm. No changes were "
            "made.",
        )
