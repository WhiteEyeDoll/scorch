from collections.abc import Container
from datetime import UTC, date, datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BeforeValidator,
    Field,
    model_validator,
)
from pydantic_core import PydanticCustomError

from scorch.errors import SafeCode
from scorch.models import OMIT_NONE, Record, StringMap
from scorch.values import DisplayText, has_controls, unique

# A provider's registered name: also the key of its settings and records.
PROVIDER_NAME_PATTERN = r"^[a-z][a-z0-9_-]{0,63}$"
ProviderName = Annotated[str, Field(pattern=PROVIDER_NAME_PATTERN)]


# A provider's credentials: what its factory receives, never empty. Never
# shown: a record holding them declares the field with ``repr=False``.
Credentials = Annotated[StringMap, Field(min_length=1)]


def _credential_text(value: str) -> str:
    if has_controls(value) or not value.strip():
        raise ValueError("A credential value must be nonblank text on one line.")
    return value.strip()


# One value of a provider's credentials, such as a token: nonblank text on
# one line, without the spaces around it, which a paste may add.
CredentialText = Annotated[str, AfterValidator(_credential_text)]


def _checked_id(value: str) -> str:
    if not value.strip() or has_controls(value):
        raise ValueError(
            "Identifiers must be nonempty and contain no control characters."
        )
    return value


def _emoji_name(value: str) -> str:
    if has_controls(value) or any(char.isspace() for char in value):
        raise ValueError("Emoji names contain no whitespace or controls.")
    return value


# An emoji's name, its shortcode: nonempty, without whitespace or controls.
EmojiName = Annotated[str, Field(min_length=1), AfterValidator(_emoji_name)]


def _checked_reference(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("Channel references must be nonempty.")
    return stripped


def _utc_timestamp(value: datetime) -> datetime:
    """An aware datetime in UTC; one that UTC cannot represent is invalid.

    Strict mode still accepts datetime subclasses, which can redefine the
    comparisons that date limits and a plan's order depend on, as a date
    subclass can for date limits.
    """
    if type(value) is not datetime:
        raise PydanticCustomError("datetime_type", "Timestamps must be datetimes.")
    try:
        return value.astimezone(UTC)
    except OverflowError:
        raise ValueError("Timestamp must be representable in UTC.") from None


def _exact_date(value: object) -> object:
    # Strict mode still accepts date subclasses, which can redefine the
    # comparisons and arithmetic every date limit depends on.
    if value is not None and type(value) is not date:
        raise PydanticCustomError("date_type", "Date limits must be dates.")
    return value


# A provider's opaque identifier: nonempty, without control characters.
OpaqueId = Annotated[str, AfterValidator(_checked_id)]
# A timezone-aware instant, normalized to UTC; never a datetime subclass.
UtcTimestamp = Annotated[AwareDatetime, AfterValidator(_utc_timestamp)]
# A calendar day, as a plain date.
Day = Annotated[date, BeforeValidator(_exact_date)]
# A channel reference as typed or saved, before its provider parses it:
# nonempty once the surrounding spaces it loses are removed.
ChannelReference = Annotated[str, AfterValidator(_checked_reference)]


class TimeBounds(Record):
    """When an item may have been created, in UTC; no limit means all dates.

    Items from ``start``, included, up to ``end``, excluded, qualify. Limits
    that leave no time between them are refused with the error type
    ``no_time_between``, so a caller can word it for its own options.

    A provider's listing receives them to narrow its reads: it must not drop
    anything inside them, and returning more is fine, because cleanup
    enforces them exactly itself.
    """

    start: UtcTimestamp | None = None
    end: UtcTimestamp | None = None

    def contains(self, instant: datetime) -> bool:
        return (self.start is None or instant >= self.start) and (
            self.end is None or instant < self.end
        )

    @model_validator(mode="after")
    def _leave_time(self) -> Self:
        if self.start is not None and self.end is not None and self.start >= self.end:
            raise PydanticCustomError(
                "no_time_between", "Cleanup start must be earlier than its end."
            )
        return self


# No limits: every date.
ALL_DATES = TimeBounds()


class Identity(Record):
    user_id: OpaqueId
    workspace_id: OpaqueId
    # Display labels for reports; None when the provider did not say.
    user: str | None = None
    workspace: str | None = None
    # Whether the service lets this account delete what other people wrote,
    # as it does for a workspace's administrators; None when the provider
    # cannot tell. Scorch still changes only the account's own items, but
    # the service would not refuse a mistake.
    may_delete_others: Annotated[bool | None, OMIT_NONE] = None

    def same_account(self, other: Identity) -> bool:
        """Whether ``other`` is the same user in the same workspace.

        Only the IDs bind an account; the display labels may differ.
        """
        return (self.user_id, self.workspace_id) == (other.user_id, other.workspace_id)


type ChannelKind = Literal["public", "private", "direct", "group_direct"]

# How a channel reference selects: one channel by its name, which resolution
# looks up as written and a pin could hold, or by its ID, or a set or a
# pattern, which expand to the channels that match.
type ReferenceKind = Literal["name", "id", "set", "pattern"]


# Which files a discovery covers: those whose every share is in the selected
# channels, the user's files shared nowhere (orphaned, from the whole
# workspace), or both.
type FileScope = Literal["channels", "orphaned", "channels_and_orphaned"]


class Channel(Record):
    id: OpaqueId
    name: str
    # Display metadata for reports only: the cleanup engine and the CLI never
    # branch on it for scope, eligibility, or how items are changed. None when
    # the provider did not say.
    kind: ChannelKind | None = None


class Ineligibility(Record):
    """Why the provider marked one of the user's items, a message, a file, or
    a reaction, not deletable, or a message not editable: a code for reports
    and scripts, and the provider's own words, which a plan's notes show
    after the number of items, such as "in an archived channel"."""

    code: SafeCode
    message: DisplayText


def _reason_only_when_not_deletable(
    deletable: bool, reason: Ineligibility | None
) -> None:
    if deletable and reason is not None:
        raise ValueError("Only an item that is not deletable has a reason for it.")


class Message(Record):
    id: OpaqueId
    channel_id: OpaqueId
    author_id: OpaqueId
    created_at: UtcTimestamp
    # Whether the service lets the user delete it: their own content, within
    # any limit the service sets; adapters must tell it explicitly apart from
    # system events.
    deletable: bool
    # Why it is not deletable, when the provider can say; None otherwise.
    ineligible_reason: Ineligibility | None = None
    # Whether the service lets the user edit it, such as False in Slack's
    # archived channels, or True past a deletion limit that edits do not
    # share. None when the provider cannot tell: it then follows
    # ``deletable``, so content that is not the user's is never edited.
    editable: bool | None = None
    # Why it is not editable, when ``editable`` is False and the provider
    # can say, such as an edit time limit; None otherwise.
    not_editable_reason: Ineligibility | None = None
    # The content itself; empty for a message without text. Content, so it
    # stays out of the record's repr.
    text: str = Field(default="", repr=False)
    # The codes of the provider's ``deletes_marked`` limitations that
    # deleting this message meets, such as Zulip's for a message that links
    # an upload, which goes with its last linking message.
    marks: frozenset[SafeCode] = frozenset()
    # A message the user scheduled to be sent, not yet sent: ``channel_id``
    # is the conversation it is to be sent to, ``created_at`` when, and
    # ``id`` the service's ID for the scheduled message, which may equal a
    # sent message's. It can only be deleted (``ScheduledMessageDeleter``).
    scheduled: bool = False

    @property
    def edit_reason(self) -> Ineligibility | None:
        """Why a redaction may not edit it, when the provider said: the
        reason it is not editable, or, when ``editable`` follows
        ``deletable``, the reason it is not deletable."""
        if self.editable is None:
            return self.ineligible_reason
        return self.not_editable_reason

    @property
    def can_edit(self) -> bool:
        """Whether a redaction may edit it: ``editable``, or ``deletable``
        when the provider could not tell; never a scheduled message."""
        if self.scheduled:
            return False
        return self.deletable if self.editable is None else self.editable

    @model_validator(mode="after")
    def _reason_matches(self) -> Self:
        _reason_only_when_not_deletable(self.deletable, self.ineligible_reason)
        if self.editable is not False and self.not_editable_reason is not None:
            raise ValueError("Only a message that is not editable has a reason for it.")
        return self


# How far a file plan reaches for a file also shared in channels outside
# the selection: only the user's shares in the selected channels, or the
# whole file, except where an excluded channel protects it.
type FileReach = Literal["selected", "everywhere"]


class ShareMessage(Record):
    """A message that holds a file in one of its conversations, and its author.

    Removing it there takes the file out of that conversation only.
    """

    channel_id: OpaqueId
    message_id: OpaqueId
    author_id: OpaqueId
    # Whether the provider can take the file out with this message, as it
    # found when listing; None when it did not check. A share it cannot take
    # out is never planned, and taking one out checks again either way.
    removable: bool | None = None


class File(Record):
    """An upload of the user's; ``channel_ids`` are its shares (none, and no
    ``unsent_shares``: orphaned).

    The shares have no default: whether a file may be deleted depends on all
    of them, so a provider states them, even when there are none. A file with
    ``hidden_shares`` has others the service counts but does not place; it
    may still be deleted, and plans warn about them. One with
    ``unsent_shares`` is shared beyond any selection of channels, and
    ``unsent_channel_ids`` says where those are to be sent, when the provider
    knows. ``share_messages`` are the messages that hold its shares, when the
    provider can say: every one in every conversation of ``channel_ids``, or
    none at all.
    """

    id: OpaqueId
    owner_id: OpaqueId
    created_at: UtcTimestamp
    channel_ids: Annotated[tuple[OpaqueId, ...], AfterValidator(unique)]
    # Shares the service reports without saying where, such as links from
    # messages the user cannot see: deleting the file removes it from them
    # too. None when the provider cannot tell.
    hidden_shares: int | None = Field(default=None, ge=0)
    # The user's own messages not sent yet that link it, which the service
    # reports, such as Zulip's synced drafts and scheduled messages. No
    # channel selection holds them, and no change takes the file out of
    # them, so they share it beyond the selected channels and it is never
    # orphaned: only a plan reaching everywhere deletes it, which removes it
    # from them too.
    unsent_shares: int = Field(default=0, ge=0)
    # The conversations those unsent messages are to be sent to, where the
    # provider knows it, such as a scheduled message's; none for a draft
    # without a recipient, or a provider that cannot tell. A plan reaching
    # everywhere keeps a file one of them is to take to an excluded channel,
    # as it keeps a file shared there.
    unsent_channel_ids: Annotated[tuple[OpaqueId, ...], AfterValidator(unique)] = ()
    share_messages: Annotated[tuple[ShareMessage, ...], AfterValidator(unique)] = ()
    # Adapters must distinguish deletable uploads from placeholders or external refs.
    deletable: bool
    # Why it is not deletable, when the provider can say; None otherwise.
    ineligible_reason: Ineligibility | None = None
    # The file type, None when the provider did not say.
    file_type: str | None = None
    size: int | None = Field(default=None, ge=0)
    # Names and titles can be as private as message text; reports hide them by
    # default, and so does the record's repr. None when the file has neither.
    name: str | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def _reason_matches(self) -> Self:
        _reason_only_when_not_deletable(self.deletable, self.ineligible_reason)
        return self

    @model_validator(mode="after")
    def _messages_match_shares(self) -> Self:
        held = {message.channel_id for message in self.share_messages}
        if self.share_messages and held != set(self.channel_ids):
            raise ValueError(
                "A file's share messages are in exactly its shared channels."
            )
        return self

    @model_validator(mode="after")
    def _destinations_counted(self) -> Self:
        if len(self.unsent_channel_ids) > self.unsent_shares:
            raise ValueError(
                "A file's unsent shares go to no more conversations than they count."
            )
        return self

    def in_listing(self, files_scope: FileScope, channels: Container[OpaqueId]) -> bool:
        """Whether a listing of ``files_scope`` over the selected ``channels``
        returns this file (``FileLister``): for ``channels``, one shared in
        any of them; for ``orphaned``, one shared nowhere the service
        places, hidden shares or not, and in no unsent message; for
        ``channels_and_orphaned``, either."""
        if not self.channel_ids:
            return files_scope != "channels" and not self.unsent_shares
        return files_scope != "orphaned" and any(
            channel in channels for channel in self.channel_ids
        )

    def shared_beyond(self, channels: Container[OpaqueId]) -> bool:
        """Whether a share of this file the service places is outside the
        selected ``channels``, or in an unsent message, so a deletion would
        reach beyond them."""
        return bool(self.unsent_shares) or any(
            channel not in channels for channel in self.channel_ids
        )

    def kept_by(self, protected: Container[OpaqueId]) -> bool:
        """Whether one of the ``protected`` channels holds this file, or is
        where an unsent message that links it is to be sent, so a deletion
        reaching everywhere would take it from there."""
        return any(
            channel in protected
            for channel in (*self.channel_ids, *self.unsent_channel_ids)
        )

    def held_in(self, channels: Container[OpaqueId]) -> list[ShareMessage]:
        """The messages that hold this file in the selected ``channels``."""
        return [
            message for message in self.share_messages if message.channel_id in channels
        ]

    def changed_since(self, planned: File) -> bool:
        """Whether this file, read again right before its deletion, is no
        longer the one ``planned`` was judged as (``FileDeleter``): it has a
        share the plan did not show, more hidden or unsent shares than the
        plan counted, an unsent one to be sent where the plan did not show,
        or is no longer deletable, as a file whose share list the provider
        cannot read in full is. A plan that could not count hidden shares
        counted none."""
        return (
            not self.deletable
            or not set(self.channel_ids) <= set(planned.channel_ids)
            or (self.hidden_shares or 0) > (planned.hidden_shares or 0)
            or self.unsent_shares > planned.unsent_shares
            or not set(self.unsent_channel_ids) <= set(planned.unsent_channel_ids)
        )


class FileShare(Record):
    """One of the user's shares of their file, to remove: the message that
    holds ``file`` in one selected channel.

    It carries the whole file as listed, so the plan's rules can judge the
    share again before it is removed.
    """

    file: File
    message: ShareMessage

    @property
    def created_at(self) -> datetime:
        """The file's upload time, which date limits apply to."""
        return self.file.created_at

    @model_validator(mode="after")
    def _a_share_of_the_file(self) -> Self:
        if self.message not in self.file.share_messages:
            raise ValueError("A file share is one of its file's share messages.")
        return self


class Reaction(Record):
    """One of the user's emoji reactions on a message; ``name`` is the shortcode.

    ``emoji_id`` is the provider's identifier for the emoji, which tells apart
    two emoji with the same name, such as a Unicode emoji and a custom one; a
    provider whose names are unique uses the name. It has no default: a
    reaction is identified by it, not by its name.

    Platforms do not expose when a reaction was added, so ``created_at`` is the
    reacted message's creation time and is what date bounds apply to.
    """

    channel_id: OpaqueId
    message_id: OpaqueId
    user_id: OpaqueId
    emoji_id: OpaqueId
    name: EmojiName
    created_at: UtcTimestamp
    # Whether the service lets the user remove it. A user's own reaction
    # usually is, so it is unless the provider marks it, such as False in
    # Zulip's archived channels.
    deletable: bool = True
    # Why it is not deletable, when the provider can say; None otherwise.
    ineligible_reason: Ineligibility | None = None
    # The reacted message's text can be as private as any message body; empty
    # when the message has none. Kept out of the record's repr.
    text: str = Field(default="", repr=False)

    @model_validator(mode="after")
    def _reason_matches(self) -> Self:
        _reason_only_when_not_deletable(self.deletable, self.ineligible_reason)
        return self


# What a deletion or a redaction found: the item changed, or it was already
# gone. A provider returns one; the engine reads anything else as uncertain.
type DeleteOutcome = Literal["deleted", "already_gone"]
type RedactionOutcome = Literal["redacted", "already_gone"]
# What removing a file's share found: removed, or already gone from there.
type RemovalOutcome = Literal["removed", "already_gone"]


# What a cleanup cleans: its subject, which a limitation names.
type SubjectName = Literal["messages", "files", "reactions"]

# Which plans of its subjects a limitation applies to: all of them
# (``always``); only reaction plans whose items were found by scanning history
# instead of the platform's index (``scanned``); only file plans that take
# files out of channels instead of deleting them (``taken_out``), or that
# cover orphaned files (``orphaned``); only message plans that may delete one
# of their sent messages (``deletes``), or redact one (``redacts``); or only
# message plans that may delete a sent message the provider marked with the
# limitation's code (``deletes_marked``).
type LimitationCondition = Literal[
    "always",
    "scanned",
    "taken_out",
    "orphaned",
    "deletes",
    "redacts",
    "deletes_marked",
]
# The conditions only file plans meet.
_FILE_CONDITIONS: frozenset[LimitationCondition] = frozenset({"taken_out", "orphaned"})
# The conditions only message plans meet.
_MESSAGE_CONDITIONS: frozenset[LimitationCondition] = frozenset(
    {"deletes", "redacts", "deletes_marked"}
)


class Limitation(Record):
    """Something a provider cannot check or do, stated on every plan of its
    subjects that meets its ``condition``, an empty one included.

    ``at_confirmation`` asks for it to be repeated wherever an application
    asks for the change to be confirmed. The engine decides which plans meet
    the condition; the provider only declares it.
    """

    code: SafeCode
    message: DisplayText
    subjects: Annotated[frozenset[SubjectName], Field(min_length=1)]
    at_confirmation: bool = False
    condition: LimitationCondition = "always"

    @model_validator(mode="after")
    def _conditions_their_subjects_meet(self) -> Self:
        # Another subject's plan never records a scan, so the warning would
        # silently never show.
        if self.condition == "scanned" and self.subjects != {"reactions"}:
            raise ValueError("Only reaction plans record a scan.")
        if self.condition in _FILE_CONDITIONS and self.subjects != {"files"}:
            raise ValueError(
                "Only file plans take files out of channels or cover orphaned files."
            )
        if self.condition in _MESSAGE_CONDITIONS and self.subjects != {"messages"}:
            raise ValueError("Only message plans delete or redact messages.")
        return self
