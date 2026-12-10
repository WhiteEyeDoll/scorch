"""Taking one of the user's files out of one Slack conversation: the message
that shares it is edited to drop it and keep its text, or deleted when it
holds nothing else, after reading the file and the message again; and
resolving exclusions on their own."""

from typing import Any

import pytest

from scorch.errors import ProviderError
from scorch.providers.slack.file_shares import mark_removable, remove_file_share
from scorch.providers.slack.files import list_files
from scorch.providers.slack.provider import SlackProvider
from tests.support.slack import (
    CONVERSATION,
    api_error,
    catalog_response,
    conversation_row,
    file_info,
    file_page,
    file_row,
    history_response,
    history_row,
    mock_client,
    owned_by_identity,
    sdk_response,
    share_of,
)

SHARE = share_of("F1")


def client_holding(text: str = "see this", files=("F1",), *, holder=None, **row):
    """A client whose file F1 is shared in C123 by a message holding
    ``files``, as history returns it with ``holder``'s fields; with
    ``holder=False``, history does not return it."""
    client = mock_client()
    client.files_info.return_value = file_info(file_row("F1", ("C123", "C999"), **row))
    held = history_row(
        "1.0", text=text, files=[{"id": file} for file in files], **(holder or {})
    )
    client.conversations_history.return_value = history_response(
        [] if holder is False else [held]
    )
    return client


async def remove(client):
    return await remove_file_share(client, SHARE, check_owner=owned_by_identity)


def writes(client) -> int:
    return client.chat_update.await_count + client.chat_delete.await_count


async def test_the_message_keeps_its_text_and_its_other_files():
    client = client_holding(files=("F1", "F2"))
    assert await remove(client) == "removed"
    (call,) = client.chat_update.await_args_list
    assert call.kwargs == {
        "channel": "C123",
        "ts": "1.0",
        "text": "see this",
        "file_ids": ["F2"],
        "blocks": None,
    }


async def test_the_message_keeps_its_formatting():
    blocks = [{"type": "rich_text", "elements": [{"type": "rich_text_section"}]}]
    client = client_holding()
    client.conversations_history.return_value = history_response(
        [history_row("1.0", text="see", blocks=blocks, files=[{"id": "F1"}])]
    )
    assert await remove(client) == "removed"
    (call,) = client.chat_update.await_args_list
    assert call.kwargs["blocks"] == blocks
    assert client.chat_delete.await_count == 0


async def test_a_threads_first_message_is_edited_like_any_other():
    # It states its own timestamp as the thread's; only a reply is left alone.
    client = client_holding(holder={"thread_ts": "1.0"})
    assert await remove(client) == "removed"
    assert client.chat_update.await_count == 1


async def test_a_message_holding_nothing_but_the_file_is_deleted():
    client = client_holding(text="")
    assert await remove(client) == "removed"
    (call,) = client.chat_delete.await_args_list
    assert call.kwargs == {"channel": "C123", "ts": "1.0"}
    assert client.chat_update.await_count == 0


# An attachment of the message's own, which an edit that does not send it keeps.
ATTACHMENT = {"fallback": "card", "text": "card"}


async def test_a_message_with_no_text_but_an_attachment_is_edited_and_keeps_it():
    client = client_holding(text="", holder={"attachments": [ATTACHMENT]})
    # The echo shows the attachment kept, and no file.
    client.chat_update.side_effect = lambda **kwargs: sdk_response(
        {
            "ok": True,
            "channel": kwargs["channel"],
            "ts": kwargs["ts"],
            "message": {"text": "", "attachments": [ATTACHMENT]},
        }
    )
    assert await remove(client) == "removed"
    (call,) = client.chat_update.await_args_list
    assert call.kwargs == {
        "channel": "C123",
        "ts": "1.0",
        "text": "",
        "file_ids": [],
        "blocks": None,
    }
    assert client.chat_delete.await_count == 0


@pytest.mark.parametrize(
    "client",
    [
        # No text and other files: the edit that would keep them is not one
        # Scorch makes.
        client_holding(text="", files=("F1", "F2")),
        # A thread reply, which the conversation's history does not hold.
        client_holding(holder=False),
        # A thread reply also sent to the conversation, which history holds.
        client_holding(holder={"thread_ts": "0.5"}),
        # Slack lists the share, but the message holds the file some other
        # way, as a forward may.
        client_holding(files=("F2",)),
        # No blocks, and a link an edit of the text alone would break.
        client_holding(text="see <https://example.test|this>"),
    ],
    ids=[
        "no-text-other-files",
        "thread-reply",
        "broadcast-reply",
        "not-among-its-files",
        "link-without-blocks",
    ],
)
async def test_a_message_scorch_does_not_edit_is_refused_unsent(client):
    with pytest.raises(ProviderError) as caught:
        await remove(client)
    assert (caught.value.code, caught.value.outcome) == (
        "share_not_removable",
        "refused",
    )
    assert writes(client) == 0


def _gone_file():
    client = client_holding()
    client.files_info.side_effect = api_error("file_not_found")
    return client


# files.info answers that no longer list the share: it names C123 nowhere,
# names it without any shares, lists another message there, gives the
# conversation an entry without a timestamp, or says its list is incomplete.
_UNLISTED: dict[str, dict[str, Any]] = {
    "named-nowhere": {
        "channels": ["C999"],
        "shares": {"public": {"C999": [{"ts": "1.0", "share_user_id": "U123"}]}},
    },
    "no-shares": {"shares": {}},
    "another-message": {"shares": {"public": {"C123": [{"ts": "2.0"}]}}},
    "no-timestamp": {"shares": {"public": {"C123": [{}]}}},
    "incomplete": {
        "shares": {"public": {"C123": [{"ts": "2.0"}]}},
        "has_more_shares": True,
    },
}


def _unlisted(answer: str, *, files=("F1",), holder=None, **history):
    """A client whose files.info leaves the share out as ``answer`` does,
    and whose history holds the message with ``files`` as ``holder`` says."""
    client = client_holding(files=files, holder=holder, **_UNLISTED[answer])
    if history:
        client.conversations_history.return_value = history_response(
            client.conversations_history.return_value.data["messages"], **history
        )
    return client


@pytest.mark.parametrize(
    "client",
    [
        _gone_file(),
        # Slack lists the share no longer, and history no longer holds the
        # message, or holds it without the file.
        *(_unlisted(answer, holder=False) for answer in _UNLISTED),
        *(_unlisted(answer, files=("F2",)) for answer in _UNLISTED),
    ],
    ids=[
        "file-gone",
        *(f"message-gone-{answer}" for answer in _UNLISTED),
        *(f"file-out-{answer}" for answer in _UNLISTED),
    ],
)
async def test_a_share_already_gone_is_not_sent(client):
    assert await remove(client) == "already_gone"
    assert writes(client) == 0


def _unreadable(code: str):
    client = _unlisted("named-nowhere")
    client.conversations_history.side_effect = api_error(code)
    return client


@pytest.mark.parametrize(
    "client",
    [
        # Slack lists the share no longer, yet its message still holds the
        # file, as in a private channel the user left.
        *(_unlisted(answer) for answer in _UNLISTED),
        # History does not return the message, but hides older history.
        _unlisted("named-nowhere", holder=False, is_limited=True),
        # The user can no longer read the conversation.
        _unreadable("channel_not_found"),
        _unreadable("not_in_channel"),
    ],
    ids=[
        *(f"still-held-{answer}" for answer in _UNLISTED),
        "hidden-history",
        "channel-not-found",
        "not-in-channel",
    ],
)
async def test_a_share_slack_no_longer_lists_but_does_not_show_gone_is_refused_unsent(
    client,
):
    with pytest.raises(ProviderError) as caught:
        await remove(client)
    assert (caught.value.code, caught.value.outcome) == ("item_unverifiable", "refused")
    assert writes(client) == 0


async def test_another_refusal_of_the_history_read_stops_the_run():
    client = _unreadable("ratelimited")
    with pytest.raises(ProviderError) as caught:
        await remove(client)
    assert (caught.value.code, caught.value.outcome) == ("ratelimited", "stopped")
    assert writes(client) == 0


def _echoing(*files: str):
    """A client whose edit answer echoes the message holding ``files``."""
    client = client_holding(files=("F1", "F2"))
    client.chat_update.side_effect = lambda **kwargs: sdk_response(
        {
            "ok": True,
            "channel": kwargs["channel"],
            "ts": kwargs["ts"],
            "message": {"files": [{"id": file} for file in files]},
        }
    )
    return client


async def test_an_echoed_message_must_no_longer_hold_the_file():
    assert await remove(_echoing("F2")) == "removed"
    client = _echoing("F1", "F2")
    with pytest.raises(ProviderError) as caught:
        await remove(client)
    assert (caught.value.code, caught.value.outcome) == (
        "invalid_update_response",
        "uncertain",
    )
    assert writes(client) == 1


@pytest.mark.parametrize(
    ("text", "method", "code"),
    [
        ("see this", "chat_update", "invalid_update_response"),
        ("", "chat_delete", "invalid_delete_response"),
    ],
    ids=["edit", "delete"],
)
@pytest.mark.parametrize(
    "named", [{"channel": "C999"}, {"ts": "2.0"}], ids=["channel", "message"]
)
async def test_an_answer_naming_another_message_leaves_the_change_unknown(
    text, method, code, named
):
    client = client_holding(text=text)
    getattr(client, method).side_effect = lambda **kwargs: sdk_response(
        {"ok": True, "channel": kwargs["channel"], "ts": kwargs["ts"]} | named
    )
    with pytest.raises(ProviderError) as caught:
        await remove(client)
    assert (caught.value.code, caught.value.outcome) == (code, "uncertain")
    assert writes(client) == 1


async def test_someone_elses_message_is_never_changed():
    client = client_holding()
    client.conversations_history.return_value = history_response(
        [history_row("1.0", user="U999", text="theirs", files=[{"id": "F1"}])]
    )
    with pytest.raises(ProviderError, match="item_owner_mismatch"):
        await remove(client)
    assert writes(client) == 0


@pytest.mark.parametrize(
    ("error", "outcome"),
    [("message_not_found", "already_gone"), ("cant_update_message", None)],
)
async def test_slacks_refusal_of_the_edit(error, outcome):
    client = client_holding()
    client.chat_update.side_effect = api_error(error)
    if outcome is not None:
        assert await remove(client) == outcome
        return
    with pytest.raises(ProviderError) as caught:
        await remove(client)
    assert (caught.value.code, caught.value.outcome) == (error, "refused")


async def test_exclusions_are_resolved_alone_and_may_match_nothing():
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", "general"), conversation_row("C456", "random")]
    )
    provider = SlackProvider(client)
    excluded = await provider.resolve_exclusions(["random", "C777"])
    # By name, then ID, as resolution orders channels.
    assert [channel.id for channel in excluded] == ["C777", "C456"]
    assert await provider.resolve_exclusions([]) == []


async def test_a_listing_without_share_messages_is_completed_for_partly_chosen_files():
    client = mock_client()
    shared = file_row("F1", ("C123", "C999"))
    # files.list left ``shares`` out; files.info names each message.
    client.files_list.return_value = file_page(
        [{key: value for key, value in shared.items() if key != "shares"}]
    )
    client.files_info.return_value = file_info(shared)
    [found] = await list_files(client, "U123", [CONVERSATION], files_scope="channels")
    assert {message.channel_id for message in found.share_messages} == {
        "C123",
        "C999",
    }
    assert client.files_info.await_count == 1


@pytest.mark.parametrize(
    ("holder", "removable"),
    [
        # Holds the file among its own files: an edit takes it out.
        (history_row("1.0", text="see this", files=[{"id": "F1"}]), True),
        # Nothing but the file: deleting the message takes it out.
        (history_row("1.0", text="", files=[{"id": "F1"}]), True),
        # No text, but an attachment of its own: an edit takes the file out.
        (
            history_row("1.0", text="", files=[{"id": "F1"}], attachments=[ATTACHMENT]),
            True,
        ),
        # A link preview or a forward holds the file only in an attachment.
        (
            history_row(
                "1.0",
                text="see <https://example.test/archives/C999/p1>",
                attachments=[{"is_msg_unfurl": True, "files": [{"id": "F1"}]}],
            ),
            False,
        ),
        # A forward made in Slack's app: no text, no files or blocks of its
        # own, and the forwarded message, its upload included, attached.
        (
            history_row(
                "1.0",
                text="",
                attachments=[
                    {
                        "is_share": True,
                        "text": "forwarded text",
                        "blocks": [{"type": "rich_text", "elements": []}],
                        "files": [{"id": "F1"}],
                    }
                ],
            ),
            False,
        ),
        # A link in text without blocks: an edit would leave its markup.
        (
            history_row(
                "1.0", text="see <https://example.test|this>", files=[{"id": "F1"}]
            ),
            False,
        ),
        # The same link with its blocks, which the edit sends back.
        (
            history_row(
                "1.0",
                text="see <https://example.test|this>",
                blocks=[{"type": "rich_text", "elements": []}],
                files=[{"id": "F1"}],
            ),
            True,
        ),
        # Other files and no text: Scorch does not choose between them.
        (history_row("1.0", text="", files=[{"id": "F1"}, {"id": "F2"}]), False),
        # Someone else's message.
        (history_row("1.0", user="U999", files=[{"id": "F1"}]), False),
        # A thread reply is not in the conversation's history.
        (None, False),
        # One also sent to the conversation is, and is left alone as well.
        (history_row("1.0", thread_ts="0.5", files=[{"id": "F1"}]), False),
    ],
    ids=[
        "edited",
        "deleted",
        "attachment",
        "preview",
        "forward",
        "link-without-blocks",
        "link-with-blocks",
        "other-files",
        "someone-else",
        "reply",
        "broadcast-reply",
    ],
)
async def test_discovery_marks_the_shares_scorch_can_take_out(holder, removable):
    client = mock_client()
    client.conversations_history.return_value = history_response(
        [] if holder is None else [holder]
    )
    [marked] = await mark_removable(
        client, [SHARE.file], user_id="U123", conversations=[CONVERSATION]
    )
    assert [(m.channel_id, m.removable) for m in marked.share_messages] == [
        ("C123", removable),
        # Outside the selected channels: not read, not marked.
        ("C999", None),
    ]
    assert client.conversations_history.await_count == 1


@pytest.mark.parametrize(
    ("held", "removable"),
    [
        ({"text": "see this"}, False),
        ({"text": "", "attachments": [ATTACHMENT]}, False),
        ({"text": ""}, True),
    ],
    ids=["edit", "edit-attachment", "delete"],
)
async def test_in_an_archived_channel_only_a_message_holding_nothing_else_is_marked(
    held, removable
):
    # Slack refuses edits there (is_inactive); the message can still be deleted.
    client = mock_client()
    client.conversations_history.return_value = history_response(
        [history_row("1.0", files=[{"id": "F1"}], **held)]
    )
    archived = CONVERSATION.model_copy(update={"archived": True})
    [marked] = await mark_removable(
        client, [SHARE.file], user_id="U123", conversations=[archived]
    )
    assert marked.share_messages[0].removable is removable


@pytest.mark.parametrize(
    "shared_in", [("C123",), ("C999",)], ids=["inside-only", "outside-only"]
)
async def test_discovery_reads_no_message_of_a_file_not_taken_out(shared_in):
    client = mock_client()
    file = SHARE.file.model_copy(
        update={
            "channel_ids": shared_in,
            "share_messages": tuple(
                m for m in SHARE.file.share_messages if m.channel_id in shared_in
            ),
        }
    )
    assert await mark_removable(
        client, [file], user_id="U123", conversations=[CONVERSATION]
    ) == [file]
    client.conversations_history.assert_not_awaited()
