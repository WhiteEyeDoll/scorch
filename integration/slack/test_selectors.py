"""Channel patterns and sets, for app tokens and browser sessions alike.

A browser session proves its listing with Slack's legacy read grant; the
private channel each run creates checks that its listing is not filtered.
"""

from integration.slack.target import SlackTarget
from integration.support import eventually


def test_patterns_and_sets_select_exactly_the_matching_channels(live: SlackTarget):
    created = [
        live.create_channel("pattern-a"),
        live.create_channel("pattern-b"),
        live.create_channel("pattern-private", private=True),
    ]
    matching = {channel.id for channel in created}
    outside = live.create_channel("outside").id
    named_private = next(c for c in created if c.name.endswith("private"))
    private = named_private.id
    prefix = named_private.name.removesuffix("private")
    pattern = f"{prefix}*"

    for channel in (*matching, outside):
        live.seed(channel, count=1)
    run = eventually(
        lambda: live.cli(
            "messages", "delete", "--preview", "--all-dates", "--include", pattern
        ),
        lambda run: run.exit_code == 0 and run.report().eligible == 3,
    )
    assert run.exit_code == 0, run
    preview = run.report()
    assert {entry.id for entry in preview.channels} == matching, run

    # Patterns also work as exclusions, and win over the inclusion.
    by_pattern: tuple[str, ...] = ("--include", pattern, "--exclude", f"{prefix}pri*")
    run = live.cli("messages", "delete", "--all-dates", *by_pattern, "--preview")
    assert run.exit_code == 0, run
    protected = run.report()
    assert {entry.id for entry in protected.channels} == matching - {private}, run
    assert protected.eligible == 2, run

    # A set expands to every conversation of its kind the token can see.
    run = live.cli(
        "messages",
        "delete",
        "--preview",
        "--all-dates",
        "--include",
        "set:private_channels",
        "--exclude",
        "set:archived",
    )
    assert run.exit_code == 0, run
    scope = {entry.id for entry in run.report().channels}
    assert private in scope, run
    assert outside not in scope, run

    # Applying uses the same frozen scope: only the protected pattern's
    # messages remain.
    deleted = live.cli("messages", "delete", "--all-dates", *by_pattern, "--no-confirm")
    assert deleted.exit_code == 0, deleted
    assert deleted.result().deleted == 2, deleted
    assert [row for row in live.history(private) if row.user == live.user_id]
    assert [row for row in live.history(outside) if row.user == live.user_id]


def test_archived_set_is_expanded_in_both_lists(live: SlackTarget):
    archived = live.create_channel("archived").id
    open_channel = live.create_channel("open").id
    live.archive(archived)

    if not live.browser_session:
        _check_archived_inclusion(live, archived, open_channel)

    # Excluded, it removes archived channels even when named explicitly. Only
    # the open channel is left to search, whichever the credential.
    run = live.cli(
        "messages",
        "delete",
        "--preview",
        "--all-dates",
        "--include",
        archived,
        "--include",
        open_channel,
        "--exclude",
        "set:archived",
    )
    assert run.exit_code == 0, run
    assert [entry.id for entry in run.report().channels] == [open_channel], run


def _check_archived_inclusion(live: SlackTarget, archived: str, open_channel: str):
    """set:archived as an inclusion, checked where the reaction index is read.

    The index is read once whatever the scope, so the report shows what
    set:archived resolved to without searching every archived channel. A
    browser session would scan each of them instead, which in a workspace of
    many archived test channels takes too long for the suite.
    """
    run = eventually(
        lambda: live.cli(
            "reactions", "remove", "--all-dates", "--include=set:archived", "--preview"
        ),
        lambda run: (
            run.exit_code == 0
            and archived in {entry.id for entry in run.report().channels}
        ),
    )
    assert run.exit_code == 0, run
    preview = run.report()
    scope = {entry.id for entry in preview.channels}
    assert archived in scope, run
    assert open_channel not in scope, run
