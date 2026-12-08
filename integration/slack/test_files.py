"""Files: channel-scoped uploads, orphans after message deletion, and deletion."""

from datetime import UTC, datetime, timedelta

from integration.slack.seeding import SeedPlan
from integration.slack.target import SlackTarget
from integration.support import eventually
from scorch.errors import ProviderError
from scorch.providers.models import Channel


def test_uploads_are_scoped_then_orphaned_then_deleted(
    live: SlackTarget, channel: Channel
):
    live.seed(channel.id, count=1, plan=SeedPlan(files=2))
    # files.list indexes a fresh upload only after roughly half a minute.
    # The JSON report lists the files themselves only with --verbose.
    run = eventually(
        lambda: live.cli(
            "files",
            "delete",
            "--preview",
            "--all-dates",
            "--include",
            channel.id,
            "--verbose",
        ),
        lambda run: run.exit_code == 0 and run.report().eligible == 2,
    )
    assert run.exit_code == 0, run
    preview = run.report()
    assert preview.eligible == 2, run
    assert preview.files is not None, run
    uploaded = {item.id for item in preview.files}
    assert all(item.channel_ids == (channel.id,) for item in preview.files), run

    # Deleting the share messages leaves the files behind as orphans. Search
    # must list all three first (the message and both upload comments): a
    # deletion planned before then misses some and leaves the files shared.
    eventually(
        lambda: live.cli(
            "messages", "delete", "--preview", "--all-dates", "--include", channel.id
        ),
        lambda run: run.exit_code == 0 and run.report().eligible == 3,
    )
    deleted = live.cli(
        "messages", "delete", "--all-dates", "--include", channel.id, "--no-confirm"
    )
    assert deleted.exit_code == 0, deleted
    assert deleted.result().deleted == 3, deleted
    # files.list then drops the removed shares after a lag.
    scoped = eventually(
        lambda: live.cli(
            "files", "delete", "--preview", "--all-dates", "--include", channel.id
        ),
        lambda run: run.exit_code == 0 and run.report().eligible == 0,
    )
    assert scoped.exit_code == 0, scoped
    assert scoped.report().eligible == 0, scoped
    # Orphan mode covers every channel, so bound it to today's uploads and
    # delete only when they are exactly this run's: never anyone else's leftovers.
    after = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    orphaned = ("--orphaned", "only", "--after", after)
    run = eventually(
        lambda: live.cli("files", "delete", "--preview", *orphaned, "--verbose"),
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
        "files", "delete", *orphaned, "--max-files", str(len(uploaded)), "--no-confirm"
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
    channels = [live.create_channel(suffix).id for suffix in ("files-a", "files-b")]
    for channel in channels:
        live.seed(channel, count=1, plan=SeedPlan(files=1))
    selection = [
        argument for channel in channels for argument in ("--include", channel)
    ]
    run = eventually(
        lambda: live.cli(
            "files", "delete", "--preview", "--all-dates", *selection, "--verbose"
        ),
        lambda run: run.exit_code == 0 and run.report().eligible == 2,
    )
    assert run.exit_code == 0, run
    found = run.report().files
    assert found is not None, run
    assert sorted(item.channel_ids for item in found) == sorted(
        (channel,) for channel in channels
    ), run
    uploaded = {item.id for item in found}

    removed = live.cli("files", "delete", "--all-dates", *selection, "--no-confirm")
    assert removed.exit_code == 0, removed
    assert removed.result().deleted == 2, removed
    remaining = eventually(
        lambda: _settled_file_ids(live),
        lambda ids: ids is not None and not uploaded & ids,
    )
    assert remaining is not None
    assert not uploaded & remaining


def test_channel_files_and_orphaned_ones_are_deleted_in_one_run(live: SlackTarget):
    """--orphaned also plans a channel's files and the user's orphans together."""
    kept, emptied = (live.create_channel(suffix).id for suffix in ("with-a", "with-b"))
    shared = live.seed(kept, count=1, plan=SeedPlan(files=1))
    orphan = live.seed(emptied, count=1, plan=SeedPlan(files=1))
    shared_id, orphan_id = (
        next(item.file_id for item in manifest.confirmed if item.file_id)
        for manifest in (shared, orphan)
    )
    # Deleting the second channel's messages leaves its upload shared nowhere.
    eventually(
        lambda: live.cli(
            "messages", "delete", "--preview", "--all-dates", "--include", emptied
        ),
        lambda run: run.exit_code == 0 and run.report().eligible == 2,
    )
    deleted = live.cli(
        "messages", "delete", "--all-dates", "--include", emptied, "--no-confirm"
    )
    assert deleted.exit_code == 0, deleted
    assert deleted.result().deleted == 2, deleted

    # Orphans come from the whole workspace: bound them to today's uploads,
    # and go on only when the planned files are exactly this run's.
    after = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    run_files = ("--include", kept, "--orphaned", "also", "--after", after)
    run = eventually(
        lambda: live.cli("files", "delete", "--preview", *run_files, "--verbose"),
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

    removed = live.cli(
        "files", "delete", *run_files, "--max-files", "2", "--no-confirm"
    )
    assert removed.exit_code == 0, removed
    assert removed.result().deleted == 2, removed
    remaining = eventually(
        lambda: _settled_file_ids(live),
        lambda ids: ids is not None and not {shared_id, orphan_id} & ids,
    )
    assert remaining is not None
    assert not {shared_id, orphan_id} & remaining


def _without_ids(value: object) -> object:
    """Blocks without the IDs Slack may give them anew on an edit."""
    if isinstance(value, dict):
        return {
            key: _without_ids(item) for key, item in value.items() if key != "block_id"
        }
    if isinstance(value, list):
        return [_without_ids(item) for item in value]
    return value


def _settled_file_ids(live: SlackTarget) -> set[str] | None:
    """The tested user's file IDs, or None while files.list has not settled."""
    try:
        return live.file_ids()
    except ProviderError as error:
        if error.code in ("incomplete_listing", "listing_changed"):
            return None
        raise


def test_a_file_shared_beyond_the_chosen_channel_is_only_taken_out(
    live: SlackTarget,
):
    """The file leaves the chosen channel and stays in the other one; the
    message that shared it keeps its text."""
    chosen, kept = (live.create_channel(suffix).id for suffix in ("out-a", "out-b"))
    comment = "*scorch* take-out <https://example.com|probe>"
    file_id = live.upload_shared([chosen, kept], comment=comment)
    run = eventually(
        lambda: live.cli(
            "files",
            "delete",
            "--preview",
            "--all-dates",
            "--include",
            chosen,
            "--verbose",
        ),
        lambda run: run.exit_code == 0 and run.report().shares_to_remove == 1,
    )
    assert run.exit_code == 0, run
    preview = run.report()
    assert (preview.eligible, preview.shares_to_remove) == (1, 1), run
    assert [entry.remove_from for entry in preview.files or ()] == [(chosen,)], run

    [shared] = [row for row in live.history(chosen) if row.blocks]
    taken = live.cli(
        "files", "delete", "--all-dates", "--include", chosen, "--no-confirm"
    )
    assert taken.exit_code == 0, taken
    assert (taken.result().removed, taken.result().deleted) == (1, 0), taken
    assert live.shared_in(file_id) == {kept}
    # The message that shared it is still there, with its formatting.
    [edited] = [row for row in live.history(chosen) if row.ts == shared.ts]
    assert _without_ids(edited.blocks) == _without_ids(shared.blocks)


def test_everywhere_deletes_a_file_shared_beyond_unless_excluded(live: SlackTarget):
    """An exclusion keeps --everywhere to taking the file out; without it,
    the whole file is deleted."""
    chosen, beyond = (live.create_channel(suffix).id for suffix in ("all-a", "all-b"))
    file_id = live.upload_shared([chosen, beyond], comment="scorch everywhere probe")
    selection = ("--all-dates", "--include", chosen, "--everywhere")
    protected = eventually(
        lambda: live.cli(
            "files", "delete", "--preview", *selection, "--exclude", beyond
        ),
        lambda run: run.exit_code == 0 and run.report().shares_to_remove == 1,
    )
    assert protected.exit_code == 0, protected
    assert (protected.report().file_reach, protected.report().shared_beyond) == (
        "everywhere",
        0,
    ), protected

    deleted = live.cli("files", "delete", *selection, "--no-confirm")
    assert deleted.exit_code == 0, deleted
    assert deleted.report().shared_beyond == 1, deleted
    assert deleted.result().deleted == 1, deleted
    assert live.shared_in(file_id) is None


def test_a_link_preview_of_a_file_is_kept_not_planned(live: SlackTarget):
    """A link to a message holding an upload, posted and previewed in another
    channel, makes Slack list the upload as shared there; nothing Scorch
    edits takes it out, so the plan keeps it in that channel."""
    source, previewing = live.create_channel("pv-a").id, live.create_channel("pv-b")
    comment = "scorch previewed upload"
    file_id = live.upload_shared([source], comment=comment)
    # The upload's message appears in the channel a moment after the upload.
    rows = eventually(
        lambda: [row for row in live.history(source) if row.text == comment],
        lambda rows: len(rows) == 1,
    )
    [shared] = rows
    live.preview_message(previewing.id, (source, shared.ts))
    selection = ("--all-dates", "--include", previewing.name)
    # files.list shows a fresh upload only after about half a minute, and
    # the preview's share arrives when Slack has rendered it.
    run = eventually(
        lambda: live.cli("files", "delete", *selection, "--preview"),
        lambda run: run.exit_code == 0 and run.report().kept_in_channels == 1,
    )
    assert run.exit_code == 0, run
    plan = run.report()
    assert (plan.eligible, plan.kept_in_channels) == (0, 1), run
    assert live.shared_in(file_id) == {source, previewing.id}
