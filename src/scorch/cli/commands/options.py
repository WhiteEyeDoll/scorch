"""Options the cleanup commands share, declared once.

Each cleanup command is a group whose subcommands, such as ``delete``,
change what their plan holds after confirmation, or with ``--preview`` only
show it. A fallback stays a flag of the subcommand it modifies. The cap and
``--verbose`` take their names and help from the command's subject.
"""

from typing import Annotated, Literal

import typer
from typer.models import OptionInfo

from scorch.cli.parsers import (
    OptionChoice,
    parse_after,
    parse_count,
    parse_duration,
    parse_instant,
)
from scorch.cli.provider_help import SelectorHelpGroup
from scorch.cli.subjects import ActionWords, Subject


def cleanup_group(summary: str) -> typer.Typer:
    """A cleanup command, whose subcommands preview or change; on its own it
    shows its help. ``summary`` is what the command list shows."""
    return typer.Typer(
        cls=SelectorHelpGroup,
        no_args_is_help=True,
        add_completion=False,
        short_help=summary,
        help=(
            f"{summary} Each subcommand shows its plan and changes it only after "
            "you confirm; with --preview it only shows the plan."
        ),
    )


# A channel reference in the provider's own syntax, which its help panel
# describes; the option itself names no provider's forms.
REFERENCE = "REFERENCE"

Inclusions = Annotated[
    list[str] | None,
    typer.Option(
        "--include",
        metavar=REFERENCE,
        help=(
            "Channels to clean up instead of the saved ones; saved exclusions still "
            "apply."
        ),
    ),
]
ExtraExclusions = Annotated[
    list[str] | None,
    typer.Option(
        "--exclude",
        metavar=REFERENCE,
        help="More channels to leave out, besides the saved exclusions.",
    ),
]


def date_option(subject: Subject, side: Literal["before", "after"]) -> OptionInfo:
    """``--before`` or ``--after`` for the subject: a date or a time."""
    return typer.Option(
        envvar=f"SCORCH_{side.upper()}",
        parser=parse_instant if side == "before" else parse_after,
        metavar="DATE|TIME",
        help=(
            f"Only {subject.dated} from {side} this date or time, such as "
            "2026-01-31, 2026-01-31T12:00, or 2026-01-31T12:00+02:00; UTC unless "
            "an offset is given."
        ),
    )


def age_option(subject: Subject, side: Literal["older", "newer"]) -> OptionInfo:
    """``--older-than`` or ``--newer-than`` for the subject: a duration back
    from now."""
    return typer.Option(
        f"--{side}-than",
        envvar=f"SCORCH_{side.upper()}_THAN",
        parser=parse_duration,
        metavar="DURATION",
        help=(
            f"Only {subject.dated} {side} than this, such as "
            + ("30d or 1y." if side == "older" else "2h or 7d.")
        ),
    )


def all_dates_option(subject: Subject) -> OptionInfo:
    """``--all-dates``: the explicit choice of no date limit.

    It has no environment variable, so a run never covers every date because
    a variable holding its limit went missing.
    """
    return typer.Option(
        "--all-dates",
        help=(
            f"Cover {subject.dated} of every date; a run needs this or a date limit."
        ),
    )


# Whether a cleanup covers a further kind of item only, or as well as the
# items in its channels, as files' --orphaned and messages' --scheduled do.
type OnlyOrAlso = Literal["only", "also"]
_ONLY_OR_ALSO = OptionChoice[OnlyOrAlso](OnlyOrAlso)


def only_or_also_option(flag: str, summary: str) -> OptionInfo:
    """An option such as ``--orphaned only|also``; ``summary`` is its help."""
    return typer.Option(
        flag, parser=_ONLY_OR_ALSO.parse, metavar=_ONLY_OR_ALSO.metavar, help=summary
    )


def no_confirm_option(words: ActionWords) -> OptionInfo:
    """``--no-confirm``, naming the word it skips, such as DELETE."""
    return typer.Option(
        "--no-confirm",
        help=f"Skip typing {words.confirm} to confirm.",
    )


PreviewOnly = Annotated[
    bool,
    typer.Option(
        "--preview",
        help="Show the plan without changing anything.",
    ),
]


def cap_option(subject: Subject) -> OptionInfo:
    """The subject's blast-radius cap, such as ``--max-messages COUNT``."""
    return typer.Option(
        subject.cap_flag,
        envvar=subject.cap_envvar,
        parser=parse_count,
        metavar="COUNT",
        help=(
            f"Stop before changing anything if more than COUNT {subject.capped} "
            "are found."
        ),
    )


def verbose_option(subject: Subject) -> OptionInfo:
    """``--verbose``: show the subject's private content."""
    return typer.Option(
        "--verbose", "-v", envvar="SCORCH_VERBOSE", help=subject.verbose_help
    )
