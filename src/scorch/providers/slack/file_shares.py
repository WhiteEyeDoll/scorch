"""Taking one of the user's files out of one conversation.

Slack shares a file in a conversation with a message, which ``files.info``
lists under the file's ``shares``. Editing that message to drop the file
takes the file out of the conversation, keeps the message's text, and keeps
the file wherever else it is shared (docs/providers/slack/behaviour.md). The
edit sends the message's text and its rich-text blocks back with its other
files, so only this file goes and the formatting stays: from the text alone,
Slack rebuilds the blocks and turns a link into its literal markup
(docs/providers/slack/behaviour.md). A message that holds nothing but the
file is deleted instead, which also works in an archived channel, where
Slack refuses edits.
"""

from collections.abc import Sequence

from pydantic import MISSING, JsonValue, StrictStr
from slack_sdk.web.async_client import AsyncWebClient

from scorch.errors import ProviderError
from scorch.models import Array, ReadOnlyMap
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
from scorch.providers.slack.validation import CHANNEL_ID, check_message_id


class _Attached(SlackPayload):
    id: FileId


class _Holder(SlackPayload):
    """The message that shares the file: whose it is, its text, and its files."""

    ts: SlackTimestamp
    # Absent means no author; an explicit null is malformed.
    user: StrictStr | MISSING = MISSING
    text: StrictStr = ""
    # Sent back as they are: Scorch never reads them.
    blocks: Array[ReadOnlyMap[str, JsonValue]] | MISSING = MISSING
    files: Array[_Attached] = ()


class _HolderPage(HistoryPage[_Holder]):
    pass


class _Changed(SlackPayload):
    channel: ChannelId
    ts: SlackTimestamp


async def _holder(client: AsyncWebClient, channel_id: str, ts: str) -> _Holder | None:
    """The message at ``ts`` in the conversation's history."""
    window = HistoryWindow(channel_id=channel_id, oldest=ts, latest=ts)
    async for page in history_pages(
        client, window, _HolderPage, limit=1, purpose="taking files out"
    ):
        for row in page.messages:
            if row.ts == ts:
                return row
    return None


def _refused(holder: _Holder, file_id: str) -> bool:
    """Whether Scorch leaves ``holder`` alone rather than take the file out
    with it: a message that does not hold the file among its own files, as a
    link preview or a forward holds it, or one with other files and no text,
    whose files Scorch does not choose between."""
    others = [attached.id for attached in holder.files if attached.id != file_id]
    return len(others) == len(holder.files) or (not holder.text and bool(others))


def _removable(
    holder: _Holder | None, conversation: Conversation, *, file_id: str, user_id: str
) -> bool:
    """Whether Scorch can take the file out with ``holder``, the user's
    message in ``conversation``, as ``remove_file_share`` would: a thread
    reply (None), which history does not hold, and a message ``_refused``
    names cannot. Slack refuses edits in an archived channel (is_inactive),
    so only a message that holds nothing but the file, which is deleted,
    can there."""
    if holder is None or holder.user != user_id or _refused(holder, file_id):
        return False
    return not holder.text or conversation.archived is not True


async def mark_removable(
    client: AsyncWebClient,
    files: Sequence[File],
    *,
    user_id: str,
    conversations: Sequence[Conversation],
) -> list[File]:
    """``files``, each of the user's share messages in ``conversations`` of a
    file also shared beyond them marked with whether Scorch can take the file
    out with it (``_removable``), by one history read each. Taking a share
    out checks again."""
    selected = {conversation.id: conversation for conversation in conversations}
    marked: list[File] = []
    for file in files:
        shares = set(file.channel_ids)
        if (
            not file.share_messages
            or not shares & selected.keys()
            or shares <= selected.keys()
        ):
            marked.append(file)
            continue
        messages: list[ShareMessage] = []
        for message in file.share_messages:
            conversation = selected.get(message.channel_id)
            if conversation is None or message.author_id != user_id:
                messages.append(message)
                continue
            holder = await _holder(client, message.channel_id, message.message_id)
            removable = _removable(
                holder, conversation, file_id=file.id, user_id=user_id
            )
            messages.append(message.model_copy(update={"removable": removable}))
        marked.append(file.model_copy(update={"share_messages": tuple(messages)}))
    return marked


def _echo(channel_id: str, ts: str, code: AdapterCode) -> Echo[_Changed]:
    return Echo(
        model=_Changed,
        confirms=lambda answer: (answer.channel, answer.ts) == (channel_id, ts),
        code=code,
    )


async def remove_file_share(
    client: AsyncWebClient, share: FileShare, *, check_owner: OwnerCheck
) -> RemovalOutcome:
    """Take ``share``'s file out of its conversation, after reading the file
    and the message again right before; a share the listing found Scorch
    cannot take out is refused before any request."""
    file, held = share.file, share.message
    check_file(file)
    CHANNEL_ID.require(held.channel_id)
    check_message_id(held.message_id)
    if held.removable is False:
        raise adapter_error("share_not_removable")
    await check_owner(file.owner_id)
    await check_owner(held.author_id)
    try:
        _current, record = await reread(client, file)
    except ProviderError as error:
        if error.code in FILE_GONE:
            return "already_gone"
        raise
    entry = record.entry(held.channel_id, held.message_id)
    if entry is None:
        # No longer shared by this message: already out of the conversation.
        return "already_gone"
    # A reply is not in the conversation's history; Scorch leaves it alone.
    reply = entry.thread_ts not in (MISSING, held.message_id)
    holder = None if reply else await _holder(client, held.channel_id, held.message_id)
    if holder is None:
        raise adapter_error("share_not_removable", outcome="refused")
    await check_owner(holder.user)
    if _refused(holder, file.id):
        # Slack still lists the share, yet nothing Scorch edits would take it
        # out, or Scorch leaves the message alone.
        raise adapter_error("share_not_removable", outcome="refused")
    others = [attached.id for attached in holder.files if attached.id != file.id]
    if not holder.text:
        # Nothing but the file: the message goes with it.
        applied = await change(
            client.chat_delete(channel=held.channel_id, ts=held.message_id),
            "message_delete",
            echo=_echo(held.channel_id, held.message_id, "invalid_delete_response"),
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
        echo=_echo(held.channel_id, held.message_id, "invalid_update_response"),
    )
    return REMOVED[applied]
