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
# from one never joined.
LEFT_CHANNELS = Limitation(
    code="left_channels_unseen",
    message=("Your messages in private Zulip channels you have left cannot be found"),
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
            return {"operator": "channel", "operand": self.stream_id}
        others = [person for person in self.participants if person != user_id]
        return {"operator": "dm", "operand": others or [user_id]}

    def holds(self, row: Row) -> bool:
        """Whether ``row`` is a message of this conversation."""
        if isinstance(row.display_recipient, str):
            return (
                self.stream_id is not None
                and row.type == "stream"
                and row.stream_id == self.stream_id
            )
        participants = tuple(sorted({person.id for person in row.display_recipient}))
        return row.type == "private" and participants == self.participants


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


def participants_of(channel_id: str) -> tuple[int, ...] | None:
    """A direct message's participants from its ID, None for a channel's."""
    if not channel_id.startswith(_DM_PREFIX):
        return None
    return tuple(int(user_id) for user_id in channel_id[len(_DM_PREFIX) :].split(","))


async def list_channels(client: ZulipClient) -> list[Conversation]:
    """Every channel the user can see, archived ones included."""
    listed = await read(
        client, "streams", Streams, params={"exclude_archived": "false"}
    )
    if len({stream.stream_id for stream in listed.streams}) != len(listed.streams):
        raise adapter_error("listing_changed")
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
    rows = await read_narrow(client, [{"operator": "is", "operand": "dm"}], Page[Row])
    found: dict[str, Conversation] = {}
    for row in rows:
        if row.type != "private" or isinstance(row.display_recipient, str):
            raise adapter_error("invalid_response")
        participants = {recipient.id for recipient in row.display_recipient}
        if user_id not in participants:
            raise adapter_error("invalid_response")
        conversation = direct_message(participants)
        found[conversation.id] = conversation
    return list(found.values())
