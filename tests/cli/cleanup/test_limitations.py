"""The CLI shows what a provider declares it cannot check or do.

Each limitation states itself on a plan of its subject with something to
change, in both output formats; one marked ``at_confirmation`` is repeated in
the DELETE prompt. The file one is tested with the files
command in test_files.py.
"""

import pytest

from scorch.providers.models import Limitation
from tests.support.cli_harness import json_output
from tests.support.reports import unwrapped

_EDITS = Limitation(
    code="edits_unchecked",
    message="Edits made elsewhere are not reported",
    subjects=frozenset({"messages"}),
)
_HISTORY = Limitation(
    code="history_unchecked",
    message="Older history may hold more of your messages",
    subjects=frozenset({"messages"}),
    at_confirmation=True,
)


@pytest.fixture
def declaring(served, provider):
    provider.limitations = (*provider.limitations, _EDITS, _HISTORY)
    return provider


def test_a_plan_states_every_limitation_of_its_subject(workspace_cli, declaring):
    data = json_output(
        workspace_cli.run("messages", "delete", "--preview", output_format="json")
    )
    assert data["limitations"] == [
        {"code": "edits_unchecked", "message": _EDITS.message},
        {"code": "history_unchecked", "message": _HISTORY.message},
    ]
    shown = unwrapped(
        workspace_cli.run("messages", "delete", "--preview", terminal_width=120).stdout
    )
    assert _EDITS.message in shown
    assert _HISTORY.message in shown


def test_only_a_limitation_marked_for_confirmation_is_repeated_there(
    terminal, workspace_cli, declaring
):
    terminal.stdin = True
    result = workspace_cli.run(
        "messages", "delete", input="DELETE\n", terminal_width=120
    )
    assert result.exit_code == 0, result.output
    shown = unwrapped(result.stderr)
    # The note in the plan and the prompt; the Action row does not repeat it.
    assert shown.count(_HISTORY.message) == 2
    prompt = f"permanently delete these messages in fake/work. {_HISTORY.message}"
    assert prompt in shown
    # The note in the plan only.
    assert shown.count(_EDITS.message) == 1


def test_a_plan_with_nothing_to_change_states_no_limitation(workspace_cli, declaring):
    result = workspace_cli.run(
        "messages",
        "delete",
        "--preview",
        "--before",
        "2000-01-01",
        output_format="json",
    )
    data = json_output(result)
    assert data["eligible"] == 0
    assert "limitations" not in data


def test_another_subjects_limitation_is_not_stated(
    workspace_cli, declaring, with_files
):
    data = json_output(
        workspace_cli.run("files", "delete", "--preview", output_format="json")
    )
    assert [item["code"] for item in data["limitations"]] == ["unreported_shares"]


_DELETING = Limitation(
    code="deletion_kept",
    message="Deleted messages are kept a while",
    subjects=frozenset({"messages"}),
    condition="deletes",
)
_REDACTING = Limitation(
    code="redaction_kept",
    message="Redacted text is kept in the history",
    subjects=frozenset({"messages"}),
    condition="redacts",
)


@pytest.mark.parametrize(
    ("change", "shown", "hidden"),
    [("delete", _DELETING, _REDACTING), ("redact", _REDACTING, _DELETING)],
)
def test_a_plan_states_only_the_limitations_its_change_meets(
    workspace_cli, served, provider, change, shown, hidden
):
    provider.limitations = (*provider.limitations, _DELETING, _REDACTING)
    data = json_output(
        workspace_cli.run("messages", change, "--preview", output_format="json")
    )
    assert [item["code"] for item in data["limitations"]] == [shown.code]
    notes = unwrapped(
        workspace_cli.run("messages", change, "--preview", terminal_width=120).stdout
    )
    assert shown.message in notes
    assert hidden.message not in notes
