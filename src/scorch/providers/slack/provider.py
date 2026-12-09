"""The Slack provider: the shared contract composed from the adapter's modules."""

import asyncio
from collections.abc import Sequence

from slack_sdk.web.async_client import AsyncWebClient

from scorch.providers.events import Wait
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
from scorch.providers.resolution import Resolution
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
from scorch.providers.slack.people import participant_names
from scorch.providers.slack.selectors import (
    parse_exclusions,
    parse_references,
    parse_selection,
)
from scorch.providers.slack.validation import USER_ID


class SlackProvider:
    """Provider-neutral operations on a caller-owned Slack SDK client.

    Resolution binds the provider to the account ``auth.test`` verifies; every
    later resolution and listing must be for that same account, and every
    listing verifies it again, so a client whose credential changes cannot mix
    two accounts' scopes. A listing reads only channels the latest resolution
    returned.
    """

    name: ProviderName = "slack"
    limitations: tuple[Limitation, ...] = (
        files.UNREPORTED_SHARES,
        reactions.SCAN_THREADS,
    )

    def __init__(self, client: AsyncWebClient, *, wait: Wait = asyncio.sleep):
        """``wait`` sleeps between search attempts after Slack's index lags."""
        self._client = client
        self._wait = wait
        # The account that resolved the channels it holds; a change binds it
        # with one ``auth.test`` when no read has yet.
        self._resolution = Resolution[Identity, Conversation](
            read_account=lambda: account_ids(client),
            identity_of=lambda account: account,
            refused=adapter_error,
        )
        # Each account's email, looked up once for this provider's session.
        self._accounts: Accounts = {}

    async def get_identity(self) -> Identity:
        return self._resolution.adopt(await get_identity(self._client, self._accounts))

    async def resolve_channels(
        self,
        include: Sequence[ChannelReference],
        *,
        exclude: Sequence[ChannelReference] = (),
    ) -> list[Channel]:
        # Selectors are checked before any request.
        selection = parse_selection(include, exclude)
        return await self._resolution.resolve(
            lambda current: resolve_channels(
                self._client, selection, team_id=current.workspace_id
            )
        )

    async def resolve_exclusions(
        self, exclude: Sequence[ChannelReference]
    ) -> list[Channel]:
        selection = parse_exclusions(exclude)
        return await self._resolution.exclusions(
            lambda current: resolve_exclusions(
                self._client, selection, team_id=current.workspace_id
            )
        )

    async def first_inclusions(
        self, channels: Sequence[Channel]
    ) -> dict[OpaqueId, int]:
        return self._resolution.first_inclusions(channels)

    async def name_participants(
        self, channels: Sequence[Channel]
    ) -> dict[OpaqueId, tuple[str, ...]]:
        """The other members' names of the direct and group direct messages
        among ``channels`` that this provider resolved; see
        ``people.participant_names``."""
        return await self._resolution.named(
            channels,
            lambda conversations, me: participant_names(
                self._client, conversations, me=me.user_id
            ),
        )

    async def resolve_literals(
        self, references: Sequence[ChannelReference]
    ) -> list[Channel | None]:
        selectors = parse_references(references)
        current = await self._resolution.verified()
        return await resolve_literals(
            self._client, selectors, team_id=current.workspace_id
        )

    async def reference_kinds(
        self, references: Sequence[ChannelReference]
    ) -> list[ReferenceKind]:
        return [selector.reference_kind for selector in parse_references(references)]

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[Message]:
        user_id = USER_ID.require(identity.user_id)
        listing = await self._resolution.listing(identity, channels)
        return await discover_messages(
            self._client,
            user_id,
            listing.conversations,
            bounds=bounds,
            wait=self._wait,
        )

    async def delete_message(self, message: Message) -> DeleteOutcome:
        return await messages.delete_message(
            self._client, message, check_owner=self._resolution.check_owner
        )

    async def redact_message(self, message: Message) -> RedactionOutcome:
        return await messages.redact_message(
            self._client, message, check_owner=self._resolution.check_owner
        )

    async def list_files(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        files_scope: FileScope,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[File]:
        user_id = USER_ID.require(identity.user_id)
        listing = await self._resolution.listing(identity, channels)
        listed = await files.list_files(
            self._client,
            user_id,
            listing.conversations,
            files_scope=files_scope,
            bounds=bounds,
        )
        return await file_shares.mark_removable(
            self._client,
            listed,
            user_id=user_id,
            conversations=listing.conversations,
        )

    async def delete_file(self, file: File) -> DeleteOutcome:
        return await files.delete_file(
            self._client, file, check_owner=self._resolution.check_owner
        )

    async def remove_file_share(self, share: FileShare) -> RemovalOutcome:
        return await file_shares.remove_file_share(
            self._client, share, check_owner=self._resolution.check_owner
        )

    async def list_reactions(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
        scan: bool = False,
    ) -> list[Reaction]:
        user_id = USER_ID.require(identity.user_id)
        listing = await self._resolution.listing(identity, channels)
        return await reactions.list_reactions(
            self._client,
            user_id,
            listing.conversations,
            bounds=bounds,
            scan=scan,
        )

    async def delete_reaction(self, reaction: Reaction) -> DeleteOutcome:
        return await reactions.delete_reaction(
            self._client, reaction, check_owner=self._resolution.check_owner
        )
