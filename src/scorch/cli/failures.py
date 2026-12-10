"""The one boundary between a command's failures and what its user sees.

``guarded`` runs a command's work; anything it raises becomes one coded error
report through ``failure_of``, the only mapping from exceptions to codes and
messages. The code depends on the error's type and the failure's meaning, and on
whether a change may already have happened, never on the command or the step
the error surfaced in. An unexpected error is named only by its type, because
its text can carry credentials or private data.
"""

import asyncio
from collections.abc import Callable, Mapping
from contextlib import suppress
from types import MappingProxyType
from typing import Annotated, NoReturn

import typer
from rich.text import Text

from scorch.application.errors import (
    SIGN_IN,
    SIGN_IN_AGAIN,
    ApplicationError,
    Declined,
    command,
    provider_code,
)
from scorch.cleanup import PlanIdentityError
from scorch.cli import console as consoles
from scorch.cli.codes import EXIT_STATUS, CliError, ErrorCode
from scorch.cli.console import escape_controls
from scorch.cli.debug import trace_unexpected
from scorch.cli.invocation import CliOptions, OutputFormat
from scorch.cli.output import emit_json
from scorch.cli.reports import TABLE_ONLY, CodedMessage, ErrorDocument
from scorch.cli.wording import option_name, sentence
from scorch.errors import (
    ChatError,
    FailureMeaning,
    ProviderError,
    RefusedInputError,
    classification,
    safe_code,
)
from scorch.models import Record
from scorch.providers.values import RefusedReferenceError
from scorch.values import prose_list


class Failure(CodedMessage):
    """A sanitized failure, as reports and error documents print it.

    It differs from a report's other coded messages, such as limitations, in
    its code: one of the CLI's error codes, so it has an exit status; and in
    what the table may add, the user's own input that JSON leaves out.
    """

    code: ErrorCode
    # The message as the table shows it, when it repeats what the user gave,
    # such as a refused channel reference, or names what the service named,
    # such as a workspace; ``message`` says it without that.
    shown: Annotated[str | None, TABLE_ONLY] = None


# What ends a command without being an error of its own.
CANCELLATIONS = (typer.Abort, KeyboardInterrupt, asyncio.CancelledError, Declined)

# The report's error when closing the provider fails after the outcomes were
# recorded; the outcomes stay correct.
CONNECTION_CLOSE_FAILED = Failure(
    code="connection_close_failed",
    message="Closing the connection failed or was interrupted after execution; "
    "known outcomes are preserved.",
)
# The report's error when closing the display of the changes fails after the
# outcomes were recorded; the connection closed, and the outcomes stay correct.
DISPLAY_CLOSE_FAILED = Failure(
    code="output_failed",
    message="Closing the progress display failed or was interrupted after "
    "execution; known outcomes are preserved.",
)


class Activity(Record):
    """What a command was doing, in the words its failures use."""

    # The start of "<label> failed: <cause>", such as "Message cleanup".
    label: str
    # What a cancellation before any change says was left unchanged.
    cancelled_message: str


class _Advice(Record):
    """The CLI code of a provider's code, and what the user can do about it."""

    code: ErrorCode
    hint: str | None = None


_SIGN_IN_AGAIN = sentence(SIGN_IN_AGAIN)
_SETUP_PROBLEM = _Advice(code="invalid_configuration", hint=_SIGN_IN_AGAIN)
# The CLI code and advice for each meaning a provider can give a failure;
# providers never name commands or options. A failure without a meaning is
# service_failed.
_ADVICE: Mapping[FailureMeaning, _Advice] = MappingProxyType(
    {
        "sign_in_failed": _Advice(code="authentication_failed", hint=_SIGN_IN_AGAIN),
        # A cleanup run and pin renew such credentials before they start.
        "expired_during_run": _Advice(
            code="authentication_failed",
            hint="Run the command again; it renews the credentials first.",
        ),
        "setup_required": _SETUP_PROBLEM,
        "callback_unavailable": _Advice(
            code="invalid_configuration",
            hint=(
                "Free the port, or register another localhost redirect URI in the "
                f"app, then run {SIGN_IN} again."
            ),
        ),
        "callback_not_received": _Advice(
            code="authentication_failed",
            hint=(
                f"Run {SIGN_IN} again. If the browser showed an error after you "
                f"approved, run {command('auth', 'login', '--no-browser')} and paste "
                "the address instead."
            ),
        ),
        "dates_required": _Advice(
            code="invalid_configuration",
            hint="Pass --older-than, --newer-than, --after, or --before.",
        ),
        "other_sign_in_required": _Advice(
            code="invalid_configuration",
            hint=(
                "Sign in another way with "
                f"{command('auth', 'login', '--method', 'METHOD')}; "
                "'scorch providers NAME' lists the methods."
            ),
        ),
        "other_account": _Advice(code="identity_mismatch"),
        "sign_in_other_account": _Advice(code="identity_mismatch", hint=_SIGN_IN_AGAIN),
    }
)
_SERVICE_FAILED = _Advice(code="service_failed")
_REFUSED_INPUT = _Advice(code="invalid_configuration")


def _advice_for(error: ProviderError | RefusedInputError) -> _Advice:
    """The advice for the failure's meaning; without one, a refused input is
    invalid_configuration and any other failure service_failed."""
    if isinstance(error, RefusedInputError):
        # A value a provider set after raising may be no meaning at all.
        meaning = error.meaning
        advice = _ADVICE.get(meaning) if isinstance(meaning, str) else None
        return _REFUSED_INPUT if advice is None else advice
    # The attributes are plain, so they are read through classification():
    # one that cannot be read, or a value a provider set afterwards, is no
    # meaning the CLI knows.
    classified = classification(error)
    meaning = None if classified is None else classified.meaning
    return _SERVICE_FAILED if meaning is None else _ADVICE[meaning]


def _hinted(message: str, error: BaseException) -> str:
    """``message``, then the hint for the provider's failure, if any."""
    advised = isinstance(error, (ProviderError, RefusedInputError))
    hint = _advice_for(error).hint if advised else None
    return message if hint is None else f"{message} {hint}"


def _failed_message(error: ChatError, activity: Activity) -> str:
    """``<label> failed: <the error's safe text>``, with its provider hint."""
    return _hinted(f"{activity.label} failed: {error}", error)


def _unexpected(error: BaseException, activity: Activity) -> str:
    return (
        f"{activity.label} failed due to an unexpected error "
        f"({type(error).__qualname__})."
    )


def _provider_code(error: BaseException) -> str | None:
    if isinstance(error, ProviderError):
        return provider_code(error)
    if isinstance(error, RefusedInputError):
        # Made safe again: a provider may have set it after raising.
        code = error.provider_code
        return None if code is None else safe_code(code)
    return error.provider_code if isinstance(error, ApplicationError) else None


def _options_advice(error: ApplicationError) -> str:
    """The application's message, then the options of the settings its
    advice names: those to give, any one of them, and those to leave out."""
    message = str(error)
    advice = error.advice
    if advice is None:
        return message
    if advice.give:
        given = [option_name(key) for key in advice.give]
        message += f" Use {prose_list(given, conjunction='or')}."
    if advice.leave_out:
        left = [option_name(key) for key in advice.leave_out]
        message += f" Leave out {prose_list(left, conjunction='and')}."
    return message


def coded_failure(error: CliError | ApplicationError | RefusedInputError) -> Failure:
    """The report of an error that names its code, or of refused inputs."""
    match error:
        case CliError():
            return Failure(code=error.code, message=str(error))
        case ApplicationError():
            message = _options_advice(error)
            name = error.workspace_name
            # The table names the workspace too; JSON, which may be saved or
            # shared, names it only by the IDs in the message.
            shown = None if name is None else f"{message} The service calls it {name}."
            return Failure(
                code=error.code,
                message=message,
                provider_code=error.provider_code,
                shown=shown,
            )
        case RefusedReferenceError():
            return Failure(
                code="invalid_configuration", message=error.problem, shown=str(error)
            )
        case _:
            return Failure(
                code=_advice_for(error).code,
                message=_hinted(str(error), error),
                provider_code=_provider_code(error),
            )


def _incomplete(error: BaseException, activity: Activity, changed_noun: str) -> Failure:
    """A failure after the first change: some changes may have completed."""
    match error:
        case _ if isinstance(error, CANCELLATIONS):
            message = f"{activity.label} was interrupted while applying."
        case ChatError():
            message = _failed_message(error, activity)
        case _:
            message = _unexpected(error, activity)
    return Failure(
        code="apply_incomplete",
        message=(
            f"{message} Some {changed_noun} may already have completed; their outcomes "
            "are unknown."
        ),
        provider_code=_provider_code(error),
    )


def failure_of(
    error: BaseException, activity: Activity, *, changed_noun: str | None = None
) -> Failure:
    """The coded report of ``error``.

    ``changed_noun`` names what may already have been changed once the first change
    began, such as "deletions"; every failure is then ``apply_incomplete``.
    """
    if changed_noun is not None:
        return _incomplete(error, activity, changed_noun)
    match error:
        case _ if isinstance(error, CANCELLATIONS):
            return Failure(code="cancelled", message=activity.cancelled_message)
        case ProviderError() | RefusedInputError(provider_code=str()):
            # A provider's refusal of an input as of a request reads alike.
            return Failure(
                code=_advice_for(error).code,
                message=_failed_message(error, activity),
                provider_code=_provider_code(error),
            )
        case CliError() | ApplicationError() | RefusedInputError():
            return coded_failure(error)
        case PlanIdentityError():
            return Failure(
                code="identity_mismatch", message=_failed_message(error, activity)
            )
        case ChatError():
            # The engine's own refusals, before any request: what was asked
            # cannot be done with this provider or selection.
            return Failure(
                code="refused_before_change", message=_failed_message(error, activity)
            )
        case _:
            return Failure(
                code="unexpected_error", message=_unexpected(error, activity)
            )


def trace_if_unexpected(error: BaseException) -> None:
    """Trace where ``error`` happened, under --debug, when Scorch has no code
    for it: it is neither a ``ChatError`` nor a cancellation."""
    if not isinstance(error, (ChatError, *CANCELLATIONS)):
        trace_unexpected(error)


def report_error(
    output_format: OutputFormat, code: ErrorCode, message: str
) -> NoReturn:
    """Report a safe message under ``code`` and exit with the code's status."""
    report_failure(output_format, Failure(code=code, message=message))


def report_failure(output_format: OutputFormat, failure: Failure) -> NoReturn:
    """Print ``failure`` and exit with its code's status.

    Only the output format is needed, so a failure is reported even before the
    invocation's options could be resolved.
    """
    # A stream that cannot be written leaves the exit status to say it.
    with suppress(OSError):
        if output_format == "json":
            emit_json(ErrorDocument(error=failure))
        else:
            shown = failure.message if failure.shown is None else failure.shown
            consoles.error_console.print(Text(escape_controls(shown)))
    raise typer.Exit(EXIT_STATUS[failure.code]) from None


def _unchanged() -> str | None:
    return None


def guarded[T](
    invocation: CliOptions,
    activity: Activity,
    work: Callable[[], T],
    *,
    changed_noun: Callable[[], str | None] = _unchanged,
) -> T:
    """Run ``work``; report anything it raises, except ``typer.Exit``, and exit.

    ``changed_noun`` says, when a failure arrives, what may already have been
    changed: None until the first change begins.
    """
    try:
        return work()
    except typer.Exit, SystemExit:
        raise
    # Sanitization boundary: provider, resource, and SDK errors can carry
    # credentials or private data; only failure_of's text is printed. Any
    # BaseException counts: a misbehaving provider may raise one mid-change.
    except BaseException as error:  # noqa: BLE001
        trace_if_unexpected(error)
        report_failure(
            invocation.output_format,
            failure_of(error, activity, changed_noun=changed_noun()),
        )
