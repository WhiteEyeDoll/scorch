"""Delete the user's own uploaded files, by channel scope or orphaned, or
preview the deletion."""

from collections.abc import Mapping
from datetime import datetime
from types import MappingProxyType
from typing import Annotated, Literal

import typer

from scorch.cli.commands.cleanup.flow import run_cleanup_command
from scorch.cli.commands.cleanup.request import cleanup_options
from scorch.cli.commands.options import (
    ExtraExclusions,
    Inclusions,
    PreviewOnly,
    all_dates_option,
    cap_option,
    cleanup_group,
    date_option,
    no_confirm_option,
    older_than_option,
    verbose_option,
)
from scorch.cli.failures import report_error
from scorch.cli.invocation import CliOptions
from scorch.cli.parsers import Duration, OptionChoice
from scorch.cli.provider_help import SelectorHelpCommand
from scorch.cli.subjects import FILES, SubjectOptions
from scorch.providers.models import FileScope

# --orphaned: your files shared nowhere you can see, only or also.
type OrphanedFiles = Literal["only", "also"]
_ORPHANED = OptionChoice[OrphanedFiles](OrphanedFiles)
_FILES_SCOPES: Mapping[OrphanedFiles | None, FileScope] = MappingProxyType(
    {None: "channels", "only": "orphaned", "also": "channels_and_orphaned"}
)

files_app = cleanup_group("Delete your own uploaded files.")


@files_app.command("delete", cls=SelectorHelpCommand)
def delete(  # noqa: PLR0913 - Typer declares one parameter per option.
    ctx: typer.Context,
    *,
    include: Inclusions = None,
    exclude: ExtraExclusions = None,
    orphaned: Annotated[
        OrphanedFiles | None,
        typer.Option(
            "--orphaned",
            parser=_ORPHANED.parse,
            metavar=_ORPHANED.metavar,
            help=(
                "Clean up your uploads shared in no channel you can see: only "
                "those, or those as well."
            ),
        ),
    ] = None,
    before: Annotated[datetime | None, date_option(FILES, "before")] = None,
    after: Annotated[datetime | None, date_option(FILES, "after")] = None,
    older_than: Annotated[Duration | None, older_than_option(FILES)] = None,
    all_dates: Annotated[bool, all_dates_option(FILES)] = False,
    everywhere: Annotated[
        bool,
        typer.Option(
            "--everywhere",
            help=(
                "Delete a file everywhere it is shared, not only in the selected "
                "channels; an excluded channel still keeps it."
            ),
        ),
    ] = False,
    preview: PreviewOnly = False,
    cap: Annotated[int | None, cap_option(FILES)] = None,
    skip_confirmation: Annotated[bool, no_confirm_option(FILES.words(None))] = False,
    verbose: Annotated[bool, verbose_option(FILES)] = False,
) -> None:
    """Delete your files permanently, after you confirm the plan."""
    invocation: CliOptions = ctx.obj
    only = orphaned == "only"
    if only and include is not None:
        report_error(
            invocation.output_format,
            "invalid_options",
            "--orphaned only selects share-less files and cannot be combined with "
            "--include.",
        )
    if only and exclude is not None:
        report_error(
            invocation.output_format,
            "invalid_options",
            "--orphaned only selects files with no share you can see, so "
            "--exclude cannot protect anything; leave it out.",
        )
    if only and everywhere:
        report_error(
            invocation.output_format,
            "invalid_options",
            "--orphaned only selects files with no share you can see, so "
            "--everywhere has nothing to reach; leave it out.",
        )
    own = SubjectOptions(
        files_scope=_FILES_SCOPES[orphaned],
        file_reach="everywhere" if everywhere else "selected",
    )
    run_cleanup_command(invocation, FILES, cleanup_options(ctx, own))
