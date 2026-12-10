"""Refusals and failures of the cleanup commands: safe, specific, and before changes.

Bad selections, options, files, and credentials are refused before a provider
is built; provider and library failures are reported by their safe text,
never their private details. tests/cli/test_error_codes.py reaches every code
once; these tests check what each failure says and what it leaves untouched.
"""

import asyncio

import pytest
import typer
from pydantic import BaseModel, ValidationError

from scorch.application.config import ConfigError
from scorch.application.errors import add_inclusions
from scorch.cleanup import TimeBounds
from scorch.cli.codes import EXIT_STATUS, ErrorCode
from scorch.cli.commands.cleanup import request
from scorch.cli.subjects import subject_named
from scorch.errors import (
    AuthenticationError,
    ChatError,
    ProviderError,
    RefusedInputError,
)
from scorch.providers.values import RefusedReferenceError
from tests.support.cli_cleanup import (
    CONFIG_PATH,
    MESSAGES,
    CleanupProvider,
    CommandSubject,
    Served,
    assert_unexpected_error,
    every_command,
    merge_workspace_settings,
)
from tests.support.cli_harness import CliHarness, assert_error, json_output
from tests.support.fake import register_fake
from tests.support.providers import FakeProvider
from tests.support.reports import unwrapped
from tests.support.secrets import (
    COOKIE,
    MESSAGE_TEXT,
    TOKEN,
    assert_private,
)


def _label(command: CommandSubject) -> str:
    return subject_named(command.name).label


# The selection and the local files.


def test_an_unknown_selected_provider_is_a_safe_usage_error(
    workspace_cli, served: Served
):
    merge_workspace_settings(
        provider="unregistered",
        workspace="remote",
        credentials={"api_key": TOKEN},
        include=["room"],
    )
    result = workspace_cli.run("messages", "delete", "--preview", workspace="remote")
    assert result.exit_code == 2, result.output
    assert "Unknown provider" in result.output
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize(
    "selectors",
    [
        [],
        ["--workspace", "missing"],
        ["-w", "missing"],
    ],
)
def test_a_run_selects_exactly_one_workspace(
    workspace_cli, served: Served, provider: CleanupProvider, selectors
):
    result = workspace_cli.invoke([*selectors, "messages", "delete", "--no-confirm"])
    assert result.exit_code == 2, result.output
    assert "workspace" in result.output.lower()
    assert served.calls == []
    assert served.opened == 0
    assert provider.changes == []
    assert_private(result)


def test_workspace_credentials_are_not_inherited(workspace_cli, served: Served):
    merge_workspace_settings(workspace="personal", credentials={})
    result = workspace_cli.run("messages", "delete", "--preview", workspace="personal")
    assert result.exit_code == 2, result.output
    assert served.calls == []
    assert served.opened == 0
    assert_private(result)


@pytest.mark.parametrize("option", ["--before", "--after"])
@pytest.mark.parametrize(
    "value",
    [
        "",
        "2023-02-29",
        "2024-13-01",
        "2024-04-31",
        "0000-01-01",
        "2024-2-01",
        "2024-02-1",
        "20240229",
        "2024-W09-4",
        " 2024-02-29",
        "2024-02-29 ",
        "２０２４-０２-２９",
        "PRIVATE_INVALID_DATE",
        # Times: only T, hours and minutes, optional seconds, Z or ±HH:MM.
        "2023-02-29T12:00",
        "2024-02-29 12:00",
        "2024-02-29x12:00",
        "2024-02-29t12:00",
        "2024-02-29T12",
        "2024-02-29T1200",
        "2024-02-29T12:00:00.5",
        "2024-02-29T12:00:00,5",
        "2024-02-29T24:00",
        "2024-02-29T12:60",
        "2024-02-29T12:00:60",
        "2024-02-29T12:00z",
        "2024-02-29T12:00+02",
        "2024-02-29T12:00+0200",
        "2024-02-29T12:00+02:00:30",
        "2024-02-29T12:00+24:00",
        "2024-02-29T12:00 +02:00",
        "2024-02-29T12:00[Europe/Helsinki]",
        # Outside what UTC can represent.
        "0001-01-01T00:30+01:00",
        "9999-12-31T23:30-01:00",
    ],
)
def test_an_invalid_date_is_a_safe_usage_error(
    *, workspace_cli, served: Served, option, value
):
    result = workspace_cli.run("messages", "delete", "--preview", option, value)
    assert result.exit_code == 2, result.output
    message = " ".join(result.output.split())
    assert f"{option} must be a date (YYYY-MM-DD) or a time" in message
    if value:
        assert value not in result.output
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_date_limits_refused_for_another_reason_are_an_unexpected_error(
    *, workspace_cli, served: Served, monkeypatch, output_format
):
    def refused(**_limits: object) -> TimeBounds:
        # A refusal no option can cause: only a defect reaches it.
        return TimeBounds.model_validate({"start": "not a time"})

    monkeypatch.setattr(request, "TimeBounds", refused)
    result = workspace_cli.run(
        *MESSAGES.line("--after", "2025-01-01"),
        output_format=output_format,
    )
    assert result.exit_code == 1, result.output
    assert_unexpected_error(
        result, output_format, command=MESSAGES, error_type="ValidationError"
    )
    assert served.calls == []


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "-inf", "PRIVATE_TIMEOUT"])
def test_the_timeout_must_be_finite_and_positive(workspace_cli, served: Served, value):
    result = workspace_cli.run("--timeout", value, "messages", "delete", "--preview")
    assert result.exit_code == 2, result.output
    assert "finite positive" in result.output
    assert "PRIVATE_TIMEOUT" not in result.output
    assert served.calls == []
    assert_private(result)


@every_command
def test_an_empty_channel_scope_is_refused(
    workspace_cli, served: Served, provider: CleanupProvider, command: CommandSubject
):
    merge_workspace_settings(include=[])
    result = workspace_cli.run(*command.line(apply=True), output_format="json")
    assert result.exit_code == 2, result.output
    # The workspace's own command to choose its channels.
    assert add_inclusions("work") in json_output(result)["error"]["message"]
    assert served.calls == []
    assert provider.changes == []


def test_a_missing_configuration_file_is_a_safe_usage_error(
    workspace_cli, served: Served
):
    CONFIG_PATH.unlink()
    result = workspace_cli.run("messages", "delete", "--preview")
    assert result.exit_code == 2
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {},
        {"token": ""},
        {"token": " "},
        {"token": 123},
        {"token": TOKEN + "\r\nInjected: yes"},
        {"token": TOKEN, "cookie": None},
        {"token": TOKEN, "cookie": COOKIE + "\n"},
    ],
)
def test_bad_credentials_are_not_echoed(workspace_cli, served: Served, data):
    merge_workspace_settings(credentials=data)
    result = workspace_cli.run("messages", "delete", "--preview")
    assert result.exit_code == 2, result.output
    assert served.calls == []
    assert served.opened == 0
    assert_private(result)


def test_a_non_utf8_configuration_file_is_safe(workspace_cli, served: Served):
    CONFIG_PATH.write_bytes(b"\xffPRIVATE")
    result = workspace_cli.run("messages", "delete", "--preview")
    assert result.exit_code == 2
    assert "PRIVATE" not in result.output
    assert served.calls == []


def test_malformed_yaml_is_safe(workspace_cli, served: Served):
    CONFIG_PATH.write_text('providers: ["' + TOKEN, encoding="utf-8")
    result = workspace_cli.run("messages", "delete", "--preview")
    assert result.exit_code == 2
    assert served.calls == []
    assert_private(result)


# Failures of the provider and the library during a run.


LIBRARY_ERRORS = [
    pytest.param(
        ChatError("Discovery reached its result limit; narrow the selection."),
        "refused_before_change",
        "failed: Discovery reached its result limit; narrow the selection.",
        id="engine",
    ),
    pytest.param(
        AuthenticationError("invalid_auth"),
        "authentication_failed",
        "Run 'scorch auth login' to sign in again.",
        id="authentication",
    ),
    pytest.param(
        ProviderError(
            "permission_missing", message="Reauthorize with read permissions."
        ),
        "service_failed",
        "failed: Reauthorize with read permissions (permission_missing).",
        id="provider",
    ),
    pytest.param(
        ValueError(TOKEN + COOKIE + MESSAGE_TEXT),
        "unexpected_error",
        "failed due to an unexpected error (ValueError).",
        id="unexpected",
    ),
]


@pytest.mark.parametrize(("error", "code", "diagnostic"), LIBRARY_ERRORS)
@pytest.mark.parametrize("output_format", ["table", "json"])
def test_discovery_failures_show_safe_diagnostics(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    error: Exception,
    code: ErrorCode,
    diagnostic: str,
    output_format: str,
):
    provider.listing_error = error
    result = workspace_cli.run(
        "messages", "delete", "--no-confirm", output_format=output_format
    )
    assert result.exit_code == EXIT_STATUS[code], result.output
    if output_format == "json":
        data = json_output(result)
        assert set(data) == {"version", "error"}
        assert data["error"]["code"] == code
        # A provider error also names the provider's own code.
        reason = error.code if isinstance(error, ProviderError) else None
        assert data["error"].get("provider_code") == reason
        message = data["error"]["message"]
    else:
        assert result.stdout == ""
        message = " ".join(result.stderr.split()).removeprefix(
            "Discovering eligible messages… "
        )
    assert message.startswith("Message cleanup failed")
    assert message.endswith(diagnostic)
    assert served.closed == 1
    assert provider.changes == []
    assert_private(result)


def test_invalid_service_data_does_not_print_its_input(
    workspace_cli, provider: CleanupProvider, served: Served
):
    class Response(BaseModel):
        count: int

    try:
        Response.model_validate({"count": MESSAGE_TEXT + TOKEN})
    except ValidationError as error:
        provider.listing_error = error
    result = workspace_cli.run("messages", "delete", "--preview")
    assert result.exit_code == 1
    assert "failed due to an unexpected error (ValidationError)" in result.stderr
    assert_private(result)


@every_command
def test_an_unexpected_error_during_a_change_is_uncertain_and_not_printed(
    workspace_cli, served: Served, provider: CleanupProvider, command: CommandSubject
):
    first, _ = command.stock_keys(provider, "K1", "K2")
    provider.replies[command.change_of(first)] = ValueError(
        TOKEN + COOKIE + MESSAGE_TEXT
    )
    result = workspace_cli.run(*command.line(apply=True))
    assert result.exit_code == 1, result.output
    assert len(provider.changes) == 1
    assert served.closed == 1
    assert result.stdout.count("⚠ Stopped before finishing") == 1
    assert "Nothing was rolled back." in unwrapped(result.stdout)
    assert "failed" not in result.stderr.lower()
    assert_private(result)


@every_command
def test_credentials_refused_during_a_run_are_an_authentication_failure(
    workspace_cli, served: Served, provider: CleanupProvider, command: CommandSubject
):
    # Credentials revoked after sign-in surface mid-run; it is a sign-in
    # problem, not a failed cleanup step.
    provider.listing_error = AuthenticationError("token_revoked")
    result = workspace_cli.run(*command.line(), output_format="json")
    assert result.exit_code == 1, result.output
    error = json_output(result)["error"]
    assert (error["code"], error["provider_code"]) == (
        "authentication_failed",
        "token_revoked",
    )
    assert error["message"].startswith(f"{_label(command)} failed:")
    assert error["message"].endswith("Run 'scorch auth login' to sign in again.")
    assert_private(result)


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_a_provider_configuration_error_during_resolution_is_a_usage_error(
    *, workspace_cli, served: Served, provider: CleanupProvider, output_format: str
):
    provider.resolution_error = RefusedInputError("Invalid channel reference.")
    result = workspace_cli.run(*MESSAGES.line(apply=True), output_format=output_format)
    assert_error(
        result,
        output_format,
        code="invalid_configuration",
        message="Invalid channel reference.",
        exit_code=2,
    )
    assert provider.changes == []
    assert served.closed == 1
    assert_private(result)


@every_command
@pytest.mark.parametrize("output_format", ["table", "json"])
def test_a_refused_reference_is_repeated_only_in_the_table(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    command: CommandSubject,
    output_format: str,
):
    # The reference, often a channel's name, helps the person find it; a
    # JSON error, which may be saved, names the problem alone.
    provider.resolution_error = RefusedReferenceError(
        "planted-reference", before="Invalid fake reference", after="; check it."
    )
    result = workspace_cli.run(*command.line(), output_format=output_format)
    assert result.exit_code == 2, result.output
    if output_format == "json":
        assert json_output(result)["error"] == {
            "code": "invalid_configuration",
            "message": "Invalid fake reference; check it.",
        }
        assert "planted-reference" not in result.output
    else:
        assert "Invalid fake reference 'planted-reference'; check it." in result.stderr
    assert_private(result)


# Failures while the provider is built.


class Options(BaseModel):
    api_key: int


def _invalid_factory(credentials, timeout):
    return Options.model_validate({"api_key": TOKEN + MESSAGE_TEXT})


def _raising(error_type: type[Exception]):
    def factory(credentials, timeout):
        raise error_type(f"{' '.join(credentials.values())} {MESSAGE_TEXT}")

    return factory


@every_command
@pytest.mark.parametrize("output_format", ["table", "json"])
@pytest.mark.parametrize(
    ("factory", "error_type"),
    [
        pytest.param(_invalid_factory, "ValidationError", id="validation"),
        pytest.param(_raising(RuntimeError), "RuntimeError", id="runtime"),
        pytest.param(_raising(TypeError), "TypeError", id="type"),
    ],
)
def test_unexpected_errors_of_a_factory_are_sanitized(
    *,
    workspace_cli: CliHarness,
    isolated_registry: None,
    command: CommandSubject,
    output_format,
    factory,
    error_type,
):
    register_fake(factory, provider_class=FakeProvider)
    result = workspace_cli.run(*command.line(), output_format=output_format)
    assert result.exit_code == 1, result.output
    assert_unexpected_error(
        result, output_format, command=command, error_type=error_type
    )


def test_a_providers_refusal_of_an_input_reads_as_its_refusal_of_a_request(
    *, workspace_cli: CliHarness, isolated_registry: None
):
    # One refusal, raised before any request and by a request: a provider
    # refuses a kind of credential by its look and by the service's answer.
    reason = "Credentials of this kind act as the app"
    errors = [
        ProviderError("app_credentials", message=reason, meaning="setup_required"),
        RefusedInputError(
            str(ProviderError("app_credentials", message=reason)),
            provider_code="app_credentials",
            meaning="setup_required",
        ),
    ]

    def factory(credentials, timeout):
        raise errors.pop()

    register_fake(factory, provider_class=FakeProvider)
    results = [
        workspace_cli.run("messages", "delete", "--preview", output_format="json")
        for _ in range(2)
    ]
    refused_input, refused_request = (json_output(result) for result in results)
    assert refused_input == refused_request
    assert refused_input["error"]["code"] == "invalid_configuration"
    assert refused_input["error"]["provider_code"] == "app_credentials"
    assert [result.exit_code for result in results] == [2, 2]


PREPARATION_ERRORS = [
    (ConfigError("Invalid workspace settings."), 2, "invalid_configuration"),
    (RefusedInputError("Invalid provider settings."), 2, "invalid_configuration"),
    (ChatError("Safe provider refusal."), 2, "refused_before_change"),
    (asyncio.CancelledError(), 1, "cancelled"),
    (KeyboardInterrupt(), 1, "cancelled"),
    (typer.Exit(7), 7, None),
]


@pytest.mark.parametrize("output_format", ["table", "json"])
@pytest.mark.parametrize(("error", "exit_code", "code"), PREPARATION_ERRORS)
def test_preparation_keeps_typed_errors_exits_and_cancellation(
    *,
    workspace_cli,
    isolated_registry: None,
    output_format: str,
    error: BaseException,
    exit_code: int,
    code: str | None,
):
    def factory(credentials, timeout):
        raise error

    register_fake(factory, provider_class=FakeProvider)
    result = workspace_cli.run(
        "messages", "delete", "--preview", output_format=output_format
    )
    assert result.exit_code == exit_code, result.output
    if code is None:
        assert result.stdout == result.stderr == ""
    elif output_format == "json":
        assert json_output(result)["error"]["code"] == code
    else:
        assert result.stdout == ""
        assert result.stderr
    assert "unexpected error" not in result.output
    assert_private(result)
