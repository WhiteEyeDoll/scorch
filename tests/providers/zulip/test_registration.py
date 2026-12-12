"""Zulip's registration: credentials checked without any request, the
fields a sign-in asks for, and the provider the factory opens."""

from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from scorch.errors import ProviderError, RefusedInputError
from scorch.providers.sign_in import EnteredValues
from scorch.providers.zulip import registration
from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.registration import (
    REGISTRATION,
    create,
    validate_credentials,
)
from scorch.providers.zulip.session import ZulipClient, ZulipCredentials
from tests.support.wire import local_server
from tests.support.zulip import ZulipServer

VALID = {
    "site": "https://chat.example.com",
    "email": "me@example.com",
    "api_key": "abcdEFGH1234",
}


@pytest.mark.parametrize(
    ("site", "expected"),
    [
        ("https://chat.example.com", "https://chat.example.com"),
        (" https://Chat.Example.com/ ", "https://chat.example.com"),
        ("https://chat.example.com:8443", "https://chat.example.com:8443"),
        ("https://[2001:db8::1]:8443", "https://[2001:db8::1]:8443"),
    ],
)
def test_the_address_is_the_organisations_root(site, expected):
    assert validate_credentials(VALID | {"site": site}).site == expected


@pytest.mark.parametrize(
    "changes",
    [
        {"site": "http://chat.example.com"},
        {"site": "https://chat.example.com/zulip"},
        {"site": "https://user:pass@chat.example.com"},
        {"site": "https://chat.example.com/?x=1"},
        {"site": "https://chat.example.com:99999"},
        {"site": "chat.example.com"},
        {"email": "not-an-email"},
        {"email": " "},
        {"api_key": "two words"},
        {"api_key": "key\x07"},
        {"ca_file": "relative/ca.pem"},
        {"ca_file": 7},
    ],
)
def test_credentials_outside_the_rules_are_refused_before_any_request(changes):
    with pytest.raises(RefusedInputError) as caught:
        create(VALID | changes, 5)
    assert "pass" not in str(caught.value)
    assert "two words" not in str(caught.value)


def test_a_ca_file_is_kept_as_a_full_path(tmp_path: Path):
    ca_file = tmp_path / "ca.pem"
    assert validate_credentials(VALID | {"ca_file": str(ca_file)}) == ZulipCredentials(
        site="https://chat.example.com",
        email="me@example.com",
        api_key="abcdEFGH1234",
        ca_file=ca_file,
    )
    assert validate_credentials(VALID | {"ca_file": " "}).ca_file is None


def test_a_sign_in_asks_for_the_address_email_key_and_optional_ca_file():
    [method] = REGISTRATION.sign_in
    assert (method.name, method.renews) == ("api-key", False)
    assert isinstance(method.flow, EnteredValues)
    fields = {field.key: field for field in method.flow.fields}
    assert list(fields) == ["site", "email", "api_key", "ca_file"]
    assert [key for key, field in fields.items() if field.secret] == ["api_key"]
    assert not fields["ca_file"].required
    assert REGISTRATION.name == "zulip"
    assert REGISTRATION.selector_help is not None
    # Archived channels are a limit on running a cleanup, not set syntax.
    assert any("set:archived" in limit for limit in REGISTRATION.platform_limits)
    archived = next(
        entry
        for entry in REGISTRATION.selector_help.sets
        if entry.selector == "set:archived"
    )
    assert "refuses" not in archived.description


def test_the_provider_states_each_limitation_once_on_the_plans_it_concerns():
    provider = ZulipProvider(MagicMock(spec=ZulipClient))
    assert provider.name == "zulip"
    assert [
        (limitation.code, limitation.condition) for limitation in provider.limitations
    ] == [
        # Resolution cannot tell a left private channel from one never
        # joined, and a plan does not record how its channels were matched.
        ("left_channels_unseen", "always"),
        ("deleted_messages_restorable", "deletes"),
        ("edit_history_kept", "redacts"),
        ("uploads_follow_messages", "deletes_marked"),
        # The listing names no scheduled message or draft that links an
        # upload, so one only they link looks orphaned.
        ("scheduled_and_draft_links_unseen", "always"),
        ("public_uploads_stay_open", "taken_out"),
    ]


async def test_the_factory_opens_nothing_until_its_context_does(tmp_path: Path):
    # A plain HTTP server cannot answer TLS: the failure comes from the
    # context, sanitized, never from the factory.
    with local_server(ZulipServer()) as url:
        site = url.replace("http://", "https://").rstrip("/")
        opening = create(VALID | {"site": site}, 5)
        with pytest.raises(ProviderError) as caught:
            async with opening:
                pass
    assert caught.value.code == "request_failed"
    assert "TLS" in str(caught.value)
    missing = VALID | {"site": site, "ca_file": str(tmp_path / "missing.pem")}
    with pytest.raises(ProviderError, match="does not exist"):
        async with create(missing, 5):
            pass


async def test_the_factory_yields_a_provider_over_the_client_it_opened(monkeypatch):
    opened: list[tuple[ZulipCredentials, float]] = []

    @asynccontextmanager
    async def fake_open(credentials, *, timeout):
        opened.append((credentials, timeout))
        yield None

    monkeypatch.setattr(registration, "open_client", fake_open)
    async with create(VALID, 7) as provider:
        assert isinstance(provider, ZulipProvider)
    assert opened == [(validate_credentials(VALID), 7)]
