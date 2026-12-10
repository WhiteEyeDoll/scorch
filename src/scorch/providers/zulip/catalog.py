"""The conversations a selection can match: the channels the user can see,
and the direct messages in their history.

Channels come from one ``GET /streams`` answer, archived ones included;
private channels the user is not in are not among them. Direct messages have
no listing: they are read from the user's direct message history to its end.

Each conversation's ID is the reference that selects it (``ChatProvider``):
a channel's is ``id:`` and its Zulip ID, and a direct message's ``dm:`` and
its participants' sorted user IDs, the user's own included, so one
conversation always has one ID.
"""

from scorch.models import Record
from scorch.providers.models import Channel, ChannelKind, Limitation
from scorch.providers.zulip.boundary import read
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.history import Term, read_narrow
from scorch.providers.zulip.payloads import GroupSetting, Page, Row, Streams
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.validation import ZulipId

# Zulip stops showing the user their own messages in a private channel they
# left (docs/providers/zulip/behaviour.md), and nothing tells such a channel
# from one never joined. Naming one is refused at resolution, but a set or
# pattern silently misses it, and a plan does not record how its channels
# were matched, so every plan states it.
LEFT_CHANNELS = Limitation(
    code="left_channels_unseen",
    message="Messages in private channels you left cannot be found",
    subjects=frozenset({"messages", "reactions"}),
)

_CHANNEL_PREFIX = "id:"
_DM_PREFIX = "dm:"
# A direct message among more participants than this is a group one.
_ONE_TO_ONE = 2


class Conversation(Record):
    """A channel or a direct message, as resolution matches it."""

    id: str
    name: str
    kind: ChannelKind
    archived: bool = False
    # A channel's Zulip ID; None for a direct message.
    stream_id: ZulipId | None = None
    # A direct message's participants, the user included; none for a channel.
    participants: tuple[int, ...] = ()
    # Who may delete their own, or anyone's, messages in a channel, beside the
    # organisation's settings; None for a direct message.
    delete_own: GroupSetting | None = None
    delete_any: GroupSetting | None = None

    def channel(self) -> Channel:
        return Channel(id=self.id, name=self.name, kind=self.kind)

    def where(self, user_id: int) -> Term:
        """The narrow term for this conversation, as ``user_id`` sees it."""
        if self.stream_id is not None:
            return Term(operator="channel", operand=self.stream_id)
        others = tuple(person for person in self.participants if person != user_id)
        return Term(operator="dm", operand=others or (user_id,))

    def holds(self, row: Row) -> bool:
        """Whether ``row`` is a message of this conversation, the one
        ``conversation_of`` names."""
        return conversation_of(row) == self.id


def channel_id(stream_id: int) -> str:
    """The ID of the channel whose Zulip ID is ``stream_id``."""
    return f"{_CHANNEL_PREFIX}{stream_id}"


def direct_message(participants: set[int]) -> Conversation:
    """The direct message among ``participants``, the user among them."""
    ordered = tuple(sorted(participants))
    identifier = _DM_PREFIX + ",".join(str(user_id) for user_id in ordered)
    return Conversation(
        id=identifier,
        name=identifier,
        kind="group_direct" if len(ordered) > _ONE_TO_ONE else "direct",
        participants=ordered,
    )


def addressed_to(kind: str, to: int | tuple[int, ...], user_id: int) -> str | None:
    """The ID of the conversation an unsent message of ``user_id``'s is to
    be sent to, as Zulip lists a scheduled message or a draft: for a
    ``stream`` one, its channel's ID, alone or as a list of one; for a
    ``private`` one, its recipients' user IDs, the user's own left out
    unless it is to themselves; None for a draft without a recipient, whose
    type is empty (docs/providers/zulip/behaviour.md)."""
    if not kind:
        return None
    if kind == "stream":
        stream = (to,) if isinstance(to, int) else to
        if len(stream) == 1:
            return channel_id(stream[0])
    elif kind == "private" and isinstance(to, tuple) and to:
        return direct_message({*to, user_id}).id
    raise adapter_error("invalid_response")


def conversation_of(row: Row) -> str:
    """The ID of the conversation ``row`` is in now, wherever it was before:
    Zulip keeps a message's ID when it is moved to another channel."""
    if isinstance(row.display_recipient, str):
        if row.type != "stream" or row.stream_id is None:
            raise adapter_error("invalid_response")
        return channel_id(row.stream_id)
    if row.type != "private":
        raise adapter_error("invalid_response")
    return direct_message({person.id for person in row.display_recipient}).id


async def list_channels(client: ZulipClient) -> list[Conversation]:
    """Every channel the user can see, archived ones included."""
    listed = await read(
        client, "streams", Streams, params={"exclude_archived": "false"}
    )
    if len({stream.stream_id for stream in listed.streams}) != len(listed.streams):
        raise adapter_error("repeated_channel")
    return [
        Conversation(
            id=channel_id(stream.stream_id),
            stream_id=stream.stream_id,
            name=stream.name,
            kind="private" if stream.invite_only else "public",
            archived=stream.is_archived,
            delete_own=stream.can_delete_own_message_group,
            delete_any=stream.can_delete_any_message_group,
        )
        for stream in listed.streams
    ]


async def list_direct_messages(client: ZulipClient, user_id: int) -> list[Conversation]:
    """Every direct message in the user's history."""
    rows = await read_narrow(
        client, [Term(operator="is", operand="dm")], Page[Row], channel_id=None
    )
    found: dict[str, Conversation] = {}
    for row in rows:
        if row.type != "private" or isinstance(row.display_recipient, str):
            raise adapter_error("invalid_message")
        participants = {recipient.id for recipient in row.display_recipient}
        if user_id not in participants:
            raise adapter_error("invalid_message")
        conversation = direct_message(participants)
        found[conversation.id] = conversation
    return list(found.values())
