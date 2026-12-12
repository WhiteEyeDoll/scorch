"""Reactions: always scanned, the user's own removed, everyone else's left."""

from integration.zulip.target import ZulipTarget
from scorch.providers.models import Channel


def test_own_reactions_are_scanned_and_removed(live: ZulipTarget, channel: Channel):
    # On someone else's message, and beside their reaction, where the
    # organisation has someone else; on the user's own otherwise.
    author = "me" if live.other_id is None else "other"
    message_id = live.send(author, channel, "react to this")
    for emoji in ("tada", "thumbs_up"):
        live.react("me", message_id, emoji)
    if live.other_id is not None:
        live.react("other", message_id, "tada")
    run = ("--all-dates", "--include", channel.name)
    preview = live.cli("reactions", "remove", "--preview", *run)
    assert preview.exit_code == 0, preview
    assert (preview.report().eligible, preview.report().scanned) == (2, True), preview

    removed = live.cli("reactions", "remove", *run, "--no-confirm")
    assert removed.exit_code == 0, removed
    assert removed.result().deleted == 2, removed
    message = live.message(message_id)
    assert message is not None
    left = [] if live.other_id is None else [("tada", live.other_id)]
    assert [
        (reaction["emoji_name"], reaction["user_id"])
        for reaction in message["reactions"]
    ] == left
