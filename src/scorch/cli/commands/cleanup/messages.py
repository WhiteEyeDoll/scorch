"""Delete or redact the user's own messages in the selected channels, or
preview either; a deletion may cover the messages the user scheduled too."""

from collections.abc import Mapping
from datetime import datetime
from types import MappingProxyType
from typing import Annotated

import typer
from pydantic import ValidationError

from scorch.application.subjects import SubjectOptions
from scorch.cleanup import MessageAction, MessageRequest, MessageScope
from scorch.cli.commands.cleanup.flow import run_cleanup_command
from scorch.cli.commands.cleanup.request import cleanup_options
from scorch.cli.commands.options import (
    ExtraExclusions,
    Inclusions,
    OnlyOrAlso,
    PreviewOnly,
    age_option,
    all_dates_option,
    cap_option,
    cleanup_group,
    date_option,
    no_confirm_option,
    only_or_also_option,
    verbose_option,
)
from scorch.cli.failures import report_error
from scorch.cli.invocation import CliOptions
from scorch.cli.parsers import Duration
from scorch.cli.provider_help import SelectorHelpCommand
from scorch.cli.subjects import MESSAGES

# --scheduled: your messages scheduled to be sent, only or also.
_MESSAGES_SCOPES: Mapping[OnlyOrAlso | None, MessageScope] = MappingProxyType(
    {None: "sent", "only": "scheduled", "also": "sent_and_scheduled"}
)

messages_app = cleanup_group("Delete or redact your own messages.")


_FALLBACK_FOR_SCHEDULED = (
    "--scheduled only selects messages not sent yet, which are only ever deleted, "
    "so --redact-on-failure has nothing to redact; leave it out."
)


def _run(
    ctx: typer.Context, action: MessageAction, messages_scope: MessageScope = "sent"
) -> None:
    invocation: CliOptions = ctx.obj
    try:
        request = MessageRequest(action=action, messages_scope=messages_scope)
    except ValidationError as error:
        # The engine's rule; the one refusal these options can cause is a
        # fallback for scheduled messages alone, anything else is a defect.
        if error.errors()[0]["type"] != "scheduled_only_deleted":
            raise
        report_error(
            invocation.output_format, "invalid_options", _FALLBACK_FOR_SCHEDULED
        )
    own = SubjectOptions(messages=request)
    run_cleanup_command(invocation, MESSAGES, cleanup_options(ctx, own))


@messages_app.command(MESSAGES.words("delete").subcommand, cls=SelectorHelpCommand)
def delete(  # noqa: PLR0913 - Typer declares one parameter per option.
    ctx: typer.Context,
    *,
    include: Inclusions = None,
    exclude: ExtraExclusions = None,
    scheduled: Annotated[
        OnlyOrAlso | None,
        only_or_also_option(
            "--scheduled",
            "Delete your messages scheduled to be sent in these channels: only "
            "those, or those as well.",
        ),
    ] = None,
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
    action = "delete_or_redact" if redact_on_failure else "delete"
    _run(ctx, action, _MESSAGES_SCOPES[scheduled])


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
