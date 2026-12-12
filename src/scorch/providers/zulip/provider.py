"""``ZulipProvider``: the modules of Zulip's provider, composed and bound to
one account."""

from collections.abc import Sequence

from scorch.providers.models import (
    ALL_DATES,
    Channel,
    ChannelReference,
    DeleteOutcome,
    File,
    FileScope,
    FileShare,
    Identity,
    Limitation,
    Message,
    OpaqueId,
    ProviderName,
    Reaction,
    RedactionOutcome,
    ReferenceKind,
    RemovalOutcome,
    TimeBounds,
)
from scorch.providers.resolution import Resolution, ResolvedProvider
from scorch.providers.zulip import (
    catalog,
    channel_resolution,
    file_shares,
    files,
    message_discovery,
    messages,
    reactions,
    scheduled,
)
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.identity import Account, AccountReader
from scorch.providers.zulip.people import participant_names
from scorch.providers.zulip.selectors import (
    parse_exclusions,
    parse_references,
    parse_selection,
)
from scorch.providers.zulip.session import ZulipClient


class ZulipProvider(ResolvedProvider[Account, Conversation]):
    """Zulip's provider over a configured SDK client, which it never closes.

    It binds to the account of its first resolution or identity, and refuses
    any other before reading, so channels resolved for one account never
    serve another.
    """

    name: ProviderName = "zulip"
    limitations: tuple[Limitation, ...] = (
        catalog.LEFT_CHANNELS,
        messages.RESTORABLE,
        messages.EDIT_HISTORY,
        messages.UPLOADS_FOLLOW,
        files.UNLISTED_LINKS,
        file_shares.PUBLIC_UPLOADS_STAY_OPEN,
    )

    def __init__(self, client: ZulipClient) -> None:
        self._client = client
        self._accounts = AccountReader(client)
        self._uploads = files.Uploads(
            client, drafts_synced=self._accounts.drafts_synced
        )
        self._resolution = Resolution[Account, Conversation](
            read_account=self._accounts.read,
            identity_of=lambda account: account.identity,
            refused=adapter_error,
        )

    async def get_identity(self) -> Identity:
        return self._resolution.adopt((await self._accounts.read()).identity)

    async def resolve_channels(
        self,
        include: Sequence[ChannelReference],
        *,
        exclude: Sequence[ChannelReference] = (),
    ) -> list[Channel]:
        selection = parse_selection(include, exclude)
        return await self._resolution.resolve(
            lambda current: channel_resolution.resolve_channels(
                self._client, selection, user_id=int(current.identity.user_id)
            )
        )

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[Message]:
        listing = await self._resolution.listing(identity, channels)
        # The settings come with the account the listing verified.
        return await message_discovery.list_messages(
            self._client,
            listing.conversations,
            permissions=listing.account.permissions,
            bounds=bounds,
        )

    async def delete_message(self, message: Message) -> DeleteOutcome:
        return await self._changed(messages.delete_message, self._client, message)

    async def list_scheduled_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[Message]:
        listing = await self._resolution.listing(identity, channels)
        return await scheduled.list_scheduled_messages(
            self._client,
            listing.conversations,
            user_id=int(identity.user_id),
            bounds=bounds,
        )

    async def delete_scheduled_message(self, message: Message) -> DeleteOutcome:
        return await self._changed(
            scheduled.delete_scheduled_message, self._client, message
        )

    async def redact_message(self, message: Message) -> RedactionOutcome:
        return await self._changed(messages.redact_message, self._client, message)

    async def list_files(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        files_scope: FileScope,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[File]:
        listing = await self._resolution.listing(identity, channels)
        uploads = await files.list_uploads(
            self._uploads,
            listing.conversations,
            user_id=int(identity.user_id),
            files_scope=files_scope,
            bounds=bounds,
        )
        # The settings come with the account the listing verified.
        return await file_shares.mark_removable(
            uploads,
            conversations=listing.conversations,
            permissions=listing.account.permissions,
        )

    async def list_reactions(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
        scan: bool = False,
    ) -> list[Reaction]:
        # Zulip has no index of a user's reactions: every listing scans.
        del scan
        listing = await self._resolution.listing(identity, channels)
        return await reactions.list_reactions(
            self._client,
            listing.conversations,
            user_id=int(identity.user_id),
            bounds=bounds,
        )

    async def delete_reaction(self, reaction: Reaction) -> DeleteOutcome:
        return await self._changed(reactions.delete_reaction, self._client, reaction)

    async def delete_file(self, file: File) -> DeleteOutcome:
        return await self._changed(files.delete_file, self._uploads, file)

    async def remove_file_share(self, share: FileShare) -> RemovalOutcome:
        return await self._changed(file_shares.remove_file_share, self._uploads, share)

    async def resolve_exclusions(
        self, exclude: Sequence[ChannelReference]
    ) -> list[Channel]:
        selection = parse_exclusions(exclude)
        return await self._resolution.exclusions(
            lambda current: channel_resolution.resolve_exclusions(
                self._client, selection, user_id=int(current.identity.user_id)
            )
        )

    async def resolve_literals(
        self, references: Sequence[ChannelReference]
    ) -> list[Channel | None]:
        selectors = parse_references(references)
        if all(selector.broad for selector in selectors):
            # Sets and patterns name no one conversation: nothing to read.
            return [None] * len(selectors)
        current = await self._resolution.verified()
        return await channel_resolution.resolve_literals(
            self._client, selectors, user_id=int(current.identity.user_id)
        )

    async def reference_kinds(
        self, references: Sequence[ChannelReference]
    ) -> list[ReferenceKind]:
        return [selector.reference_kind for selector in parse_references(references)]

    async def name_participants(
        self, channels: Sequence[Channel]
    ) -> dict[OpaqueId, tuple[str, ...]]:
        """The other participants' names of the direct messages among
        ``channels`` that this provider resolved; see
        ``people.participant_names``."""
        return await self._resolution.named(
            channels,
            lambda conversations, me: participant_names(
                self._client, conversations, me=int(me.user_id)
            ),
        )
