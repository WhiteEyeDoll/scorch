"""The shared rules of Slack payload models: strict types and safe refusals."""

import pytest
from pydantic import MISSING, StrictStr, TypeAdapter, ValidationError

from scorch.errors import ProviderError
from scorch.models import Array
from scorch.providers.slack.errors import AdapterCode
from scorch.providers.slack.payloads import (
    Count,
    SlackPayload,
    SlackTimestamp,
    TeamId,
    parse,
)
from tests.support.slack import TOKEN


@pytest.mark.parametrize(
    "value", [None, 1, "", "W123", "t123", "T123\n", "T123 ", "T-1", TOKEN]
)
def test_invalid_team_ids(value):
    with pytest.raises(ValidationError):
        TypeAdapter(TeamId).validate_python(value)


@pytest.mark.parametrize("value", ["T123", "T0ABC9"])
def test_valid_team_ids(value):
    assert TypeAdapter(TeamId).validate_python(value) == value


@pytest.mark.parametrize("value", [True, False, 1.0, -1, "1", None])
def test_counts_are_non_negative_integers_never_booleans(value):
    with pytest.raises(ValidationError):
        TypeAdapter(Count).validate_python(value)


@pytest.mark.parametrize("value", ["1700000000.000100", "1.0", "0001.5"])
def test_timestamps_keep_the_exact_string_slack_sent(value):
    assert TypeAdapter(SlackTimestamp).validate_python(value) == value


@pytest.mark.parametrize("value", [("a",), None, {"a": 1}, "a", [1]])
def test_arrays_accept_only_json_arrays_of_their_type(value):
    with pytest.raises(ValidationError):
        TypeAdapter(Array[StrictStr]).validate_python(value)


class _Probe(SlackPayload):
    first: Count
    second: StrictStr | MISSING = MISSING
    rows: Array[StrictStr] = ()


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (None, "invalid_response"),
        ({}, "invalid_pagination"),
        ({"first": True}, "invalid_pagination"),
        # The first failing field in declaration order decides.
        ({"first": TOKEN, "second": None}, "invalid_pagination"),
        ({"first": 1, "second": None}, "invalid_response"),
        ({"first": 1, "rows": TOKEN}, "invalid_message_list"),
        ({"first": 1, "rows": ["a", 1]}, "invalid_message"),
    ],
)
def test_parse_refuses_with_the_first_failing_fields_code_and_no_input(data, code):
    codes: dict[str, AdapterCode] = {
        "first": "invalid_pagination",
        "rows": "invalid_message_list",
        "rows.*": "invalid_message",
    }
    with pytest.raises(ProviderError) as caught:
        parse(_Probe, data, "invalid_response", codes=codes)
    assert caught.value.code == code
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    assert TOKEN not in str(caught.value)


def test_unread_fields_are_ignored_and_absent_stays_apart_from_null():
    parsed = parse(_Probe, {"first": 0, "extra": TOKEN}, "invalid_response")
    assert parsed.second is MISSING
    assert "extra" not in parsed.model_dump()
