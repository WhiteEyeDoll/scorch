"""``ZulipProvider``: the modules of Zulip's provider, composed and bound to
one account."""

from collections.abc import Sequence

from scorch.models import Record
from scorch.providers.models import (
    NO_HINTS,
    Channel,
    ChannelReference,
    DateHints,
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
    RemovalOutcome,
)
from scorch.providers.resolution import AccountBinding, ResolvedChannels
from scorch.providers.zulip import (
    catalog,
    channel_resolution,
    file_shares,
    files,
    message_discovery,
    messages,
    reactions,
)
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.identity import Account, read_account
from scorch.providers.zulip.people import channel_labels
from scorch.providers.zulip.selectors import (
    parse_exclusions,
    parse_references,
    parse_selection,
)
from scorch.providers.zulip.session import ZulipClient


class _Listing(Record):
    """A listing's account, verified as the one the credentials act as now,
    and the conversations it reads."""

    account: Account
    conversations: tuple[Conversation, ...]


class ZulipProvider:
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
        file_shares.PUBLIC_UPLOADS_STAY_OPEN,
    )

    def __init__(self, client: ZulipClient) -> None:
        self._client = client
        self._resolved = ResolvedChannels[Conversation](
            lambda: adapter_error("channel_not_resolved")
        )
        self._binding = AccountBinding(
            verify=self._identity,
            mismatch=lambda: adapter_error("channel_identity_mismatch"),
            other_owner=lambda: adapter_error("item_owner_mismatch"),
        )

    async def _identity(self) -> Identity:
        """The account the credentials act as now."""
        return (await read_account(self._client)).identity

    async def get_identity(self) -> Identity:
        return self._binding.adopt(await self._identity())

    async def _bound_account(self) -> Account:
        """The account the credentials act as now, which must be the bound
        one."""
        account = await read_account(self._client)
        self._binding.check(account.identity)
        return account

    async def resolve_channels(
        self,
        include: Sequence[ChannelReference],
        *,
        exclude: Sequence[ChannelReference] = (),
    ) -> list[Channel]:
        selection = parse_selection(include, exclude)
        verified = (await self._bound_account()).identity
        # A resolution that fails leaves nothing to list.
        self._resolved.replace(())
        resolved = await channel_resolution.resolve_channels(
            self._client, selection, user_id=int(verified.user_id)
        )
        self._binding.bind(verified)
        return self._resolved.replace(resolved)

    async def _listing(
        self, identity: Identity, channels: Sequence[Channel]
    ) -> _Listing:
        """The channels as the latest resolution returned them, for the
        account the credentials act as now, which must be ``identity``."""
        conversations = tuple(self._resolved.require(channel) for channel in channels)
        account = await self._bound_account()
        if not identity.same_account(account.identity):
            raise adapter_error("channel_identity_mismatch")
        self._binding.bind(account.identity)
        return _Listing(account=account, conversations=conversations)

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        hints: DateHints = NO_HINTS,
    ) -> list[Message]:
        listing = await self._listing(identity, channels)
        # The settings come with the account the listing verified: one
        # register answer for both.
        return await message_discovery.list_messages(
            self._client,
            listing.conversations,
            permissions=listing.account.permissions,
            hints=hints,
        )

    async def delete_message(self, message: Message) -> DeleteOutcome:
        return await messages.delete_message(
            self._client, message, check_owner=self._binding.check_owner
        )

    async def redact_message(self, message: Message) -> RedactionOutcome:
        return await messages.redact_message(
            self._client, message, check_owner=self._binding.check_owner
        )

    async def list_files(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        files_scope: FileScope,
        hints: DateHints = NO_HINTS,
    ) -> list[File]:
        # Uploads have no date filter; the engine filters by date exactly.
        del hints
        listing = await self._listing(identity, channels)
        uploads = await files.list_uploads(
            self._client,
            listing.conversations,
            user_id=int(identity.user_id),
            files_scope=files_scope,
        )
        # The settings come with the account the listing verified.
        return file_shares.mark_removable(
            uploads,
            conversations=listing.conversations,
            permissions=listing.account.permissions,
        )

    async def list_reactions(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        hints: DateHints = NO_HINTS,
        scan: bool = False,
    ) -> list[Reaction]:
        # Zulip has no index of a user's reactions: every listing scans.
        del scan
        listing = await self._listing(identity, channels)
        return await reactions.list_reactions(
            self._client,
            listing.conversations,
            user_id=int(identity.user_id),
            hints=hints,
        )

    async def delete_reaction(self, reaction: Reaction) -> DeleteOutcome:
        return await reactions.delete_reaction(
            self._client, reaction, check_owner=self._binding.check_owner
        )

    async def delete_file(self, file: File) -> DeleteOutcome:
        return await files.delete_file(
            self._client, file, check_owner=self._binding.check_owner
        )

    async def remove_file_share(self, share: FileShare) -> RemovalOutcome:
        return await file_shares.remove_file_share(
            self._client, share, check_owner=self._binding.check_owner
        )

    async def resolve_exclusions(
        self, exclude: Sequence[ChannelReference]
    ) -> list[Channel]:
        selection = parse_exclusions(exclude)
        verified = (await self._bound_account()).identity
        excluded = await channel_resolution.resolve_exclusions(
            self._client, selection, user_id=int(verified.user_id)
        )
        return [conversation.channel() for conversation in excluded]

    async def resolve_literals(
        self, references: Sequence[ChannelReference]
    ) -> list[Channel | None]:
        selectors = parse_references(references)
        if all(selector.broad for selector in selectors):
            # Sets and patterns name no one conversation: nothing to read.
            return [None] * len(selectors)
        verified = (await self._bound_account()).identity
        return await channel_resolution.resolve_literals(
            self._client, selectors, user_id=int(verified.user_id)
        )

    async def label_channels(self, channels: Sequence[Channel]) -> dict[OpaqueId, str]:
        """Labels for the direct messages among ``channels`` that this
        provider resolved; see ``people.channel_labels``."""
        bound = self._binding.account
        if bound is None:
            return {}
        return await channel_labels(
            self._client, self._resolved.among(channels), me=int(bound.user_id)
        )
