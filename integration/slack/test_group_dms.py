"""Group direct messages: selected by their set, searched by ID, and deleted."""

import pytest

from integration.slack.target import SlackTarget
from integration.support import eventually


def test_group_direct_messages_are_found_and_deleted(live: SlackTarget):
    group = live.open_group_dm()
    if group is None:
        pytest.skip("a group direct message needs two other members in the workspace")
    manifest = live.seed(group, count=2)
    seeded = {item.timestamp for item in manifest.confirmed if item.kind == "message"}
    assert len(seeded) == 2
    # Unlike a channel, a group direct message is reused between runs, so it
    # may hold messages an interrupted run left: only this run's are required.
    run = eventually(
        lambda: live.cli(
            "messages",
            "--all-dates",
            "--include",
            "set:group_direct_messages",
            "--verbose",
        ),
        lambda run: (
            run.exit_code == 0
            and seeded <= {item.message_id for item in run.report().messages or ()}
        ),
    )
    assert run.exit_code == 0, run
    (entry,) = [entry for entry in run.report().channels if entry.id == group]
    assert entry.kind == "group_direct", run
    assert entry.count >= 2, run

    deleted = live.cli(
        "messages", "--all-dates", "--include", group, "--delete", "--no-confirm"
    )
    assert deleted.exit_code == 0, deleted
    assert deleted.result().deleted >= 2, deleted
    assert deleted.result().failed == 0, deleted
    # Slack cannot archive a group direct message; the test leaves it empty.
    remaining = eventually(
        lambda: live.history(group),
        lambda rows: not any(row.user == live.user_id for row in rows),
    )
    assert not any(row.user == live.user_id for row in remaining)
