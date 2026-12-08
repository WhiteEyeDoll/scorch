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
    parse_after,
    parse_count,
    parse_instant,
    parse_older_than,
)
from scorch.cli.provider_help import ProviderHelpGroup
from scorch.cli.subjects import Subject


def cleanup_group(help_: str) -> typer.Typer:
    """A cleanup command, whose subcommands preview or change; on its own it
    shows its help."""
    return typer.Typer(
        cls=ProviderHelpGroup,
        no_args_is_help=True,
        add_completion=False,
        help=(
            f"{help_} Each subcommand shows its plan and asks you to type its "
            "name, such as DELETE, before changing anything, unless --no-confirm "
            "is given; with --preview it only shows the plan."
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
    typer.Option("--no-confirm", help="Skip the confirmation, such as typing DELETE."),
]
PreviewOnly = Annotated[
    bool,
    typer.Option(
        "--preview",
        help=(
            "Only show the plan this command would carry out; nothing is changed. "
            "Cannot be combined with --no-confirm."
        ),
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
            "Safety cap: stop before changing anything if more than COUNT "
            f"{subject.plural} are found."
        ),
    )


def verbose_option(subject: Subject) -> OptionInfo:
    """``--verbose``: show the subject's private content."""
    return typer.Option(
        "--verbose", "-v", envvar="SCORCH_VERBOSE", help=subject.verbose_help
    )
