"""Files: channel-scoped uploads, orphans after message deletion, and deletion."""

from datetime import UTC, datetime, timedelta

from integration.slack.seeding import SeedPlan
from integration.slack.target import SlackTarget
from integration.support import eventually
from scorch.errors import ProviderError


def test_uploads_are_scoped_then_orphaned_then_deleted(live: SlackTarget, channel: str):
    live.seed(channel, count=1, plan=SeedPlan(files=2))
    # files.list indexes a fresh upload only after roughly half a minute.
    # The JSON report lists the files themselves only with --verbose.
    run = eventually(
        lambda: live.cli("files", "--all-dates", "--include", channel, "--verbose"),
        lambda run: run.exit_code == 0 and run.report().eligible == 2,
    )
    assert run.exit_code == 0, run
    preview = run.report()
    assert preview.eligible == 2, run
    assert preview.files is not None, run
    uploaded = {item.id for item in preview.files}
    assert all(item.channel_ids == (channel,) for item in preview.files), run

    # Deleting the share messages leaves the files behind as orphans. Search
    # must list all three first (the message and both upload comments): a
    # deletion planned before then misses some and leaves the files shared.
    eventually(
        lambda: live.cli("messages", "--all-dates", "--include", channel),
        lambda run: run.exit_code == 0 and run.report().eligible == 3,
    )
    deleted = live.cli(
        "messages", "--all-dates", "--include", channel, "--delete", "--no-confirm"
    )
    assert deleted.exit_code == 0, deleted
    assert deleted.result().deleted == 3, deleted
    # files.list then drops the removed shares after a lag.
    scoped = eventually(
        lambda: live.cli("files", "--all-dates", "--include", channel),
        lambda run: run.exit_code == 0 and run.report().eligible == 0,
    )
    assert scoped.exit_code == 0, scoped
    assert scoped.report().eligible == 0, scoped
    # Orphan mode covers every channel, so bound it to today's uploads and
    # delete only when they are exactly this run's: never anyone else's leftovers.
    after = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    orphaned = ("files", "--orphaned", "--after", after)
    run = eventually(
        lambda: live.cli(*orphaned, "--verbose"),
        lambda run: (
            run.exit_code == 0
            and uploaded <= {item.id for item in run.report().files or ()}
        ),
    )
    assert run.exit_code == 0, run
    orphans = run.report().files
    assert orphans is not None, run
    others = {item.id for item in orphans} - uploaded
    assert not others, f"other orphaned uploads since {after}; remove them first"

    removed = live.cli(
        *orphaned, "--max-files", str(len(uploaded)), "--delete", "--no-confirm"
    )
    assert removed.exit_code == 0, removed
    assert removed.result().deleted == len(uploaded), removed
    # files.list counts deleted uploads for a while, so its pages do not add
    # up; the shared paginator refuses such a listing, so wait for it to settle.
    remaining = eventually(
        lambda: _settled_file_ids(live),
        lambda ids: ids is not None and not uploaded & ids,
    )
    assert remaining is not None
    assert not uploaded & remaining


def test_uploads_in_several_channels_are_found_and_deleted_together(
    live: SlackTarget,
):
    """Selecting several channels lists the user's files across all of them:
    once for every channel, or channel by channel when that is cheaper."""
    channels = [live.create_channel("files-a"), live.create_channel("files-b")]
    for channel in channels:
        live.seed(channel, count=1, plan=SeedPlan(files=1))
    selection = [
        argument for channel in channels for argument in ("--include", channel)
    ]
    run = eventually(
        lambda: live.cli("files", "--all-dates", *selection, "--verbose"),
        lambda run: run.exit_code == 0 and run.report().eligible == 2,
    )
    assert run.exit_code == 0, run
    found = run.report().files
    assert found is not None, run
    assert sorted(item.channel_ids for item in found) == sorted(
        (channel,) for channel in channels
    ), run
    uploaded = {item.id for item in found}

    removed = live.cli("files", "--all-dates", *selection, "--delete", "--no-confirm")
    assert removed.exit_code == 0, removed
    assert removed.result().deleted == 2, removed
    remaining = eventually(
        lambda: _settled_file_ids(live),
        lambda ids: ids is not None and not uploaded & ids,
    )
    assert remaining is not None
    assert not uploaded & remaining


def test_channel_files_and_orphaned_ones_are_deleted_in_one_run(live: SlackTarget):
    """--with-orphaned plans a channel's files and the user's orphans together."""
    kept, emptied = live.create_channel("with-a"), live.create_channel("with-b")
    shared = live.seed(kept, count=1, plan=SeedPlan(files=1))
    orphan = live.seed(emptied, count=1, plan=SeedPlan(files=1))
    shared_id, orphan_id = (
        next(item.file_id for item in manifest.confirmed if item.file_id)
        for manifest in (shared, orphan)
    )
    # Deleting the second channel's messages leaves its upload shared nowhere.
    eventually(
        lambda: live.cli("messages", "--all-dates", "--include", emptied),
        lambda run: run.exit_code == 0 and run.report().eligible == 2,
    )
    deleted = live.cli(
        "messages", "--all-dates", "--include", emptied, "--delete", "--no-confirm"
    )
    assert deleted.exit_code == 0, deleted
    assert deleted.result().deleted == 2, deleted

    # Orphans come from the whole workspace: bound them to today's uploads,
    # and go on only when the planned files are exactly this run's.
    after = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    run_files = ("files", "--include", kept, "--with-orphaned", "--after", after)
    run = eventually(
        lambda: live.cli(*run_files, "--verbose"),
        lambda run: (
            run.exit_code == 0
            and {shared_id, orphan_id} <= {item.id for item in run.report().files or ()}
        ),
    )
    assert run.exit_code == 0, run
    preview = run.report()
    assert preview.files_scope == "channels_and_orphaned", run
    planned = {item.id for item in preview.files or ()}
    others = planned - {shared_id, orphan_id}
    assert not others, f"other orphaned uploads since {after}; remove them first"

    removed = live.cli(*run_files, "--max-files", "2", "--delete", "--no-confirm")
    assert removed.exit_code == 0, removed
    assert removed.result().deleted == 2, removed
    remaining = eventually(
        lambda: _settled_file_ids(live),
        lambda ids: ids is not None and not {shared_id, orphan_id} & ids,
    )
    assert remaining is not None
    assert not {shared_id, orphan_id} & remaining


def _settled_file_ids(live: SlackTarget) -> set[str] | None:
    """The tested user's file IDs, or None while files.list has not settled."""
    try:
        return live.file_ids()
    except ProviderError as error:
        if error.code in ("incomplete_listing", "listing_changed"):
            return None
        raise
