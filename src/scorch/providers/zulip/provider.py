"""``ZulipProvider``: the modules of Zulip's provider, composed and bound to
one account."""

from collections.abc import Sequence
from typing import ClassVar

from scorch.providers.capabilities import ProviderCapability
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
from scorch.providers.resolution import AccountBinding
from scorch.providers.zulip import (
    changes,
    channel_resolution,
    file_shares,
    files,
    messages,
    reactions,
)
from scorch.providers.zulip.catalog import Conversation, participants_of, people
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.identity import get_identity
from scorch.providers.zulip.selectors import parse_exclusions, parse_selection
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.settings import read_permissions

# Messages are deleted, or redacted with the hash of their content.
_MESSAGE_CHANGES: tuple[ProviderCapability, ...] = ("message_delete", "message_redact")
# Uploads are deleted, or taken out of a conversation.
_UPLOAD_CHANGES: tuple[ProviderCapability, ...] = ("file_delete", "file_share_remove")

# Zulip stops showing the user their own messages in a private channel they
# left (docs/providers/zulip/behaviour.md), and nothing tells such a channel
# from one never joined.
LEFT_CHANNELS = Limitation(
    code="left_channels_unseen",
    message=("Your messages in private Zulip channels you have left cannot be found"),
    subjects=frozenset({"messages", "reactions"}),
)


RESTORABLE = Limitation(
    code="deleted_messages_restorable",
    message="Zulip server administrators can restore deleted messages for 30 days",
    subjects=frozenset({"messages"}),
)
EDIT_HISTORY = Limitation(
    code="edit_history_kept",
    message=(
        "Redacting keeps the original text in Zulip's edit history, which other "
        "members can read"
    ),
    subjects=frozenset({"messages"}),
)
UPLOADS_FOLLOW = Limitation(
    code="uploads_follow_messages",
    message=(
        "Deleting the last message that links to an upload deletes the upload too"
    ),
    subjects=frozenset({"messages"}),
)
# Once an upload was linked in a public channel, Zulip keeps it open to every
# member, even after the link is edited out or its message deleted
# (docs/providers/zulip/behaviour.md); only deleting the upload ends that.
PUBLIC_UPLOADS_STAY_OPEN = Limitation(
    code="public_uploads_stay_open",
    message=(
        "Zulip keeps an upload open to every member once it was linked in a "
        "public channel; taking it out of a channel removes the link, not that "
        "access"
    ),
    subjects=frozenset({"files"}),
    at_confirmation=True,
    condition="taken_out",
)


class ZulipProvider:
    """Zulip's provider over a configured SDK client, which it never closes.

    It binds to the account of its first resolution and refuses any other
    before reading, so channels resolved for one account never serve another.
    """

    capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset(
        {*_MESSAGE_CHANGES, *_UPLOAD_CHANGES, "reaction_delete"}
    )

    def __init__(self, client: ZulipClient) -> None:
        self._client = client
        # The latest resolution's conversations: the only ones a listing reads.
        self._conversations: dict[str, Conversation] = {}
        self._binding = AccountBinding(
            lambda: adapter_error("channel_identity_mismatch")
        )

    @property
    def name(self) -> ProviderName:
        return "zulip"

    @property
    def limitations(self) -> tuple[Limitation, ...]:
        return (
            LEFT_CHANNELS,
            RESTORABLE,
            EDIT_HISTORY,
            UPLOADS_FOLLOW,
            PUBLIC_UPLOADS_STAY_OPEN,
        )

    async def get_identity(self) -> Identity:
        return await get_identity(self._client)

    async def resolve_channels(
        self,
        include: Sequence[ChannelReference],
        *,
        exclude: Sequence[ChannelReference] = (),
    ) -> list[Channel]:
        selection = parse_selection(include, exclude)
        verified = self._binding.check(await get_identity(self._client))
        # An earlier resolution's, or a failed one's, never serve a listing.
        self._conversations = {}
        resolved = await channel_resolution.resolve_channels(
            self._client, selection, user_id=int(verified.user_id)
        )
        self._binding.bind(verified)
        self._conversations = {
            conversation.id: conversation for conversation in resolved
        }
        return [conversation.channel() for conversation in resolved]

    async def _listing(
        self, identity: Identity, channels: Sequence[Channel]
    ) -> list[Conversation]:
        """The channels as the latest resolution returned them, for the
        account the credentials act as now, which must be ``identity``."""
        conversations = []
        for channel in channels:
            conversation = self._conversations.get(channel.id)
            if conversation is None or conversation.channel() != channel:
                raise adapter_error("channel_not_found")
            conversations.append(conversation)
        verified = self._binding.check(await get_identity(self._client))
        if not identity.same_account(verified):
            raise adapter_error("channel_identity_mismatch")
        self._binding.bind(verified)
        return conversations

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        hints: DateHints = NO_HINTS,
    ) -> list[Message]:
        conversations = await self._listing(identity, channels)
        permissions = await read_permissions(self._client, int(identity.user_id))
        return await messages.list_messages(
            self._client, conversations, permissions=permissions, hints=hints
        )

    async def _account_user(self) -> str:
        """The user a change's target must belong to: the bound account's,
        binding it when no read has yet."""
        bound = self._binding.account
        if bound is None:
            bound = self._binding.bind(await get_identity(self._client))
        return bound.user_id

    async def delete_message(self, message: Message) -> DeleteOutcome:
        return await changes.delete_message(
            self._client, message, account_user=self._account_user
        )

    async def redact_message(self, message: Message) -> RedactionOutcome:
        return await changes.redact_message(
            self._client, message, account_user=self._account_user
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
        conversations = await self._listing(identity, channels)
        return await files.list_files(
            self._client,
            conversations,
            user_id=int(identity.user_id),
            files_scope=files_scope,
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
        conversations = await self._listing(identity, channels)
        return await reactions.list_reactions(
            self._client, conversations, user_id=int(identity.user_id), hints=hints
        )

    async def delete_reaction(self, reaction: Reaction) -> DeleteOutcome:
        return await reactions.delete_reaction(
            self._client, reaction, account_user=self._account_user
        )

    async def delete_file(self, file: File) -> DeleteOutcome:
        return await files.delete_file(
            self._client, file, account_user=self._account_user
        )

    async def remove_file_share(self, share: FileShare) -> RemovalOutcome:
        return await file_shares.remove_file_share(
            self._client, share, account_user=self._account_user
        )

    async def resolve_exclusions(
        self, exclude: Sequence[ChannelReference]
    ) -> list[Channel]:
        selection = parse_exclusions(exclude)
        verified = self._binding.check(await get_identity(self._client))
        excluded = await channel_resolution.resolve_exclusions(
            self._client, selection, user_id=int(verified.user_id)
        )
        return [conversation.channel() for conversation in excluded]

    async def resolve_literals(
        self, references: Sequence[ChannelReference]
    ) -> list[Channel | None]:
        parse_selection(references, [])
        verified = self._binding.check(await get_identity(self._client))
        return await channel_resolution.resolve_literals(
            self._client, references, user_id=int(verified.user_id)
        )

    async def label_channels(self, channels: Sequence[Channel]) -> dict[OpaqueId, str]:
        """The other participants' names for each direct message among
        ``channels``, or the user's own for a message to themselves."""
        direct = {
            channel.id: participants
            for channel in channels
            if (participants := participants_of(channel.id)) is not None
        }
        if not direct:
            return {}
        names = await people(self._client)
        bound = self._binding.account
        own = int(bound.user_id) if bound is not None else None
        labels: dict[OpaqueId, str] = {}
        for channel_id, participants in direct.items():
            others = [user_id for user_id in participants if user_id != own] or list(
                participants
            )
            if all(user_id in names for user_id in others):
                labels[channel_id] = ", ".join(names[user_id] for user_id in others)
        return labels
