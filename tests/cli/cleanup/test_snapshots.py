"""Golden output of the cleanup commands, human and JSON, across their outcomes.

Each case runs one command against the fake provider and compares exit code,
stdout, and stderr with its snapshot. See ``tests/support/snapshots`` for how to
accept an intended change.
"""

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest
from syrupy.assertion import SnapshotAssertion

from scorch.errors import ProviderError
from tests.support.cli_cleanup import (
    CREATED_AT,
    CleanupProvider,
    RedactingCleanupProvider,
    add_files,
    add_reactions,
    merge_workspace_settings,
    message,
    workspace_provider,
    write_pins,
)
from tests.support.providers import (
    deletion,
    file_deletion,
    reaction_removal,
    redaction,
    scheduled_deletion,
)
from tests.support.secrets import assert_private
from tests.support.snapshots import render_result, steady_duration

WIDTH = 100

type Setup = Callable[[CleanupProvider], None]


def _messages(provider: CleanupProvider) -> None:
    pass


def _reactions_scanned(provider: CleanupProvider) -> None:
    """As ``add_reactions``, from credentials that cannot use the reaction index."""
    add_reactions(provider)
    provider.notes["C1"] = ["reaction_scan"]


def _message_refused(provider: CleanupProvider) -> None:
    provider.replies[deletion("opaque:1/α")] = ProviderError(
        "cant_delete_message", outcome="refused"
    )


def _message_stops(provider: CleanupProvider) -> None:
    provider.replies[deletion("opaque:1/α")] = ProviderError("fatal_error")


def _message_redactable(provider: CleanupProvider) -> None:
    provider.replies[deletion("opaque:1/α")] = ProviderError(
        "cant_delete_message", outcome="refused", fallback="redact"
    )


def _unresolvable(provider: CleanupProvider) -> None:
    provider.resolution_error = ProviderError("channel_not_found")


def _file_refused(provider: CleanupProvider) -> None:
    add_files(provider)
    provider.replies[file_deletion("F1")] = ProviderError(
        "cant_delete_file", outcome="refused"
    )


def _reaction_refused(provider: CleanupProvider) -> None:
    add_reactions(provider)
    provider.replies[reaction_removal("1.0", "tada")] = ProviderError(
        "no_reaction", outcome="refused"
    )


def _scheduled(provider: CleanupProvider) -> None:
    """Alice's two sent messages, and one she scheduled to be sent a day
    later, which the service refuses to delete."""
    provider.messages.append(
        message(3, created_at=CREATED_AT + timedelta(days=1), scheduled=True)
    )
    provider.replies[scheduled_deletion("opaque:3/α")] = ProviderError(
        "cant_delete_message", outcome="refused"
    )


def _edit_refused(provider: CleanupProvider) -> None:
    provider.replies[redaction("opaque:1/α")] = ProviderError(
        "edit_window_closed", outcome="refused", fallback="delete"
    )


JSON = ["--output-format", "json"]
WORK = ["--workspace", "work"]


def case(name: str, args: list[str], setup: Setup = _messages, *, redacts=False):
    return pytest.param(args, setup, redacts, id=name)


def both(name: str, args: list[str], setup: Setup = _messages, *, redacts=False):
    """The case in table mode and as ``<name>-json``."""
    return [
        case(name, [*WORK, *args], setup, redacts=redacts),
        case(f"{name}-json", [*JSON, *WORK, *args], setup, redacts=redacts),
    ]


DELETE = ["delete", "--no-confirm"]
CASES = [
    # Messages: preview, deletion, redaction, and the ways a run ends early.
    *both("messages-preview", ["messages", "delete", "--preview"]),
    *both("messages-preview-verbose", ["messages", "delete", "--preview", "--verbose"]),
    *both("messages-delete", ["messages", *DELETE]),
    *both("messages-delete-without-no-confirm", ["messages", "delete"]),
    *both("messages-delete-refused", ["messages", *DELETE], _message_refused),
    *both("messages-delete-stopped", ["messages", *DELETE], _message_stops),
    *both("messages-over-cap", ["messages", *DELETE, "--max-messages", "1"]),
    *both("messages-unresolvable", ["messages", "delete", "--preview"], _unresolvable),
    *both("messages-redact", ["messages", "redact", "--no-confirm"], redacts=True),
    case(
        "messages-fallback-preview",
        [*WORK, "messages", "delete", "--preview", "--redact-on-failure"],
        redacts=True,
    ),
    *both(
        "messages-fallback",
        ["messages", *DELETE, "--redact-on-failure"],
        _message_redactable,
        redacts=True,
    ),
    case(
        "messages-delete-fallback",
        [*WORK, "messages", "redact", "--delete-on-failure", "--no-confirm"],
        _edit_refused,
        redacts=True,
    ),
    # Scheduled messages: with the sent ones, and alone, their deletion refused.
    *both(
        "messages-with-scheduled",
        ["messages", "delete", "--preview", "--scheduled", "also", "--verbose"],
        _scheduled,
    ),
    *both(
        "messages-scheduled", ["messages", *DELETE, "--scheduled", "only"], _scheduled
    ),
    # The fallback reaches only the sent ones, as the Action row says.
    case(
        "messages-fallback-with-scheduled",
        [*WORK, "messages", *DELETE, "--redact-on-failure", "--scheduled", "also"],
        _scheduled,
        redacts=True,
    ),
    # Files: scoped and orphaned plans, and a partial failure.
    *both("files-preview", ["files", "delete", "--preview"], add_files),
    *both(
        "files-orphaned",
        ["files", "delete", "--preview", "--orphaned", "only"],
        add_files,
    ),
    *both(
        "files-with-orphaned",
        ["files", "delete", "--preview", "--orphaned", "also"],
        add_files,
    ),
    *both("files-delete", ["files", *DELETE], _file_refused),
    # Reactions: index and scan plans, and a partial failure.
    *both("reactions-preview", ["reactions", "remove", "--preview"], add_reactions),
    case(
        "reactions-scan",
        [*WORK, "reactions", "remove", "--preview", "--scan"],
        _reactions_scanned,
    ),
    *both(
        "reactions-remove", ["reactions", "remove", "--no-confirm"], _reaction_refused
    ),
]


def _rendered(workspace_cli, tmp_path: Path, args: list[str], **invoke) -> str:
    result = workspace_cli.invoke(args, terminal_width=WIDTH, **invoke)
    assert_private(result, verbose="--verbose" in args)
    return steady_duration(render_result(result, replacements={str(tmp_path): "<tmp>"}))


@pytest.fixture
def provider(request: pytest.FixtureRequest) -> CleanupProvider:
    redacts = getattr(request, "param", False)
    return workspace_provider(RedactingCleanupProvider if redacts else CleanupProvider)


@pytest.mark.parametrize(("args", "setup", "provider"), CASES, indirect=["provider"])
def test_cleanup_output(
    *,
    workspace_cli,
    tmp_path,
    served,
    snapshot: SnapshotAssertion,
    provider,
    args,
    setup,
):
    setup(provider)
    assert _rendered(workspace_cli, tmp_path, args) == snapshot


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param("DELETE\n", id="messages-confirmed"),
        pytest.param("no\n", id="messages-confirmation-refused"),
    ],
)
def test_interactive_confirmation_output(
    *,
    terminal,
    workspace_cli,
    served,
    tmp_path,
    snapshot: SnapshotAssertion,
    answer: str,
) -> None:
    terminal.stdin = terminal.stdout = True
    rendered = _rendered(
        workspace_cli, tmp_path, [*WORK, "messages", "delete"], input=answer
    )
    assert rendered == snapshot


def test_renamed_pin_output(
    workspace_cli, served, tmp_path, snapshot: SnapshotAssertion
) -> None:
    merge_workspace_settings(include=["old-general", "C0123456789"])
    write_pins({"old-general": "C1", "C0123456789": "C0123456789"})
    rendered = _rendered(
        workspace_cli, tmp_path, [*WORK, "messages", "delete", "--preview"]
    )
    assert rendered == snapshot
