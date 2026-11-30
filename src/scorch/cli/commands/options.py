"""Options the cleanup commands share, declared once.

The action flags stay with their command: they differ in name and in what
they combine with. The cap and ``--verbose`` take their names and help from
the command's subject.
"""

from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Literal

import typer
from typer.models import OptionInfo

from scorch.cli.parsers import (
    Duration,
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


def _date_limit(
    side: Literal["before", "after"], parser: Callable[[str], datetime]
) -> OptionInfo:
    """``--before`` or ``--after``: a date or time that ``parser`` reads."""
    return typer.Option(
        envvar=f"SCORCH_{side.upper()}",
        parser=parser,
        metavar="DATE|TIME",
        help=(
            f"Only items from {side} this UTC date, or this time "
            "(YYYY-MM-DDTHH:MM[:SS], UTC unless it ends in an offset); the "
            "date or time itself is not included."
        ),
    )


Before = Annotated[datetime | None, _date_limit("before", parse_instant)]
After = Annotated[datetime | None, _date_limit("after", parse_after)]
OlderThan = Annotated[
    Duration | None,
    typer.Option(
        "--older-than",
        envvar="SCORCH_OLDER_THAN",
        parser=parse_older_than,
        metavar="DURATION",
        help="Only items older than this, for example 24h, 30d, 4w, 6m, or 1y.",
    ),
]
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
