"""How each kind of item is shown: in the verbose plan table, as the
progress line's item, and in a failed item's row.

Items and failures reach the views as the unions the engine reports, so each
is shown by its own type here, in one module, instead of each view branching
on the subject.
"""

from collections.abc import Mapping

from scorch.cleanup import (
    FileFailure,
    FileShareFailure,
    MessageFailure,
    ReactionFailure,
)
from scorch.cleanup.models import AnyFailure
from scorch.cli.render.widgets import compact_timestamp, human_size
from scorch.cli.reports import CleanupReport, FileEntry
from scorch.models import Record
from scorch.providers.models import File, FileShare, Message, OpaqueId, Reaction

# Written for a person: IDs and full ISO timestamps stay in the JSON report,
# and the channel list above already maps channel names to IDs.

# After a scheduled message's time, which is when it is to be sent, and its
# ID in a failure's row.
_SCHEDULED = " (scheduled)"


class MessageRow(Record):
    """A message in the verbose plan table."""

    channel: str
    sent_at: str
    text: str


class FileRow(Record):
    """A file in the verbose plan table; its ID stands in for a missing name."""

    name: str
    file_type: str
    size: str
    uploaded_at: str
    channels: str


class ReactionRow(Record):
    """A reaction in the plan table, with the reacted text when it is shown.

    Date limits apply to the reacted message's creation time, so that is the
    time shown; a reaction's own time is not exposed by the platforms.
    """

    channel: str
    reaction: str
    message_sent_at: str
    text: str | None = None


class FailureRow(Record):
    """A failed item's row: its identifiers, then what went wrong.

    Each kind of item sets only its own identifiers; the table shows every
    identifier some row has, so a file run's failed files and failed shares
    share one table, each row empty where its kind has no such identifier.
    ``reason`` and ``outcome`` are columns only when the table needs them,
    and empty in a row without one.
    """

    channel_id: OpaqueId | None = None
    message_id: OpaqueId | None = None
    file_id: OpaqueId | None = None
    # The emoji, which serialization leaves out of a report; the table shows it.
    reaction: str | None = None
    code: str
    reason: str | None = None
    outcome: str | None = None


type ItemRow = MessageRow | FileRow | ReactionRow


def _message_rows(report: CleanupReport, names: Mapping[str, str]) -> list[ItemRow]:
    return [
        MessageRow(
            channel=names.get(message.channel_id, message.channel_id),
            sent_at=compact_timestamp(message.created_at)
            + (_SCHEDULED if message.scheduled else ""),
            text=message.text or "",
        )
        for message in report.messages or ()
    ]


def _share_text(file: FileEntry, channel_id: str, names: Mapping[str, str]) -> str:
    name = names.get(channel_id, channel_id)
    return f"{name} (taken out)" if channel_id in file.remove_from else name


def _file_rows(report: CleanupReport, names: Mapping[str, str]) -> list[ItemRow]:
    return [
        FileRow(
            name=file.name or file.id,
            file_type=file.file_type or "—",
            size="—" if file.size is None else human_size(file.size),
            uploaded_at=compact_timestamp(file.created_at),
            channels=", ".join(
                [
                    *(
                        _share_text(file, channel_id, names)
                        for channel_id in file.channel_ids
                    ),
                    *(
                        [f"{file.hidden_shares:,} where you cannot see"]
                        if file.hidden_shares
                        else []
                    ),
                    *(
                        [f"{file.unsent_shares:,} in messages not sent yet"]
                        if file.unsent_shares
                        else []
                    ),
                ]
            )
            or "—",
        )
        for file in report.files or ()
    ]


def _reaction_rows(report: CleanupReport, names: Mapping[str, str]) -> list[ItemRow]:
    return [
        ReactionRow(
            channel=names.get(reaction.channel_id, reaction.channel_id),
            reaction=f":{reaction.name}:",
            message_sent_at=compact_timestamp(reaction.message_created_at),
            text=reaction.text,
        )
        for reaction in report.reactions or ()
    ]


def item_rows(report: CleanupReport, names: Mapping[str, str]) -> list[ItemRow]:
    """The verbose table of the report's items, channels named by ``names``."""
    match report.subject:
        case "messages":
            return _message_rows(report, names)
        case "files":
            return _file_rows(report, names)
        case "reactions":
            return _reaction_rows(report, names)


def item_text(item: Message | File | FileShare | Reaction) -> str:
    """The item's content as the progress line shows it while it is changed."""
    match item:
        case Message():
            return item.text
        case Reaction():
            return f":{item.name}: {item.text}".rstrip()
        case File():
            return f"{item.id} {item.name}".rstrip()
        case FileShare():
            return f"{item.file.id} {item.file.name}".rstrip()


def failure_row(
    failure: AnyFailure, *, reason: str | None, outcome: str | None
) -> FailureRow:
    """A failed item's row, with the ``reason`` and ``outcome`` cells given."""
    match failure:
        case MessageFailure():
            return FailureRow(
                channel_id=failure.channel_id,
                message_id=failure.message_id
                + (_SCHEDULED if failure.scheduled else ""),
                code=failure.code,
                reason=reason,
                outcome=outcome,
            )
        case FileFailure():
            return FailureRow(
                file_id=failure.file_id,
                code=failure.code,
                reason=reason,
                outcome=outcome,
            )
        case FileShareFailure():
            return FailureRow(
                channel_id=failure.channel_id,
                message_id=failure.message_id,
                file_id=failure.file_id,
                code=failure.code,
                reason=reason,
                outcome=outcome,
            )
        case ReactionFailure():
            return FailureRow(
                channel_id=failure.channel_id,
                message_id=failure.message_id,
                reaction=failure.name or "",
                code=failure.code,
                reason=reason,
                outcome=outcome,
            )
