"""Zulip's registration: credentials checked without any request, the
fields a sign-in asks for, and the provider the factory opens."""

from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from scorch.errors import ProviderError, RefusedInputError
from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import (
    ChannelLabeler,
    ExclusionResolver,
    FileLister,
    LiteralResolver,
    MessageLister,
    ReactionLister,
)
from scorch.providers.conformance import conforms, implements
from scorch.providers.zulip import registration
from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.registration import (
    REGISTRATION,
    create,
    validate_credentials,
)
from scorch.providers.zulip.session import ZulipCredentials, open_client
from tests.support.protocols import typed_as_protocols
from tests.support.wire import local_server
from tests.support.zulip import ZulipServer, credentials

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
    fields = {field.key: field for field in REGISTRATION.credential_fields}
    assert list(fields) == ["site", "email", "api_key", "ca_file"]
    assert [key for key, field in fields.items() if field.secret] == ["api_key"]
    assert not fields["ca_file"].required
    assert REGISTRATION.name == "zulip"
    assert REGISTRATION.selector_help is not None


async def test_the_provider_conforms_to_what_it_implements_and_no_more():
    with local_server(ZulipServer()) as url:
        async with open_client(credentials(url), timeout=5) as client:
            provider = ZulipProvider(client)
            views = typed_as_protocols(
                file_deleter=provider,
                share_remover=provider,
                exclusions=provider,
                file_lister=provider,
                labeler=provider,
                resolver=provider,
                redactor=provider,
                deleter=provider,
                message_lister=provider,
                chat=provider,
            )
            assert len(views) == 10
    for protocol in (
        ChatProvider,
        MessageLister,
        FileLister,
        LiteralResolver,
        ExclusionResolver,
        ChannelLabeler,
    ):
        assert conforms(provider, protocol), protocol.__name__
    assert provider.name == "zulip"
    assert provider.capabilities == {
        "message_delete",
        "message_redact",
        "file_delete",
        "file_share_remove",
    }
    for capability in provider.capabilities:
        assert implements(provider, capability), capability
    assert [limitation.code for limitation in provider.limitations] == [
        "left_channels_unseen",
        "deleted_messages_restorable",
        "edit_history_kept",
        "uploads_follow_messages",
        "public_uploads_stay_open",
    ]
    assert not isinstance(provider, ReactionLister)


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
