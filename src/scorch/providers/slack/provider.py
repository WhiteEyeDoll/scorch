"""The Slack provider: the shared contract composed from the adapter's modules."""

import asyncio
from collections.abc import Sequence
from typing import ClassVar

from slack_sdk.web.async_client import AsyncWebClient

from scorch.errors import RefusedInputError
from scorch.models import Record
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
from scorch.providers.slack import file_shares, files, messages, reactions
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.channel_resolution import (
    resolve_channels,
    resolve_exclusions,
    resolve_literals,
)
from scorch.providers.slack.errors import adapter_error
from scorch.providers.slack.identity import Accounts, account_ids, get_identity
from scorch.providers.slack.message_discovery import discover_messages
from scorch.providers.slack.payloads import UserId
from scorch.providers.slack.people import channel_labels
from scorch.providers.slack.selectors import (
    is_selector_list,
    parse_exclusions,
    parse_selection,
    parse_selector,
)
from scorch.providers.slack.session import Wait
from scorch.providers.slack.validation import CHANNEL_ID, USER_ID


class _Listing(Record):
    """A listing's user and the conversations it reads."""

    user_id: UserId
    conversations: tuple[Conversation, ...]


class SlackProvider:
    """Provider-neutral operations on a caller-owned Slack SDK client.

    Resolution binds the provider to the account ``auth.test`` verifies; every
    later resolution and listing must be for that same account, and every
    listing verifies it again, so a client whose credential changes cannot mix
    two accounts' scopes. A listing reads only channels the latest resolution
    returned.
    """

    name: ProviderName = "slack"
    capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset(
        {
            "message_delete",
            "message_redact",
            "file_delete",
            "file_share_remove",
            "reaction_delete",
        }
    )
    limitations: tuple[Limitation, ...] = (
        files.UNREPORTED_SHARES,
        reactions.SCAN_THREADS,
    )

    def __init__(self, client: AsyncWebClient, *, wait: Wait = asyncio.sleep):
        """``wait`` sleeps between search attempts after Slack's index lags."""
        self._client = client
        self._wait = wait
        # The account that resolved the channels below.
        self._binding = AccountBinding(
            lambda: adapter_error("channel_identity_mismatch")
        )
        self._conversations: dict[str, Conversation] = {}
        # Each account's email, looked up once for this provider's session.
        self._accounts: Accounts = {}

    async def get_identity(self) -> Identity:
        identity = await get_identity(self._client, self._accounts)
        # The account a change must belong to, when no read has bound one;
        # the engine asks for it right before the first change.
        if self._binding.account is None:
            self._binding.bind(identity)
        return identity

    async def _account_user(self) -> str:
        """The user a change's target must belong to: the bound account's,
        binding it with one ``auth.test`` when no read has yet."""
        bound = self._binding.account
        if bound is None:
            bound = self._binding.bind(await account_ids(self._client))
        return bound.user_id

    async def _bound_account(self) -> Identity:
        """The account the credential acts as, which must be the bound one."""
        return self._binding.check(await account_ids(self._client))

    async def resolve_channels(
        self,
        include: Sequence[ChannelReference],
        *,
        exclude: Sequence[ChannelReference] = (),
    ) -> list[Channel]:
        # Selectors are checked before any request.
        selection = parse_selection(include, exclude)
        current = await self._bound_account()
        # Only the latest resolution's channels may be listed, so channels an
        # earlier selection named, or one that failed, never leak into a later
        # listing.
        self._conversations = {}
        resolved = await resolve_channels(
            self._client, selection, team_id=current.workspace_id
        )
        self._binding.bind(current)
        self._conversations = {
            conversation.id: conversation for conversation in resolved
        }
        return [conversation.channel() for conversation in resolved]

    async def resolve_exclusions(
        self, exclude: Sequence[ChannelReference]
    ) -> list[Channel]:
        selection = parse_exclusions(exclude)
        current = await self._bound_account()
        excluded = await resolve_exclusions(
            self._client, selection, team_id=current.workspace_id
        )
        return [conversation.channel() for conversation in excluded]

    async def label_channels(self, channels: Sequence[Channel]) -> dict[OpaqueId, str]:
        """Labels for the direct and group direct messages among ``channels``
        that this provider resolved; see ``people.channel_labels``."""
        bound = self._binding.account
        if bound is None:
            return {}
        resolved = [
            self._conversations[channel.id]
            for channel in channels
            if channel.id in self._conversations
        ]
        return await channel_labels(self._client, resolved, me=bound.user_id)

    async def resolve_literals(
        self, references: Sequence[ChannelReference]
    ) -> list[Channel | None]:
        if not is_selector_list(references):
            raise RefusedInputError("Invalid Slack channel references to resolve.")
        selectors = [parse_selector(reference) for reference in references]
        current = await self._bound_account()
        return await resolve_literals(
            self._client, selectors, team_id=current.workspace_id
        )

    async def _listing(
        self, identity: Identity, channels: Sequence[Channel]
    ) -> _Listing:
        """What a listing reads: the identity's user, verified as the account
        the credential signs in as now, then each channel as the latest
        resolution returned it. A listing without channels, such as one of
        orphaned files, is verified the same way."""
        user_id = USER_ID.require(identity.user_id)
        conversations = tuple(self._resolved(channel) for channel in channels)
        current = await self._bound_account()
        if not identity.same_account(current):
            raise adapter_error("channel_identity_mismatch")
        self._binding.bind(current)
        return _Listing(user_id=user_id, conversations=conversations)

    def _resolved(self, channel: Channel) -> Conversation:
        """The channel as the latest resolution returned it."""
        CHANNEL_ID.require(channel.id)
        resolved = self._conversations.get(channel.id)
        if resolved is None:
            raise adapter_error("channel_not_resolved")
        return resolved

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        hints: DateHints = NO_HINTS,
    ) -> list[Message]:
        listing = await self._listing(identity, channels)
        return await discover_messages(
            self._client,
            listing.user_id,
            listing.conversations,
            hints=hints,
            wait=self._wait,
        )

    async def delete_message(self, message: Message) -> DeleteOutcome:
        return await messages.delete_message(
            self._client, message, account_user=self._account_user
        )

    async def redact_message(self, message: Message) -> RedactionOutcome:
        return await messages.redact_message(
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
        listing = await self._listing(identity, channels)
        listed = await files.list_files(
            self._client,
            listing.user_id,
            listing.conversations,
            files_scope=files_scope,
            hints=hints,
        )
        return await file_shares.mark_removable(
            self._client,
            listed,
            user_id=listing.user_id,
            selected={conversation.id for conversation in listing.conversations},
        )

    async def delete_file(self, file: File) -> DeleteOutcome:
        return await files.delete_file(
            self._client, file, account_user=self._account_user
        )

    async def remove_file_share(self, share: FileShare) -> RemovalOutcome:
        return await file_shares.remove_file_share(
            self._client, share, account_user=self._account_user
        )

    async def list_reactions(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        hints: DateHints = NO_HINTS,
        scan: bool = False,
    ) -> list[Reaction]:
        listing = await self._listing(identity, channels)
        return await reactions.list_reactions(
            self._client,
            listing.user_id,
            listing.conversations,
            hints=hints,
            scan=scan,
        )

    async def delete_reaction(self, reaction: Reaction) -> DeleteOutcome:
        return await reactions.delete_reaction(
            self._client, reaction, account_user=self._account_user
        )
