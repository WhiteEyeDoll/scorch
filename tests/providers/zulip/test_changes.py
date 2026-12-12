"""What every change does with Zulip's answer: messages, files, and reactions alike.

Each subject is one row of ``SUBJECTS``: the provider operation, the request
it sends once, the read that tells after a refusal whether the item is gone,
and the targets it must refuse before sending anything. Behaviour specific to
one subject (the redaction's hash, the upload read again before deleting, the
links edited out of a share's message, the reaction's emoji) stays in that
subject's own module.
"""

from typing import Any

import pytest

from scorch.errors import AuthenticationError, ChangeKind, ProviderError
from scorch.models import Record
from scorch.providers.events import RateLimitWait, observe_rate_limits
from scorch.providers.models import File, FileShare, Message, Reaction
from tests.support.wire import Answer
from tests.support.zulip import (
    ANSWERS,
    LINKED,
    MESSAGE,
    ORPHAN,
    REACTION,
    SCHEDULED,
    SHARE,
    Sent,
    ZulipServer,
    attachment,
    attachments,
    by_ids,
    error,
    message_row,
    rate_limited,
    scheduled,
    scheduled_row,
    stream,
    streams,
    success,
)

MESSAGES = "GET /api/v1/messages"
ATTACHMENTS = "GET /api/v1/attachments"
SCHEDULED_MESSAGES = "GET /api/v1/scheduled_messages"


class ReadBack(Record):
    """The read that tells a refused item gone from one still there: its
    answer while the item is there, and once it is gone, or None where that
    read cannot tell an item gone; and the answer of ``unseen_route`` once
    it leaves the item out, which cannot tell it gone from hidden or sent,
    or None where no such read decides."""

    route: str
    present: object
    gone: object | None
    unseen: object | None = None
    unseen_route: str = MESSAGES


class Meanwhile(Record):
    """How the item changes while its change waits out a rate limit: what
    ``route`` answers then, and the code that refuses sending it again."""

    route: str
    answer: object
    code: str


class Subject(Record):
    """One kind of change, as the provider exposes it and Zulip answers it."""

    operation: str
    target: Message | File | FileShare | Reaction
    # The request that makes the change, and the outcome when it succeeds.
    route: str
    changed: str
    # The fallback a refusal allows when the item is still there.
    fallback: ChangeKind | None
    read_back: ReadBack
    # Targets refused before any request, as changes to ``target``, each
    # with the code that refuses it.
    malformed: tuple[tuple[dict[str, Any], str], ...]
    # The change to the target that makes it another user's.
    theirs: dict[str, Any]
    meanwhile: Meanwhile
    # Whether the change edits the message with its expected content, which
    # Zulip refuses once the message was edited since it was read.
    edits: bool = False


_MESSAGE_READ_BACK = ReadBack(
    route=MESSAGES, present=by_ids([message_row(11)]), gone=None, unseen=by_ids([])
)
_HELD = SHARE.message
# Message 11 moved to random.
_MOVED = Meanwhile(
    route=MESSAGES, answer=by_ids([message_row(11, stream_id=4)]), code="message_moved"
)
_MALFORMED_MESSAGES = (
    ({"id": "4x"}, "invalid_message_id"),
    ({"id": "0"}, "invalid_message_id"),
    ({"channel_id": "dm:9,"}, "invalid_channel_id"),
    # A channel's bare Zulip ID, which reads as a name: not an ID Scorch writes.
    ({"channel_id": "3"}, "invalid_channel_id"),
)
SUBJECTS = {
    "message_delete": Subject(
        operation="delete_message",
        target=MESSAGE,
        route="DELETE /api/v1/messages/11",
        changed="deleted",
        fallback="redact",
        read_back=_MESSAGE_READ_BACK,
        malformed=(
            *_MALFORMED_MESSAGES,
            ({"deletable": False, "editable": True}, "message_not_changeable"),
            ({"scheduled": True}, "message_not_changeable"),
        ),
        theirs={"author_id": "10"},
        meanwhile=_MOVED,
    ),
    "message_redact": Subject(
        operation="redact_message",
        target=MESSAGE,
        route="PATCH /api/v1/messages/11",
        changed="redacted",
        fallback="delete",
        read_back=_MESSAGE_READ_BACK,
        malformed=(
            *_MALFORMED_MESSAGES,
            ({"editable": False}, "message_not_changeable"),
            ({"scheduled": True}, "message_not_changeable"),
        ),
        theirs={"author_id": "10"},
        meanwhile=_MOVED,
        edits=True,
    ),
    "file_delete": Subject(
        operation="delete_file",
        target=ORPHAN,
        route="DELETE /api/v1/attachments/1",
        changed="deleted",
        fallback=None,
        # The upload is listed again before it is deleted, too.
        read_back=ReadBack(
            route=ATTACHMENTS, present=attachments(attachment(1)), gone=attachments()
        ),
        malformed=(
            ({"deletable": False}, "file_not_deletable"),
            ({"id": "x1"}, "invalid_file_id"),
            ({"id": "01"}, "invalid_file_id"),
        ),
        theirs={"owner_id": "10"},
        # Message 12 in random linked it.
        meanwhile=Meanwhile(
            route=ATTACHMENTS,
            answer=attachments(attachment(1, 12)),
            code="file_changed",
        ),
    ),
    "file_share_remove": Subject(
        operation="remove_file_share",
        target=SHARE,
        # Message 11 keeps its other text, so it is edited.
        route="PATCH /api/v1/messages/11",
        changed="removed",
        fallback=None,
        # The upload is listed again, which reads its messages again too.
        read_back=ReadBack(
            route=ATTACHMENTS,
            present=attachments(attachment(1, 11, 12)),
            gone=attachments(attachment(1, 12)),
            unseen=by_ids(LINKED[1:]),
        ),
        malformed=(
            (
                {"message": _HELD.model_copy(update={"message_id": "0"})},
                "invalid_message_id",
            ),
            (
                {"message": _HELD.model_copy(update={"channel_id": "3"})},
                "invalid_channel_id",
            ),
            (
                {"message": _HELD.model_copy(update={"removable": False})},
                "share_not_removable",
            ),
            (
                {"file": SHARE.file.model_copy(update={"deletable": False})},
                "file_not_deletable",
            ),
            ({"file": SHARE.file.model_copy(update={"id": "x1"})}, "invalid_file_id"),
        ),
        theirs={"message": _HELD.model_copy(update={"author_id": "10"})},
        # Message 11 was edited, which a deletion would not check.
        meanwhile=Meanwhile(
            route=MESSAGES,
            answer=by_ids(
                [message_row(11, content=f"edited {LINKED[0]['content']}"), LINKED[1]]
            ),
            code="message_changed",
        ),
        edits=True,
    ),
    "reaction_delete": Subject(
        operation="delete_reaction",
        target=REACTION,
        route="DELETE /api/v1/messages/11/reactions",
        changed="deleted",
        fallback=None,
        # A message gone answers BAD_REQUEST, as for any change of it.
        read_back=_MESSAGE_READ_BACK,
        malformed=(
            ({"emoji_id": "thumbs_up"}, "invalid_emoji_id"),
            ({"emoji_id": "new_emoji:1f44d"}, "invalid_emoji_id"),
            ({"message_id": "0"}, "invalid_message_id"),
            ({"channel_id": "3"}, "invalid_channel_id"),
            ({"deletable": False}, "reaction_not_removable"),
        ),
        theirs={"user_id": "10"},
        meanwhile=_MOVED,
    ),
    "scheduled_message_delete": Subject(
        operation="delete_scheduled_message",
        target=SCHEDULED,
        route="DELETE /api/v1/scheduled_messages/5",
        changed="deleted",
        fallback=None,
        # The scheduled messages are listed again before one is deleted, too;
        # one no longer listed may have been sent.
        read_back=ReadBack(
            route=SCHEDULED_MESSAGES,
            present=scheduled(scheduled_row(5)),
            gone=None,
            unseen=scheduled(),
            unseen_route=SCHEDULED_MESSAGES,
        ),
        malformed=(
            *_MALFORMED_MESSAGES,
            ({"scheduled": False}, "message_not_changeable"),
            ({"deletable": False}, "message_not_changeable"),
        ),
        theirs={"author_id": "10"},
        # Now to be sent to random.
        meanwhile=Meanwhile(
            route=SCHEDULED_MESSAGES,
            answer=scheduled(scheduled_row(5, 4)),
            code="message_moved",
        ),
    ),
}


@pytest.fixture(params=list(SUBJECTS))
def subject(request) -> Subject:
    return SUBJECTS[request.param]


@pytest.fixture
def zulip(subject: Subject) -> ZulipServer:
    """Makes the change, and reads the item back as still there."""
    return ZulipServer(
        {
            "GET /api/v1/streams": streams(stream(3, "general")),
            MESSAGES: by_ids(LINKED),
            subject.route: success(),
            subject.read_back.route: subject.read_back.present,
        }
    )


def reading_back(
    zulip: ZulipServer, subject: Subject, found: object, *, route: str | None = None
) -> None:
    """Once the change is sent, the read back, or the read of ``route``,
    answers ``found``."""
    route = route or subject.read_back.route
    before = zulip.answers[route]

    def answer(sent: Sent) -> object:
        now = found if subject.route in zulip.routes() else before
        return now(sent) if callable(now) else now

    zulip.answers[route] = answer


def reading(field: str) -> list[str]:
    """The subjects whose read back has an answer for ``field``."""
    return [
        name
        for name, subject in SUBJECTS.items()
        if getattr(subject.read_back, field) is not None
    ]


async def make(provider, subject: Subject, **changes: Any) -> object:
    target = subject.target.model_copy(update=changes)
    return await getattr(provider, subject.operation)(target)


async def test_a_change_the_server_makes_is_one_request(provider, zulip, subject):
    assert await make(provider, subject) == subject.changed
    assert zulip.routes().count(subject.route) == 1
    # Its success is the confirmation: nothing is read back after it.
    assert zulip.routes()[-1] == subject.route


@pytest.mark.parametrize("subject", reading("gone"), indirect=True)
async def test_a_refused_change_of_an_item_gone_is_already_gone(
    provider, zulip, subject
):
    zulip.answers[subject.route] = error("BAD_REQUEST")
    reading_back(zulip, subject, subject.read_back.gone)
    assert await make(provider, subject) == "already_gone"
    routes = zulip.routes()
    assert subject.read_back.route in routes[routes.index(subject.route) :]


@pytest.mark.parametrize("subject", reading("unseen"), indirect=True)
async def test_a_refused_change_of_an_item_the_read_leaves_out_is_unverifiable(
    provider, zulip, subject
):
    # Zulip leaves out a message gone and one hidden from the user alike.
    zulip.answers[subject.route] = error("BAD_REQUEST")
    reading_back(
        zulip, subject, subject.read_back.unseen, route=subject.read_back.unseen_route
    )
    with pytest.raises(ProviderError) as caught:
        await make(provider, subject)
    refused = caught.value
    assert (refused.code, refused.outcome, refused.fallback) == (
        "item_unverifiable",
        "refused",
        None,
    )
    assert zulip.routes().count(subject.route) == 1


def _failing_observer(wait: RateLimitWait) -> None:
    raise RuntimeError


@pytest.mark.parametrize(
    "read_back",
    ["present", "refused", "unreadable", "malformed", "not-asked", "rate-limited"],
)
async def test_a_refusal_of_an_item_still_there_lets_the_run_go_on(
    provider, zulip, subject, read_back
):
    # A read that cannot tell counts the item as there: an ID Zulip could not
    # have sent, or a message it was not asked for, is no sign of one gone.
    # So does one whose rate-limit wait an observer fails to report: the
    # change was sent, so the failure must not make it unattempted.
    found = {
        "present": subject.read_back.present,
        "refused": error("BAD_REQUEST"),
        "unreadable": Answer(status=200, body=b"x"),
        "malformed": success(messages=[{"id": 0}], attachments=[{"id": 0}]),
        "not-asked": success(messages=[message_row(12)], attachments=[{"id": 0}]),
        "rate-limited": rate_limited(),
    }[read_back]
    zulip.answers[subject.route] = error("BAD_REQUEST")
    reading_back(zulip, subject, found)
    with (
        observe_rate_limits(_failing_observer),
        pytest.raises(ProviderError) as caught,
    ):
        await make(provider, subject)
    refused = caught.value
    assert (refused.code, refused.outcome, refused.fallback) == (
        "change_refused",
        "refused",
        subject.fallback,
    )
    assert "private server text" not in str(refused)


async def test_a_change_waiting_out_a_rate_limit_is_judged_again_before_it_goes_again(
    provider, zulip, subject, waits
):
    # The server refused the change before acting on it; meanwhile the item
    # changed, as the change's own reads would have seen right before it.
    zulip.answers[subject.route] = lambda sent: (
        rate_limited() if zulip.routes().count(subject.route) == 1 else success()
    )
    reading_back(
        zulip, subject, subject.meanwhile.answer, route=subject.meanwhile.route
    )
    with pytest.raises(ProviderError) as caught:
        await make(provider, subject)
    refused = caught.value
    assert (refused.code, refused.outcome, refused.fallback) == (
        subject.meanwhile.code,
        "refused",
        None,
    )
    assert waits.delays == [0]
    assert zulip.routes().count(subject.route) == 1


async def test_refused_credentials_stop_the_run(provider, zulip, subject):
    zulip.answers[subject.route] = error("UNAUTHORIZED")
    with pytest.raises(AuthenticationError) as caught:
        await make(provider, subject)
    assert (caught.value.code, caught.value.outcome) == ("unauthorized", "stopped")


@pytest.mark.parametrize(
    "answer",
    [error("SOMETHING_NEW"), Answer(status=502, body=b"<html>")],
    ids=["unknown-code", "not-zulip"],
)
async def test_an_answer_scorch_does_not_know_is_uncertain(
    provider, zulip, subject, answer
):
    zulip.answers[subject.route] = answer
    with pytest.raises(ProviderError) as caught:
        await make(provider, subject)
    assert caught.value.outcome == "uncertain"
    assert zulip.routes().count(subject.route) == 1


async def test_a_changed_message_answer_refuses_only_an_edit(provider, zulip, subject):
    # Only an edit sends the content it expects; to any other change, the
    # answer is one Scorch does not expect.
    zulip.answers[subject.route] = error("EXPECTATION_MISMATCH")
    with pytest.raises(ProviderError) as caught:
        await make(provider, subject)
    assert (caught.value.code, caught.value.outcome) == (
        ("message_changed", "refused")
        if subject.edits
        else ("expectation_mismatch", "uncertain")
    )
    assert zulip.routes().count(subject.route) == 1


async def test_a_target_scorch_could_not_have_found_is_never_read_or_sent(
    provider, zulip, subject
):
    opened = len(zulip.sent)
    for changes, code in subject.malformed:
        with pytest.raises(ProviderError) as caught:
            await make(provider, subject, **changes)
        assert caught.value.code == code, changes
    assert zulip.routes()[opened:] == []


async def test_another_users_item_is_refused_before_any_change(
    provider, zulip, subject
):
    with pytest.raises(ProviderError) as caught:
        await make(provider, subject, **subject.theirs)
    assert caught.value.code == "item_owner_mismatch"
    # Only who the account is was asked.
    assert set(zulip.routes()) <= set(ANSWERS)


@pytest.mark.parametrize("first", ["resolution", "identity"])
async def test_the_account_bound_first_is_the_one_changes_must_belong_to(
    provider, zulip, subject, first
):
    if first == "resolution":
        await provider.resolve_channels(["general"])
    else:
        await provider.get_identity()
    asked = len(zulip.sent)
    assert await make(provider, subject) == subject.changed
    # The bound account answers; who the account is is not asked again.
    assert not set(zulip.routes()[asked:]) & set(ANSWERS)


# The changes that name a message by its ID alone, which Zulip keeps when the
# message is moved to another conversation.
BY_MESSAGE_ID = ["message_delete", "message_redact", "reaction_delete"]


@pytest.mark.parametrize("subject", BY_MESSAGE_ID, indirect=True)
async def test_a_direct_message_is_changed_like_a_channels(provider, zulip, subject):
    zulip.answers[MESSAGES] = by_ids([message_row(11, participants=(9, 10))])
    assert await make(provider, subject, channel_id="dm:9,10") == subject.changed


@pytest.mark.parametrize("subject", BY_MESSAGE_ID, indirect=True)
@pytest.mark.parametrize(
    "now",
    [message_row(11, stream_id=4), message_row(11, participants=(9, 10))],
    ids=["another-channel", "a-direct-message"],
)
async def test_a_message_moved_since_the_plan_is_left_where_it_is(
    provider, zulip, subject, now
):
    zulip.answers[MESSAGES] = by_ids([now])
    with pytest.raises(ProviderError) as caught:
        await make(provider, subject)
    moved = caught.value
    assert (moved.code, moved.outcome, moved.fallback) == (
        "message_moved",
        "refused",
        None,
    )
    assert subject.route not in zulip.routes()


@pytest.mark.parametrize("subject", BY_MESSAGE_ID, indirect=True)
async def test_a_message_the_read_leaves_out_is_unverifiable_unsent(
    provider, zulip, subject
):
    # Gone and hidden from the user read alike, so neither is called gone.
    zulip.answers[MESSAGES] = by_ids([])
    with pytest.raises(ProviderError) as caught:
        await make(provider, subject)
    unseen = caught.value
    assert (unseen.code, unseen.outcome, unseen.fallback) == (
        "item_unverifiable",
        "refused",
        None,
    )
    assert subject.route not in zulip.routes()
