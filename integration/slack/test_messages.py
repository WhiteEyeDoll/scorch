"""Messages: every seeded shape previews, redacts and deletes; archives refuse edits."""

from integration.cli import CliRun
from integration.slack.seeding import SeedPlan
from integration.slack.target import SlackTarget
from integration.support import eventually
from scorch.providers.models import Channel
from scorch.providers.values import REDACTION_TEXT


def test_shapes_preview_redact_and_delete(live: SlackTarget, channel: Channel):
    manifest = live.seed(channel.id, count=2, plan=SeedPlan(shapes=True, threads=2))
    created = {item.timestamp for item in manifest.confirmed}
    # Search indexes new posts within seconds, but not instantly.
    run = eventually(
        lambda: live.cli(
            "messages", "delete", "--preview", "--all-dates", "--include", channel.id
        ),
        lambda run: run.exit_code == 0 and run.report().eligible == len(created),
    )
    assert run.exit_code == 0, run
    preview = run.report()
    assert preview.eligible == len(created), run
    assert preview.channels[0].id == channel.id, run

    redacted = live.cli(
        "messages", "redact", "--all-dates", "--include", channel.id, "--no-confirm"
    )
    assert redacted.exit_code == 0, redacted
    outcome = redacted.result()
    assert outcome.redacted == len(created), redacted
    assert outcome.failed == 0, redacted
    remaining = {row.ts: row for row in live.history(channel.id) if row.ts in created}
    assert set(remaining) == created
    assert all(row.text == REDACTION_TEXT for row in remaining.values())
    assert all(not row.attachments for row in remaining.values())

    deleted = live.cli(
        "messages", "delete", "--all-dates", "--include", channel.id, "--no-confirm"
    )
    assert deleted.exit_code == 0, deleted
    assert deleted.result().deleted == len(created), deleted
    assert not any(row.ts in created for row in live.history(channel.id))


def test_archived_channels_refuse_edits_but_allow_deletion(
    live: SlackTarget, channel: Channel
):
    manifest = live.seed(channel.id, count=3)
    eventually(
        lambda: live.cli(
            "messages", "delete", "--preview", "--all-dates", "--include", channel.id
        ),
        lambda run: run.exit_code == 0 and run.report().eligible == 3,
    )
    live.archive(channel.id)
    # Slack refuses edits there, so a redaction plan leaves the messages out.
    redacted = live.cli(
        "messages", "redact", "--all-dates", "--include", channel.id, "--no-confirm"
    )
    assert redacted.exit_code == 0, redacted
    plan = redacted.report()
    # With nothing eligible, nothing is applied: the report is the plan.
    assert plan.eligible == 0, redacted
    assert plan.result is None, redacted
    assert plan.not_editable == 3, redacted
    assert redacted.omits("limitations"), redacted

    # With the deletion fallback they stay in the plan: Slack refuses each
    # edit (is_inactive), and each message is then deleted.
    deleted = live.cli(
        "messages",
        "redact",
        "--all-dates",
        "--include",
        channel.id,
        "--delete-on-failure",
        "--no-confirm",
    )
    assert deleted.exit_code == 0, deleted
    outcome = deleted.result()
    assert outcome.deleted == 3, deleted
    assert outcome.redacted == 0, deleted
    created = {item.timestamp for item in manifest.confirmed}
    assert not any(row.ts in created for row in live.history(channel.id))


def test_discovery_survives_the_search_index_lag_after_deletions(
    live: SlackTarget, channel: Channel
):
    manifest = live.seed(channel.id, count=24)
    timestamps = [item.timestamp for item in manifest.confirmed]
    eventually(
        lambda: live.cli(
            "messages", "delete", "--preview", "--all-dates", "--include", channel.id
        ),
        lambda run: run.exit_code == 0 and run.report().eligible == 24,
    )
    for ts in timestamps[:8]:
        assert ts is not None
        live.delete_message(channel.id, ts)
    # Right after deletions the search index stays inconsistent for about half a
    # minute. Discovery must keep succeeding (retrying internally) and report the
    # survivors once the index settles; a failed probe is a regression.
    probes: list[CliRun] = []

    def probe() -> CliRun:
        run = live.cli(
            "messages", "delete", "--preview", "--all-dates", "--include", channel.id
        )
        probes.append(run)
        return run

    run = eventually(
        probe, lambda run: run.exit_code == 0 and run.report().eligible == 16
    )
    assert run.exit_code == 0, run
    assert run.report().eligible == 16, run
    assert all(probed.exit_code == 0 for probed in probes), probes
    deleted = live.cli(
        "messages", "delete", "--all-dates", "--include", channel.id, "--no-confirm"
    )
    assert deleted.exit_code == 0, deleted
    assert deleted.result().deleted == 16, deleted
