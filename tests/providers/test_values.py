import math

import pytest

from scorch.providers.values import REDACTION_TEXT, channel_references, validate_timeout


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


def test_channel_references_are_stripped_and_deduplicated_in_order():
    assert channel_references([" b ", "a", "b"]) == ["b", "a"]
    assert channel_references([]) == []


@pytest.mark.parametrize(
    "value", [None, "a", ("a",), [""], ["a", "  "], [1], [b"a"], {"a": 1}]
)
def test_channel_references_must_be_a_list_of_nonempty_strings(value):
    assert channel_references(value) is None
