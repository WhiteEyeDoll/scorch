"""Taking an upload out of one Zulip conversation: every link to it is
edited out of the user's own message, which keeps its other text, or the
message is deleted when it holds nothing else; a share the organisation's
rules would refuse to take out is never planned; and resolving exclusions on
their own."""

import hashlib
from datetime import UTC, datetime

import pytest

from scorch.cleanup import FileCleanup
from scorch.errors import ProviderError
from scorch.providers.models import File, FileShare, ShareMessage
from scorch.providers.zulip.links import UPLOAD_REMOVED, without_links
from tests.support.wire import Answer
from tests.support.zulip import (
    SENT,
    USER_ID,
    ZulipServer,
    attachment,
    attachments,
    by_ids,
    error,
    members,
    message_row,
    rate_limited,
    registered,
    scheduled,
    scheduled_row,
    stream,
    streams,
    success,
    upload_path,
)

STREAMS = "GET /api/v1/streams"
MESSAGES = "GET /api/v1/messages"
ATTACHMENTS = "GET /api/v1/attachments"
SCHEDULED_MESSAGES = "GET /api/v1/scheduled_messages"
REGISTER = "POST /api/v1/register"
RANDOM = stream(4, "random")
PATH = upload_path(1)
LINK = f"[report](/user_uploads/{PATH})"
ADDRESS = f"https://chat.example/user_uploads/{PATH}"
# Another upload's address.
OTHER = f"https://chat.example/user_uploads/{upload_path(7, 'other.png')}"
EDIT = "PATCH /api/v1/messages/11"
DELETE = "DELETE /api/v1/messages/11"
HELD = ShareMessage(channel_id="id:3", message_id="11", author_id=str(USER_ID))
SHARE = FileShare(
    file=File(
        id="1",
        owner_id=str(USER_ID),
        created_at=datetime.fromtimestamp(SENT, UTC),
        channel_ids=("id:3", "id:4"),
        share_messages=(
            HELD,
            ShareMessage(channel_id="id:4", message_id="12", author_id=str(USER_ID)),
        ),
        deletable=True,
    ),
    message=HELD,
)


def holding(content: str, *, sender: int = USER_ID) -> list[dict[str, object]]:
    """Message 11 in general holding ``content``, and 12 in random."""
    return [
        message_row(11, sender=sender, content=content),
        message_row(12, stream_id=4, content=LINK),
    ]


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer(
        {
            "GET /api/v1/attachments": attachments(attachment(1, 11, 12)),
            "GET /api/v1/messages": by_ids(holding(f"see {LINK} here")),
            EDIT: success(),
            DELETE: success(),
        }
    )


@pytest.mark.parametrize(
    ("content", "kept"),
    [
        (f"see {LINK} here", "see  here"),
        (f"![pic]({ADDRESS}) and text", "and text"),
        (f'[report]({ADDRESS} "title") and text', "and text"),
        (f"{ADDRESS}\n\nnotes", "notes"),
        (f"{ADDRESS}?download=1 and <{ADDRESS}>", "and"),
        (f"{LINK}\n{LINK}", ""),
        (f"[a [b [c]] d]({ADDRESS}) text", "text"),
        (f"file:{ADDRESS} and ({ADDRESS})", "file: and ()"),
        (f"|{OTHER}|{ADDRESS}|", f"|{OTHER}||"),
        # Fenced blocks whose content Zulip reads as Markdown.
        (f"```quote\n{LINK}\n```", "```quote\n\n```"),
        (f"```quoted\n{LINK}\n```", "```quoted\n\n```"),
        (f"```Spoiler Title\n{LINK}\n```", "```Spoiler Title\n\n```"),
        (
            f"````quote\n```quote\nx\n```\n{ADDRESS}\n````",
            "````quote\n```quote\nx\n```\n\n````",
        ),
        # Indented lines that continue a list, or a paragraph, are not code.
        (f"- item\n\n    see {ADDRESS}", "- item\n\n    see"),
        (f"intro\n    see {ADDRESS}", "intro\n    see"),
        # In a quote, Zulip takes off the marker and one space, and reads a
        # tab as spaces to the next multiple of four.
        (f"> text\n>\n>    see {ADDRESS}", "> text\n>\n>    see"),
        (f">\tsee {ADDRESS}", ">\tsee"),
        (f"> text\n>     see {ADDRESS}", "> text\n>     see"),
        (f"> - item\n>\n>     see {ADDRESS}", "> - item\n>\n>     see"),
        # A fence opens a block only at a line's very start.
        (f" ```\n{LINK}\n\nafter", " ```\n\n\nafter"),
        # Backticks across a blank line are no code span.
        (f"`a\n\n{ADDRESS} b`", "`a\n\nb`"),
        # Only blank lines go from the start: indentation makes code.
        (f"{LINK}\n\n    code line", "    code line"),
        (f"    code line\n\n{LINK}", "    code line"),
        # A longer address that begins with the upload's is another's.
        (f"{LINK} {ADDRESS}.bak", None),
        # Zulip links an address only with its scheme, and not glued to what
        # comes before it, which is then part of something else.
        (f"{LINK} /user_uploads/{PATH}", None),
        (f"{OTHER},{ADDRESS} end", None),
        (f"{OTHER};{ADDRESS} end", None),
        (f"see https://example.org/a?u={ADDRESS} end", None),
        (f"[x]({OTHER}#{ADDRESS}) end", None),
        (f"{LINK} *{ADDRESS}*", None),
        # In a link's text, or a target Scorch does not read, it links
        # something else, or nothing Scorch can edit out.
        (f"[{ADDRESS}](https://example.org/x)", None),
        (f"[a [b [c [d]]]]({ADDRESS}) x", None),
        (f"`/user_uploads/{PATH}` in code", None),
        ("no link at all", None),
    ],
    ids=[
        "markdown",
        "image-with-host",
        "titled",
        "bare",
        "bare-with-query-and-brackets",
        "only-links",
        "nested-brackets",
        "after-a-colon-and-in-parentheses",
        "table-cells",
        "quote",
        "quoted",
        "spoiler",
        "nested-quote",
        "list-continuation",
        "paragraph-continuation",
        "quote-three-spaces-in",
        "quote-tab",
        "quote-continuation",
        "quote-list-continuation",
        "not-a-fence",
        "backticks-across-paragraphs",
        "blank-lines-at-the-start",
        "indentation-kept",
        "longer-address",
        "unlinked-address",
        "after-a-comma",
        "after-a-semicolon",
        "inside-another-address",
        "in-another-links-fragment",
        "emphasised",
        "in-link-text",
        "deeper-brackets",
        "only-in-code",
        "none",
    ],
)
def test_every_link_to_the_upload_is_taken_out(content, kept):
    assert without_links(content, PATH) == kept


@pytest.mark.parametrize(
    ("code", "kept"),
    [
        (f"```\ncurl {ADDRESS}?x=1\n```", "```\ncurl {removed}\n```"),
        (
            f"~~~~ python\nx = '/user_uploads/{PATH}'\n~~~~",
            "~~~~ python\nx = '{removed}'\n~~~~",
        ),
        (f"`{LINK}`", "`[report]({removed})`"),
        (f"``a ` {ADDRESS}``", "``a ` {removed}``"),
        (f"```math\n{ADDRESS}\n```", "```math\n{removed}\n```"),
        # Only a line equal to the opening fence closes a block.
        (
            f"```\na\n````\ncurl {ADDRESS}\n```",
            "```\na\n````\ncurl {removed}\n```",
        ),
        (
            f"````\n```\ncurl {ADDRESS}\n````",
            "````\n```\ncurl {removed}\n````",
        ),
        (f"```\n~~~\ncurl {ADDRESS}\n```", "```\n~~~\ncurl {removed}\n```"),
        (f"```\na\n  ```\n{ADDRESS}\n```", "```\na\n  ```\n{removed}\n```"),
        # A fence is one only at the start of a line: these are inline code.
        (f" ```\ncurl {ADDRESS}\n ```", " ```\ncurl {removed}\n ```"),
        (
            f"````quote\n```\ncurl {ADDRESS}\n```\n````",
            "````quote\n```\ncurl {removed}\n```\n````",
        ),
        # Lines indented by four spaces or a tab that start a block.
        (f"\n    curl {ADDRESS} -o f\n", "    curl {removed} -o f\n"),
        (
            f"\n\tcurl {ADDRESS}\n\n    more {ADDRESS}",
            "\tcurl {removed}\n\n    more {removed}",
        ),
        (f"```\nx\n```\n    curl {ADDRESS}", "```\nx\n```\n    curl {removed}"),
        # Inside a quote, after its marker and one space, as at the start.
        (f"> text\n>\n>     curl {ADDRESS}", "> text\n>\n>     curl {removed}"),
        (f">     curl {ADDRESS}", ">     curl {removed}"),
        (
            f"> > text\n> >\n> >     curl {ADDRESS}",
            "> > text\n> >\n> >     curl {removed}",
        ),
        (f">     a\n    curl {ADDRESS}", ">     a\n    curl {removed}"),
        (f">    \tcurl {ADDRESS}", ">    \tcurl {removed}"),
        # A heading or a rule is a block of its own, which the next line
        # follows as a new block.
        (f"# h\n    curl {ADDRESS}", "# h\n    curl {removed}"),
        (f"***\n    curl {ADDRESS}", "***\n    curl {removed}"),
        # A list item's content is indented by two more.
        (f"\n- item\n\n      curl {ADDRESS}", "- item\n\n      curl {removed}"),
        (f"\n- item\n\n  >     curl {ADDRESS}", "- item\n\n  >     curl {removed}"),
    ],
    ids=[
        "fenced",
        "fenced-with-language",
        "inline",
        "inline-double",
        "math",
        "longer-fence-inside",
        "shorter-fence-inside",
        "other-fence-inside",
        "indented-fence-inside",
        "indented-fence",
        "code-in-a-quote",
        "indented",
        "tab-indented-and-continued",
        "indented-after-a-fence",
        "quoted-after-a-quoted-blank",
        "quoted-first-line",
        "nested-quote",
        "quoted-lazy-line",
        "quoted-tab",
        "after-a-heading",
        "after-a-rule",
        "list-item",
        "quote-in-a-list-item",
    ],
)
def test_the_address_in_code_is_replaced_with_a_marker(code, kept):
    # Code links nothing, and still reads as it did.
    kept = kept.format(removed=UPLOAD_REMOVED)
    assert without_links(f"{LINK}\n{code}\nafter", PATH) == f"{kept}\nafter"


async def test_the_message_keeps_its_other_text(provider, zulip):
    assert await provider.remove_file_share(SHARE) == "removed"
    [sent] = [sent for sent in zulip.sent if sent.route == EDIT]
    original = f"see {LINK} here"
    assert sent.params == {
        "content": "see  here",
        "prev_content_sha256": hashlib.sha256(original.encode()).hexdigest(),
    }
    assert DELETE not in zulip.routes()


async def test_a_message_holding_only_the_link_is_deleted(provider, zulip):
    zulip.answers["GET /api/v1/messages"] = by_ids(holding(LINK))
    assert await provider.remove_file_share(SHARE) == "removed"
    assert zulip.routes().count(DELETE) == 1
    assert EDIT not in zulip.routes()


async def test_an_unreadable_answer_to_the_deletion_leaves_it_unknown(provider, zulip):
    # The edit's case is among every provider's rules; the deletion is the
    # same share's other change.
    zulip.answers["GET /api/v1/messages"] = by_ids(holding(LINK))
    zulip.answers[DELETE] = Answer(status=502, body=b"<html>Bad Gateway</html>")
    with pytest.raises(ProviderError) as caught:
        await provider.remove_file_share(SHARE)
    assert caught.value.outcome == "uncertain"
    assert zulip.routes().count(DELETE) == 1


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        (
            {"GET /api/v1/messages": by_ids(holding(LINK, sender=10))},
            "item_owner_mismatch",
        ),
        (
            {"GET /api/v1/messages": by_ids(holding(f"/user_uploads/{PATH}"))},
            "share_not_removable",
        ),
    ],
    ids=["someone-elses", "not-a-link"],
)
async def test_a_message_scorch_must_not_edit_is_never_sent(
    provider, zulip, answers, code
):
    zulip.answers.update(answers)
    with pytest.raises(ProviderError) as caught:
        await provider.remove_file_share(SHARE)
    assert caught.value.code == code
    assert EDIT not in zulip.routes()
    assert DELETE not in zulip.routes()


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"message_id": "0"}, "invalid_message_id"),
        # A channel's bare Zulip ID, which reads as a name: not an ID Scorch
        # writes, and never one the upload's listing names.
        ({"channel_id": "3"}, "invalid_channel_id"),
        # The listing found Scorch cannot take the upload out with it.
        ({"removable": False}, "share_not_removable"),
    ],
)
async def test_a_share_message_no_listing_offers_is_refused_before_any_request(
    provider, zulip, changes, code
):
    opened = len(zulip.sent)
    held = SHARE.message.model_copy(update=changes)
    with pytest.raises(ProviderError) as caught:
        await provider.remove_file_share(SHARE.model_copy(update={"message": held}))
    assert (caught.value.code, caught.value.outcome) == (code, "stopped")
    assert zulip.routes()[opened:] == []


@pytest.mark.parametrize(
    ("listed", "read"),
    [
        (attachments(), holding(LINK)),
        (attachments(attachment(1, 12)), holding(LINK)),
        # Message 11 was moved to random.
        (
            attachments(attachment(1, 11, 12)),
            [message_row(11, stream_id=4), *holding(LINK)[1:]],
        ),
    ],
    ids=["gone", "unlinked", "moved"],
)
async def test_a_share_already_gone_is_not_sent(provider, zulip, listed, read):
    zulip.answers["GET /api/v1/attachments"] = listed
    zulip.answers["GET /api/v1/messages"] = by_ids(read)
    assert await provider.remove_file_share(SHARE) == "already_gone"
    assert EDIT not in zulip.routes()
    assert DELETE not in zulip.routes()


async def test_a_share_whose_message_the_read_leaves_out_is_refused_unsent(
    provider, zulip
):
    # Still listed as linking the upload, yet not returned: gone or hidden
    # from the user, as in a private channel they left.
    zulip.answers["GET /api/v1/messages"] = by_ids(holding(LINK)[1:])
    with pytest.raises(ProviderError) as caught:
        await provider.remove_file_share(SHARE)
    assert (caught.value.code, caught.value.outcome) == ("item_unverifiable", "refused")
    assert EDIT not in zulip.routes()
    assert DELETE not in zulip.routes()


@pytest.mark.parametrize(
    ("listed", "deleted"),
    [
        (attachment(1, 11, 12), True),
        # Linked only where the user cannot see: still not the last link.
        (attachment(1, 11, 99), True),
        # Nothing else links it any more: deleting would delete the upload.
        (attachment(1, 11), False),
    ],
    ids=["linked-elsewhere", "hidden-share", "last-link"],
)
async def test_a_message_holding_only_the_link_is_deleted_only_while_another_links_it(
    provider, zulip, listed, deleted
):
    zulip.answers["GET /api/v1/attachments"] = attachments(listed)
    zulip.answers["GET /api/v1/messages"] = by_ids(holding(LINK))
    if deleted:
        assert await provider.remove_file_share(SHARE) == "removed"
    else:
        with pytest.raises(ProviderError) as caught:
            await provider.remove_file_share(SHARE)
        assert (caught.value.code, caught.value.outcome) == ("file_changed", "refused")
    assert zulip.routes().count(DELETE) == int(deleted)


@pytest.mark.parametrize(
    ("meanwhile", "code"),
    [
        (attachments(attachment(1, 11)), "file_changed"),
        (attachments(attachment(1, 12)), None),
    ],
    ids=["now-the-last-link", "link-gone"],
)
async def test_a_deletion_waiting_out_a_rate_limit_goes_again_only_as_judged(
    provider, zulip, waits, meanwhile, code
):
    # A deletion sends no content to check: while it waits, the other links
    # may go, or this one, and the upload's listing is judged again first.
    zulip.answers[MESSAGES] = by_ids(holding(LINK))
    zulip.answers[DELETE] = rate_limited()
    listed = zulip.answers[ATTACHMENTS]
    zulip.answers[ATTACHMENTS] = lambda sent: (
        meanwhile if DELETE in zulip.routes() else listed
    )
    if code is None:
        assert await provider.remove_file_share(SHARE) == "already_gone"
    else:
        with pytest.raises(ProviderError) as caught:
            await provider.remove_file_share(SHARE)
        assert (caught.value.code, caught.value.outcome) == (code, "refused")
    assert waits.delays == [0]
    assert zulip.routes().count(DELETE) == 1


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (error("EXPECTATION_MISMATCH"), "message_changed"),
        (error("BAD_REQUEST"), "change_refused"),
    ],
)
async def test_a_refused_edit_changed_nothing(provider, zulip, answer, code):
    zulip.answers[EDIT] = answer
    with pytest.raises(ProviderError) as caught:
        await provider.remove_file_share(SHARE)
    assert (caught.value.code, caught.value.outcome, caught.value.fallback) == (
        code,
        "refused",
        None,
    )


async def test_a_listing_names_each_linking_message_and_its_sender(provider, zulip):
    zulip.answers["GET /api/v1/streams"] = streams(
        stream(3, "general"), stream(4, "random")
    )
    zulip.answers["GET /api/v1/messages"] = by_ids(
        [message_row(11, content=LINK), message_row(12, stream_id=4, sender=10)]
    )
    channels = await provider.resolve_channels(["general"])
    me = await provider.get_identity()
    [listed] = await provider.list_files(me, channels, files_scope="channels")
    # Only the user's own message in a selected channel is judged.
    assert listed.share_messages == (
        HELD.model_copy(update={"removable": True}),
        ShareMessage(channel_id="id:4", message_id="12", author_id="10"),
    )


_LIMIT = 600


@pytest.mark.parametrize(
    ("answers", "planned"),
    [
        ({}, True),
        ({STREAMS: streams(stream(3, "general", archived=True), RANDOM)}, False),
        ({REGISTER: registered(realm_allow_message_editing=False)}, False),
        (
            {REGISTER: registered(realm_message_content_edit_limit_seconds=_LIMIT)},
            False,
        ),
        # Only the link: the message is deleted, which the deletion limit
        # decides, not the edit limit.
        (
            {
                MESSAGES: by_ids(holding(LINK)),
                REGISTER: registered(realm_message_content_edit_limit_seconds=_LIMIT),
            },
            True,
        ),
        (
            {
                MESSAGES: by_ids(holding(LINK)),
                REGISTER: registered(realm_message_content_delete_limit_seconds=_LIMIT),
            },
            False,
        ),
        ({MESSAGES: by_ids(holding(f"/user_uploads/{PATH} here"))}, False),
        # Only the link, and the upload's last sent one, linked beyond the
        # channel only from a scheduled message: deleting the message would
        # delete the upload.
        (
            {
                MESSAGES: by_ids(holding(LINK)),
                ATTACHMENTS: attachments(attachment(1, 11)),
                SCHEDULED_MESSAGES: scheduled(scheduled_row(5, content=LINK)),
            },
            False,
        ),
    ],
    ids=[
        "editable",
        "archived",
        "editing-off",
        "past-edit-limit",
        "only-link-past-edit-limit",
        "only-link-past-delete-limit",
        "not-a-link",
        "only-link-last-sent",
    ],
)
async def test_a_share_zulip_would_refuse_to_take_out_is_never_planned(
    provider, zulip, answers, planned
):
    zulip.answers.update({STREAMS: streams(stream(3, "general"), RANDOM)} | answers)
    plan = await FileCleanup(provider).discover(["general"])
    taken_out = [
        (share.message.message_id, share.message.removable) for share in plan.shares
    ]
    assert taken_out == ([("11", True)] if planned else [])
    assert plan.kept_in_channels == (0 if planned else 1)


async def test_exclusions_are_resolved_alone_and_may_match_nothing(provider, zulip):
    zulip.answers["GET /api/v1/streams"] = streams(
        stream(3, "general"), stream(4, "random")
    )
    zulip.answers["GET /api/v1/users"] = members({9: "Test Me"})
    excluded = await provider.resolve_exclusions(["random", "nothing-*"])
    assert [channel.id for channel in excluded] == ["id:4"]
    assert await provider.resolve_exclusions([]) == []


async def test_a_share_is_judged_from_a_fresh_listing_after_a_deletion(provider, zulip):
    # A deletion just listed the uploads, with message 11 linking upload 1.
    zulip.answers["GET /api/v1/attachments"] = attachments(
        attachment(1, 11, 12), attachment(2)
    )
    zulip.answers["DELETE /api/v1/attachments/2"] = success()
    orphan = SHARE.file.model_copy(
        update={"id": "2", "channel_ids": (), "share_messages": ()}
    )
    assert await provider.delete_file(orphan) == "deleted"
    # Then the link was edited out of message 11.
    zulip.answers["GET /api/v1/attachments"] = attachments(attachment(1, 12))
    assert await provider.remove_file_share(SHARE) == "already_gone"
    assert EDIT not in zulip.routes()
