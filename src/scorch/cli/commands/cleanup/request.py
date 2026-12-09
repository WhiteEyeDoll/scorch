"""What a cleanup command was asked, and the checks made before signing in."""

from collections.abc import Callable
from datetime import UTC, datetime

import typer
from pydantic import ValidationError

from scorch.application.runs import RunChannels, RunMode
from scorch.application.subjects import SubjectOptions
from scorch.cleanup import TimeBounds
from scorch.cli.console import interactive
from scorch.cli.failures import report_error
from scorch.cli.invocation import CliOptions
from scorch.cli.parsers import Duration, first_after, option_references
from scorch.cli.subjects import Subject
from scorch.models import Record
from scorch.providers.models import UtcTimestamp


class DateOptions(Record):
    """The date-limit options as given, checked together by ``time_bounds()``.

    ``before`` is the excluded end the option names, and ``after`` the first
    instant after the date or time it names. ``older_than`` and
    ``newer_than`` are their rolling forms, fixed by ``time_bounds()``.
    """

    before: UtcTimestamp | None = None
    after: UtcTimestamp | None = None
    older_than: Duration | None = None
    newer_than: Duration | None = None
    # --all-dates: no limit, chosen explicitly.
    all_dates: bool = False

    @property
    def limited(self) -> bool:
        """Whether any date limit was given."""
        return any(
            limit is not None
            for limit in (self.before, self.after, self.older_than, self.newer_than)
        )


class CleanupOptions(Record):
    """The options of one cleanup command, as given on its command line.

    ``channels`` holds ``--include`` and ``--exclude`` as ``option_references``
    checked them, and ``own`` the options only one subject has.
    """

    channels: RunChannels = RunChannels()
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


def cleanup_options(ctx: typer.Context, own: SubjectOptions) -> CleanupOptions:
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
        channels=RunChannels(
            include=None
            if include is None
            else option_references(include, flag="--include"),
            exclude=option_references(given["exclude"], flag="--exclude"),
        ),
        dates=DateOptions(
            before=given["before"],
            after=given["after"],
            older_than=given["older_than"],
            newer_than=given["newer_than"],
            all_dates=given["all_dates"],
        ),
        cap=given["cap"],
        mode="preview" if given["preview"] else "apply",
        skip_confirmation=given["skip_confirmation"],
        verbose=given["verbose"],
        own=own,
        change_command=_change_command(ctx) if given["preview"] else None,
    )


_NO_TIME_BETWEEN = (
    "The lower limit, --after or --newer-than, and the upper limit, --before or "
    "--older-than, leave no time between them; a date excludes its whole day, a "
    "time only itself."
)


def _cutoff(
    invocation: CliOptions,
    back: Callable[[datetime], datetime],
    now: datetime,
    *,
    flag: str,
) -> datetime:
    """``now`` moved back by ``back``, a duration's method for the limit it
    sets; a cutoff the calendar cannot hold is a date error."""
    try:
        return back(now)
    except OverflowError:
        report_error(
            invocation.output_format,
            "invalid_dates",
            f"The {flag} cutoff is outside the supported date range.",
        )


def _limits(invocation: CliOptions, dates: DateOptions) -> TimeBounds:
    """The limits as given, with each rolling cutoff fixed from one moment;
    both exclude their own instant."""
    now = datetime.now(UTC)
    start = dates.after
    if dates.newer_than is not None:
        start = first_after(
            _cutoff(invocation, dates.newer_than.start_before, now, flag="--newer-than")
        )
    end = dates.before
    if dates.older_than is not None:
        end = _cutoff(invocation, dates.older_than.end_before, now, flag="--older-than")
    return TimeBounds(start=start, end=end)


_DATES_REQUIRED = (
    "Choose the dates: give --older-than, --newer-than, --before, or --after, or "
    "--all-dates to cover every date."
)


def time_bounds(invocation: CliOptions, dates: DateOptions) -> TimeBounds:
    """Check the date options together and fix the rolling cutoffs once.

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
    # Each pair names one limit twice: as a date or time, and as a duration
    # back from now.
    for fixed, rolling, flags in (
        (dates.before, dates.older_than, "--before and --older-than"),
        (dates.after, dates.newer_than, "--after and --newer-than"),
    ):
        if fixed is not None and rolling is not None:
            report_error(
                invocation.output_format,
                "invalid_dates",
                f"{flags} are mutually exclusive.",
            )
    try:
        return _limits(invocation, dates)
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
        confirm = subject.words(options.own.messages.action).confirm
        report_error(
            invocation.output_format,
            "confirmation_required",
            f"{subject.label} cannot ask you to type {confirm} in JSON mode or without "
            "a terminal; review a preview, then add --no-confirm. No changes were "
            "made.",
        )
