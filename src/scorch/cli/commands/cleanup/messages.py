"""Preview, delete, or redact the user's own messages in the selected channels."""

from datetime import datetime
from typing import Annotated

import typer

from scorch.cleanup import MessageAction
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
from scorch.cli.subjects import MESSAGES, SubjectOptions


def _action(
    invocation: CliOptions,
    *,
    delete: bool,
    redact: bool,
    redact_on_failure: bool,
    delete_on_failure: bool,
) -> MessageAction:
    """The action the flags choose, refusing combinations that contradict.

    An on-failure flag alone previews the action it modifies; only --delete or
    --redact applies one.
    """
    message = None
    if delete and redact:
        message = "--delete and --redact are mutually exclusive."
    elif redact and redact_on_failure:
        message = "--redact and --redact-on-failure are mutually exclusive."
    elif delete_on_failure and (delete or redact_on_failure):
        message = (
            "--delete-on-failure modifies --redact; it cannot be combined with "
            "--delete or --redact-on-failure."
        )
    if message is not None:
        report_error(invocation.output_format, "invalid_options", message)
    if delete_on_failure:
        return "redact_or_delete"
    if redact:
        return "redact"
    return "delete_or_redact" if redact_on_failure else "delete"


def messages(  # noqa: PLR0913 - Typer declares one parameter per option.
    ctx: typer.Context,
    *,
    include: Inclusions = None,
    exclude: ExtraExclusions = None,
    before: Annotated[datetime | None, date_option(MESSAGES, "before")] = None,
    after: Annotated[datetime | None, date_option(MESSAGES, "after")] = None,
    older_than: Annotated[Duration | None, older_than_option(MESSAGES)] = None,
    all_dates: Annotated[bool, all_dates_option(MESSAGES)] = False,
    delete: Annotated[
        bool,
        typer.Option(
            "--delete",
            help=(
                f"Delete the messages; {CONFIRMED}. Cannot be combined with --redact."
            ),
        ),
    ] = False,
    redact: Annotated[
        bool,
        typer.Option(
            "--redact",
            help=(
                f"Replace message text with a marker instead of deleting; {CONFIRMED}. "
                "This edits, it does not erase. Cannot be combined with --delete."
            ),
        ),
    ] = False,
    redact_on_failure: Annotated[
        bool,
        typer.Option(
            "--redact-on-failure",
            help=(
                "With --delete: when a message cannot be deleted, replace its text "
                "with a marker instead. This edits the message; it does not erase it."
            ),
        ),
    ] = False,
    delete_on_failure: Annotated[
        bool,
        typer.Option(
            "--delete-on-failure",
            help=(
                "With --redact: when the service refuses to edit a message, "
                "delete it permanently instead. Never after an uncertain failure."
            ),
        ),
    ] = False,
    cap: Annotated[int | None, cap_option(MESSAGES)] = None,
    skip_confirmation: SkipConfirmation = False,
    verbose: Annotated[bool, verbose_option(MESSAGES)] = False,
) -> None:
    """Preview your messages; --delete or --redact changes them after confirmation."""
    invocation: CliOptions = ctx.obj
    action = _action(
        invocation,
        delete=delete,
        redact=redact,
        redact_on_failure=redact_on_failure,
        delete_on_failure=delete_on_failure,
    )
    run_cleanup_command(
        invocation,
        MESSAGES,
        cleanup_options(
            ctx, change=delete or redact, own=SubjectOptions(action=action)
        ),
    )
