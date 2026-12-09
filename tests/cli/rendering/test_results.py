"""A run's result: outcome counts, failure codes, and what may have changed."""

import pytest

from scorch.cleanup import CleanupResult, FileShareFailure, MessageAction
from scorch.providers.models import SubjectName
from tests.support.reports import (
    failure,
    failure_reasons,
    failure_table,
    finished,
    rendered,
    subject_report,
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
    assert "✗ Finished with failures" in output
    assert "Failed 1 · of 1 eligible" in output
    assert failure_reasons(output) == ["1 request_failed"]
    assert (failure_table(output) != []) == verbose
    assert MESSAGE_TEXT not in output
    assert "general" not in output


@pytest.mark.parametrize("share_first", [True, False])
def test_a_file_runs_failed_files_and_shares_share_one_set_of_columns(share_first):
    share = FileShareFailure(
        file_id="F1", channel_id="C1", message_id="1.0", code="denied"
    )
    failures = (share, failure("files")) if share_first else (failure("files"), share)
    result = CleanupResult(eligible=2, failed=2, failures=failures)
    header, *rows = failure_table(run("files", result))
    assert header == ["Channel ID", "Message ID", "File ID", "Code"]
    # Each row stays under its own columns, empty where its kind has none.
    by_file = {row[2]: row for row in rows}
    assert by_file["F1"] == ["C1", "1.0", "F1", "denied"]
    assert by_file["F0"] == ["", "", "F0", "denied"]


def test_result_summary_and_failure_table_are_separated_from_other_stages():
    result = CleanupResult(eligible=1, failed=1, failures=(failure("messages"),))
    lines = run("messages", result).splitlines()
    assert lines[0] == ""
    assert lines[1].startswith("╭─ ✗ Finished with failures ")
    starts = [index for index, line in enumerate(lines) if line.startswith("╭")]
    ends = [index for index, line in enumerate(lines) if line.startswith("╰")]
    # The result panel, then the failure table after one blank line.
    assert starts == [1, ends[0] + 2]
    assert lines[ends[0] + 1] == ""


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
    assert output.count("unknown outcome") == 1
    assert output.count("may already have been deleted") == 1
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
def test_result_summary_shows_each_nonzero_count_once_and_leaves_out_zeros(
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
    counts = {
        "Deleted": deleted,
        "Redacted": redacted,
        "Already gone": gone,
        "Failed": failed,
        "Not attempted": eligible - processed,
    }
    shown = [f"{label} {count:,}" for label, count in counts.items() if count]
    assert " · ".join([*shown, f"of {eligible:,} eligible"]) in output
    # A count of zero is left out, and not attempted is said once.
    for label, count in counts.items():
        assert (label in output) == bool(count)
    assert output.lower().count("not attempted") == (processed < eligible)


@pytest.mark.parametrize(
    ("subject", "label"),
    [("messages", "Deleted"), ("files", "Deleted"), ("reactions", "Removed")],
)
def test_summaries_label_their_own_changes_and_omit_impossible_redactions(
    subject, label
):
    result = CleanupResult(eligible=3, deleted=2, already_gone=1)
    output = quiet_run(subject, result)
    assert f"{label} 2 · Already gone 1 · of 3 eligible" in output
    assert "Redacted" not in output
    assert "Failed" not in output


@pytest.mark.parametrize(
    ("subject", "action", "outcome"),
    [
        ("messages", "delete", "the message may already have been deleted"),
        ("messages", "redact", "the message may already have been redacted"),
        (
            "messages",
            "delete_or_redact",
            "the message may already have been deleted or redacted",
        ),
        (
            "files",
            "delete",
            "the file may already have been deleted or taken out of a channel",
        ),
        ("reactions", "delete", "the reaction may already have been removed"),
    ],
)
@pytest.mark.parametrize(
    ("interrupted", "title"),
    [
        (False, "⚠ Stopped before finishing"),
        (True, "⚠ Interrupted before finishing"),
    ],
)
def test_stop_warnings_name_their_own_subject_and_action(
    *, subject, action, outcome, interrupted, title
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
    assert title in output
    # The warning names the one reason, so no breakdown repeats it.
    assert (
        f"1 failed request has an unknown outcome (interrupted): {outcome}. "
        "Nothing was rolled back. Preview again before retrying."
    ) in output
    assert "Why they failed" not in output
    # The time taken is the panel's bottom edge, after every warning.
    assert output.index("Preview again") < output.index("Time taken: 1.50 seconds")
    if subject != "messages":
        assert "message" not in output
        assert "redact" not in output


@pytest.mark.parametrize(
    ("failures", "reasons"),
    [
        ((failure("messages", code="interrupted", uncertain=True),), []),
        (
            (failure("messages", code="denied"),),
            ["1 denied"],
        ),
        (
            (
                failure("messages", 0, code="denied"),
                failure("messages", 1, code="interrupted", uncertain=True),
            ),
            ["1 denied", "1 interrupted"],
        ),
    ],
    ids=["one-unknown-outcome", "one-refusal", "two-reasons"],
)
def test_why_they_failed_is_shown_unless_the_warning_already_says(failures, reasons):
    result = CleanupResult(eligible=3, failed=len(failures), failures=failures)
    output = quiet_run("messages", result, interrupted=True)
    assert failure_reasons(output) == reasons
    # The reason is said once: in the breakdown, or else in the warning.
    assert unwrapped(output).count("interrupted") == any(
        failure.uncertain for failure in failures
    )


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
    rows = failure_table(run(subject, result))
    header, body = rows[0], rows[1:]
    assert header[-1] == ("Code" if outcomes is None else "Outcome")
    assert "Kind" not in header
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
    rows = failure_table(run(subject, result))
    header, body = rows[0], rows[1:]
    assert header[-3:] == ["Code", "Reason", "Outcome"]
    assert sorted(row[-2] for row in body) == ["", "The time limit passed"]
    assert all(len(row) == len(header) for row in body)
