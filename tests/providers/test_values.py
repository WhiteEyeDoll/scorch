import math

import pytest

from scorch.errors import RefusedInputError
from scorch.providers.values import (
    REDACTION_TEXT,
    RefusedReferenceError,
    channel_references,
    credential_text,
    optional_credential_text,
    shown_reference,
    validate_timeout,
)


def test_redaction_marker_attributes_the_edit_to_the_author():
    assert REDACTION_TEXT == "Message content redacted by its author using Scorch."


@pytest.mark.parametrize(
    "value", [True, False, None, "1", 0, -1, 0.0, math.nan, math.inf, -math.inf, [1]]
)
def test_invalid_timeouts_share_one_message(value):
    with pytest.raises(ValueError, match=r"Timeout must be a finite positive number\."):
        validate_timeout(value)
    with pytest.raises(ValueError, match="Request timeout must be a finite positive"):
        validate_timeout(value, label="Request timeout")


@pytest.mark.parametrize(("value", "expected"), [(1, 1.0), (2.5, 2.5), (10**6, 1e6)])
def test_valid_timeouts_become_floats(value, expected):
    result = validate_timeout(value)
    assert result == expected
    assert type(result) is float


@pytest.mark.parametrize("value", [[" b ", "a", "b"], (" b ", "a", "b")])
def test_channel_references_are_stripped_and_deduplicated_in_order(value):
    assert channel_references(value) == ["b", "a"]
    assert channel_references(()) == []


@pytest.mark.parametrize(
    "value", [None, "a", b"a", [""], ["a", "  "], [1], [b"a"], {"a": 1}, {"a"}]
)
def test_channel_references_must_be_a_sequence_of_nonempty_strings(value):
    assert channel_references(value) is None


def test_a_reference_is_repeated_quoted_shortened_and_with_controls_escaped():
    assert shown_reference("general") == "'general'"
    assert shown_reference("bad name\x1b[2J") == "'bad name\\x1b[2J'"
    assert shown_reference("x" * 80) == repr("x" * 80)
    assert shown_reference("x" * 200) == repr("x" * 77 + "...")


def test_a_refused_reference_names_the_problem_apart_from_the_reference():
    refusal = RefusedReferenceError("bad name", before="Invalid", after="; fix it.")
    assert str(refusal) == "Invalid 'bad name'; fix it."
    assert refusal.problem == "Invalid; fix it."


def test_a_credential_value_is_read_without_the_spaces_around_it():
    assert credential_text({"key": " PRIVATE-value "}, "key") == "PRIVATE-value"
    assert optional_credential_text({"key": " PRIVATE-value "}, "key") == (
        "PRIVATE-value"
    )


@pytest.mark.parametrize(
    "credentials",
    [{}, {"key": ""}, {"key": " "}, {"key": None}, {"key": 1}]
    + [{"key": f"PRIVATE{control}value"} for control in "\r\n\t\x00\x7f\x9b"],
)
def test_a_credential_value_is_nonblank_text_on_one_line(credentials):
    with pytest.raises(RefusedInputError) as caught:
        credential_text(credentials, "key")
    # The refusal names the key, never the value.
    assert "key" in str(caught.value)
    assert "PRIVATE" not in str(caught.value)


@pytest.mark.parametrize("credentials", [{}, {"key": ""}, {"key": " "}])
def test_an_optional_credential_value_left_out_or_blank_is_none(credentials):
    assert optional_credential_text(credentials, "key") is None


@pytest.mark.parametrize("value", [None, 1, "PRIVATE\nvalue"])
def test_an_optional_credential_value_given_is_held_to_the_rule(value):
    with pytest.raises(RefusedInputError):
        optional_credential_text({"key": value}, "key")
