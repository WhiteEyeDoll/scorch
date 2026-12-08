"""Every error code, reached through a real command, with its documented status.

Codes depend on what failed and on whether a change may have happened, never
on the command: the same failure is checked in every command that can meet it.
"""

import errno
import re
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from pydantic import ValidationError

from scorch.application.config import WorkspaceConfig
from scorch.cli.codes import EXIT_STATUS, ErrorCode
from scorch.errors import AuthenticationError, FailureMeaning, ProviderError
from scorch.models import Record
from scorch.providers.models import Channel, DeleteOutcome
from scorch.values import Choice
from tests.support import cli_cleanup
from tests.support.cli_cleanup import (
    PinningProvider,
    Served,
    merge_workspace_settings,
    serve,
    workspace_provider,
    write_pins,
)
from tests.support.cli_harness import CliHarness, forbid_provider_requests, json_output
from tests.support.providers import deletion
from tests.support.secrets import (
    TOKEN,
    assert_private,
)

DOCS = Path(__file__).resolve().parents[2] / "docs" / "cli.md"

workspace_cli = cli_cleanup.workspace_cli

type Setup = Callable[[PinningProvider], None]


class Escape(BaseException):
    """What a misbehaving provider raises that no ordinary handler catches."""


@pytest.fixture
def served(isolated_registry: None, monkeypatch: pytest.MonkeyPatch) -> Served:
    forbid_provider_requests(monkeypatch, "Error-code tests must not use the network")
    return serve(workspace_provider(PinningProvider))


@pytest.fixture
def provider(served: Served) -> PinningProvider:
    assert isinstance(served.provider, PinningProvider)
    return served.provider


def _nothing(provider: PinningProvider) -> None:
    pass


def _resolution_fails(error: BaseException) -> Setup:
    def setup(provider: PinningProvider) -> None:
        provider.resolution_error = error

    return setup


def _other_account(provider: PinningProvider) -> None:
    merge_workspace_settings(
        credentials={"token": TOKEN}, account={"user_id": "U2", "workspace_id": "T1"}
    )


def _stale_pin(provider: PinningProvider) -> None:
    write_pins({"no-longer-saved": "C5"})


def _nothing_matches(provider: PinningProvider) -> None:
    merge_workspace_settings(include=["nowhere"])


def _short_pin_answer(provider: PinningProvider) -> None:
    async def short(references: Sequence[str]) -> list[Channel | None]:
        return []

    provider.pin_reply = short


def _escape_mid_change(provider: PinningProvider) -> None:
    async def escape() -> DeleteOutcome:
        raise Escape

    provider.replies[deletion("opaque:1/α")] = escape


def _unprintable(*args: object, **kwargs: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


async def _closing_fails() -> None:
    raise RuntimeError(TOKEN)


class Case(Record):
    args: tuple[str, ...]
    setup: Callable[[PinningProvider], None] = _nothing
    provider_code: str | None = None
    # Closing the provider fails after the outcomes were recorded, so the code
    # arrives as the report's error, beside the outcomes it keeps.
    closing_fails: bool = False
    # The report cannot be printed, so the code arrives on standard error,
    # with the outcomes, as one line.
    printing_fails: bool = False


DELETE = ("messages", "delete", "--no-confirm")
CASES: dict[ErrorCode, Case] = {
    "usage_error": Case(args=("messages", "delete", "--max-messages", "zero")),
    "invalid_options": Case(
        args=("files", "delete", "--preview", "--orphaned", "only", "--everywhere")
    ),
    "invalid_dates": Case(
        args=(
            "messages",
            "delete",
            "--preview",
            "--before",
            "2025-01-01",
            "--older-than",
            "1d",
        )
    ),
    "confirmation_required": Case(args=("messages", "delete")),
    "interactive_auth_required": Case(
        args=(
            "auth",
            "login",
        )
    ),
    "invalid_configuration": Case(
        args=("messages", "delete", "--preview"),
        setup=_resolution_fails(
            ProviderError("missing_scope", meaning="setup_required")
        ),
        provider_code="missing_scope",
    ),
    "identity_mismatch": Case(
        args=("messages", "delete", "--preview"), setup=_other_account
    ),
    "stale_pins": Case(args=("messages", "delete", "--preview"), setup=_stale_pin),
    "refused_before_change": Case(
        args=("messages", "delete", "--preview"), setup=_nothing_matches
    ),
    "authentication_failed": Case(
        args=("messages", "delete", "--preview"),
        setup=_resolution_fails(AuthenticationError("invalid_auth")),
        provider_code="invalid_auth",
    ),
    "plan_too_large": Case(args=(*DELETE, "--max-messages", "1")),
    "service_failed": Case(
        args=("messages", "delete", "--preview"),
        setup=_resolution_fails(ProviderError("channel_not_found")),
        provider_code="channel_not_found",
    ),
    "invalid_provider_data": Case(
        args=("pin", "--no-confirm"), setup=_short_pin_answer
    ),
    "unexpected_error": Case(
        args=("messages", "delete", "--preview"),
        setup=_resolution_fails(RuntimeError(TOKEN)),
    ),
    "cancelled": Case(
        args=("messages", "delete", "--preview"),
        setup=_resolution_fails(KeyboardInterrupt()),
    ),
    "apply_incomplete": Case(args=DELETE, setup=_escape_mid_change),
    "connection_close_failed": Case(args=DELETE, closing_fails=True),
    "output_failed": Case(args=DELETE, printing_fails=True),
}


def _error(result) -> dict:
    document = json_output(result)
    assert set(document) == {"version", "error"}, document
    return document["error"]


def test_every_code_has_a_case() -> None:
    assert set(CASES) == set(Choice[ErrorCode](ErrorCode).values)


@pytest.mark.parametrize("code", CASES)
def test_each_code_is_reached_through_a_command(
    workspace_cli: CliHarness,
    served: Served,
    provider: PinningProvider,
    code: ErrorCode,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = CASES[code]
    case.setup(provider)
    if case.closing_fails:
        served.on_exit = _closing_fails
    if case.printing_fails:
        monkeypatch.setattr("scorch.cli.commands.cleanup.flow.emit", _unprintable)
    result = workspace_cli.run(*case.args, output_format="json")
    if case.printing_fails:
        assert result.stdout == ""
        assert f"({code})" in result.stderr
    else:
        if case.closing_fails:
            report = json_output(result)
            assert report["result"]["deleted"] > 0, report
            error = report["error"]
        else:
            error = _error(result)
        assert (error["code"], error.get("provider_code")) == (
            code,
            case.provider_code,
        )
    assert result.exit_code == EXIT_STATUS[code]
    assert_private(result)


def test_a_failure_after_the_first_change_says_changes_may_have_completed(
    workspace_cli: CliHarness, provider: PinningProvider
) -> None:
    _escape_mid_change(provider)
    message = _error(workspace_cli.run(*DELETE, output_format="json"))["message"]
    assert "Some deletions may already have completed" in message


# One failure of the account check, as each command that signs in meets it.
FAILURES = [
    (AuthenticationError("invalid_auth"), "authentication_failed", "invalid_auth"),
    (ProviderError("request_failed"), "service_failed", "request_failed"),
    (
        ProviderError("missing_scope", meaning="setup_required"),
        "invalid_configuration",
        "missing_scope",
    ),
    (RuntimeError(TOKEN), "unexpected_error", None),
]
COMMANDS = [
    ("messages", "delete", "--preview"),
    ("files", "delete", "--preview"),
    ("reactions", "remove", "--preview", "--after", "2020-01-01"),
    ("pin", "--no-confirm"),
    ("auth", "check"),
]


@pytest.mark.parametrize(("failure", "code", "provider_code"), FAILURES)
@pytest.mark.parametrize("command", COMMANDS, ids=" ".join)
def test_the_same_failure_has_the_same_code_in_every_command(
    *,
    workspace_cli: CliHarness,
    provider: PinningProvider,
    failure: BaseException,
    code: ErrorCode,
    provider_code: str | None,
    command: tuple[str, ...],
) -> None:
    def identity_fails() -> None:
        raise failure

    provider.on_identity = identity_fails
    result = workspace_cli.run(*command, output_format="json")
    error = _error(result)
    assert error["code"] == code
    assert error.get("provider_code") == provider_code
    assert result.exit_code == EXIT_STATUS[code]
    assert_private(result)


_ROW = re.compile(r"^\| `([a-z_]+)` +\|.*\| +([12]) +\|$")


def test_docs_list_every_code_with_its_exit_status() -> None:
    documented = {
        match[1]: int(match[2])
        for line in DOCS.read_text(encoding="utf-8").splitlines()
        if (match := _ROW.match(line))
    }
    assert documented == dict(EXIT_STATUS)


def _validation_error() -> ValidationError:
    """A model refusing a value, as a bug in Scorch's own code would raise."""
    try:
        WorkspaceConfig.model_validate({"unknown": 1})
    except ValidationError as error:
        return error
    raise AssertionError("the model accepted an unknown field")


# What a provider raises while resolving the channels, the code it is reported
# under, its provider code, and the hint the message ends with.
RESOLUTION_FAILURES = [
    (_validation_error(), "unexpected_error", None, "(ValidationError)."),
    (
        # A shared code means the same without being told, as a custom
        # provider may raise it.
        ProviderError("channel_identity_mismatch"),
        "identity_mismatch",
        "channel_identity_mismatch",
        "reported channel_identity_mismatch.",
    ),
    (
        AuthenticationError("account_inactive"),
        "authentication_failed",
        "account_inactive",
        "Run 'scorch auth login' to sign in again.",
    ),
    (
        ProviderError("oauth_callback_unavailable", meaning="callback_unavailable"),
        "invalid_configuration",
        "oauth_callback_unavailable",
        "then run 'scorch auth login' again.",
    ),
    (
        ProviderError("oauth_callback_timeout", meaning="callback_not_received"),
        "authentication_failed",
        "oauth_callback_timeout",
        "run 'scorch auth login --no-browser' and paste the address instead.",
    ),
]


@pytest.mark.parametrize(
    ("failure", "code", "provider_code", "ending"), RESOLUTION_FAILURES
)
def test_a_provider_failure_is_reported_by_what_it_means(
    *,
    workspace_cli: CliHarness,
    provider: PinningProvider,
    failure: BaseException,
    code: ErrorCode,
    provider_code: str | None,
    ending: str,
) -> None:
    provider.resolution_error = failure
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    error = _error(result)
    assert (error["code"], error.get("provider_code")) == (code, provider_code)
    assert error["message"].endswith(ending)
    assert result.exit_code == EXIT_STATUS[code]


@pytest.mark.parametrize("meaning", Choice[FailureMeaning](FailureMeaning).values)
def test_every_meaning_has_a_cli_code_whatever_the_provider_calls_it(
    *, workspace_cli: CliHarness, provider: PinningProvider, meaning: FailureMeaning
) -> None:
    provider.resolution_error = ProviderError("any_provider_code", meaning=meaning)
    error = _error(
        workspace_cli.run("messages", "delete", "--preview", output_format="json")
    )
    assert error["code"] != "service_failed"
    assert error["provider_code"] == "any_provider_code"


def test_a_code_without_a_meaning_is_a_service_failure_whatever_it_is(
    workspace_cli: CliHarness, provider: PinningProvider
) -> None:
    # The CLI knows no provider's codes: one that another provider would mean
    # something by is only a failed request here.
    provider.resolution_error = ProviderError("missing_scope")
    error = _error(
        workspace_cli.run("messages", "delete", "--preview", output_format="json")
    )
    assert (error["code"], error["provider_code"]) == (
        "service_failed",
        "missing_scope",
    )


def test_a_meaning_set_after_construction_is_a_service_failure(
    workspace_cli: CliHarness, provider: PinningProvider
) -> None:
    failure = ProviderError("refused_by_service")
    failure.meaning = f"private {TOKEN}"  # ty: ignore[invalid-assignment]
    provider.resolution_error = failure
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    error = _error(result)
    assert (error["code"], error["provider_code"]) == (
        "service_failed",
        "refused_by_service",
    )
    assert_private(result)


def test_an_account_change_before_apply_is_an_identity_mismatch(
    workspace_cli: CliHarness, provider: PinningProvider
) -> None:
    calls = []

    def switch_after_discovery() -> None:
        calls.append(None)
        if len(calls) > 1:
            provider.identity = provider.identity.model_copy(update={"user_id": "U2"})

    provider.on_identity = switch_after_discovery
    result = workspace_cli.run(*DELETE, output_format="json")
    error = _error(result)
    assert error["code"] == "identity_mismatch"
    assert "belongs to a different user or workspace" in error["message"]
    assert result.exit_code == 2
    assert provider.changes == []
