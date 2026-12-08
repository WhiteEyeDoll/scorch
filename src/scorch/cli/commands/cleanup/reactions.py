"""Remove the user's own emoji reactions within the channel scope, or preview
the removal."""

from datetime import datetime
from typing import Annotated

import typer

from scorch.cli.commands.cleanup.flow import run_cleanup_command
from scorch.cli.commands.cleanup.request import cleanup_options
from scorch.cli.commands.options import (
    ExtraExclusions,
    Inclusions,
    PreviewOnly,
    SkipConfirmation,
    all_dates_option,
    cap_option,
    cleanup_group,
    date_option,
    older_than_option,
    verbose_option,
)
from scorch.cli.parsers import Duration
from scorch.cli.provider_help import ProviderHelpCommand
from scorch.cli.subjects import REACTIONS, SubjectOptions

reactions_app = cleanup_group("Remove your own emoji reactions in the chosen channels.")


@reactions_app.command("remove", cls=ProviderHelpCommand)
def remove(  # noqa: PLR0913 - Typer declares one parameter per option.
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
    preview: PreviewOnly = False,
    cap: Annotated[int | None, cap_option(REACTIONS)] = None,
    skip_confirmation: SkipConfirmation = False,
    verbose: Annotated[bool, verbose_option(REACTIONS)] = False,
) -> None:
    """Remove your reactions, after you confirm the plan; messages stay."""
    own = SubjectOptions(scan=scan)
    run_cleanup_command(ctx.obj, REACTIONS, cleanup_options(ctx, own))
