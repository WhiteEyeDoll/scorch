"""A run's result: outcome counts, failure codes, and what may have changed."""

import pytest

from scorch.cleanup import CleanupResult, MessageAction
from scorch.providers.models import SubjectName
from tests.support.reports import (
    failure,
    failure_reasons,
    finished,
    rendered,
    subject_report,
    table_rows,
    timed,
    unwrapped,
)
from tests.support.secrets import MESSAGE_TEXT

SUBJECTS: tuple[SubjectName, ...] = ("messages", "files", "reactions")


def run(
    subject: SubjectName, result: CleanupResult, *, interrupted: bool = False
) -> str:
    """The result view of a run of ``result.eligible`` planted items."""
    report = subject_report(
        subject,
        count=result.eligible,
        apply=True,
        verbose=True,
        action="delete_or_redact" if result.redacted else "delete",
    )
    return rendered(
        finished(report, result, interrupted=interrupted),
        verbose=True,
    )


def quiet_run(
    subject: SubjectName,
    result: CleanupResult,
    *,
    interrupted: bool = False,
    action: MessageAction = "delete",
) -> str:
    """The result view without ``--verbose``."""
    report = finished(
        subject_report(subject, count=result.eligible, apply=True, action=action),
        result,
        interrupted=interrupted,
    )
    return rendered(report)


@pytest.mark.parametrize("subject", SUBJECTS)
@pytest.mark.parametrize("verbose", [False, True])
def test_counts_always_render_but_failure_details_require_verbose(subject, verbose):
    result = CleanupResult(
        eligible=1, failed=1, failures=(failure(subject, code="request_failed"),)
    )
    output = run(subject, result) if verbose else quiet_run(subject, result)
    assert "Cleanup result" in output
    assert "Processed 1 of 1 eligible" in output
    assert "Already gone 0 · Failed 1" in output
    # Deletion alone never redacts, so a zero redaction count is left out.
    assert "Redacted" not in output
    assert failure_reasons(output) == ["1 request_failed"]
    assert (table_rows(output, "Why they failed") != []) == verbose
    assert MESSAGE_TEXT not in output
    assert "general" not in output


def test_result_summary_and_failure_table_are_separated_from_other_stages():
    result = CleanupResult(eligible=1, failed=1, failures=(failure("messages"),))
    lines = run("messages", result).splitlines()
    assert lines[0] == ""
    assert "Cleanup result" in lines[1]
    assert lines[2] == ""
    assert lines[3] == "Deleted 0 · Already gone 0 · Failed 1"
    assert lines[4] == "Processed 1 of 1 eligible"
    starts = [index for index, line in enumerate(lines) if line.startswith("╭")]
    assert len(starts) == 1
    assert lines[starts[0] - 1] == ""
    assert lines[starts[0] - 2].strip() == "1 denied"
    assert lines[starts[0] - 3] == "Why they failed:"


def test_failure_codes_are_aggregated_without_item_details():
    codes = ("invalid_update_response", "request_failed", "invalid_update_response")
    result = CleanupResult(
        eligible=8,
        failed=3,
        failures=tuple(
            failure("messages", index, code=code) for index, code in enumerate(codes)
        ),
    )
    output = quiet_run("messages", result)
    assert failure_reasons(output) == [
        "2 invalid_update_response",
        "1 request_failed",
    ]
    assert "0.0" not in output
    assert "general" not in output


def test_failures_are_explained_by_reason_most_frequent_first():
    failures = (
        failure("messages", 0, code="message_too_old", reason="The time limit passed"),
        failure("messages", 1, code="request_failed", uncertain=True),
        failure("messages", 2, code="message_too_old", reason="The time limit passed"),
        failure("messages", 3, code="refused", reason="[red]Literal[/red] words"),
    )
    result = CleanupResult(eligible=4, failed=4, failures=failures)
    output = quiet_run("messages", result)
    assert failure_reasons(output) == [
        "2 The time limit passed (message_too_old)",
        "1 [red]Literal[/red] words (refused)",
        "1 request_failed",
    ]


@pytest.mark.parametrize(
    "code", ["PRIVATE_MESSAGE_BODY\n", "[red]private[/red]", "private\x1b[2J"]
)
def test_human_failure_summary_does_not_render_malformed_codes(code):
    result = CleanupResult(
        eligible=1, failed=1, failures=(failure("messages", code=code),)
    )
    output = run("messages", result)
    assert failure_reasons(output) == ["1 unknown_error"]
    assert code not in output
    assert "private" not in output.lower()
    assert "\x1b" not in output


@pytest.mark.parametrize(
    ("codes", "expected"),
    [
        (["interrupted"], "1 failed request has an unknown outcome"),
        (
            ["interrupted", "request_failed"],
            "2 failed requests have an unknown outcome",
        ),
    ],
)
def test_uncertain_failures_are_flagged_as_unknown_outcomes(codes, expected):
    result = CleanupResult(
        eligible=5,
        deleted=2,
        failed=len(codes),
        failures=tuple(
            failure("messages", index, code=code, uncertain=True)
            for index, code in enumerate(codes)
        ),
    )
    output = unwrapped(quiet_run("messages", result, interrupted=True))
    assert expected in output
    assert "may already have been deleted" in output
    assert "0.0" not in output
    assert MESSAGE_TEXT not in output


@pytest.mark.parametrize("eligible", [2, 3], ids=["complete", "stopped"])
def test_definite_failures_carry_no_unknown_outcome_warning(eligible):
    result = CleanupResult(
        eligible=eligible,
        deleted=1,
        failed=1,
        failures=(failure("messages", code="cant_delete_message"),),
    )
    output = unwrapped(quiet_run("messages", result))
    assert "Why they failed: 1 cant_delete_message" in output
    assert "unknown outcome" not in output
    assert "uncertain" not in result.model_dump(mode="json")["failures"][0]


@pytest.mark.parametrize("width", [40, 80, 140])
@pytest.mark.parametrize(
    ("eligible", "deleted", "redacted", "gone", "failed"),
    [
        (0, 0, 0, 0, 0),
        (10, 2, 1, 1, 1),
        (2048, 2000, 25, 20, 3),
    ],
)
def test_result_summary_preserves_counts_and_reports_unattempted_messages(
    *, width, eligible, deleted, redacted, gone, failed
):
    result = CleanupResult(
        eligible=eligible,
        deleted=deleted,
        redacted=redacted,
        already_gone=gone,
        failed=failed,
        failures=tuple(failure("messages", index) for index in range(failed)),
    )
    processed = deleted + redacted + gone + failed
    # The fallback action counts both changes, so every counter is shown.
    report = finished(
        subject_report(
            "messages", count=eligible, apply=True, action="delete_or_redact"
        ),
        result,
    )
    output = unwrapped(rendered(report, width=width))
    assert (
        f"Deleted {deleted:,} · Redacted {redacted:,} · Already gone {gone:,} · "
        f"Failed {failed:,}"
    ) in output
    assert f"Processed {processed:,} of {eligible:,} eligible" in output
    assert ("not attempted" in output) == (processed < eligible)
    if processed < eligible:
        assert f"{eligible - processed:,} not attempted" in output
    assert "╭" not in output


@pytest.mark.parametrize(
    ("subject", "label"),
    [("messages", "Deleted"), ("files", "Deleted"), ("reactions", "Removed")],
)
def test_summaries_label_their_own_changes_and_omit_impossible_redactions(
    subject, label
):
    result = CleanupResult(eligible=3, deleted=2, already_gone=1)
    output = quiet_run(subject, result)
    assert f"{label} 2 · Already gone 1 · Failed 0" in output
    assert "Redacted" not in output


@pytest.mark.parametrize(
    ("subject", "action", "changed", "outcome"),
    [
        (
            "messages",
            "delete",
            "deleted a message",
            "the message may already have been deleted",
        ),
        (
            "messages",
            "redact",
            "redacted a message",
            "the message may already have been redacted",
        ),
        (
            "messages",
            "delete_or_redact",
            "changed a message",
            "the message may already have been deleted or redacted",
        ),
        (
            "files",
            "delete",
            "changed a file",
            "the file may already have been deleted or taken out of a channel",
        ),
        (
            "reactions",
            "delete",
            "removed a reaction",
            "the reaction may already have been removed",
        ),
    ],
)
@pytest.mark.parametrize(
    ("interrupted", "heading"),
    [
        (False, "Cleanup stopped early (known partial counts)"),
        (True, "Cleanup interrupted (known partial counts)"),
    ],
)
def test_stop_warnings_name_their_own_subject_and_action(
    *, subject, action, changed, outcome, interrupted, heading
):
    result = CleanupResult(
        eligible=3,
        deleted=1,
        failed=1,
        failures=(failure(subject, 1, code="interrupted", uncertain=True),),
    )
    report = finished(
        subject_report(subject, count=3, apply=True, action=action),
        result,
        interrupted=interrupted,
    )
    output = unwrapped(rendered(timed(report, 1.5)))
    assert heading in output
    assert f"Remaining {subject} were not attempted" in output
    assert f"may already have {changed}; there is no rollback." in output
    assert f"{outcome}. Preview again before retrying." in output
    # The time taken comes after every warning.
    assert output.index("there is no rollback") < output.index("Time taken")
    if subject != "messages":
        assert "message" not in output
        assert "redact" not in output


@pytest.mark.parametrize("subject", SUBJECTS)
@pytest.mark.parametrize(
    ("uncertain", "outcomes"),
    [
        ([False, True], ["failed", "unknown"]),
        ([True, False], ["unknown", "failed"]),
        ([True], ["unknown"]),
        ([False, False], None),
    ],
    ids=["certain-first", "uncertain-first", "uncertain-only", "all-certain"],
)
def test_the_verbose_failure_table_marks_unknown_outcomes_in_any_order(
    subject, uncertain, outcomes
):
    result = CleanupResult(
        eligible=len(uncertain),
        failed=len(uncertain),
        failures=tuple(
            failure(subject, index, uncertain=flag)
            for index, flag in enumerate(uncertain)
        ),
    )
    rows = table_rows(run(subject, result), "Why they failed")
    header, body = rows[0], rows[1:]
    assert header[-1] == ("code" if outcomes is None else "outcome")
    assert "kind" not in header
    if outcomes is not None:
        assert [row[-1] for row in body] == outcomes


@pytest.mark.parametrize("subject", SUBJECTS)
@pytest.mark.parametrize("reasoned_first", [True, False])
def test_a_verbose_failure_table_keeps_the_reason_column_whatever_comes_first(
    subject, reasoned_first
):
    reasoned = failure(subject, 0, code="refused", reason="The time limit passed")
    bare = failure(subject, 1, code="interrupted", uncertain=True)
    failures = (reasoned, bare) if reasoned_first else (bare, reasoned)
    result = CleanupResult(eligible=2, failed=2, failures=failures)
    rows = table_rows(run(subject, result), "Why they failed")
    header, body = rows[0], rows[1:]
    assert header[-3:] == ["code", "reason", "outcome"]
    assert sorted(row[-2] for row in body) == ["", "The time limit passed"]
    assert all(len(row) == len(header) for row in body)
