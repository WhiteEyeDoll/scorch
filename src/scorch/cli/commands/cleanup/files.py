"""Preview and delete the user's own uploaded files, by channel scope or orphaned."""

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
from scorch.cli.failures import report_error
from scorch.cli.invocation import CliOptions
from scorch.cli.parsers import Duration
from scorch.cli.subjects import FILES, SubjectOptions
from scorch.providers.models import FileScope


def files(  # noqa: PLR0913 - Typer declares one parameter per option.
    ctx: typer.Context,
    *,
    include: Inclusions = None,
    exclude: ExtraExclusions = None,
    orphaned: Annotated[
        bool,
        typer.Option(
            "--orphaned",
            help=(
                "Your uploads that are no longer shared in any channel, instead of "
                "files in the chosen channels."
            ),
        ),
    ] = False,
    with_orphaned: Annotated[
        bool,
        typer.Option(
            "--with-orphaned",
            help=(
                "Also your uploads that are no longer shared in any channel, from "
                "the whole workspace, besides the files in the chosen channels."
            ),
        ),
    ] = False,
    before: Annotated[datetime | None, date_option(FILES, "before")] = None,
    after: Annotated[datetime | None, date_option(FILES, "after")] = None,
    older_than: Annotated[Duration | None, older_than_option(FILES)] = None,
    all_dates: Annotated[bool, all_dates_option(FILES)] = False,
    delete: Annotated[
        bool,
        typer.Option(
            "--delete",
            help=(f"Delete the files; {CONFIRMED}."),
        ),
    ] = False,
    everywhere: Annotated[
        bool,
        typer.Option(
            "--everywhere",
            help=(
                "Delete a file that is also shared in channels you did not choose "
                "everywhere it is shared, unless an excluded channel holds it. "
                "Without it, such a file is only taken out of the chosen channels."
            ),
        ),
    ] = False,
    cap: Annotated[int | None, cap_option(FILES)] = None,
    skip_confirmation: SkipConfirmation = False,
    verbose: Annotated[bool, verbose_option(FILES)] = False,
) -> None:
    """Preview your uploaded files; delete them with --delete after confirmation."""
    invocation: CliOptions = ctx.obj
    if orphaned and with_orphaned:
        report_error(
            invocation.output_format,
            "invalid_options",
            "--orphaned selects only share-less files and --with-orphaned adds them "
            "to the chosen channels' files; choose one.",
        )
    if orphaned and include is not None:
        report_error(
            invocation.output_format,
            "invalid_options",
            "--orphaned selects share-less files and cannot be combined with "
            "--include.",
        )
    if orphaned and exclude is not None:
        report_error(
            invocation.output_format,
            "invalid_options",
            "--orphaned selects files that are shared nowhere, so --exclude "
            "cannot protect anything; leave it out.",
        )
    if orphaned and everywhere:
        report_error(
            invocation.output_format,
            "invalid_options",
            "--orphaned selects files that are shared nowhere, so --everywhere "
            "has nothing to reach; leave it out.",
        )
    if orphaned:
        files_scope: FileScope = "orphaned"
    elif with_orphaned:
        files_scope = "channels_and_orphaned"
    else:
        files_scope = "channels"
    run_cleanup_command(
        invocation,
        FILES,
        cleanup_options(
            ctx,
            change=delete,
            own=SubjectOptions(
                files_scope=files_scope,
                file_reach="everywhere" if everywhere else "selected",
            ),
        ),
    )
