from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import ClassVar, cast
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from scorch.cleanup import MessageCleanup
from scorch.errors import RefusedInputError
from scorch.providers import registry
from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import ProviderCapability
from scorch.providers.models import (
    NO_HINTS,
    Channel,
    DateHints,
    DeleteOutcome,
    File,
    Identity,
    Limitation,
    Message,
    RedactionOutcome,
)
from scorch.providers.registration import Registration
from scorch.providers.selector_help import SelectorHelp
from scorch.providers.sign_in import (
    BrowserApproval,
    CredentialField,
    EnteredValues,
    SignInMethod,
)
from tests.support.builtins import builtin_names
from tests.support.items import message
from tests.support.registry import (
    recording,
    register_builtins,
    unreachable_authorize,
    unreachable_factory,
    unreachable_refresh,
)
from tests.support.secrets import COOKIE, TOKEN, assert_sanitized


class AlternateProvider:
    name = "alternate"
    capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset()
    limitations: tuple[Limitation, ...] = ()

    async def get_identity(self) -> Identity:
        return Identity(user_id="opaque-user", workspace_id="opaque-workspace")

    async def resolve_channels(
        self, include: Sequence[str], *, exclude: Sequence[str] = ()
    ) -> list[Channel]:
        excluded = set(exclude)
        return [
            Channel(id=entry, name=entry) for entry in include if entry not in excluded
        ]

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        hints: DateHints = NO_HINTS,
    ) -> list[Message]:
        return []


async def test_registry_explicit_alternate_provider_and_sorted_names():
    events = []
    credentials: Mapping[str, str] = {"custom": "credential", "cookie": "123"}

    def factory(
        settings: Mapping[str, object], timeout: float
    ) -> AbstractAsyncContextManager[ChatProvider]:
        assert settings is credentials
        assert timeout == 7
        events.append("factory")
        return recording(AlternateProvider(), events)

    registry.register_provider(
        Registration(
            provider_class=AlternateProvider, name="alternate", factory=factory
        )
    )
    assert registry.provider_names() == tuple(sorted(("alternate", *builtin_names())))
    manager = registry.create_provider("alternate", credentials, timeout=7)
    assert events == ["factory"]

    async with manager as provider:
        assert not hasattr(provider, "__aenter__")
        assert not hasattr(provider, "__aexit__")
        assert provider.name == "alternate"
        assert (await provider.get_identity()).workspace_id == "opaque-workspace"
        assert await provider.resolve_channels(["arbitrary/id"], exclude=[]) == [
            Channel(id="arbitrary/id", name="arbitrary/id")
        ]
    assert events == ["factory", "enter", "exit"]


@pytest.mark.parametrize(
    "returned_name", [*builtin_names(), "unknown", f"{TOKEN} {COOKIE}"]
)
async def test_registry_rejects_mismatched_provider_name_and_closes_context(
    returned_name,
):
    provider = AlternateProvider()
    provider.name = returned_name
    events = []
    registry.register_provider(
        Registration(
            provider_class=AlternateProvider,
            name="alternate",
            factory=lambda credentials, timeout: recording(provider, events),
        )
    )
    manager = registry.create_provider("alternate", {})
    assert events == []

    with pytest.raises(RefusedInputError) as caught:
        async with manager:
            pytest.fail("Mismatched provider must not be yielded.")
    assert_sanitized(caught.value)
    assert events == ["enter", "exit"]


@pytest.mark.parametrize(
    "name", ["", "Upper", " leading", "trailing ", "bad/name", "bad\nname", "a" * 65]
)
def test_a_registration_refuses_invalid_names(name):
    factory = MagicMock()
    with pytest.raises(ValidationError):
        Registration(provider_class=AlternateProvider, name=name, factory=factory)
    factory.assert_not_called()


@pytest.mark.parametrize("builtin", builtin_names())
def test_registry_rejects_duplicate_without_overriding_builtin(builtin):
    factory = MagicMock()
    with pytest.raises(RefusedInputError):
        registry.register_provider(
            Registration(
                provider_class=AlternateProvider, name=builtin, factory=factory
            )
        )
    factory.assert_not_called()
    with pytest.raises(RefusedInputError):
        registry.create_provider(builtin, {})


def test_every_builtin_provider_is_registered(monkeypatch):
    builtins = [
        Registration(
            provider_class=AlternateProvider, name=name, factory=unreachable_factory
        )
        for name in ("second", "first")
    ]
    register_builtins(monkeypatch, builtins)
    assert registry.provider_names() == ("first", "second")
    assert [registry.registration_of(builtin.name) for builtin in builtins] == builtins


def test_two_builtins_with_one_name_are_refused(monkeypatch):
    twice = [
        Registration(
            provider_class=AlternateProvider, name="same", factory=unreachable_factory
        )
    ] * 2
    with pytest.raises(RefusedInputError, match="already registered"):
        register_builtins(monkeypatch, twice)


def test_registry_unknown_name_is_sanitized():
    with pytest.raises(RefusedInputError) as caught:
        registry.create_provider(f"{TOKEN} {COOKIE}", {"token": TOKEN})
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    "timeout",
    [0, -1, float("inf"), float("-inf"), float("nan"), True, "secret", None, 10**1000],
)
def test_registry_validates_timeout_before_custom_factory(timeout):
    factory = MagicMock()
    registry.register_provider(
        Registration(
            provider_class=AlternateProvider, name="alternate", factory=factory
        )
    )
    with pytest.raises(RefusedInputError):
        registry.create_provider("alternate", {}, timeout=timeout)
    factory.assert_not_called()


# A valid part of every kind; each case below makes one of them invalid.
_VALID_PARTS: dict[str, object] = {
    "provider_class": AlternateProvider,
    "factory": unreachable_factory,
    "sign_in": (
        SignInMethod(
            name="app",
            summary="Approve the app.",
            flow=BrowserApproval(
                fields=(), authorize=unreachable_authorize, refresh=unreachable_refresh
            ),
        ),
        SignInMethod(
            name="api-key",
            summary="Paste the key.",
            flow=EnteredValues(fields=(CredentialField(key="api_key", label="Key"),)),
        ),
    ),
    "selector_help": SelectorHelp(display_name="Example", literals="References."),
}


_SIGN_IN = _VALID_PARTS["sign_in"]
assert isinstance(_SIGN_IN, tuple)


@pytest.mark.parametrize(
    ("part", "value"),
    [
        ("provider_class", "private-invalid-class"),
        # A class that declares no capabilities of its own.
        ("provider_class", object),
        ("factory", "private-invalid-factory"),
        ("sign_in", list(_SIGN_IN)),
        ("sign_in", ("private-invalid-method",)),
        ("sign_in", ({"name": "private-method", "summary": "S."},)),
        ("sign_in", (_SIGN_IN[0], _SIGN_IN[0])),
        ("selector_help", "private-invalid-metadata"),
        ("selector_help", {}),
    ],
)
def test_a_registration_refuses_an_invalid_part_without_echoing_it(part, value):
    parts = _VALID_PARTS | {part: value}
    with pytest.raises(ValidationError) as caught:
        Registration(name="example", **parts)  # ty: ignore[invalid-argument-type]
    assert caught.value.errors()[0]["loc"][0] == part
    assert "private" not in str(caught.value)


@pytest.mark.parametrize(
    "registration",
    [
        {"name": "example", **_VALID_PARTS},
        "example",
        None,
    ],
)
def test_only_a_registration_registers(registration):
    with pytest.raises(RefusedInputError, match="Invalid provider registration"):
        # Deliberately ill-typed, to exercise runtime validation.
        registry.register_provider(registration)
    assert "example" not in registry.provider_names()
    with pytest.raises(RefusedInputError, match="Unknown provider"):
        registry.registration_of("example")


async def test_cleanup_uses_operations_only_provider_inside_factory_context():
    events = []
    target = message("opaque-message", "opaque/channel", author="opaque-user")

    class CleanupProvider(AlternateProvider):
        capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset(
            {"message_delete"}
        )

        async def list_messages(
            self,
            identity: Identity,
            channels: Sequence[Channel],
            *,
            hints: DateHints = NO_HINTS,
        ) -> list[Message]:
            events.append("list")
            return [target]

        async def delete_message(self, message: Message) -> DeleteOutcome:
            events.append("delete")
            return "deleted"

    registry.register_provider(
        Registration(
            provider_class=CleanupProvider,
            name="alternate",
            factory=lambda credentials, timeout: recording(CleanupProvider(), events),
        )
    )
    async with registry.create_provider("alternate", {}) as provider:
        cleanup = MessageCleanup(provider)
        result = await cleanup.apply(await cleanup.discover([target.channel_id]))
    assert result.deleted == 1
    # Discovery and the change both run while the factory's context is open.
    assert events == ["enter", "list", "delete", "exit"]


def test_registry_rejects_nonmapping_credentials():
    with pytest.raises(RefusedInputError):
        registry.create_provider(builtin_names()[0], cast("Mapping[str, str]", []))


class _DeclaresRedaction(AlternateProvider):
    """Declares redaction but implements nothing to make it."""

    capabilities = frozenset({"message_redact"})


class _RedactsWithoutDeclaring(AlternateProvider):
    """Implements redaction without declaring it: it stays unused, never refused."""

    async def redact_message(self, message: Message) -> RedactionOutcome:
        raise AssertionError("an undeclared change is never made")


class _RedactsWithOtherParameters(AlternateProvider):
    """Declares redaction, written against another version of the interface."""

    capabilities = frozenset({"message_redact"})

    async def redact_message(self, message: Message, reason: str) -> RedactionOutcome:
        raise AssertionError("a mismatched change is never made")


class _ListsFilesWithOtherParameters(AlternateProvider):
    """Lists files without the ``files_scope`` the engine passes."""

    async def list_files(self, identity: Identity, channels: Sequence[Channel]) -> list:
        raise AssertionError("a mismatched read is never called")


class _CoreWithOtherParameters(AlternateProvider):
    """Resolves channels without the ``exclude`` the engine always passes."""

    async def resolve_channels(self, include: Sequence[str]) -> list[Channel]:  # ty: ignore[incompatible-method-override]
        raise AssertionError("a mismatched core method is never called")


class _BrokenCapabilities(AlternateProvider):
    @property
    def capabilities(self) -> frozenset[ProviderCapability]:  # ty: ignore[incompatible-property-override]
        raise RuntimeError("PRIVATE_DETAIL")


class _LimitationsAsText(AlternateProvider):
    """Declares a limitation as text instead of a ``Limitation`` record."""

    limitations = ("Some shares are not reported",)  # ty: ignore[invalid-assignment]


class _BrokenLimitations(AlternateProvider):
    @property
    def limitations(self) -> tuple[Limitation, ...]:  # ty: ignore[incompatible-property-override]
        raise RuntimeError("PRIVATE_DETAIL")


class _MissingLimitations(AlternateProvider):
    """Declares no limitations at all: a property that raises AttributeError
    reads like a missing attribute, which is not "none"."""

    @property
    def limitations(self) -> tuple[Limitation, ...]:  # ty: ignore[incompatible-property-override]
        raise AttributeError("PRIVATE_DETAIL")


class _BrokenName(AlternateProvider):
    @property
    def name(self) -> str:
        raise RuntimeError("PRIVATE_DETAIL")


def _open(provider) -> AbstractAsyncContextManager[ChatProvider]:
    @asynccontextmanager
    async def context() -> AsyncGenerator[ChatProvider]:
        yield provider

    registry.register_provider(
        Registration(
            provider_class=AlternateProvider,
            name="alternate",
            factory=lambda credentials, timeout: context(),
        )
    )
    return registry.create_provider("alternate", {})


@pytest.mark.parametrize(
    ("provider", "says"),
    [
        (_DeclaresRedaction(), "does not support message_redact, which it declares"),
        (
            _RedactsWithOtherParameters(),
            "does not support message_redact, which it declares",
        ),
        (_BrokenCapabilities(), "Invalid provider capabilities"),
        (_LimitationsAsText(), "Invalid provider limitations"),
        (_BrokenLimitations(), "Invalid provider limitations"),
        (_MissingLimitations(), "Invalid provider limitations"),
        (_BrokenName(), "does not match its registration"),
    ],
)
async def test_a_provider_that_cannot_make_a_declared_change_is_refused_on_open(
    provider, says
):
    with pytest.raises(RefusedInputError, match=says) as caught:
        async with _open(provider):
            pytest.fail("A provider with a broken declaration must not be yielded.")
    assert "PRIVATE_DETAIL" not in str(caught.value)


async def test_an_implemented_but_undeclared_change_opens_and_stays_unused():
    async with _open(_RedactsWithoutDeclaring()) as provider:
        assert provider.capabilities == frozenset()


@pytest.mark.parametrize(
    ("provider", "interface"),
    [
        (_ListsFilesWithOtherParameters(), "FileLister"),
        (_CoreWithOtherParameters(), "ChatProvider"),
    ],
)
async def test_a_method_with_other_parameters_is_refused_on_open(provider, interface):
    with pytest.raises(
        RefusedInputError,
        match=f"does not support the {interface} interface",
    ):
        async with _open(provider):
            pytest.fail("A mismatched provider must not be yielded.")


class _RedactsAndDeclares(_RedactsWithoutDeclaring):
    """Declares the redaction it implements, which its registered class,
    ``AlternateProvider``, does not."""

    capabilities = frozenset({"message_redact"})


class _Unrelated:
    """Declares and implements what ``AlternateProvider`` does, without being
    one."""

    name = "alternate"
    capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset()
    limitations: tuple[Limitation, ...] = ()
    get_identity = AlternateProvider.get_identity
    resolve_channels = AlternateProvider.resolve_channels


@pytest.mark.parametrize("provider", [_RedactsAndDeclares(), _Unrelated()])
async def test_a_provider_unlike_its_registered_class_is_refused_on_open(provider):
    # What an application reads from the registration, such as the cleanups
    # it offers, would otherwise differ from what a run can do.
    with pytest.raises(RefusedInputError, match="do not match its registration"):
        async with _open(provider):
            pytest.fail("A provider unlike its registration must not be yielded.")


class _DeletesAndRedacts(AlternateProvider):
    capabilities = frozenset({"message_delete", "message_redact"})

    async def delete_message(self, message: Message) -> DeleteOutcome:
        raise AssertionError("never called")

    async def redact_message(self, message: Message, reason: str) -> RedactionOutcome:
        raise AssertionError("a mismatched change is never offered")


class _Unlisted(_Unrelated):
    """Lists nothing."""


class _DeletesWithoutListing(AlternateProvider):
    capabilities = frozenset({"file_delete"})

    async def delete_file(self, file: File) -> DeleteOutcome:
        raise AssertionError("never called")


@pytest.mark.parametrize(
    ("provider_class", "cleanups"),
    [
        # One declared change that conforms; the redaction it declares is
        # written against another version of the interface.
        (_DeletesAndRedacts, {"messages": frozenset({"message_delete"})}),
        # Implemented without being declared: previews only.
        (_RedactsWithoutDeclaring, {"messages": frozenset()}),
        # Declared and implemented, but files cannot be listed.
        (_DeletesWithoutListing, {"messages": frozenset()}),
        # Nothing listed.
        (_Unlisted, {}),
    ],
)
def test_a_registration_offers_the_cleanups_its_class_lists_and_changes(
    provider_class, cleanups
):
    registration = Registration(
        name="example", provider_class=provider_class, factory=unreachable_factory
    )
    assert registration.cleanups() == cleanups
