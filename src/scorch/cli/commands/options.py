"""Options the cleanup commands share, declared once.

The action flags stay with their command: they differ in name and in what
they combine with. The cap and ``--verbose`` take their names and help from
the command's subject.
"""

from typing import Annotated, Literal

import typer
from typer.models import OptionInfo

from scorch.cli.parsers import (
    parse_after,
    parse_count,
    parse_instant,
    parse_older_than,
)
from scorch.cli.subjects import Subject

# A channel reference in the provider's own syntax, which its help panel
# describes; the option itself names no provider's forms.
REFERENCE = "REFERENCE"

Inclusions = Annotated[
    list[str] | None,
    typer.Option(
        "--include",
        metavar=REFERENCE,
        help=(
            "What to clean up in this run instead of the saved inclusions (saved "
            "exclusions still apply); repeat for several."
        ),
    ),
]
ExtraExclusions = Annotated[
    list[str] | None,
    typer.Option(
        "--exclude",
        metavar=REFERENCE,
        help="Extra places to protect in this run; repeat for several.",
    ),
]


def date_option(subject: Subject, side: Literal["before", "after"]) -> OptionInfo:
    """``--before`` or ``--after`` for the subject: a date or a time."""
    return typer.Option(
        envvar=f"SCORCH_{side.upper()}",
        parser=parse_instant if side == "before" else parse_after,
        metavar="DATE|TIME",
        help=(
            f"Only {subject.dated} from {side} this UTC date, or this time "
            "(YYYY-MM-DDTHH:MM[:SS], UTC unless it ends in an offset); the "
            "date or time itself is not included."
        ),
    )


def older_than_option(subject: Subject) -> OptionInfo:
    """``--older-than`` for the subject: a duration back from now."""
    return typer.Option(
        "--older-than",
        envvar="SCORCH_OLDER_THAN",
        parser=parse_older_than,
        metavar="DURATION",
        help=(
            f"Only {subject.dated} older than this, for example 24h, 30d, 4w, "
            "6m, or 1y."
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
            f"Cover {subject.dated} of every date. A run needs either this or "
            "--older-than, --before, or --after."
        ),
    )


SkipConfirmation = Annotated[
    bool,
    typer.Option("--no-confirm", help="Skip the DELETE confirmation."),
]
# How every change flag is confirmed, as its help says.
CONFIRMED = "asks you to type DELETE unless --no-confirm is given"


def cap_option(subject: Subject) -> OptionInfo:
    """The subject's blast-radius cap, such as ``--max-messages COUNT``."""
    return typer.Option(
        subject.cap_flag,
        envvar=subject.cap_envvar,
        parser=parse_count,
        metavar="COUNT",
        help=(
            "Safety cap: stop before changing anything if more than COUNT "
            f"{subject.plural} are found."
        ),
    )


def verbose_option(subject: Subject) -> OptionInfo:
    """``--verbose``: show the subject's private content."""
    return typer.Option(
        "--verbose", "-v", envvar="SCORCH_VERBOSE", help=subject.verbose_help
    )
