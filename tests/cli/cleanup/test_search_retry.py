"""A provider restarting an inconsistent search is shown live, in human mode only.

Messages and reactions are found by search; file listings send no notes.
"""

import json
from collections.abc import Sequence

import pytest

from scorch.providers.events import DiscoveryNote, notify_discovery_note
from scorch.providers.models import ALL_DATES, Channel, Identity, Message, TimeBounds
from tests.support.cli_cleanup import (
    COMMANDS,
    CleanupProvider,
    CommandSubject,
    Served,
    serve,
    workspace_provider,
)
from tests.support.cli_harness import json_output
from tests.support.secrets import (
    assert_private,
)

searched = pytest.mark.parametrize(
    "command",
    [command for command in COMMANDS if command.name != "files"],
    ids=lambda command: command.name,
)


@searched
@pytest.mark.parametrize("output_format", ["table", "json"])
def test_search_retries_are_shown_on_stderr_in_human_mode_only(
    *, workspace_cli, served, provider, command: CommandSubject, output_format
):
    command.stock_keys(provider, "K1")
    provider.notes["C1"] = ["search_retry", "search_retry"]
    result = workspace_cli.run(
        command.name, command.change, "--preview", output_format=output_format
    )
    assert result.exit_code == 0, result.output
    if output_format == "table":
        assert result.stderr.count("Retrying…") == 2
        # Shown on the terminal by the channel's name, never in the report.
        assert "Search results for general are inconsistent" in result.stderr
        assert "Retrying" not in result.stdout
        # The plan itself carries no retry note; it is live status only.
        assert "search_retry" not in result.output
    else:
        assert "Retrying" not in result.output
        assert "search_retry" not in json.dumps(json_output(result))
    assert_private(result)


class _UnsafeNotes(CleanupProvider):
    """Names the channel of its retry notes with terminal control characters,
    past the note's own validation, as a careless provider could."""

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[Message]:
        notify_discovery_note(
            DiscoveryNote.model_construct(kind="search_retry", channel_id="C1\x1b[2J\n")
        )
        return await super().list_messages(identity, channels, bounds=bounds)


@pytest.fixture
def unsafe_notes(isolated_registry: None) -> Served:
    return serve(workspace_provider(_UnsafeNotes))


def test_retry_status_escapes_control_characters_from_the_provider(
    workspace_cli, unsafe_notes
):
    result = workspace_cli.run("messages", "delete", "--preview")
    assert result.exit_code == 0, result.output
    assert "\x1b[2J" not in result.stderr
    assert "Retrying…" in result.stderr
