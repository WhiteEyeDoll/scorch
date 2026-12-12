"""What the shared suites learn about each built-in provider.

Each built-in provider's own test support module, ``tests/support/<name>.py``,
defines ``PROFILE``. The shared suites iterate the built-in registrations and
read those profiles, so adding a provider changes no shared test.
"""

import importlib
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from types import MappingProxyType
from typing import Any, get_protocol_members

from scorch.errors import CommonCode, ProviderError
from scorch.models import ReadOnlyMap, Record
from scorch.providers import registry
from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import CHANGES, ProviderCapability
from scorch.providers.models import File, Ineligibility
from tests.support.wire import Answer, Request

# The outcome of each change that succeeded, where it is not "deleted".
_CHANGED: Mapping[ProviderCapability, str] = MappingProxyType(
    {"message_redact": "redacted", "file_share_remove": "removed"}
)


class ChangeCase(Record):
    """One change a built-in provider implements, scripted for the local server
    in tests/support/wire.py: the rules every provider keeps are checked with
    it (tests/providers/test_provider_rules.py)."""

    capability: ProviderCapability
    # The item the change is made to, as the provider's listing gives it.
    item: Any
    # Answers the provider's requests, the change succeeding.
    respond: Callable[[Request], Answer]
    # Whether a request is the change itself, which the rules count.
    is_write: Callable[[Request], bool]
    # The platform's refusal of a write for a rate limit, with no wait, which
    # it sends before acting on the request.
    rate_limited: Answer

    async def change(self, provider: ChatProvider) -> object:
        """Make the change on the opened provider and return its outcome."""
        # The one method of the protocol that implements the change.
        (method,) = get_protocol_members(CHANGES[self.capability].protocol)
        return await getattr(provider, method)(self.item)

    @property
    def changed(self) -> str:
        """The outcome of the change succeeding, such as "deleted"."""
        return _CHANGED.get(self.capability, "deleted")


class ShareCase(Record):
    """A file listing in which the platform does not place every share of a
    file, scripted for the local server: the provider must count the others
    as hidden shares or not offer the file."""

    respond: Callable[[Request], Answer]
    # Lists the files on the opened provider.
    listing: Callable[[Any], Awaitable[list[File]]]


class ResolutionCase(Record):
    """Channel resolution scripted for the local server: references that each
    select one conversation, and the answers to every request resolving them,
    or their conversations' IDs, sends. A resolved channel's ID must select
    that channel again (tests/providers/test_provider_rules.py)."""

    respond: Callable[[Request], Answer]
    # One for each kind of conversation the provider resolves: a channel,
    # and a direct message where it has them.
    references: tuple[str, ...]


class ProviderProfile(Record):
    """What shared tests need to know about one built-in provider."""

    # The provider's SDK and transport packages, which the cleanup library must
    # never load.
    sdk_packages: tuple[str, ...]
    # The dotted paths of the SDK methods every request goes through, which
    # suites that must not reach the network replace.
    request_methods: tuple[str, ...]
    # Builds the provider without credentials or network, for conformance.
    offline: Callable[[], ChatProvider]
    # The provider's own error for a code every provider shares, as it
    # reports one.
    shared_error: Callable[[CommonCode], ProviderError]
    # The codes only this provider reports, beside the shared ones.
    own_codes: tuple[str, ...]
    # The provider's words for every code it describes, its own and the
    # shared ones.
    messages: ReadOnlyMap[str, str]
    # Every reason it gives an item it marks not deletable, or a message not
    # editable, which a plan's notes show in its words.
    ineligibilities: tuple[Ineligibility, ...]
    # The provider's parser of a channel selection: inclusions and
    # exclusions in, a selection with one selector for each out.
    parse_selection: Callable[[tuple[str, ...], tuple[str, ...]], Any]
    # Opens the provider against the local server at an address.
    open_at: Callable[[str], AbstractAsyncContextManager[Any]]
    # One case for each change the provider implements.
    changes: tuple[ChangeCase, ...]
    # Resolution of each kind of conversation it resolves.
    resolution: ResolutionCase
    # Unreported shares, for a provider that lists files.
    unreadable_shares: ShareCase | None = None


def builtin_names() -> tuple[str, ...]:
    """The built-in providers, as the registry registers them."""
    return tuple(builtin.name for builtin in registry._BUILTINS)


def package(name: str) -> str:
    """The built-in provider's package, from the module of its factory."""
    (builtin,) = [entry for entry in registry._BUILTINS if entry.name == name]
    parts = builtin.factory.__module__.split(".")
    assert parts[:2] == ["scorch", "providers"], parts
    assert len(parts) > 2, parts
    return ".".join(parts[:3])


def profile(name: str) -> ProviderProfile:
    """The built-in provider's profile, from ``tests/support/<name>.py``."""
    found = importlib.import_module(f"tests.support.{name}").PROFILE
    assert isinstance(found, ProviderProfile), name
    return found


def provider_modules(*, besides: str | None = None) -> tuple[str, ...]:
    """Every built-in provider's package and SDK packages, which shared code
    reaches only through the registry; with ``besides``, every provider's but
    that one's, which its own package never reaches."""
    return tuple(
        module
        for name in builtin_names()
        if name != besides
        for module in (package(name), *profile(name).sdk_packages)
    )
