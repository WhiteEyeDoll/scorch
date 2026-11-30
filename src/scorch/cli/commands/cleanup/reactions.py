"""Preview and remove the user's own emoji reactions within the channel scope."""

from typing import Annotated

import typer

from scorch.cli.commands.cleanup.flow import run_cleanup_command
from scorch.cli.commands.cleanup.request import cleanup_options
from scorch.cli.commands.options import (
    CONFIRMED,
    After,
    Before,
    ExtraExclusions,
    Inclusions,
    OlderThan,
    SkipConfirmation,
    cap_option,
    verbose_option,
)
from scorch.cli.invocation import CliOptions
from scorch.cli.subjects import REACTIONS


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
    before: Before = None,
    after: After = None,
    older_than: OlderThan = None,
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
        cleanup_options(ctx, change=remove, scan=scan),
    )
