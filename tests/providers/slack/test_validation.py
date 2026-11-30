import pytest

from scorch.errors import ProviderError
from scorch.providers.slack.validation import (
    CHANNEL_ID,
    FILE_ID,
    USER_ID,
    require_search_target,
    timestamp_instant,
    valid_channel_name,
    valid_emoji_name,
    valid_group_dm_name,
    valid_timestamp,
)
from tests.support.slack import COOKIE, TOKEN


@pytest.mark.parametrize(
    "value", [None, True, 1, 1.1, "", "c123", "U123", "C123 ", "C123\n", TOKEN]
)
def test_invalid_channel_ids(value):
    with pytest.raises(ProviderError, match="invalid_channel_id"):
        CHANNEL_ID.require(value)


@pytest.mark.parametrize("value", [None, 1, "", "B123", "u123", "U123\n", COOKIE])
def test_invalid_user_ids(value):
    with pytest.raises(ProviderError, match="invalid_user_id"):
        USER_ID.require(value)


def test_reference_syntax():
    for value in ("C123", "G123", "D123"):
        assert CHANNEL_ID.require(value) == value
    for value in ("U123", "W123"):
        assert USER_ID.require(value) == value


@pytest.mark.parametrize(
    "value",
    [
        None,
        1.1,
        True,
        "",
        "0.0",
        "NaN",
        "Infinity",
        "1e9",
        "1",
        ".1",
        "1.",
        "-1.1",
        "+1.1",
        "1.1\n",
        "١.١",
    ],
)
def test_invalid_fixed_decimal_timestamps(value):
    assert not valid_timestamp(value)


def test_timestamp_validation_does_not_round_or_normalize_identity():
    assert valid_timestamp("0001700000000.000001")
    assert valid_timestamp("1.000000000000000000000000000001")
    assert timestamp_instant("0001700000000.000001").microsecond == 1
    with pytest.raises(ProviderError):
        timestamp_instant("1.000000000000000000000000000001")


@pytest.mark.parametrize(
    "value",
    [
        "general",
        "Mixed_CASE-123",
        "тест-канал",
        "日本語",
        "jämpti",
        "pølse-kanal",
        "ja\u0308mpti",  # the same letter, decomposed
        "\u212a-channel",
        "a" * 79,
    ],
)
def test_channel_names_may_use_any_script(value):
    assert valid_channel_name(value)
    assert not valid_channel_name(value + "*")
    assert valid_channel_name(value + "*", pattern=True)


@pytest.mark.parametrize(
    "value",
    [
        None,
        1,
        "",
        "a" * 81,
        "with space",
        "tab\tbed",
        "zero\u200bwidth",
        "nbsp\u00a0here",
        "#hash",
        "at@sign",
        "!negated",
        "regex.*",
        "pattern?",
        "[a-z]",
        "a/b",
        "colon:here",
        "line\u2028break",
        "<#C123>",
        "<@U123>",
        "a,b",
        "pipe|d",
        "ctrl\x1b[2J",
    ],
)
def test_reserved_or_unprintable_channel_names_are_rejected(value):
    assert not valid_channel_name(value)
    assert not valid_channel_name(value, pattern=True)


@pytest.mark.parametrize("value", ["<#C123>", "<#G0ABC>", "<@U123>", "<@W123>"])
def test_search_targets_are_ids_or_peers(value):
    assert require_search_target(value) == value


@pytest.mark.parametrize(
    "value",
    [None, "general", "#general", "<#D123>", "<#c123>", "<@B123>", "<#C123> OR x"],
)
def test_names_and_other_text_are_never_search_targets(value):
    with pytest.raises(ProviderError, match="invalid_search_target"):
        require_search_target(value)


@pytest.mark.parametrize("value", [None, 1, "", "f123", "F123\n", "C123", TOKEN])
def test_invalid_file_ids(value):
    with pytest.raises(ProviderError, match="invalid_file_id"):
        FILE_ID.require(value)


@pytest.mark.parametrize(
    "value",
    [
        "fire",
        "+1",
        "jämpti",
        "pølse",
        "了解",
        "jämpti::skin-tone-3",
        "fire::skin-tone-2",
    ],
)
def test_emoji_names_may_use_any_script_and_a_skin_tone(value):
    assert valid_emoji_name(value)


@pytest.mark.parametrize(
    "value",
    [None, 1, "", ":fire:", "fire:face", "fire face", "fire::skin-tone-7", "a\u200bb"],
)
def test_an_emoji_name_has_no_colons_spaces_or_invisible_characters(value):
    assert not valid_emoji_name(value)


@pytest.mark.parametrize(
    "value", ["mpdm-first.user--second-1", "mpdm-jämpti--åäö-1", "mpdm-了解--b-1"]
)
def test_group_dm_names_may_use_any_script(value):
    assert valid_group_dm_name(value)
