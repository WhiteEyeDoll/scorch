"""The report models are the JSON contract's field list and omission rules."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from scorch.cleanup import CleanupResult, MessageFailure
from scorch.cli.commands.cleanup.execution import RunState
from scorch.cli.config import WorkspaceConfig, WorkspaceSelection
from scorch.cli.reports import (
    ChannelEntry,
    CleanupReport,
    CodedMessage,
    CredentialsEntry,
    ErrorDocument,
    MessageEntry,
    PinEntry,
    PinReport,
    RenamedEntry,
    SetupReport,
    pin_report,
)
from tests.support.fake import FAKE
from tests.support.items import ME
from tests.support.secrets import MESSAGE_TEXT

SELECTION = WorkspaceSelection(
    provider=FAKE,
    workspace="work",
    settings=WorkspaceConfig(include=("room/general",)),
    timeout=30.0,
)


def minimal() -> CleanupReport:
    return CleanupReport(
        mode="preview",
        subject="messages",
        provider=FAKE,
        identity=ME,
        channels=(ChannelEntry(id="C1", name="general", count=0),),
        eligible=0,
    )


def test_a_rejected_report_value_never_echoes_message_text():
    with pytest.raises(ValidationError) as report_error:
        MessageEntry(
            channel_id="C1",
            message_id="1.0",
            created_at=datetime(2024, 1, 1, tzinfo=UTC),
            text=MESSAGE_TEXT.encode(),  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(ValidationError) as result_error:
        CleanupResult(eligible=MESSAGE_TEXT)  # ty: ignore[invalid-argument-type]
    for caught in (report_error, result_error):
        assert MESSAGE_TEXT not in str(caught.value)


def stopped_run() -> CleanupReport:
    """A redaction run, given its fields out of the contract's order."""
    return CleanupReport(
        duration_seconds=1.5,
        error=CodedMessage(code="connection_close_failed", message="m"),
        interrupted=True,
        stopped=True,
        result=CleanupResult(
            eligible=3,
            redacted=1,
            failed=1,
            failures=(
                MessageFailure(
                    channel_id="C1", message_id="2.0", code="denied", reason="No"
                ),
            ),
        ),
        messages=(
            MessageEntry(
                channel_id="C1",
                message_id="1.0",
                created_at=datetime(2025, 6, 1, tzinfo=UTC),
                text="body",
            ),
        ),
        history_limited=True,
        stale_candidates=1,
        ineligible=1,
        oldest=datetime(2025, 6, 1, tzinfo=UTC),
        newest=datetime(2025, 6, 1, tzinfo=UTC),
        eligible=1,
        renamed=(
            RenamedEntry(list="include", reference="old", id="C1", name="general"),
        ),
        pinned_by={"C1": "old"},
        channels=(
            ChannelEntry(
                count=1, pinned_as="old", kind="public", name="general", id="C1"
            ),
        ),
        cap=5,
        action="redact",
        end=datetime(2026, 1, 1, tzinfo=UTC),
        start=datetime(2025, 1, 2, tzinfo=UTC),
        older_than="30d",
        exclude=("protected",),
        include=("old",),
        identity=ME,
        workspace="work",
        provider=FAKE,
        subject="messages",
        mode="apply",
    )


def test_document_keys_follow_the_contract_order_whatever_the_fill_order():
    report = stopped_run()
    document = report.model_dump(mode="json")
    assert list(document) == [
        "version",
        "mode",
        "subject",
        "provider",
        "identity",
        "start",
        "end",
        "older_than",
        "action",
        "cap",
        "channels",
        "renamed",
        "eligible",
        "oldest",
        "newest",
        "ineligible",
        "stale_candidates",
        "history_limited",
        "messages",
        "result",
        "stopped",
        "interrupted",
        "error",
        "duration_seconds",
    ]
    assert list(document["channels"][0]) == ["id", "kind", "count"]
    # The result adds the items never attempted, and names each failure's
    # kind first.
    assert list(document["result"]) == [
        "eligible",
        "deleted",
        "redacted",
        "already_gone",
        "failed",
        "unattempted",
        "failures",
    ]
    assert document["result"]["unattempted"] == 1
    assert list(document["result"]["failures"][0]) == [
        "kind",
        "code",
        "reason",
        "channel_id",
        "message_id",
    ]
    # What the CLI prints is JSON; a consumer reads it back into the same
    # document. Message text is table-only, so it does not come back.
    read = CleanupReport.model_validate_json(report.model_dump_json())
    assert read.model_dump(mode="json") == document


def test_setup_documents_omit_their_optional_fields_until_set():
    # tests/cli/test_config_show.py checks a whole document without them.
    signed_in = SetupReport(
        provider=FAKE,
        workspace="work",
        status="authenticated",
        credential_store="auto",
        exclude=("protected",),
        directory=Path("/config/scorch"),
        credentials=CredentialsEntry(location=None),
        identity=ME,
        warning=CodedMessage(code="credentials_unavailable", message="m"),
    )
    document = signed_in.model_dump(mode="json")
    assert list(document) == [
        "version",
        "provider",
        "workspace",
        "status",
        "exclude",
        "credential_store",
        "directory",
        "credentials",
        "identity",
        "warning",
    ]
    # Not signed in is a known location, reported as null.
    assert document["credentials"] == {"location": None}
    keychain = CredentialsEntry(location="keychain", keychain="Keychain")
    assert keychain.model_dump(mode="json") == {
        "location": "keychain",
        "keychain": "Keychain",
    }


def test_a_pin_document_without_renamed_entries_omits_the_list():
    dynamic = PinEntry(
        list="include", reference="set:public_channels", result="dynamic"
    )
    current = PinEntry(
        list="include", reference="general", id="C1", name="general", result="pinned"
    )
    document = pin_report(
        SELECTION, ME, (dynamic, current), status="previewed"
    ).model_dump(mode="json")
    assert "renamed" not in document
    # tests/cli/pin/test_pin.py checks each entry's fields, and the renamed
    # entries a document lists, in the JSON report.
    assert [pin["reference"] for pin in document["pins"]] == [
        "set:public_channels",
        "general",
    ]


def test_outcomes_reach_the_report_only_once_a_run_records_them():
    state = RunState()
    state.report = minimal()
    # A teardown failure before any outcome has nothing to mark.
    state.mark_teardown_failed()
    assert state.recorded() is None
    assert not state.report.stopped
    state.record(CleanupResult(eligible=0))
    assert state.recorded() is state.report
    state.mark_teardown_failed()
    report = state.report_of_run()
    # Every item was reached, so the run did not stop early.
    assert not report.stopped
    assert report.error is not None
    assert report.error.code == "connection_close_failed"
    assert report.result == CleanupResult(eligible=0)


@pytest.mark.parametrize("unattempted", [0, 2, -1, "1", True, 1.0])
def test_a_read_back_result_must_agree_with_its_unattempted_count(unattempted):
    document = stopped_run().model_dump(mode="json")
    document["result"]["unattempted"] = unattempted
    with pytest.raises(ValidationError, match="unattempted count"):
        CleanupReport.model_validate_json(json.dumps(document))


def test_a_result_reads_back_with_or_without_its_unattempted_count():
    report = stopped_run()
    assert report.result is not None
    document = report.model_dump(mode="json")
    assert document["result"]["unattempted"] == report.result.unattempted
    read = CleanupReport.model_validate_json(json.dumps(document))
    assert read.result == report.result
    del document["result"]["unattempted"]
    assert CleanupReport.model_validate_json(json.dumps(document)).result == read.result


@pytest.mark.parametrize(
    "change",
    [
        {"version": 0},
        {"version": 2},
        {"version": "1"},
        {"version": None},
        # A misspelled field is refused, never silently dropped.
        {"stoped": True},  # codespell:ignore stoped
        {"eligible": "1"},
    ],
    ids=["version-0", "version-2", "version-text", "no-version", "unknown", "lax"],
)
def test_every_document_starts_with_its_version_and_refuses_any_other_shape(change):
    document = minimal().model_dump()
    assert next(iter(document)) == "version"
    assert document["version"] == 1
    # The document as it stands is valid, so only the change is refused.
    CleanupReport.model_validate(document)
    with pytest.raises(ValidationError) as caught:
        CleanupReport.model_validate(document | change)
    assert [error["loc"] for error in caught.value.errors()] == [tuple(change)]
    for model in (SetupReport, PinReport, ErrorDocument):
        assert model.model_fields["version"].default == 1
