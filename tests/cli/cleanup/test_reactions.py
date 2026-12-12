"""The reactions command: scoped previews, scan fallback, authorization, privacy."""

import pytest

from scorch.errors import ProviderError
from tests.support.cli_harness import json_output
from tests.support.providers import reaction_removal
from tests.support.secrets import (
    REACTED_TEXT,
    assert_private,
)


def _listings(provider) -> list[tuple[tuple[str, ...], bool]]:
    """Each reaction listing's channels and whether it asked for a scan."""
    return [(listing.channel_ids, listing.scan) for listing in provider.listings]


def _removed(provider) -> list[tuple[str, str]]:
    return [
        (reaction.message_id, reaction.name)
        for reaction in provider.received("delete_reaction")
    ]


@pytest.mark.parametrize("verbose", [False, True])
def test_preview_lists_reactions_without_message_text(
    workspace_cli, with_reactions, verbose
):
    flags = ["--verbose"] if verbose else []
    result = workspace_cli.run(
        "reactions", "remove", "--preview", *flags, output_format="json"
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["mode"] == "preview"
    assert data["subject"] == "reactions"
    assert not {"include", "exclude"} & set(data)
    assert data["channels"] == [{"id": "C1", "count": 2}]
    assert data["eligible"] == 2
    assert "scanned" not in data
    # Both reactions are on one message; the entry names it, never its text.
    entry = {
        "channel_id": "C1",
        "message_id": "1.0",
        "message_created_at": "2023-11-14T22:13:20+00:00",
    }
    # Listed only with --verbose.
    assert data.get("reactions") == ([entry, entry] if verbose else None)
    assert _listings(with_reactions) == [(("C1",), False)]
    assert _removed(with_reactions) == []
    assert_private(result)


@pytest.mark.parametrize("verbose", [False, True])
def test_a_table_preview_counts_the_reacted_messages_and_shows_emoji_if_verbose(
    workspace_cli, with_reactions, verbose
):
    flags = ["--verbose"] if verbose else []
    result = workspace_cli.run(
        "reactions", "remove", "--preview", *flags, terminal_width=140
    )
    assert result.exit_code == 0, result.output
    assert (
        "2 eligible reactions on 1 message in 1 channel · sent 2023-11-14 – 2023-11-14"
        in result.stdout
    )
    assert (":fire:" in result.stdout) == verbose
    assert (":tada:" in result.stdout) == verbose


def test_scan_is_forwarded_announced_live_and_recorded(workspace_cli, with_reactions):
    # The provider says when it scans: asked to, or because the credentials
    # cannot use the reaction index.
    with_reactions.notes["C1"] = ["reaction_scan"]
    result = workspace_cli.run(
        "reactions",
        "remove",
        "--preview",
        "--scan",
        "--after",
        "2023-11-01",
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["scanned"] is True
    assert data["start"] == "2023-11-02T00:00:00+00:00"
    assert _listings(with_reactions) == [(("C1",), True)]

    with_reactions.listings.clear()
    result = workspace_cli.run(
        "reactions", "remove", "--preview", "--after", "2023-11-01", terminal_width=140
    )
    assert result.exit_code == 0, result.output
    assert "Reading each selected channel's history" in " ".join(result.stderr.split())
    assert "Channel history was scanned within the date limits" in result.stdout
    assert _listings(with_reactions) == [(("C1",), False)]


def test_scan_without_a_window_fails_with_guidance(workspace_cli, with_reactions):
    with_reactions.listing_error = ProviderError(
        "reaction_scan_needs_dates", meaning="dates_required"
    )
    result = workspace_cli.run("reactions", "remove", "--scan", "--no-confirm")
    assert result.exit_code == 2, result.output
    message = " ".join(result.stderr.split())
    assert "Pass --older-than, --newer-than, --after, or --before." in message
    assert _removed(with_reactions) == []
    assert_private(result)


def test_confirmed_removal_removes_only_your_reactions_in_scope(
    terminal, workspace_cli, with_reactions
):
    terminal.stdin = True
    result = workspace_cli.run(
        "reactions", "remove", input="REMOVE\n", terminal_width=120
    )
    assert result.exit_code == 0, result.output
    assert _removed(with_reactions) == [
        ("1.0", "fire"),
        ("1.0", "tada"),
    ]
    assert "Removed 2" in result.stdout
    assert "Redacted" not in result.stdout
    assert "Deleted" not in result.stdout
    assert "Type REMOVE to remove these reactions" in result.stderr
    assert "Remove your reactions only" in result.stderr
    assert "# Channels" in result.stderr
    assert "☺ Reactions" not in result.stderr
    assert REACTED_TEXT not in result.output
    assert_private(result)


def test_json_remove_reports_failures_by_message_without_the_emoji(
    workspace_cli, with_reactions
):
    with_reactions.replies[reaction_removal("1.0", "tada")] = ProviderError(
        "no_permission", outcome="refused"
    )
    result = workspace_cli.run(
        "reactions", "remove", "--no-confirm", output_format="json"
    )
    assert result.exit_code == 1, result.output
    data = json_output(result)
    # test_subjects checks the counts every command reports; a reaction's
    # failure names its message, never the emoji.
    assert (data["result"]["eligible"], data["result"]["deleted"]) == (2, 1)
    assert data["result"]["failures"] == [
        {
            "kind": "reaction",
            "channel_id": "C1",
            "message_id": "1.0",
            "code": "no_permission",
        }
    ]
    assert_private(result)
