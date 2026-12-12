"""Zulip's error table: what its own codes ask of the user."""

from scorch.errors import AuthenticationError
from scorch.providers.zulip.errors import adapter_error


def test_what_needs_other_credentials_or_another_server_says_so():
    assert not isinstance(adapter_error("ratelimited"), AuthenticationError)
    assert adapter_error("bot_unsupported").meaning == "setup_required"
    assert adapter_error("server_too_old").meaning == "setup_required"
