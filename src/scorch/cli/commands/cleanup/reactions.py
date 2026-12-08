"""Preview and remove the user's own emoji reactions within the channel scope."""

from datetime import datetime
from typing import Annotated

import typer

from scorch.cli.commands.cleanup.flow import run_cleanup_command
from scorch.cli.commands.cleanup.request import cleanup_options
from scorch.cli.commands.options import (
    CONFIRMED,
    ExtraExclusions,
    Inclusions,
    SkipConfirmation,
    all_dates_option,
    cap_option,
    date_option,
    older_than_option,
    verbose_option,
)
from scorch.cli.invocation import CliOptions
from scorch.cli.parsers import Duration
from scorch.cli.subjects import REACTIONS, SubjectOptions


def reactions(  # noqa: PLR0913 - Typer declares one parameter per option.
    ctx: typer.Context,
    *,
    include: Inclusions = None,
    exclude: ExtraExclusions = None,
    scan: Annotated[
        bool,
        typer.Option(
            "--scan",
            help=(
                "Read channel history for the date range instead of listing your "
                "reactions directly; automatic when the credentials cannot list them."
            ),
        ),
    ] = False,
    before: Annotated[datetime | None, date_option(REACTIONS, "before")] = None,
    after: Annotated[datetime | None, date_option(REACTIONS, "after")] = None,
    older_than: Annotated[Duration | None, older_than_option(REACTIONS)] = None,
    all_dates: Annotated[bool, all_dates_option(REACTIONS)] = False,
    remove: Annotated[
        bool,
        typer.Option(
            "--remove",
            help=(f"Remove the reactions; {CONFIRMED}."),
        ),
    ] = False,
    cap: Annotated[int | None, cap_option(REACTIONS)] = None,
    skip_confirmation: SkipConfirmation = False,
    verbose: Annotated[bool, verbose_option(REACTIONS)] = False,
) -> None:
    """Preview your emoji reactions; remove them with --remove after confirmation."""
    invocation: CliOptions = ctx.obj
    run_cleanup_command(
        invocation,
        REACTIONS,
        cleanup_options(ctx, change=remove, own=SubjectOptions(scan=scan)),
    )
