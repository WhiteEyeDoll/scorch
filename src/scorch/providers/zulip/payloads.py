"""Models of the Zulip answers the provider reads: only the fields it uses.

Every ID in them is a ``ZulipId``, so an answer naming an ID Zulip could not
have sent, such as 0, is invalid; so is a time no date can hold, a negative
size or time limit, or an emoji name with spaces or code with controls,
which the records built from them refuse.
"""

from typing import Annotated, Literal, Self

from pydantic import BeforeValidator, Field, JsonValue, StrictInt, model_validator

from scorch.models import Array, Payload
from scorch.providers.models import EmojiName, OpaqueId
from scorch.providers.zulip.validation import ZulipId

# The last second a date can hold, 9999-12-31 23:59:59 UTC, since the epoch.
_LAST_SECOND = 253402300799
# A time in seconds since the epoch, from the epoch to the last date.
EpochSeconds = Annotated[StrictInt, Field(ge=0, le=_LAST_SECOND)]
# The same time in seconds or in milliseconds, which an upload's may be.
EpochSecondsOrMilliseconds = Annotated[
    StrictInt, Field(ge=0, le=_LAST_SECOND * 1000 + 999)
]
# A time limit in seconds, no longer than from the epoch to the last date:
# one that long is no limit for any message.
LimitSeconds = Annotated[StrictInt, Field(ge=0, le=_LAST_SECOND)]


class ZulipPayload(Payload):
    """A record of a Zulip answer: the fields Scorch reads, strictly typed."""


# Whether Zulip did what a request asked.
type Result = Literal["success", "error"]


def _code(value: object) -> object:
    # A code that is not a string names nothing Scorch knows: none.
    return value if isinstance(value, str) else None


class Reply(ZulipPayload):
    """What every Zulip answer holds: its result, an error's code, and the
    wait a rate limit asks for, in seconds, as sent."""

    result: Result
    code: Annotated[str | None, BeforeValidator(_code)] = None
    # Any value: the boundary waits only for a number it accepts.
    retry_after: JsonValue = Field(default=None, alias="retry-after")


class OwnUser(ZulipPayload):
    """``GET /users/me``: the signed-in account."""

    user_id: ZulipId
    is_bot: bool
    full_name: str
    # The account's own login email; Zulip may show others a placeholder.
    delivery_email: str | None = None


class AnonymousGroup(ZulipPayload):
    """A group setting that names its members instead of a user group."""

    direct_members: Array[ZulipId]
    direct_subgroups: Array[ZulipId]


# Who a permission is for: a user group's ID, or the members it names.
type GroupSetting = ZulipId | AnonymousGroup


class UserGroup(ZulipPayload):
    """One user group: its direct members, and the groups whose members it
    includes too."""

    id: ZulipId
    members: Array[ZulipId]
    direct_subgroup_ids: Array[ZulipId]


class UserSettings(ZulipPayload):
    """The signed-in user's settings in ``POST /register``: whether the
    server keeps their drafts."""

    enable_drafts_synchronization: bool


class Realm(ZulipPayload):
    """``POST /register``: the organisation, from the server's feature level
    on, who may delete and edit messages, and until when, with the user
    groups those settings name; a time limit of None is none; and the
    signed-in user's settings. It opens an event queue, ``queue_id``.
    ``realm_uuid`` arrived with Zulip Server 12.0, so a server older than
    that has none; the provider refuses one older than 13.0 anyway."""

    queue_id: str | None = None
    zulip_feature_level: int
    realm_name: str
    realm_uuid: str | None = None
    realm_can_delete_own_message_group: GroupSetting
    realm_can_delete_any_message_group: GroupSetting
    realm_message_content_delete_limit_seconds: LimitSeconds | None
    realm_allow_message_editing: bool
    realm_message_content_edit_limit_seconds: LimitSeconds | None
    realm_user_groups: Array[UserGroup]
    user_settings: UserSettings


class Stream(ZulipPayload):
    """One channel of ``GET /streams``, with who may delete messages there,
    beside the organisation's settings."""

    stream_id: ZulipId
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

    user_id: ZulipId
    full_name: str


class Members(ZulipPayload):
    """``GET /users``: every user of the organisation, in one answer."""

    members: Array[Member]


class Recipient(ZulipPayload):
    """One participant of a direct message."""

    id: ZulipId


class Identified(ZulipPayload):
    """One message of ``GET /messages``, by its ID alone."""

    id: ZulipId


class Row(Identified):
    """One message of ``GET /messages``: what every listing reads. A channel
    message names its channel; a direct message lists its participants."""

    type: str
    # When it was sent.
    timestamp: EpochSeconds
    stream_id: ZulipId | None = None
    display_recipient: Array[Recipient] | str


class MessageRow(Row):
    """A message as discovery reads it: its sender and its raw content."""

    sender_id: ZulipId
    content: str


class ReactionRow(ZulipPayload):
    """One reaction on a message: its emoji, by name, code, and type, and
    the user who reacted."""

    emoji_name: EmojiName
    # Part of the reaction's ID, which holds no control characters.
    emoji_code: OpaqueId
    reaction_type: str
    user_id: ZulipId


class ReactedRow(MessageRow):
    """A message as a reaction scan reads it, with everyone's reactions."""

    reactions: Array[ReactionRow]


class Fetched[Item: Identified](ZulipPayload):
    """``GET /messages`` by ID: the messages that exist and the user can
    see, each read as ``Item``."""

    messages: Array[Item]


class Page[Item: Identified](ZulipPayload):
    """One page of a narrow of ``GET /messages``, each message read as
    ``Item``."""

    messages: Array[Item]
    found_newest: bool
    history_limited: bool = False


class Attachment(ZulipPayload):
    """One upload of ``GET /attachments``, with every message that links it."""

    id: ZulipId
    name: str
    size: Annotated[StrictInt, Field(ge=0)]
    # When it was uploaded, in seconds since the epoch; Zulip's reference
    # says milliseconds, which a value this large would be.
    create_time: EpochSecondsOrMilliseconds
    message_ids: Array[ZulipId]
    # Where it is stored: the part of its address after ``/user_uploads/``,
    # which every link to it holds.
    path_id: str


class Attachments(ZulipPayload):
    """``GET /attachments``: every upload of the user's, in one answer."""

    attachments: Array[Attachment]


class ScheduledRow(ZulipPayload):
    """One of ``GET /scheduled_messages``: a message the user scheduled and
    has not sent yet, its content, when it is to be sent, and where: a
    channel's ID for a channel message, or the recipients' user IDs, without
    the user's own unless it is to themselves, for a direct message."""

    scheduled_message_id: ZulipId
    type: str
    to: ZulipId | Array[ZulipId]
    content: str
    scheduled_delivery_timestamp: EpochSeconds


class ScheduledMessages(ZulipPayload):
    """``GET /scheduled_messages``: every message the user scheduled and has
    not sent yet, in one answer."""

    scheduled_messages: Array[ScheduledRow]


class Draft(ZulipPayload):
    """One of ``GET /drafts``: a draft's content, and where it is to be
    sent: its type, empty for a draft without a recipient, and its
    recipients, the channel's ID for a channel message, or the user IDs of a
    direct message's, without the user's own unless it is to themselves."""

    type: str
    to: Array[ZulipId]
    content: str


class Drafts(ZulipPayload):
    """``GET /drafts``: every draft the server keeps for the user, in one
    answer, and how many it says there are."""

    count: Annotated[StrictInt, Field(ge=0)]
    drafts: Array[Draft]

    @model_validator(mode="after")
    def _all_listed(self) -> Self:
        # A draft the answer counts but leaves out could link an upload, which
        # would then be judged orphaned.
        if len(self.drafts) != self.count:
            raise ValueError("The drafts listed differ from their count.")
        return self
