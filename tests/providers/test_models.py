from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from scorch.providers.models import (
    Channel,
    File,
    Identity,
    Ineligibility,
    Message,
    Reaction,
)
from tests.support.items import file


@pytest.mark.parametrize(
    ("other", "same"),
    [
        (Identity(user_id="U1", workspace_id="T1", user="a", workspace="b"), True),
        (Identity(user_id="U2", workspace_id="T1"), False),
        (Identity(user_id="U1", workspace_id="T2"), False),
    ],
    ids=["labels-differ", "other-user", "other-workspace"],
)
def test_an_account_is_its_user_and_workspace_ids(other, same):
    identity = Identity(user_id="U1", workspace_id="T1")
    assert identity.same_account(other) is same
    assert other.same_account(identity) is same


NOON = datetime(2026, 1, 2, 12, tzinfo=timezone(timedelta(hours=2)))
RECORDS = {
    Identity: {"user_id": "U1", "workspace_id": "T1"},
    Channel: {"id": "C1", "name": "general"},
    Message: {
        "id": "1.0",
        "channel_id": "C1",
        "author_id": "U1",
        "created_at": NOON,
        "deletable": True,
    },
    File: {
        "id": "F1",
        "owner_id": "U1",
        "created_at": NOON,
        "channel_ids": (),
        "deletable": True,
    },
    Reaction: {
        "channel_id": "C1",
        "message_id": "1.0",
        "user_id": "U1",
        "emoji_id": "wave",
        "name": "wave",
        "created_at": NOON,
    },
}
ID_FIELDS = [
    (model, field)
    for model, fields in RECORDS.items()
    for field in fields
    if field == "id" or field.endswith("_id")
]


def test_every_declared_identifier_field_is_exercised():
    # A new ID field must join RECORDS, where the test below checks its type.
    declared = {
        (model, name)
        for model in RECORDS
        for name in model.model_fields
        if name == "id" or name.endswith("_id")
    }
    assert declared == set(ID_FIELDS)


@pytest.mark.parametrize(("model", "field"), ID_FIELDS)
@pytest.mark.parametrize("value", ["", "  ", "C\x00", "C\x7f", "C\n"])
def test_identifiers_must_be_nonempty_without_controls(model, field, value):
    with pytest.raises(ValidationError, match="Identifiers must be nonempty"):
        model.model_validate(RECORDS[model] | {field: value})


@pytest.mark.parametrize("value", ["", " ", "C\x07"])
def test_file_share_ids_follow_the_identifier_rule(value):
    with pytest.raises(ValidationError, match="Identifiers must be nonempty"):
        File.model_validate(RECORDS[File] | {"channel_ids": ("C1", value)})


@pytest.mark.parametrize("model", [Message, File, Reaction])
def test_only_an_item_that_is_not_deletable_has_a_reason(model):
    reason = Ineligibility(code="archived", message="in an archived channel")
    assert (
        model.model_validate(
            RECORDS[model] | {"deletable": False, "ineligible_reason": reason}
        ).ineligible_reason
        == reason
    )
    with pytest.raises(ValidationError, match="Only an item that is not deletable"):
        model.model_validate(RECORDS[model] | {"ineligible_reason": reason})


def test_a_reaction_is_deletable_unless_its_provider_marks_it():
    assert Reaction.model_validate(RECORDS[Reaction]).deletable is True


def test_file_share_ids_are_deduplicated_in_order():
    file = File.model_validate(RECORDS[File] | {"channel_ids": ("C2", "C1", "C2")})
    assert file.channel_ids == ("C2", "C1")


@pytest.mark.parametrize("model", [Message, File, Reaction])
def test_timestamps_are_normalized_to_utc(model):
    record = model.model_validate(RECORDS[model])
    assert record.created_at == NOON
    assert record.created_at.tzinfo is UTC


@pytest.mark.parametrize("value", ["C\x9b", "C\x85"])
def test_identifiers_refuse_c1_controls_too(value):
    # C1 controls steer some terminals as their escaped C0 forms do.
    with pytest.raises(ValidationError, match="Identifiers must be nonempty"):
        Channel.model_validate(RECORDS[Channel] | {"id": value})


class _Instant(datetime):
    pass


@pytest.mark.parametrize("model", [Message, File, Reaction])
def test_timestamps_take_only_plain_datetimes(model):
    # A subclass can redefine the comparisons date limits rely on.
    instant = _Instant(2026, 1, 2, 12, tzinfo=UTC)
    with pytest.raises(ValidationError, match="Timestamps must be datetimes"):
        model.model_validate(RECORDS[model] | {"created_at": instant})


@pytest.mark.parametrize(
    ("model", "field"),
    [(Message, "text"), (Reaction, "text"), (File, "name")],
)
def test_content_stays_out_of_a_records_repr(model, field):
    record = model.model_validate(RECORDS[model] | {field: "PRIVATE_CONTENT"})
    assert "PRIVATE_CONTENT" not in repr(record)
    assert getattr(record, field) == "PRIVATE_CONTENT"


PLANNED = file("F1", "C1", "C2", hidden_shares=1, unsent_shares=1, unsent_to=("C4",))


@pytest.mark.parametrize(
    ("current", "changed"),
    [
        (PLANNED, False),
        (file("F1", "C1", hidden_shares=1, unsent_shares=1, unsent_to=("C4",)), False),
        (file("F1", "C1", "C2", unsent_shares=1, unsent_to=("C4",)), False),
        (file("F1", "C1", "C2", hidden_shares=1), False),
        (file("F1", "C1", "C2", hidden_shares=1, unsent_shares=1), False),
        (
            file("F1", "C1", "C2", "C3", hidden_shares=1, unsent_shares=1),
            True,
        ),
        (file("F1", "C1", "C2", hidden_shares=2, unsent_shares=1), True),
        (
            file("F1", "C1", "C2", hidden_shares=1, unsent_shares=1, deletable=False),
            True,
        ),
        (file("F1", "C1", "C2", hidden_shares=1, unsent_shares=2), True),
        (
            file("F1", "C1", "C2", hidden_shares=1, unsent_shares=1, unsent_to=("C5",)),
            True,
        ),
    ],
    ids=[
        "same",
        "fewer-shares",
        "fewer-hidden-shares",
        "fewer-unsent-shares",
        "unsent-to-nowhere-known",
        "new-share",
        "more-hidden-shares",
        "no-longer-deletable",
        "more-unsent-shares",
        "unsent-to-elsewhere",
    ],
)
def test_a_file_read_again_changed_when_its_deletion_reaches_further(current, changed):
    assert current.changed_since(PLANNED) is changed


@pytest.mark.parametrize(
    ("current", "beyond"),
    [(file("F1", "C1"), False), (file("F1", "C1", unsent_shares=1), True)],
    ids=["selected-only", "also-unsent"],
)
def test_a_share_in_an_unsent_message_is_beyond_any_channels(current, beyond):
    assert current.shared_beyond(frozenset({"C1"})) is beyond


@pytest.mark.parametrize(
    ("current", "kept"),
    [
        (file("F1", "C1", "C2"), False),
        (file("F1", "C1", "C3"), True),
        (file("F1", "C1", unsent_shares=1), False),
        (file("F1", "C1", unsent_shares=1, unsent_to=("C2",)), False),
        (file("F1", "C1", unsent_shares=1, unsent_to=("C3",)), True),
    ],
    ids=["shared", "shared-there", "unsent", "unsent-elsewhere", "unsent-there"],
)
def test_a_protected_channel_keeps_a_file_shared_or_to_be_sent_there(current, kept):
    assert current.kept_by(frozenset({"C3"})) is kept


def test_unsent_shares_go_to_no_more_conversations_than_they_count():
    with pytest.raises(ValidationError, match="no more conversations"):
        file("F1", "C1", unsent_shares=1, unsent_to=("C2", "C3"))


def test_hidden_shares_a_plan_could_not_count_are_more_than_it_counted():
    assert file("F1", "C1", hidden_shares=1).changed_since(file("F1", "C1"))


@pytest.mark.parametrize(
    ("files_scope", "listed"),
    [
        ("channels", {"selected"}),
        ("orphaned", {"orphaned", "hidden-only"}),
        ("channels_and_orphaned", {"selected", "orphaned", "hidden-only"}),
    ],
)
def test_a_listing_returns_the_files_its_scope_covers(files_scope, listed):
    files = {
        "selected": file("F1", "C2", "C9"),
        "elsewhere": file("F2", "C9"),
        "orphaned": file("F3"),
        "hidden-only": file("F4", hidden_shares=2),
        # In an unsent message only: never orphaned.
        "unsent-only": file("F5", unsent_shares=1),
    }
    assert {
        name
        for name, candidate in files.items()
        if candidate.in_listing(files_scope, frozenset({"C1", "C2"}))
    } == listed
