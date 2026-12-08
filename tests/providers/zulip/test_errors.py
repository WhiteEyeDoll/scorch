"""Zulip's error table: wording for every code Scorch reports."""

import pytest

from scorch.errors import AuthenticationError, CommonCode
from scorch.providers.zulip.errors import MESSAGES, ZulipOnlyCode, adapter_error
from scorch.values import Choice

SHARED = Choice[CommonCode](CommonCode).values
OWN = Choice[ZulipOnlyCode](ZulipOnlyCode).values


def test_zulip_adds_codes_only_where_the_shared_ones_fall_short():
    assert set(SHARED).isdisjoint(OWN)


@pytest.mark.parametrize("code", [*SHARED, *OWN])
def test_each_code_scorch_reports_is_worded(code):
    reported = adapter_error(code, outcome="uncertain")
    assert (reported.code, reported.outcome) == (code, "uncertain")
    assert MESSAGES[code] in str(reported)


@pytest.mark.parametrize("text", MESSAGES.values())
def test_the_wording_leaves_cli_hints_to_the_cli(text):
    assert "scorch " not in text
    assert "--" not in text


def test_what_needs_other_credentials_or_another_server_says_so():
    assert not isinstance(adapter_error("ratelimited"), AuthenticationError)
    assert adapter_error("bot_unsupported").meaning == "setup_required"
    assert adapter_error("server_too_old").meaning == "setup_required"
