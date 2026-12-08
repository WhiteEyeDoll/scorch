"""What a plan says it will do: the action, the redaction marker and warning."""

import pytest

from scorch.cleanup import CleanupResult
from scorch.cli.subjects import subject_named
from scorch.providers.values import REDACTION_TEXT
from tests.support.reports import (
    finished,
    message_report,
    rendered,
    subject_report,
    unwrapped,
)
from tests.support.secrets import MESSAGE_TEXT

REDACTION_WARNING = (
    "Redaction edits content; it is not erasure. Original content may remain in "
    "retained history, exports, uploads, or other users’ quotes/replies."
)
POLICIES = [
    pytest.param("delete", "Delete messages only; no redaction fallback", id="delete"),
    pytest.param("redact", "Redact content only; never delete", id="redact"),
    pytest.param(
        "delete_or_redact",
        "Delete; redact content if deletion is refused",
        id="delete-or-redact",
    ),
    pytest.param(
        "redact_or_delete",
        "Redact content; permanently delete messages that cannot be edited",
        id="redact-or-delete",
    ),
]


@pytest.mark.parametrize(("action", "described"), POLICIES)
@pytest.mark.parametrize("apply", [False, True], ids=["preview", "authorization"])
def test_every_plan_shows_the_selected_policy_and_only_applicable_warnings(
    action, described, apply
):
    report = message_report(apply=apply, action=action)
    output = rendered(report, width=45)
    text = unwrapped(output)
    if apply:
        assert output.count("Action") == 1
        assert f"Action {described}" in text
    else:
        # A preview is read-only: it shows no action, and its subtitle, too
        # wide for 45 columns, says what it spares.
        assert "Action" not in output
        subtitle = "nothing will be deleted or edited" in rendered(report)
        assert subtitle == (action != "delete")
    redacts = apply and action != "delete"
    assert ("Marker" in output) == redacts
    assert ("Warning" in output) == redacts
    assert (REDACTION_TEXT in text) == redacts
    assert (REDACTION_WARNING in text) == redacts
    assert MESSAGE_TEXT not in output
    assert "# Channels" in output
    assert report.model_dump(mode="json")["action"] == action


@pytest.mark.parametrize(
    ("subject", "title", "warning", "described"),
    [
        (
            "files",
            "Deletion plan",
            "⚠ Permanent deletion · review this scope",
            subject_named("files").words(None).summary,
        ),
        (
            "reactions",
            "Removal plan",
            "⚠ Reaction removal · messages stay · review this scope",
            "Remove your reactions only; the messages themselves are not changed",
        ),
    ],
)
def test_file_and_reaction_plans_state_their_own_policy_without_redaction(
    subject, title, warning, described
):
    text = unwrapped(rendered(subject_report(subject, apply=True)))
    assert title in text
    assert warning in text
    assert f"Action {described}" in text
    assert "Marker" not in text
    assert "redact" not in text.lower()
    assert "action" not in subject_report(subject).model_dump(mode="json")


@pytest.mark.parametrize(("action", "described"), POLICIES)
def test_a_result_does_not_repeat_plan_context_or_policy(action, described):
    report = finished(
        message_report(apply=True, verbose=True, action=action),
        CleanupResult(eligible=1, redacted=1)
        if "redact" in action
        else CleanupResult(eligible=1, deleted=1),
    )
    output = rendered(report, verbose=True)
    assert "Cleanup result" in output
    assert "Processed 1 of 1 eligible" in output
    for label in (
        "Workspace",
        "User",
        "Configuration",
        "Dates",
        "Scope",
        "Action",
        "Marker",
        "Warning",
        "# Channels",
        "✉ Messages",
        described,
        "Redaction edits content",
        REDACTION_TEXT,
        MESSAGE_TEXT,
    ):
        assert label not in output


@pytest.mark.parametrize("width", [80, 140])
def test_redact_only_policy_warns_about_edits_without_claiming_deletion(width):
    output = rendered(message_report(apply=True, action="redact"), width=width)
    text = unwrapped(output)
    # The redact case of the policy test checks the marker and the warning.
    assert "Redaction plan" in text
    assert "⚠ Content redaction only · no deletion · review this scope" in text
    assert "Permanent deletion" not in text
    assert "Delete; redact" not in text
