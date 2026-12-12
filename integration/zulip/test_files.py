"""Uploads: deleted when every link is in the chosen channels, taken out of
them when one is beyond, deleted everywhere with --whole-files unless an
exclusion holds one, and found orphaned."""

from integration.zulip.target import ZulipTarget
from scorch.providers.models import Channel


def test_an_upload_linked_only_in_the_chosen_channel_is_deleted(
    live: ZulipTarget, channel: Channel
):
    upload = live.upload("me", "only-here.txt")
    live.send("me", channel, f"[file]({upload.url})")
    run = live.cli(
        "files", "delete", "--all-dates", "--include", channel.name, "--no-confirm"
    )
    assert run.exit_code == 0, run
    assert run.result().deleted == 1, run
    assert live.links(upload) is None


def test_an_upload_linked_beyond_is_taken_out_and_the_text_kept(live: ZulipTarget):
    chosen, kept = live.create_channel("out-a"), live.create_channel("out-b")
    upload = live.upload("me", "shared.txt")
    held = live.send("me", chosen, f"before [file]({upload.url}) after")
    elsewhere = live.send("me", kept, f"[file]({upload.url})")
    run = live.cli(
        "files", "delete", "--all-dates", "--include", chosen.name, "--no-confirm"
    )
    assert run.exit_code == 0, run
    assert (run.result().removed, run.result().deleted) == (1, 0), run
    assert live.links(upload) == (elsewhere,)
    message = live.message(held)
    assert message is not None
    assert message["content"] == "before  after"


def test_everywhere_deletes_an_upload_linked_beyond_unless_excluded(
    live: ZulipTarget,
):
    chosen, beyond = live.create_channel("all-a"), live.create_channel("all-b")
    upload = live.upload("me", "everywhere.txt")
    live.send("me", chosen, f"[file]({upload.url})")
    live.send("me", beyond, f"[file]({upload.url})")
    selection = ("--all-dates", "--include", chosen.name, "--whole-files")
    protected = live.cli(
        "files", "delete", "--preview", *selection, "--exclude", beyond.name
    )
    assert protected.exit_code == 0, protected
    report = protected.report()
    assert (report.shares_to_remove, report.shared_beyond) == (1, 0), protected

    deleted = live.cli("files", "delete", *selection, "--no-confirm")
    assert deleted.exit_code == 0, deleted
    assert deleted.result().deleted == 1, deleted
    assert live.links(upload) is None


def test_an_upload_linked_nowhere_is_orphaned(live: ZulipTarget):
    after = live.now()
    upload = live.upload("me", "orphan.txt")
    orphaned = ("--orphaned", "only", "--after", after)
    preview = live.cli("files", "delete", "--preview", *orphaned, "--verbose")
    assert preview.exit_code == 0, preview
    assert [entry.id for entry in preview.report().files or ()] == [str(upload.id)]
    deleted = live.cli("files", "delete", *orphaned, "--max-files", "1", "--no-confirm")
    assert deleted.exit_code == 0, deleted
    assert deleted.result().deleted == 1, deleted
    assert live.links(upload) is None
