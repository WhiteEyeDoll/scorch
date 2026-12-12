"""Messages: the user's own found by channel, pattern, or direct message, then
deleted or redacted; everyone else's left as they are."""

from integration.zulip.target import ZulipTarget
from scorch.providers.models import Channel
from scorch.providers.values import REDACTION_TEXT


def test_own_messages_are_found_and_deleted(live: ZulipTarget, channel: Channel):
    mine = [live.send("me", channel, f"scorch message {n}") for n in range(2)]
    # Someone else's message stays, where the organisation has someone else.
    theirs = (
        None
        if live.other_id is None
        else live.send("other", channel, "someone else's message")
    )
    run = ("--all-dates", "--include", channel.name)
    preview = live.cli("messages", "delete", "--preview", *run)
    assert preview.exit_code == 0, preview
    assert preview.report().eligible == 2, preview

    deleted = live.cli("messages", "delete", *run, "--no-confirm")
    assert deleted.exit_code == 0, deleted
    assert deleted.result().deleted == 2, deleted
    assert [live.message(message_id) for message_id in mine] == [None, None]
    if theirs is not None:
        assert live.message(theirs) is not None


def test_a_redaction_replaces_the_text(live: ZulipTarget, channel: Channel):
    message_id = live.send("me", channel, "scorch text to redact")
    redacted = live.cli(
        "messages", "redact", "--all-dates", "--include", channel.name, "--no-confirm"
    )
    assert redacted.exit_code == 0, redacted
    assert redacted.result().redacted == 1, redacted
    current = live.message(message_id)
    assert current is not None
    assert current["content"] == REDACTION_TEXT


def test_a_pattern_and_a_direct_message_select_the_user_s_messages(
    live: ZulipTarget, other_id: int
):
    after = live.now()
    first, second = live.create_channel("pat-a"), live.create_channel("pat-b")
    for channel in (first, second):
        live.send("me", channel, "scorch patterned")
    direct = live.send_direct("me", other_id, "scorch direct")
    run = live.cli(
        "messages",
        "delete",
        "--after",
        after,
        "--include",
        f"scorch-it-{live.tag}-pat-*",
        "--include",
        f"dm:{other_id}",
        "--no-confirm",
    )
    assert run.exit_code == 0, run
    pair = ",".join(str(user) for user in sorted((live.user_id, other_id)))
    assert {entry.id for entry in run.report().channels} == {
        first.id,
        second.id,
        f"dm:{pair}",
    }, run
    assert run.result().deleted == 3, run
    assert live.message(direct) is None
