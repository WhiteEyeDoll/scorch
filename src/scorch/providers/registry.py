from collections.abc import AsyncGenerator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from scorch.errors import RefusedInputError
from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import READ_PROTOCOLS
from scorch.providers.conformance import (
    INVALID_CAPABILITIES,
    INVALID_LIMITATIONS,
    conforms,
    declared_capabilities,
    declared_limitations,
    declared_name,
    implements,
    not_implemented_message,
)
from scorch.providers.models import ProviderName
from scorch.providers.registration import Registration
from scorch.providers.slack.registration import REGISTRATION as SLACK
from scorch.providers.values import DEFAULT_TIMEOUT, validate_timeout
from scorch.providers.zulip.registration import REGISTRATION as ZULIP

# The providers that ship with Scorch, registered when this module is first
# imported.
_BUILTINS: tuple[Registration, ...] = (SLACK, ZULIP)

# Process-wide: a registration lasts for the running process, and the CLI
# reads the same registrations an embedding script made.
_registrations: dict[str, Registration] = {}


def register_provider(registration: Registration) -> None:
    """Register a provider: its side-effect-free factory, its sign-in hooks,
    and its selector help.

    ``Registration`` validates its fields when it is built; anything that is
    not one is refused here.
    """
    if not isinstance(registration, Registration):
        raise RefusedInputError("Invalid provider registration.")
    if registration.name in _registrations:
        raise RefusedInputError("Provider is already registered.")
    _registrations[registration.name] = registration


def registration_of(name: ProviderName) -> Registration:
    """What ``name`` registered, without constructing a provider."""
    if not isinstance(name, str) or name not in _registrations:
        raise RefusedInputError("Unknown provider.")
    return _registrations[name]


def provider_names() -> tuple[ProviderName, ...]:
    return tuple(sorted(_registrations))


def create_provider(
    name: ProviderName,
    credentials: Mapping[str, str],
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> AbstractAsyncContextManager[ChatProvider]:
    """Validate settings without opening a transport or doing I/O.

    The timeout is validated here, for every factory: a factory receives it as
    a finite, positive float.
    """
    try:
        timeout = validate_timeout(timeout)
    except ValueError as error:
        raise RefusedInputError(str(error)) from None
    if not isinstance(credentials, Mapping):
        raise RefusedInputError("Credentials must be a mapping.")
    registration = registration_of(name)
    return _checked_provider(registration, registration.factory(credentials, timeout))


@asynccontextmanager
async def _checked_provider(
    registration: Registration, manager: AbstractAsyncContextManager[ChatProvider]
) -> AsyncGenerator[ChatProvider]:
    async with manager as provider:
        if declared_name(provider) != registration.name:
            raise RefusedInputError("Provider name does not match its registration.")
        _check_interfaces(provider)
        _check_capabilities(provider)
        # What an application reads from the registration, such as the
        # cleanups it offers, is what this provider declares.
        if not isinstance(provider, registration.provider_class) or (
            declared_capabilities(provider)
            != declared_capabilities(registration.provider_class)
        ):
            raise RefusedInputError(
                "Provider capabilities do not match its registration."
            )
        # Like the capabilities: refused as soon as the provider opens, before
        # anything is discovered. This only refuses earlier; the engine reads
        # the limitations again at discovery, and that check is authoritative.
        if declared_limitations(provider) is None:
            raise RefusedInputError(INVALID_LIMITATIONS)
        yield provider


def _check_interfaces(provider: ChatProvider) -> None:
    """The core methods, and each read the provider has, are callable as their
    protocols say, or ``RefusedInputError``.

    A read the provider does not have is simply unsupported; one it has with
    other parameters would fail only once called.
    """
    if not conforms(provider, ChatProvider):
        raise RefusedInputError(not_implemented_message(ChatProvider))
    for protocol in READ_PROTOCOLS:
        if isinstance(provider, protocol) and not conforms(provider, protocol):
            raise RefusedInputError(not_implemented_message(protocol))


def _check_capabilities(provider: ChatProvider) -> None:
    """Every declared change has a callable method, or ``RefusedInputError``.

    Checked when the provider opens, so a provider that declares a change it
    cannot make is refused before anything is discovered or confirmed. The
    engine checks again before the first change; this only refuses earlier.
    """
    capabilities = declared_capabilities(provider)
    if capabilities is None:
        raise RefusedInputError(INVALID_CAPABILITIES)
    missing = sorted(
        capability
        for capability in capabilities
        if not implements(provider, capability)
    )
    if missing:
        raise RefusedInputError(
            f"This provider does not support {', '.join(missing)}, which it declares."
        )


def _register_builtins() -> None:
    for builtin in _BUILTINS:
        register_provider(builtin)


_register_builtins()
