"""Plans state their action and scope; human results do not repeat the plan."""

import re

import pytest

from scorch.errors import ProviderError
from scorch.providers.models import Channel, Identity
from scorch.providers.values import REDACTION_TEXT
from tests.support.cli_cleanup import (
    COMMANDS,
    UNREPORTED_SHARES,
    CommandSubject,
    ExpandingSelectors,
    RedactingCleanupProvider,
    changed,
    merge_workspace_settings,
    workspace_provider,
)
from tests.support.cli_harness import json_output
from tests.support.fake import FAKE
from tests.support.items import ME
from tests.support.providers import Resolution
from tests.support.reports import unwrapped
from tests.support.secrets import (
    assert_private,
)
from tests.support.snapshots import steady_duration

MESSAGES, FILES, REACTIONS = COMMANDS
_DELETE_POLICY = "Delete messages only; no redaction fallback"
_REDACT_POLICY = "Redact content only; never delete"
_FALLBACK_POLICY = "Delete; redact content if deletion is refused"
_FILES_POLICY = (
    "Delete files; a deleted file disappears from every conversation it is shared "
    f"in. {UNREPORTED_SHARES.message}"
)
_REACTIONS_POLICY = (
    "Remove your reactions only; the messages themselves are not changed"
)


def _change(command: CommandSubject, action: str, json_policy: str | None, *counts):
    """A run of ``command`` under ``action``: its flags, and deleted/redacted counts."""
    flags = {
        _REDACT_POLICY: ["--redact"],
        _FALLBACK_POLICY: ["--delete", "--redact-on-failure"],
    }.get(action, [command.change_flag])
    return pytest.param(
        command, flags, action, json_policy, counts, id=f"{command.name}-{action[:6]}"
    )


POLICIES = [
    _change(MESSAGES, _DELETE_POLICY, "delete", 3, 0),
    _change(MESSAGES, _REDACT_POLICY, "redact", 0, 3),
    _change(MESSAGES, _FALLBACK_POLICY, "delete_or_redact", 2, 1),
    _change(FILES, _FILES_POLICY, None, 3, 0),
    _change(REACTIONS, _REACTIONS_POLICY, None, 3, 0),
]
SCOPE_FLAGS = [
    "--include",
    "set:public_channels",
    "--include",
    "project*",
    "--exclude",
    "C4",
    "--after",
    "2023-01-01",
    "--before",
    "2024-01-01",
]


class PlanProvider(ExpandingSelectors, RedactingCleanupProvider):
    """Alice's workspace, renamed, with platform-like selectors."""


@pytest.fixture
def provider() -> PlanProvider:
    provider = workspace_provider(PlanProvider)
    provider.identity = Identity(
        user_id=ME.user_id,
        workspace_id=ME.workspace_id,
        user="reviewer@example.test",
        workspace="Remote team",
    )
    provider.channels += [
        Channel(id="C2", name="project-winter"),
        Channel(id="C3", name="saved-exclusion"),
        Channel(id="C4", name="runtime-exclusion"),
    ]
    return provider


def _stock(provider, command: CommandSubject, action: str | None = None) -> list:
    """Two items in general and one in project-winter, saved selectors aside.

    Under the fallback action, the first message's deletion is refused.
    """
    merge_workspace_settings(include=["saved*"], exclude=["C3"])
    items = [command.item("K1"), command.item("K2"), command.item("K3", channel="C2")]
    command.stock(provider, items)
    if action == _FALLBACK_POLICY:
        provider.replies[command.change_of(items[0])] = ProviderError(
            "delete_refused", outcome="refused", fallback="redact"
        )
    return items


def _assert_plan_context(output: str, command: CommandSubject, action: str | None):
    """``action`` is None for previews, which are read-only and state none."""
    plain = unwrapped(output)
    rows = [
        f"Workspace Remote team · {ME.workspace_id}",
        f"User reviewer@example.test · {ME.user_id}",
        f"Configuration {FAKE}/work",
        "Include set:public_channels project*",
        "Exclude C3 C4",
        ("Dates From 2023-01-02 00:00 UTC · Until 2024-01-01 00:00 UTC"),
        # Each reaction here is on a message of its own.
        (
            f"Scope 3 eligible {command.name}"
            f"{' on 3 messages' if command.name == 'reactions' else ''} in 2 channels"
        ),
        *([f"Action {action}"] if action else []),
    ]
    for row in rows:
        assert plain.count(row) == 1, (row, output)
    assert output.count("Action") == (0 if action is None else 1)
    redacts = action in {_REDACT_POLICY, _FALLBACK_POLICY}
    assert (plain.count(f"Marker {REDACTION_TEXT}") == 1) == redacts
    assert plain.count("Redaction edits content; it is not erasure") == int(redacts)
    assert output.count("# Channels") == 1
    for name, identifier, count in (("general", "C1", 2), ("project-winter", "C2", 1)):
        row = rf"│\s*{name}\s*│\s*{identifier}\s*│\s*{count}\s*│"
        assert len(re.findall(row, output)) == 1, output
    for absent in ("saved*", "saved-exclusion", "runtime-exclusion"):
        assert absent not in output


def _assert_discovered_once(provider, served) -> None:
    assert provider.resolutions == [
        Resolution(include=("set:public_channels", "project*"), exclude=("C3", "C4"))
    ]
    assert {
        channel for listing in provider.listings for channel in listing.channel_ids
    } == {
        "C1",
        "C2",
    }
    assert len(served.calls) == 1
    assert served.opened == served.closed == 1


PREVIEWS = [
    *[pytest.param(command, [], id=command.name) for command in COMMANDS],
    *[
        pytest.param(command, ["--no-confirm"], id=f"{command.name}-no-confirm")
        for command in COMMANDS
    ],
    pytest.param(
        MESSAGES, ["--redact-on-failure", "--no-confirm"], id="messages-fallback"
    ),
]


@pytest.mark.parametrize(("command", "flags"), PREVIEWS)
def test_a_preview_states_the_whole_scope_and_no_policy(
    *, workspace_cli, served, provider, command: CommandSubject, flags
):
    _stock(provider, command)
    result = workspace_cli.run(command.name, *SCOPE_FLAGS, *flags)
    assert result.exit_code == 0, result.output
    _assert_plan_context(result.stdout, command, None)
    assert result.stdout.count("Preview (no changes)") == 1
    assert "Read-only" in result.stdout
    assert result.stdout.count("Time taken") == 1
    assert "Cleanup result" not in result.output
    assert "Type DELETE" not in result.output
    assert provider.changes == []
    _assert_discovered_once(provider, served)
    assert_private(result)


def _assert_outcomes_only(output: str, command: CommandSubject, counts) -> None:
    lines = steady_duration(output).splitlines()
    assert lines[0] == lines[2] == ""
    assert "Cleanup result" in lines[1]
    assert output.count("Cleanup result") == 1
    deleted, redacted = counts
    # Each action counts only the changes it can make.
    counts = [f"{command.done_label} {deleted}"] * bool(deleted)
    counts += [f"Redacted {redacted}"] * bool(redacted)
    assert lines[3] == " · ".join([*counts, "Already gone 0", "Failed 0"])
    assert lines[4] == "Processed 3 of 3 eligible"
    assert output.count("Time taken") == 1
    for absent in (
        "Preview (no changes)",
        "Action",
        "Workspace",
        "Configuration",
        "Include",
        "Exclude",
        "Scope",
        "# Channels",
        "eligible messages",
        "Remote team",
        "reviewer@example.test",
        f"{FAKE}/work",
        "set:public_channels",
        "general",
        "project-winter",
        "C1",
        "C2",
    ):
        assert absent not in output


@pytest.mark.parametrize(
    ("command", "flags", "action", "json_policy", "counts"), POLICIES
)
def test_a_confirmed_run_states_the_plan_before_and_only_outcomes_after(
    *,
    terminal,
    workspace_cli,
    served,
    provider,
    command,
    flags,
    action,
    json_policy,
    counts,
):
    terminal.stdin = True
    items = _stock(provider, command, action)
    result = workspace_cli.run(
        command.name, *SCOPE_FLAGS, *flags, "--verbose", input="DELETE\n"
    )
    assert result.exit_code == 0, result.output
    before_prompt = result.stderr.split("Type DELETE", 1)[0]
    _assert_plan_context(before_prompt, command, action)
    _assert_outcomes_only(result.stdout, command, counts)
    assert "Cleanup result" not in result.stderr
    assert set(changed(provider)) == {command.key(item) for item in items}
    _assert_discovered_once(provider, served)
    assert_private(result, verbose=True)


@pytest.mark.parametrize(
    ("command", "flags", "action", "json_policy", "counts"), POLICIES
)
def test_json_keeps_the_whole_plan_context(
    *, workspace_cli, served, provider, command, flags, action, json_policy, counts
):
    items = _stock(provider, command, action)
    result = workspace_cli.run(
        command.name,
        *SCOPE_FLAGS,
        *flags,
        "--no-confirm",
        "--verbose",
        output_format="json",
        terminal_width=20,
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["mode"] == "apply"
    assert data["subject"] == command.name
    assert data["provider"] == FAKE
    # IDs only: no alias, account labels, or selectors as typed.
    assert data["identity"] == {"user_id": ME.user_id, "workspace_id": ME.workspace_id}
    assert not {"workspace", "include", "exclude", "pins"} & set(data)
    assert data["channels"] == [
        {"id": "C1", "count": 2},
        {"id": "C2", "count": 1},
    ]
    assert (data["start"], data["end"]) == (
        "2023-01-02T00:00:00+00:00",
        "2024-01-01T00:00:00+00:00",
    )
    assert data["eligible"] == 3
    assert data.get("action") == json_policy
    assert command.planned_ids(data) == [command.key(item) for item in items]
    deleted, redacted = counts
    assert (data["result"]["deleted"], data["result"]["redacted"]) == (
        deleted,
        redacted,
    )
    assert isinstance(data["duration_seconds"], float)
    _assert_discovered_once(provider, served)
    assert_private(result, verbose=True)
