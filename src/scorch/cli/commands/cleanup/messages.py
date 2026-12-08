"""Delete or redact the user's own messages in the selected channels, or
preview either."""

from datetime import datetime
from typing import Annotated

import typer

from scorch.cleanup import MessageAction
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
from scorch.cli.subjects import MESSAGES, SubjectOptions

messages_app = cleanup_group(
    "Delete or redact your own messages in the chosen channels."
)


def _run(ctx: typer.Context, action: MessageAction) -> None:
    options = cleanup_options(ctx, SubjectOptions(action=action))
    run_cleanup_command(ctx.obj, MESSAGES, options)


@messages_app.command("delete", cls=ProviderHelpCommand)
def delete(  # noqa: PLR0913 - Typer declares one parameter per option.
    ctx: typer.Context,
    *,
    include: Inclusions = None,
    exclude: ExtraExclusions = None,
    before: Annotated[datetime | None, date_option(MESSAGES, "before")] = None,
    after: Annotated[datetime | None, date_option(MESSAGES, "after")] = None,
    older_than: Annotated[Duration | None, older_than_option(MESSAGES)] = None,
    all_dates: Annotated[bool, all_dates_option(MESSAGES)] = False,
    redact_on_failure: Annotated[
        bool,
        typer.Option(
            "--redact-on-failure",
            help=(
                "When a message cannot be deleted, replace its text with a marker "
                "instead. This edits the message; it does not erase it."
            ),
        ),
    ] = False,
    preview: PreviewOnly = False,
    cap: Annotated[int | None, cap_option(MESSAGES)] = None,
    skip_confirmation: SkipConfirmation = False,
    verbose: Annotated[bool, verbose_option(MESSAGES)] = False,
) -> None:
    """Delete your messages permanently, after you confirm the plan."""
    _run(ctx, "delete_or_redact" if redact_on_failure else "delete")


@messages_app.command("redact", cls=ProviderHelpCommand)
def redact(  # noqa: PLR0913 - Typer declares one parameter per option.
    ctx: typer.Context,
    *,
    include: Inclusions = None,
    exclude: ExtraExclusions = None,
    before: Annotated[datetime | None, date_option(MESSAGES, "before")] = None,
    after: Annotated[datetime | None, date_option(MESSAGES, "after")] = None,
    older_than: Annotated[Duration | None, older_than_option(MESSAGES)] = None,
    all_dates: Annotated[bool, all_dates_option(MESSAGES)] = False,
    delete_on_failure: Annotated[
        bool,
        typer.Option(
            "--delete-on-failure",
            help=(
                "When the service refuses to edit a message, delete it permanently "
                "instead. Never after an uncertain failure."
            ),
        ),
    ] = False,
    preview: PreviewOnly = False,
    cap: Annotated[int | None, cap_option(MESSAGES)] = None,
    skip_confirmation: SkipConfirmation = False,
    verbose: Annotated[bool, verbose_option(MESSAGES)] = False,
) -> None:
    """Replace your messages' text with a marker, after you confirm the plan."""
    _run(ctx, "redact_or_delete" if delete_on_failure else "redact")
