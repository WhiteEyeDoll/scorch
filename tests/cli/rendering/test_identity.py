"""The account a plan names: remote names first, IDs muted, never local aliases."""

import pytest
from rich.text import Text

from scorch.cli.theme import DARK
from scorch.providers.models import Identity
from tests.support.reports import (
    assert_role,
    message_report,
    rendered,
    styled,
)


def line_of(output: Text, label: str) -> Text:
    """The line of the panel row ``label``, with its styles."""
    plain = output.plain
    start = plain.index(f"{label} ")
    start = plain.rfind("\n", 0, start) + 1
    end = plain.index("\n", start)
    return output[start:end]


@pytest.mark.parametrize("user", [None, "alice"])
@pytest.mark.parametrize("workspace", [None, "Remote Org"])
def test_missing_names_fall_back_to_emphasized_ids_not_local_aliases(user, workspace):
    report = message_report(
        identity=Identity(
            user_id="U1", workspace_id="T1", user=user, workspace=workspace
        )
    )
    output = rendered(report)
    colours = styled(report)
    for label, name, identifier in (
        ("Workspace", workspace, "T1"),
        ("User", user, "U1"),
    ):
        row = next(line for line in output.splitlines() if f"{label} " in line)
        assert (f"{name} · {identifier}" if name else identifier) in row
        assert "work" not in row.replace("Workspace", "")
        line = line_of(colours, label)
        assert_role(line, label, DARK.label)
        if name:
            # A remote name comes first and stands out; its ID is muted.
            assert_role(line, name, DARK.emphasis)
            assert_role(line, "·", DARK.muted)
            assert_role(line, identifier, DARK.muted)
        else:
            assert " · " not in row
            assert_role(line, identifier, DARK.emphasis)


@pytest.mark.parametrize("width", [45, 80, 140])
@pytest.mark.parametrize("field", ["workspace", "user"])
def test_remote_names_are_literal_unicode_and_controls_are_safe_at_narrow_widths(
    field, width
):
    name = "[bold]日本語[/bold]\x1b[2J\x07\r\x08\x9b\u202e\u202c\u2066\u2069\ud800"
    identity = Identity(
        user_id="U1",
        workspace_id="T1",
        user=name if field == "user" else None,
        workspace=name if field == "workspace" else None,
    )
    report = message_report(identity=identity)
    output = rendered(report, width=width)
    compact = "".join(output.replace("│", "").split())
    assert (
        r"[bold]日本語[/bold]\x1b[2J\x07\r\x08\x9b\u202e\u202c\u2066\u2069\ud800"
        in compact
    )
    for control in "\x1b\x07\r\x08\x9b\u202e\u202c\u2066\u2069\ud800":
        assert control not in output
    assert all(Text(line).cell_len <= width for line in output.splitlines())
    # The report keeps the name exactly for the view, which escapes it; JSON
    # names the account by ID only, and never the local workspace alias.
    assert getattr(report.identity, field) == name
    document = report.model_dump(mode="json")
    assert document["identity"] == {"user_id": "U1", "workspace_id": "T1"}
    assert "workspace" not in document
