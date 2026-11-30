from collections.abc import Sequence
from typing import Protocol

from scorch.providers.capabilities import ProviderCapability
from scorch.providers.models import (
    NO_HINTS,
    Channel,
    ChannelReference,
    DateHints,
    Identity,
    Limitation,
    Message,
    ProviderName,
)


class ChatProvider(Protocol):
    """Async adapter contract for channel-scoped, own-message cleanup.

    Providers own credentials, reference validation, pagination, rate limits,
    system-message classification and API error translation. Discovery must fail
    rather than silently return a known-incomplete/truncated result. References
    and IDs are opaque to the cleanup engine. No methods print or prompt.
    Resource lifetime belongs to the factory's context manager, not this protocol.

    Expected failures are sanitized ChatError/ProviderError instances. Changes
    are declared explicitly and implemented through separate protocols; reads
    are implemented through their protocols alone.
    """

    @property
    def name(self) -> ProviderName: ...

    @property
    def capabilities(self) -> frozenset[ProviderCapability]: ...

    @property
    def limitations(self) -> tuple[Limitation, ...]:
        """What the provider cannot check or do; ``()`` when nothing.

        Required, so a declaration that cannot be read is never taken for
        none: every plan of a listed subject states these.
        """
        ...

    async def get_identity(self) -> Identity: ...

    async def resolve_channels(
        self,
        include: Sequence[ChannelReference],
        *,
        exclude: Sequence[ChannelReference],
    ) -> list[Channel]:
        """Return the final concrete scope after resolving and subtracting exclusions.

        Providers own reference syntax for both inclusions and exclusions.
        Invalid or unsupported selectors must fail rather than be ignored. An
        empty inclusion list or final scope must never expand to default/all channels.
        The engine always passes ``exclude``, an empty list when nothing is excluded.
        """
        ...

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        hints: DateHints = NO_HINTS,
    ) -> list[Message]:
        """Return the messages in ``channels``, each confirmed by an
        authoritative read, no narrower than ``hints``.

        One call covers one discovery: it receives every resolved channel, so a
        provider can search them all at once when that takes fewer requests.
        """
        ...
