"""Reactions: discovery via the index or a bounded scan, then removal of own ones."""

from datetime import UTC, datetime, timedelta

from integration.slack.seeding import SeedPlan
from integration.slack.target import SlackTarget
from integration.support import eventually
from scorch.providers.models import Channel


def test_reactions_are_found_and_removed(live: SlackTarget, channel: Channel):
    manifest = live.seed(channel.id, count=2, plan=SeedPlan(reactions=("fire", "tada")))
    # The report names each reaction by its message; the emoji is content,
    # which JSON never holds. Two emoji on each of two messages.
    reacted = sorted(
        item.timestamp or "" for item in manifest.confirmed if item.kind == "reaction"
    )
    since = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    # The JSON report lists the reactions themselves only with --verbose.
    run = eventually(
        lambda: live.cli(
            "reactions",
            "remove",
            "--preview",
            "--include",
            channel.id,
            "--after",
            since,
            "-v",
        ),
        lambda run: (
            run.exit_code == 0
            and sorted(r.message_id for r in run.report().reactions or ()) == reacted
        ),
    )
    assert run.exit_code == 0, run
    preview = run.report()
    assert preview.reactions is not None, run
    assert sorted(r.message_id for r in preview.reactions) == reacted, run
    assert run.omits("text"), run
    assert all(r.name is None for r in preview.reactions), run
    # Slack refuses its reaction index to browser-session tokens, so those scan
    # history; an app token must use the index, never fall back silently.
    if live.browser_session:
        assert preview.scanned, run
    else:
        assert run.omits("scanned"), run

    removed = live.cli(
        "reactions", "remove", "--include", channel.id, "--after", since, "--no-confirm"
    )
    assert removed.exit_code == 0, removed
    assert removed.result().deleted == len(reacted), removed
    for row in live.history(channel.id):
        for reaction in row.reactions:
            assert live.user_id not in reaction.users
