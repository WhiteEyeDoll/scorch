"""The conversations a selection can match: the channels the user can see,
the direct messages in their history, and the organisation's users.

Channels come from one ``GET /streams`` answer, archived ones included;
private channels the user is not in are not among them. Direct messages have
no listing: they are read from the user's direct message history to its end.
A direct message's ID is ``dm:`` and its participants' sorted user IDs, the
user's own included, so one conversation always has one ID.
"""

from scorch.models import Record
from scorch.providers.models import Channel, ChannelKind
from scorch.providers.zulip.boundary import read
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.history import read_narrow
from scorch.providers.zulip.payloads import GroupSetting, Members, Row, Streams
from scorch.providers.zulip.session import ZulipClient

_DM_PREFIX = "dm:"
# A direct message among more participants than this is a group one.
_ONE_TO_ONE = 2


class Conversation(Record):
    """A channel or a direct message, as resolution matches it."""

    id: str
    name: str
    kind: ChannelKind
    archived: bool = False
    # A direct message's participants, the user included; none for a channel.
    participants: tuple[int, ...] = ()
    # Who may delete their own, or anyone's, messages in a channel, beside the
    # organisation's settings; None for a direct message.
    delete_own: GroupSetting | None = None
    delete_any: GroupSetting | None = None

    def channel(self) -> Channel:
        return Channel(id=self.id, name=self.name, kind=self.kind)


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
            id=str(stream.stream_id),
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
    rows = await read_narrow(client, [{"operator": "is", "operand": "dm"}], Row)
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


async def people(client: ZulipClient) -> dict[int, str]:
    """The organisation's users by ID, with their full names."""
    listed = await read(client, "users", Members)
    return {member.user_id: member.full_name for member in listed.members}
