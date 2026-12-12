"""Remove the user's own emoji reactions within the channel scope, or preview
the removal."""

from datetime import datetime
from typing import Annotated

import typer

from scorch.application.subjects import SubjectOptions
from scorch.cleanup import ReactionRequest
from scorch.cli.commands.cleanup.flow import run_cleanup_command
from scorch.cli.commands.cleanup.request import cleanup_options
from scorch.cli.commands.options import (
    ExtraExclusions,
    Inclusions,
    PreviewOnly,
    age_option,
    all_dates_option,
    cap_option,
    cleanup_group,
    date_option,
    no_confirm_option,
    verbose_option,
)
from scorch.cli.parsers import Duration
from scorch.cli.provider_help import SelectorHelpCommand
from scorch.cli.subjects import REACTIONS

reactions_app = cleanup_group("Remove your own emoji reactions.")


@reactions_app.command(REACTIONS.change, cls=SelectorHelpCommand)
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
                "Find your reactions by reading channel history instead of the "
                "service's index."
            ),
        ),
    ] = False,
    before: Annotated[datetime | None, date_option(REACTIONS, "before")] = None,
    after: Annotated[datetime | None, date_option(REACTIONS, "after")] = None,
    older_than: Annotated[Duration | None, age_option(REACTIONS, "older")] = None,
    newer_than: Annotated[Duration | None, age_option(REACTIONS, "newer")] = None,
    all_dates: Annotated[bool, all_dates_option(REACTIONS)] = False,
    preview: PreviewOnly = False,
    cap: Annotated[int | None, cap_option(REACTIONS)] = None,
    skip_confirmation: Annotated[
        bool, no_confirm_option(REACTIONS.words(None))
    ] = False,
    verbose: Annotated[bool, verbose_option(REACTIONS)] = False,
) -> None:
    """Remove your reactions, after you confirm the plan; the messages stay."""
    own = SubjectOptions(reactions=ReactionRequest(scan=scan))
    run_cleanup_command(ctx.obj, REACTIONS, cleanup_options(ctx, own))
