"""Conversation metadata and complete, workspace-bound Slack enumeration."""

import re
from collections.abc import Mapping, MutableMapping
from types import MappingProxyType
from typing import Annotated

from pydantic import MISSING, Field, JsonValue, StrictBool
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from scorch.models import Array, Record
from scorch.providers.events import DiscoveryProgress, notify_discovery_progress
from scorch.providers.models import Channel, ChannelKind
from scorch.providers.slack.boundary import ok_response, read
from scorch.providers.slack.errors import AdapterCode, adapter_error, scope_refusal
from scorch.providers.slack.pages import (
    CURSOR_CODES,
    CURSOR_PAGE_SIZE,
    CursorPage,
    cursor_pages,
)
from scorch.providers.slack.payloads import (
    ChannelId,
    Malformed,
    SlackPayload,
    TeamId,
    UserId,
    Workspaced,
    accepted,
    deferred,
    essentials,
    parse,
)
from scorch.providers.slack.scopes import Scope, UserScope
from scorch.providers.slack.selectors import ConversationType
from scorch.providers.slack.validation import (
    USER_ID,
    valid_channel_name,
    valid_group_dm_name,
)

_READ_SCOPES: Mapping[ConversationType, UserScope] = MappingProxyType(
    {
        "public_channel": "channels:read",
        "private_channel": "groups:read",
        "im": "im:read",
        "mpim": "mpim:read",
    }
)
# Looking one conversation up needs the read scope of its type.
_LOOKUP_SCOPE = Scope(
    scopes=tuple(_READ_SCOPES.values()), any_of=True, purpose="channel lookup"
)
# The legacy umbrella grant browser sessions hold; see _check_scopes.
_LEGACY_READ = "read"
_SCOPE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9:_.-]*")
# The selectors of both lists decide what is listed, so exclusions add scopes.
_LISTING_PURPOSE = "channel listing for these channels and exclusions"


# The shared kind of each of Slack's conversation types.
_KINDS: Mapping[ConversationType, ChannelKind] = MappingProxyType(
    {
        "public_channel": "public",
        "private_channel": "private",
        "im": "direct",
        "mpim": "group_direct",
    }
)


class Conversation(Record):
    """A conversation as Slack's metadata describes it, once checked.

    Resolution selects these, and discovery and labelling read them.
    """

    id: ChannelId
    name: str
    conversation_type: ConversationType
    # None: Slack did not say, which only set:archived refuses. True: Slack
    # refuses edits in it.
    archived: bool | None = None
    # A direct message's other member.
    peer: UserId | None = None

    @property
    def search_target(self) -> str:
        """The conversation a search is limited to, as the search names it: a
        direct message by its other member, any other conversation by its ID,
        never by a name."""
        return f"<@{self.peer}>" if self.peer is not None else f"<#{self.id}>"

    def channel(self) -> Channel:
        return Channel(id=self.id, name=self.name, kind=_KINDS[self.conversation_type])


class ConversationRow(Workspaced):
    """A conversation from ``conversations.list`` or ``conversations.info``."""

    id: ChannelId
    # Present or absent: an absent flag is not the same as false.
    is_im: StrictBool | MISSING = MISSING
    is_mpim: StrictBool | MISSING = MISSING
    is_private: StrictBool | MISSING = MISSING
    is_archived: StrictBool | MISSING = MISSING
    # Each is read, and checked, only for the kinds of conversation that use it.
    user: JsonValue | MISSING = MISSING
    name: JsonValue | MISSING = MISSING


class _NamedEssentials(SlackPayload):
    name: JsonValue | MISSING = MISSING


# A literal-only listing looks for names, so only the rows it selects must be
# well formed; a broad listing selects, and so checks, every row.
type _ListedRow = Annotated[
    ConversationRow | Malformed[_NamedEssentials],
    deferred(
        ConversationRow,
        _NamedEssentials,
        "invalid_channel",
        codes={"id": "invalid_channel_id"},
    ),
]


class _ConversationPage(CursorPage, Workspaced):
    is_limited: StrictBool = False
    channels: Annotated[Array[_ListedRow], Field(max_length=CURSOR_PAGE_SIZE)]


_PAGE_CODES: Mapping[str, AdapterCode] = MappingProxyType(
    {**CURSOR_CODES, "channels.*": "invalid_channel"}
)


class _ConversationInfo(Workspaced):
    channel: ConversationRow


def conversation_of(row: ConversationRow, *, team_id: TeamId) -> Conversation:
    """One conversation from Slack's metadata, refused when it is inconsistent."""
    row.check_workspace(team_id)
    if row.is_im is True:
        return _direct_message(row)
    return _named_conversation(row)


async def described_conversation(
    client: AsyncWebClient, channel_id: ChannelId, *, team_id: TeamId
) -> Conversation:
    """The conversation ``conversations.info`` describes for ``channel_id``."""
    answer = await read(
        client.conversations_info(channel=channel_id),
        _ConversationInfo,
        "invalid_channel",
        codes={"channel.id": "invalid_channel_id"},
        scope=_LOOKUP_SCOPE,
    )
    answer.check_workspace(team_id)
    conversation = conversation_of(answer.channel, team_id=team_id)
    if conversation.id != channel_id:
        raise adapter_error("invalid_channel")
    return conversation


def _direct_message(row: ConversationRow) -> Conversation:
    if row.is_mpim is True or row.is_private is False:
        raise adapter_error("invalid_channel_type")
    if not row.id.startswith("D"):
        raise adapter_error("invalid_channel")
    peer = USER_ID.require(row.user)
    # conversations.list documents sparse IM rows: is_im and the verified peer
    # suffice; absent is_mpim/is_private do not mean public channels, and an
    # absent is_archived means an ordinary, open DM. DMs have no Slack name;
    # they are labelled by peer so previews stay readable.
    return Conversation(
        id=row.id,
        name=f"dm:{peer}",
        conversation_type="im",
        archived=False if row.is_archived is MISSING else row.is_archived,
        peer=peer,
    )


def _named_conversation(row: ConversationRow) -> Conversation:
    """A channel or group DM, which must state its type flags and its name."""
    if row.id.startswith("D"):
        raise adapter_error("invalid_channel")
    if MISSING in (row.is_im, row.is_mpim, row.is_private):
        raise adapter_error("invalid_channel_type")
    name = row.name
    archived = None if row.is_archived is MISSING else row.is_archived
    if row.is_mpim is True:
        if row.is_private is False:
            raise adapter_error("invalid_channel_type")
        # Generated from the members' names, which may use any script; only
        # metadata to show, never a search target or a query expression.
        if not valid_group_dm_name(name):
            raise adapter_error("invalid_channel")
        return Conversation(
            id=row.id, name=name, conversation_type="mpim", archived=archived
        )
    if not valid_channel_name(name):
        raise adapter_error("invalid_channel")
    conversation_type: ConversationType = (
        "private_channel" if row.is_private is True else "public_channel"
    )
    return Conversation(
        id=row.id, name=name, conversation_type=conversation_type, archived=archived
    )


def add_conversation(
    catalog: MutableMapping[str, Conversation], conversation: Conversation
) -> None:
    previous = catalog.get(conversation.id)
    if previous is not None and previous != conversation:
        raise adapter_error("channel_metadata_changed")
    catalog[conversation.id] = conversation


def _scope_header(response: AsyncSlackResponse, name: str) -> set[str] | None:
    """The scopes in one response header, or None unless it is there exactly once."""
    headers = response.headers
    if not isinstance(headers, Mapping):
        return None
    values = [
        value
        for key, value in headers.items()
        if isinstance(key, str) and key.lower() == name
    ]
    if len(values) != 1 or not isinstance(values[0], str) or not values[0].strip():
        return None
    scopes = {scope.strip() for scope in values[0].split(",")}
    if any(not _SCOPE.fullmatch(scope) for scope in scopes):
        return None
    return scopes


def _check_scopes(
    response: AsyncSlackResponse, required: tuple[UserScope, ...]
) -> None:
    """The page's ``x-oauth-scopes`` header must prove every required read scope.

    The legacy ``read`` grant of a browser session proves them all when the same
    page's ``x-accepted-oauth-scopes`` header lists it for this method. Slack
    documents no per-category equivalence. With a browser session, the live
    test test_patterns_and_sets_select_exactly_the_matching_channels in
    integration/slack/test_selectors.py finds a private channel this way; that the
    listing matches a Slack-app token's of the same person is an observation
    (docs/providers/slack/behaviour.md). Were Slack to
    filter a category anyway, the scope could only shrink: exclusions are
    matched against every channel the run can select.
    """
    scopes = _scope_header(response, "x-oauth-scopes")
    if scopes is None:
        raise adapter_error("channel_scopes_unverified")
    accepting = _scope_header(response, "x-accepted-oauth-scopes") or set()
    if _LEGACY_READ in scopes & accepting:
        return
    missing = [scope for scope in required if scope not in scopes]
    if missing:
        raise scope_refusal(Scope(scopes=tuple(missing), purpose=_LISTING_PURPOSE))


async def enumerate_conversations(
    client: AsyncWebClient,
    catalog: MutableMapping[str, Conversation],
    *,
    types: tuple[ConversationType, ...],
    team_id: TeamId,
    names: frozenset[str] | None,
) -> None:
    """Exhaust every cursor of the workspace's conversations of ``types``.

    With ``names``, the listing is a literal-only lookup: it adds only the
    rows with those names, needs no proof of scopes, and stops after the page
    on which the last of them was found, so a name is ambiguous only among
    the pages read. Slack refuses to create or rename a channel to a name
    that is taken (``name_taken``), and a workspace can hold far more channels
    than a lookup of a few names should read. Without ``names``, it is a
    broad expansion: every page is read, every row is checked and added, and
    each page must prove the read scopes of every listed type, so a category
    Slack filtered out by permission is never taken for an empty one.

    Each page read is reported as discovery progress; Slack does not say how
    many there are.
    """
    required = tuple(_READ_SCOPES[kind] for kind in types)
    scope = Scope(scopes=required, purpose=_LISTING_PURPOSE)

    async def page(cursor: str | None) -> _ConversationPage:
        response = await ok_response(
            client.conversations_list(
                types=",".join(types),
                exclude_archived=False,
                limit=CURSOR_PAGE_SIZE,
                cursor=cursor,
                team_id=team_id,
            ),
            scope=scope,
        )
        if names is None:
            _check_scopes(response, required)
        listed = parse(
            _ConversationPage, response.data, "invalid_channel_list", codes=_PAGE_CODES
        )
        listed.check_workspace(team_id)
        if listed.is_limited:
            raise adapter_error("incomplete_channel_list")
        return listed

    unseen = None if names is None else set(names)
    pages = 0
    notify_discovery_progress(DiscoveryProgress(step="channels", unit="pages", done=0))
    async for listed in cursor_pages(page):
        for row in listed.channels:
            name = essentials(row).name
            if names is not None and not (isinstance(name, str) and name in names):
                continue
            conversation = conversation_of(accepted(row), team_id=team_id)
            if conversation.conversation_type not in types:
                raise adapter_error("invalid_channel_type")
            add_conversation(catalog, conversation)
            if unseen is not None:
                unseen.discard(conversation.name)
        pages += 1
        notify_discovery_progress(
            DiscoveryProgress(step="channels", unit="pages", done=pages)
        )
        if unseen is not None and not unseen:
            return
