"""Delete or redact the user's own messages in the selected channels, or
preview either."""

from datetime import datetime
from typing import Annotated

import typer

from scorch.application.subjects import SubjectOptions
from scorch.cleanup import MessageAction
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
from scorch.cli.subjects import MESSAGES

messages_app = cleanup_group("Delete or redact your own messages.")


def _run(ctx: typer.Context, action: MessageAction) -> None:
    options = cleanup_options(ctx, SubjectOptions(action=action))
    run_cleanup_command(ctx.obj, MESSAGES, options)


@messages_app.command(MESSAGES.words("delete").subcommand, cls=SelectorHelpCommand)
def delete(  # noqa: PLR0913 - Typer declares one parameter per option.
    ctx: typer.Context,
    *,
    include: Inclusions = None,
    exclude: ExtraExclusions = None,
    before: Annotated[datetime | None, date_option(MESSAGES, "before")] = None,
    after: Annotated[datetime | None, date_option(MESSAGES, "after")] = None,
    older_than: Annotated[Duration | None, age_option(MESSAGES, "older")] = None,
    newer_than: Annotated[Duration | None, age_option(MESSAGES, "newer")] = None,
    all_dates: Annotated[bool, all_dates_option(MESSAGES)] = False,
    redact_on_failure: Annotated[
        bool,
        typer.Option(
            "--redact-on-failure",
            help="Redact a message the service refuses to delete.",
        ),
    ] = False,
    preview: PreviewOnly = False,
    cap: Annotated[int | None, cap_option(MESSAGES)] = None,
    skip_confirmation: Annotated[
        bool, no_confirm_option(MESSAGES.words("delete"))
    ] = False,
    verbose: Annotated[bool, verbose_option(MESSAGES)] = False,
) -> None:
    """Delete your messages permanently, after you confirm the plan."""
    _run(ctx, "delete_or_redact" if redact_on_failure else "delete")


@messages_app.command(MESSAGES.words("redact").subcommand, cls=SelectorHelpCommand)
def redact(  # noqa: PLR0913 - Typer declares one parameter per option.
    ctx: typer.Context,
    *,
    include: Inclusions = None,
    exclude: ExtraExclusions = None,
    before: Annotated[datetime | None, date_option(MESSAGES, "before")] = None,
    after: Annotated[datetime | None, date_option(MESSAGES, "after")] = None,
    older_than: Annotated[Duration | None, age_option(MESSAGES, "older")] = None,
    newer_than: Annotated[Duration | None, age_option(MESSAGES, "newer")] = None,
    all_dates: Annotated[bool, all_dates_option(MESSAGES)] = False,
    delete_on_failure: Annotated[
        bool,
        typer.Option(
            "--delete-on-failure",
            help="Delete a message the service refuses to edit.",
        ),
    ] = False,
    preview: PreviewOnly = False,
    cap: Annotated[int | None, cap_option(MESSAGES)] = None,
    skip_confirmation: Annotated[
        bool, no_confirm_option(MESSAGES.words("redact"))
    ] = False,
    verbose: Annotated[bool, verbose_option(MESSAGES)] = False,
) -> None:
    """Replace your messages' text with a marker, after you confirm the plan."""
    _run(ctx, "redact_or_delete" if delete_on_failure else "redact")
