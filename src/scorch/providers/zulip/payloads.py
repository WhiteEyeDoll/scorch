"""Models of the Zulip answers the provider reads: only the fields it uses."""

from pydantic import JsonValue

from scorch.models import Array, Payload


class ZulipPayload(Payload):
    """A record of a Zulip answer: the fields Scorch reads, strictly typed."""


class OwnUser(ZulipPayload):
    """``GET /users/me``: the signed-in account."""

    user_id: int
    is_bot: bool
    full_name: str
    # The account's own login email; Zulip may show others a placeholder.
    delivery_email: str | None = None


class Queued(ZulipPayload):
    """An answer of ``POST /register``, which opens an event queue."""

    queue_id: str | None = None


class AnonymousGroup(ZulipPayload):
    """A group setting that names its members instead of a user group."""

    direct_members: Array[int]
    direct_subgroups: Array[int]


# Who a permission is for: a user group's ID, or the members it names.
type GroupSetting = int | AnonymousGroup


class UserGroup(ZulipPayload):
    """One user group: its direct members, and the groups whose members it
    includes too."""

    id: int
    members: Array[int]
    direct_subgroup_ids: Array[int]


class Registered(Queued):
    """``POST /register``: the organisation, from the server's feature level
    on, and who may delete anyone's messages. ``realm_uuid`` arrived with
    Zulip Server 12.0, so a server older than that has none; the provider
    refuses one older than 13.0 anyway."""

    zulip_feature_level: int
    realm_name: str
    realm_uuid: str | None = None
    realm_can_delete_any_message_group: GroupSetting
    realm_user_groups: Array[UserGroup]


class Stream(ZulipPayload):
    """One channel of ``GET /streams``, with who may delete messages there,
    beside the organisation's settings."""

    stream_id: int
    name: str
    # A private channel.
    invite_only: bool
    is_archived: bool
    can_delete_own_message_group: GroupSetting | None = None
    can_delete_any_message_group: GroupSetting | None = None


class Streams(ZulipPayload):
    """``GET /streams``: every channel the user can see, in one answer."""

    streams: Array[Stream]


class Member(ZulipPayload):
    """One user of ``GET /users``."""

    user_id: int
    full_name: str


class Members(ZulipPayload):
    """``GET /users``: every user of the organisation, in one answer."""

    members: Array[Member]


class Recipient(ZulipPayload):
    """One participant of a direct message."""

    id: int


class Row(ZulipPayload):
    """One message of ``GET /messages``: what every listing reads. A channel
    message names its channel; a direct message lists its participants."""

    id: int
    type: str
    # When it was sent, in seconds since the epoch.
    timestamp: int
    stream_id: int | None = None
    display_recipient: Array[Recipient] | str


class MessageRow(Row):
    """A message as discovery reads it: its sender and its raw content."""

    sender_id: int
    content: str


class ReactionRow(ZulipPayload):
    """One reaction on a message: its emoji, by name, code, and type, and
    the user who reacted."""

    emoji_name: str
    emoji_code: str
    reaction_type: str
    user_id: int


class ReactedRow(MessageRow):
    """A message as a reaction scan reads it, with everyone's reactions."""

    reactions: Array[ReactionRow]


class RealmSettings(Queued):
    """``POST /register``: who may delete and edit messages, and until when;
    a time limit of None is none."""

    realm_can_delete_own_message_group: GroupSetting
    realm_can_delete_any_message_group: GroupSetting
    realm_message_content_delete_limit_seconds: int | None
    realm_allow_message_editing: bool
    realm_message_content_edit_limit_seconds: int | None
    realm_user_groups: Array[UserGroup]


class Page(ZulipPayload):
    """One page of ``GET /messages``; its messages are parsed into the rows
    the reader asked for."""

    messages: Array[dict[str, JsonValue]]
    found_newest: bool
    history_limited: bool = False


class Fetched(ZulipPayload):
    """``GET /messages`` by ID: the messages that exist and the user can see,
    parsed into rows by the reader."""

    messages: Array[dict[str, JsonValue]]


class Attachment(ZulipPayload):
    """One upload of ``GET /attachments``, with every message that links it."""

    id: int
    name: str
    size: int
    # When it was uploaded, in seconds since the epoch; Zulip's reference
    # says milliseconds, which a value this large would be.
    create_time: int
    message_ids: Array[int]
    # Where it is stored: the part of its address after ``/user_uploads/``,
    # which every link to it holds.
    path_id: str


class Attachments(ZulipPayload):
    """``GET /attachments``: every upload of the user's, in one answer."""

    attachments: Array[Attachment]
