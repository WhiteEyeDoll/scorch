"""Taking one of the user's files out of one conversation.

Slack shares a file in a conversation with a message, which ``files.info``
lists under the file's ``shares``. Editing that message to drop the file
takes the file out of the conversation, keeps the message's text, and keeps
the file wherever else it is shared (docs/providers/slack/behaviour.md). The
edit sends the message's text and its rich-text blocks back with its other
files, so only this file goes and the formatting stays: from the text alone,
Slack rebuilds the blocks and turns a link into its literal markup
(docs/providers/slack/behaviour.md). So a message without blocks, which only
older history holds, is left alone when its text holds markup, such as a
link. An edit that does not send the message's attachments keeps them, so a
message with no text keeps its attachments too (docs/providers/slack/behaviour.md).
A message that holds nothing but the file, with no text, no other file, and
no attachment, is deleted instead, which also works in an archived channel,
where Slack refuses edits. Its blocks need no check: Slack makes a message's
text from its blocks when none is sent, so a message with empty text has no
blocks (docs/providers/slack/behaviour.md).
"""

import re
from collections.abc import Sequence

from pydantic import MISSING, JsonValue, StrictStr
from slack_sdk.web.async_client import AsyncWebClient

from scorch.errors import ProviderError
from scorch.models import Array, ReadOnlyMap, Record
from scorch.providers import shares
from scorch.providers.models import File, FileShare, RemovalOutcome, ShareMessage
from scorch.providers.resolution import OwnerCheck
from scorch.providers.slack.boundary import REMOVED, Echo, change
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.errors import FILE_GONE, AdapterCode, adapter_error
from scorch.providers.slack.files import check_file, reread
from scorch.providers.slack.history import HistoryPage, HistoryWindow, history_pages
from scorch.providers.slack.payloads import (
    ChannelId,
    FileId,
    SlackPayload,
    SlackTimestamp,
)
from scorch.providers.slack.validation import CHANNEL_ID, check_target

# Slack's markup in a message's text, such as a link, <https://...|label>, or
# a mention: Slack writes a literal "<" as "&lt;".
_MARKUP = re.compile(r"<[^<>]+>")
# A history read Slack refuses because the user can no longer read the
# conversation, as after leaving a private one.
_UNREADABLE = frozenset({"channel_not_found", "not_in_channel"})


class _Attached(SlackPayload):
    id: FileId


class _Holder(SlackPayload):
    """The message that shares the file: whose it is, its text, its files,
    whether it has attachments of its own, and its thread when it is a
    reply."""

    ts: SlackTimestamp
    thread_ts: SlackTimestamp | MISSING = MISSING
    # Absent means no author; an explicit null is malformed.
    user: StrictStr | MISSING = MISSING
    text: StrictStr = ""
    # Sent back as they are: Scorch never reads them.
    blocks: Array[ReadOnlyMap[str, JsonValue]] | MISSING = MISSING
    files: Array[_Attached] = ()
    # Read only for whether there are any, any value but an empty list
    # counting as some: an edit keeps them by not sending them.
    attachments: JsonValue | MISSING = MISSING

    @property
    def only_the_file(self) -> bool:
        """Whether the message holds nothing but the file it shares, so
        deleting it takes nothing else away: no text and no attachment.
        ``_refused`` leaves alone one with no text and other files."""
        return not self.text and self.attachments in (MISSING, [])


class _HolderPage(HistoryPage[_Holder]):
    pass


class _Found(Record):
    """What a history read at one message's timestamp found: the message, or
    None when history did not return it, and whether Slack said it hides
    older history, so that a message it did not return may only be hidden."""

    holder: _Holder | None
    hidden: bool


class _Echoed(SlackPayload):
    # Only its own files tell whether it still holds the file; the
    # attachments an edit keeps do not.
    files: Array[_Attached] = ()


class _Changed(SlackPayload):
    channel: ChannelId
    ts: SlackTimestamp
    # The edited message, which Slack echoes after an edit, not a deletion.
    message: _Echoed | MISSING = MISSING


async def _holder(client: AsyncWebClient, channel_id: str, ts: str) -> _Found:
    """The message at ``ts`` in the conversation's history."""
    window = HistoryWindow(channel_id=channel_id, oldest=ts, latest=ts)
    hidden = False
    async for page in history_pages(
        client, window, _HolderPage, limit=1, purpose="taking files out"
    ):
        hidden = hidden or page.is_limited
        for row in page.messages:
            if row.ts == ts:
                return _Found(holder=row, hidden=hidden)
    return _Found(holder=None, hidden=hidden)


def _refused(holder: _Holder, file_id: str) -> bool:
    """Whether Scorch leaves ``holder`` alone rather than take the file out
    with it: a thread reply also sent to the conversation, the one reply its
    history holds; a message that does not hold the file among its own
    files, as a link preview or a forward holds it; one with other files
    and no text, whose files Scorch does not choose between; or one without
    blocks whose text holds markup, which an edit would turn into its
    literal text."""
    if holder.thread_ts not in (MISSING, holder.ts):
        return True
    if holder.blocks is MISSING and _MARKUP.search(holder.text):
        return True
    others = [attached.id for attached in holder.files if attached.id != file_id]
    return len(others) == len(holder.files) or (not holder.text and bool(others))


def _removable(
    holder: _Holder | None, conversation: Conversation, *, file_id: str, user_id: str
) -> bool:
    """Whether Scorch can take the file out with ``holder``, the user's
    message in ``conversation``, as ``remove_file_share`` would: a message
    history does not return (None), as it returns no thread reply but one
    also sent to the conversation, and one ``_refused`` names cannot. Slack
    refuses edits in an archived channel (is_inactive), so only a message
    that holds nothing but the file, which is deleted, can there."""
    if holder is None or holder.user != user_id or _refused(holder, file_id):
        return False
    return holder.only_the_file or conversation.archived is not True


async def mark_removable(
    client: AsyncWebClient,
    files: Sequence[File],
    *,
    user_id: str,
    conversations: Sequence[Conversation],
) -> list[File]:
    """``files``, the user's share messages that ``shares.mark_removable``
    asks about each judged by ``_removable``, by one history read each.
    Taking a share out checks again."""

    async def judge(
        file: File, message: ShareMessage, conversation: Conversation
    ) -> bool:
        found = await _holder(client, message.channel_id, message.message_id)
        return _removable(found.holder, conversation, file_id=file.id, user_id=user_id)

    return await shares.mark_removable(
        files, conversations, user_id=user_id, judge=judge
    )


def _echo(share: ShareMessage, file_id: str, code: AdapterCode) -> Echo[_Changed]:
    """An answer naming the share's message, and, when it echoes the edited
    message, without the file among its files."""

    def confirms(answer: _Changed) -> bool:
        echoed = () if answer.message is MISSING else answer.message.files
        return (answer.channel, answer.ts) == (
            share.channel_id,
            share.message_id,
        ) and all(attached.id != file_id for attached in echoed)

    return Echo(model=_Changed, confirms=confirms, code=code)


async def _unlisted(
    client: AsyncWebClient, held: ShareMessage, file_id: str
) -> RemovalOutcome:
    """A share ``files.info`` no longer lists: already gone when history
    shows its message gone, or no longer holding the file among its own
    files. Slack also drops a share it hides from the user, as in a private
    conversation they left (docs/providers/slack/behaviour.md), and leaves
    shares out of a list it says is incomplete, so a message that still
    holds the file, one that hidden older history may hold, and a
    conversation the user can no longer read leave the share unverifiable."""
    try:
        found = await _holder(client, held.channel_id, held.message_id)
    except ProviderError as error:
        if error.code in _UNREADABLE:
            raise adapter_error("item_unverifiable", outcome="refused") from None
        raise
    holder = found.holder
    may_be_there = (
        found.hidden
        if holder is None
        else any(attached.id == file_id for attached in holder.files)
    )
    if may_be_there:
        raise adapter_error("item_unverifiable", outcome="refused")
    return "already_gone"


async def remove_file_share(
    client: AsyncWebClient, share: FileShare, *, check_owner: OwnerCheck
) -> RemovalOutcome:
    """Take ``share``'s file out of its conversation, after reading the file
    and the message again right before; a share the listing found Scorch
    cannot take out is refused before any request."""
    file, held = share.file, share.message
    check_file(file)
    check_target(
        CHANNEL_ID, held.channel_id, held.author_id, message_id=held.message_id
    )
    await shares.check_share(share, check_owner=check_owner, refused=adapter_error)
    try:
        _current, record = await reread(client, file)
    except ProviderError as error:
        if error.code in FILE_GONE:
            return "already_gone"
        raise
    if record.entry(held.channel_id, held.message_id) is None:
        return await _unlisted(client, held, file.id)
    holder = (await _holder(client, held.channel_id, held.message_id)).holder
    if holder is None:
        # Not in the conversation's history, as a thread reply is not.
        raise adapter_error("share_not_removable", outcome="refused")
    await check_owner(holder.user)
    if _refused(holder, file.id):
        # Slack still lists the share, yet nothing Scorch edits would take it
        # out, or Scorch leaves the message alone.
        raise adapter_error("share_not_removable", outcome="refused")
    others = [attached.id for attached in holder.files if attached.id != file.id]
    if holder.only_the_file:
        # Nothing but the file: the message goes with it.
        applied = await change(
            client.chat_delete(channel=held.channel_id, ts=held.message_id),
            "message_delete",
            echo=_echo(held, file.id, "invalid_delete_response"),
        )
        return REMOVED[applied]
    applied = await change(
        client.chat_update(
            channel=held.channel_id,
            ts=held.message_id,
            text=holder.text,
            file_ids=others,
            # The SDK leaves an absent value out of the request.
            blocks=None
            if holder.blocks is MISSING
            else [dict(block) for block in holder.blocks],
        ),
        "file_share_remove",
        echo=_echo(held, file.id, "invalid_update_response"),
    )
    return REMOVED[applied]
