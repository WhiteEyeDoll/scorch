"""The one set of item builders, for the items engine tests plan, in one
small synthetic workspace.

Every item belongs to ``ME`` and is created at noon UTC on a day of January
2024, unless a test asks otherwise: by ``day``, or at ``created_at``. The CLI
and report suites build theirs here too, with their own workspace's values
(``tests/support/cli_cleanup.py`` and ``tests/support/reports.py``).
"""

from datetime import UTC, date, datetime, time, timedelta

from scorch.providers.models import (
    Channel,
    File,
    Identity,
    Ineligibility,
    Message,
    Reaction,
    ShareMessage,
    TimeBounds,
)

ME = Identity(user_id="me", workspace_id="ws")
# ME with the names the provider shows beside the IDs, for what a person reads.
LABELLED_ME = Identity(
    user_id=ME.user_id, workspace_id=ME.workspace_id, user="alice", workspace="team"
)
GENERAL = Channel(id="C1", name="general")
RANDOM = Channel(id="C2", name="random")
OTHER = Channel(id="C3", name="other")


def noon(day: int) -> datetime:
    return datetime(2024, 1, day, 12, tzinfo=UTC)


def excluding(*, before: date | None = None, after: date | None = None) -> TimeBounds:
    """The time bounds of limits that exclude whole UTC days, as the CLI's
    dates do: from midnight after ``after`` to midnight starting ``before``."""
    return TimeBounds(
        start=None
        if after is None
        else datetime.combine(after + timedelta(days=1), time.min, tzinfo=UTC),
        end=None if before is None else datetime.combine(before, time.min, tzinfo=UTC),
    )


def message(
    identifier: str,
    channel: str = "C1",
    *,
    author: str = "me",
    deletable: bool = True,
    editable: bool | None = None,
    day: int = 10,
    created_at: datetime | None = None,
    text: str = "",
    reason: Ineligibility | None = None,
    edit_reason: Ineligibility | None = None,
    marks: frozenset[str] = frozenset(),
    scheduled: bool = False,
) -> Message:
    """A message; ``reason`` makes it not deletable, and ``edit_reason`` not
    editable, for that reason. Whether it may be edited follows deletion
    unless ``editable`` or ``edit_reason`` says otherwise. ``marks`` are the
    provider's limitation codes deleting it meets; ``scheduled`` makes it
    one to be sent at its time."""
    return Message(
        id=identifier,
        channel_id=channel,
        author_id=author,
        created_at=created_at or noon(day),
        deletable=deletable and reason is None,
        ineligible_reason=reason,
        editable=False if edit_reason is not None else editable,
        not_editable_reason=edit_reason,
        text=text,
        marks=marks,
        scheduled=scheduled,
    )


def file(
    identifier: str,
    *channels: str,
    owner: str = "me",
    deletable: bool = True,
    day: int = 10,
    created_at: datetime | None = None,
    file_type: str = "text",
    size: int | None = 3,
    name: str | None = None,
    reason: Ineligibility | None = None,
    hidden_shares: int | None = None,
    unsent_shares: int = 0,
    unsent_to: tuple[str, ...] = (),
    held: bool = False,
    others: tuple[str, ...] = (),
) -> File:
    """A file shared in ``channels``, with none an orphaned one; ``reason``
    makes it not deletable, for that reason. Its ``unsent_shares`` are to be
    sent to ``unsent_to``, as far as known. With ``held``, its share
    messages are listed: the owner's in each channel, someone else's in
    ``others``."""
    return File(
        id=identifier,
        owner_id=owner,
        created_at=created_at or noon(day),
        channel_ids=channels,
        share_messages=tuple(
            share_message(channel, "someone" if channel in others else owner)
            for channel in channels
        )
        if held
        else (),
        hidden_shares=hidden_shares,
        unsent_shares=unsent_shares,
        unsent_channel_ids=unsent_to,
        deletable=deletable and reason is None,
        ineligible_reason=reason,
        file_type=file_type,
        size=size,
        name=name,
    )


def share_message(channel: str, author: str = "me") -> ShareMessage:
    """The message that shares a file in ``channel``, by ``author``."""
    return ShareMessage(channel_id=channel, message_id=f"{channel}-1", author_id=author)


def reaction(
    message_id: str,
    name: str = "fire",
    *,
    channel: str = "C1",
    user: str = "me",
    day: int = 10,
    created_at: datetime | None = None,
    text: str = "",
    emoji_id: str | None = None,
    reason: Ineligibility | None = None,
) -> Reaction:
    """A reaction; its emoji is its name unless ``emoji_id`` says otherwise,
    and ``reason`` makes it not deletable, for that reason."""
    return Reaction(
        channel_id=channel,
        message_id=message_id,
        user_id=user,
        emoji_id=emoji_id or name,
        name=name,
        created_at=created_at or noon(day),
        deletable=reason is None,
        ineligible_reason=reason,
        text=text,
    )
