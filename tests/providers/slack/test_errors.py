"""The adapter's error table: one message per code, and safe transport wording."""

import ssl

import aiohttp
import pytest

from scorch.errors import CommonCode
from scorch.providers.slack.errors import (
    MESSAGES,
    SlackOnlyCode,
    adapter_error,
    refusal,
    scope_refusal,
    transport_failure,
)
from scorch.providers.slack.scopes import Scope
from scorch.values import Choice
from tests.support.secrets import assert_sanitized
from tests.support.slack import CONNECTION_KEY, COOKIE, TOKEN

# AdapterCode is the shared codes and Slack's own: every one of them.
ADAPTER_CODES = (
    *Choice[CommonCode](CommonCode).values,
    *Choice[SlackOnlyCode](SlackOnlyCode).values,
)


def test_slack_adds_codes_only_for_what_the_shared_ones_do_not_cover():
    shared = set(Choice[CommonCode](CommonCode).values)
    assert not shared & set(Choice[SlackOnlyCode](SlackOnlyCode).values)


@pytest.mark.parametrize("code", ADAPTER_CODES)
def test_every_scorch_code_has_its_message(code):
    error = adapter_error(code)
    assert error.code == code
    assert str(error) == f"{MESSAGES[code].rstrip('.')} ({code})."


@pytest.mark.parametrize("code", list(MESSAGES))
def test_no_message_names_a_cli_command_or_option(code):
    # The CLI adds its own hint from the code.
    assert "scorch " not in MESSAGES[code]
    assert "--" not in MESSAGES[code]


def test_described_slack_codes_keep_their_code_beside_the_description():
    error = refusal("not_in_channel")
    assert error.code == "not_in_channel"
    assert MESSAGES["not_in_channel"] in str(error)


@pytest.mark.parametrize(
    ("error", "meaning"),
    [
        (refusal("invalid_auth"), "sign_in_failed"),
        (refusal("invalid_refresh_token"), "sign_in_failed"),
        (adapter_error("oauth_state_mismatch"), "sign_in_failed"),
        (refusal("bad_redirect_uri"), "setup_required"),
        (
            scope_refusal(Scope(scopes=("files:read",), purpose="file discovery")),
            "setup_required",
        ),
        (adapter_error("oauth_missing_scopes"), "setup_required"),
        (adapter_error("oauth_callback_unavailable"), "callback_unavailable"),
        (adapter_error("oauth_callback_timeout"), "callback_not_received"),
        (adapter_error("oauth_authorization_timeout"), "sign_in_failed"),
        (adapter_error("reaction_scan_needs_dates"), "dates_required"),
        (adapter_error("channel_scopes_unverified"), "other_sign_in_required"),
        (adapter_error("channel_identity_mismatch"), "other_account"),
        (adapter_error("oauth_identity_mismatch"), "sign_in_other_account"),
        (refusal("not_in_channel"), None),
        (transport_failure(TimeoutError()), None),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_each_code_that_asks_something_of_the_user_carries_its_meaning(error, meaning):
    assert error.meaning == meaning


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (TimeoutError(TOKEN + COOKIE), "did not answer"),
        (aiohttp.ServerTimeoutError(TOKEN + COOKIE), "did not answer"),
        (
            aiohttp.ClientConnectorError(CONNECTION_KEY, OSError(101, TOKEN + COOKIE)),
            "Could not connect",
        ),
        (
            aiohttp.ClientConnectorCertificateError(
                CONNECTION_KEY, ssl.SSLCertVerificationError(1, TOKEN + COOKIE)
            ),
            "TLS certificate",
        ),
        (ssl.SSLCertVerificationError(1, TOKEN + COOKIE), "TLS certificate"),
        (aiohttp.ServerDisconnectedError(TOKEN + COOKIE), "was lost"),
        (aiohttp.ClientPayloadError(TOKEN + COOKIE), "Unexpected"),
    ],
)
def test_transport_failures_say_what_happened_and_name_only_their_class(error, kind):
    failure = transport_failure(error)
    # A lost connection or timeout may follow a change Slack already made, so
    # every transport failure stops; only the description differs.
    assert failure.code == "request_failed"
    assert failure.outcome == "stopped"
    assert kind in str(failure)
    assert type(error).__qualname__ in str(failure)
    assert_sanitized(failure)


def test_a_scope_refusal_names_alternative_scopes_as_alternatives():
    scope = Scope(
        scopes=("channels:history", "groups:history", "im:history", "mpim:history"),
        any_of=True,
        purpose="message verification",
    )
    assert "im:history, or mpim:history user scope" in str(scope_refusal(scope))
