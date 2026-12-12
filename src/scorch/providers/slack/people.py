"""Other people's display names, and the names of the other members of
direct and group direct messages, which label them."""

from collections.abc import Sequence

from pydantic import MISSING, StrictStr
from slack_sdk.web.async_client import AsyncWebClient

from scorch.errors import ProviderError
from scorch.models import Array
from scorch.providers.models import OpaqueId
from scorch.providers.slack.boundary import read
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.pages import (
    CURSOR_CODES,
    CURSOR_PAGE_SIZE,
    CursorPage,
    cursor_pages,
)
from scorch.providers.slack.payloads import ChannelId, SlackPayload, UserId
from scorch.providers.slack.scopes import GROUP_MEMBERS, MEMBER_NAMES
from scorch.values import readable, unique

# At most this many people are looked up to label one plan's conversations.
LABEL_LOOKUPS = 100


# Refusals about one person or one conversation, or one answer Scorch could
# not read: that one is left unnamed. Any other refusal, such as a missing
# scope, revoked credentials, or rate limits that ran out, would refuse every
# lookup alike, so it is raised for the caller to stop asking.
_ONE_PERSON = frozenset({"user_not_found", "user_not_visible", "invalid_user"})
_ONE_CONVERSATION = frozenset({"channel_not_found", "invalid_user_list"})


class _Profile(SlackPayload):
    display_name: StrictStr | MISSING = MISSING
    real_name: StrictStr | MISSING = MISSING


class _Member(SlackPayload):
    id: UserId
    name: StrictStr | MISSING = MISSING
    profile: _Profile = _Profile()

    def shown_name(self) -> str | None:
        """The name Slack shows: the display name, the full name, or the handle.

        A name that is blank or holds control characters is left out, so a
        label is always text a person can read.
        """
        for name in (self.profile.display_name, self.profile.real_name, self.name):
            text = readable(name.strip()) if isinstance(name, str) else None
            if text is not None:
                return text
        return None


class _UserAnswer(SlackPayload):
    """A ``users.info`` answer as labelling reads it.

    The signed-in account's email is read from the same method by its own
    model in ``identity.py``. Each declares only the fields its reader uses,
    so a malformed name never stops identification and a malformed email
    never costs a label.
    """

    user: _Member


class _ConversationMembers(CursorPage):
    members: Array[UserId]


async def shown_name(client: AsyncWebClient, user_id: UserId) -> str | None:
    """The name Slack shows for one member; None when it will not name this person.

    The names only label direct messages for a person to read; they never
    decide anything. A refusal that would refuse every lookup is raised.
    """
    try:
        answer = await read(
            client.users_info(user=user_id),
            _UserAnswer,
            "invalid_user",
            scope=MEMBER_NAMES,
        )
    except ProviderError as error:
        if error.code in _ONE_PERSON:
            return None
        raise
    return answer.user.shown_name() if answer.user.id == user_id else None


async def conversation_members(
    client: AsyncWebClient, channel_id: ChannelId
) -> list[UserId] | None:
    """The members of a conversation; None when Slack will not list them.

    Like the names, the members only label a group direct message. A refusal
    that would refuse every conversation is raised.
    """

    async def page(cursor: str | None) -> _ConversationMembers:
        return await read(
            client.conversations_members(
                channel=channel_id, limit=CURSOR_PAGE_SIZE, cursor=cursor
            ),
            _ConversationMembers,
            "invalid_user_list",
            codes=CURSOR_CODES,
            scope=GROUP_MEMBERS,
        )

    members: list[UserId] = []
    try:
        async for listed in cursor_pages(page):
            members.extend(listed.members)
    except ProviderError as error:
        if error.code in _ONE_CONVERSATION:
            return None
        raise
    return members


async def participant_names(
    client: AsyncWebClient, conversations: Sequence[Conversation], *, me: UserId
) -> dict[OpaqueId, tuple[str, ...]]:
    """The other members' names of the direct and group direct messages
    among ``conversations``.

    Direct messages come first: each costs one lookup and earns one name. A
    group direct message is named only when every other member can be
    named within the lookups left, and no more members are read once none
    are. A refusal that would refuse every lookup ends the naming, which
    keeps the names it has.
    """
    names: dict[UserId, str | None] = {}
    labels: dict[OpaqueId, tuple[str, ...]] = {}
    try:
        for conversation in conversations:
            if conversation.peer is None or len(names) >= LABEL_LOOKUPS:
                continue
            if conversation.peer not in names:
                names[conversation.peer] = await shown_name(client, conversation.peer)
            shown = names[conversation.peer]
            if shown is not None:
                labels[conversation.id] = (shown,)
        for conversation in conversations:
            if conversation.conversation_type != "mpim" or len(names) >= LABEL_LOOKUPS:
                continue
            others = await _group_names(client, conversation.id, names, me=me)
            if others is not None:
                labels[conversation.id] = others
    except ProviderError:
        # Labels are display only: the refusal costs the labels not yet
        # found, never the run.
        pass
    return labels


async def _group_names(
    client: AsyncWebClient,
    channel_id: OpaqueId,
    names: dict[UserId, str | None],
    *,
    me: UserId,
) -> tuple[str, ...] | None:
    """The other members' names, looking up into ``names`` only when every
    other member fits in the lookups left."""
    members = await conversation_members(client, channel_id)
    others = [member for member in members or [] if member != me]
    unknown = unique(member for member in others if member not in names)
    if not others or len(names) + len(unknown) > LABEL_LOOKUPS:
        return None
    for member in unknown:
        names[member] = await shown_name(client, member)
    shown = tuple(name for member in others if (name := names[member]) is not None)
    return shown if len(shown) == len(others) else None
