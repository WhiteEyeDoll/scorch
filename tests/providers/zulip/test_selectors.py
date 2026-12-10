"""Zulip's channel syntax, checked before any request."""

import pytest

from scorch.errors import RefusedInputError
from scorch.providers.values import RefusedReferenceError, shown_reference
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.selectors import Selector, parse_selection, parse_selector


@pytest.mark.parametrize(
    ("reference", "parsed"),
    [
        ("general", Selector(kind="name", value="general")),
        (" #General ", Selector(kind="name", value="General")),
        ("2024", Selector(kind="name", value="2024")),
        ("id:42", Selector(kind="id", ids=(42,))),
        ("dm:10", Selector(kind="dm", ids=(10,))),
        ("dm:10, 12", Selector(kind="dm", ids=(10, 12))),
        ("project-*", Selector(kind="pattern", value="project-*")),
        ("set:archived", Selector(kind="set", value="set:archived")),
    ],
)
def test_each_form_is_read(reference, parsed):
    assert parse_selector(reference) == parsed


@pytest.mark.parametrize(
    ("pattern", "name", "matches"),
    [
        ("project-*", "Project-One", True),
        ("*", "general", True),
        ("[legal] *", "[legal] contracts", True),
        ("[legal] *", "l notes", False),
        ("help?*", "help? desk", True),
        ("help?*", "helpers lounge", False),
        ("[!a]*", "zebra", False),
        ("a.*", "abc", False),
        # The whole name, not a part of it.
        ("*-old", "project-old-archive", False),
        ("proj*", "my project", False),
        ("a*b", "xaxb", False),
        ("a*a", "a", False),
        ("*a*b*", "BA ab", True),
        ("a*b*c", "a-c-b", False),
        # Each part where it is first found, never tried twice: this takes
        # no time, where a backtracking match would take hours.
        ("*a" * 12 + "b", "a" * 60, False),
    ],
)
def test_a_pattern_has_one_wildcard_and_every_other_character_is_itself(
    pattern, name, matches
):
    channel = Conversation(id="id:1", name=name, kind="public", stream_id=1)
    assert parse_selector(pattern).matches(channel) is matches


@pytest.mark.parametrize(
    "reference",
    [
        "#",
        "id:",
        "id:abc",
        "id:1,2",
        "id:0",
        "dm:0",
        "dm:10,10",
        "dm:ten",
        "set:everything",
        "x" * 61,
        "bad\x07name",
    ],
)
def test_a_reference_outside_the_syntax_is_refused(reference):
    with pytest.raises(RefusedInputError):
        parse_selector(reference)


@pytest.mark.parametrize("reference", ["set:private-plan", "private\x07plan"])
def test_a_refusal_repeats_the_reference_as_every_provider_does(reference):
    with pytest.raises(RefusedReferenceError) as caught:
        parse_selector(reference)
    assert shown_reference(reference) in str(caught.value)
    assert "\x07" not in str(caught.value)
    assert shown_reference(reference) not in caught.value.problem


@pytest.mark.parametrize(
    ("include", "exclude"),
    [("general", []), ([], []), (["general"], "random"), (None, [])],
    ids=["lone-string", "no-inclusions", "lone-exclusion", "not-a-list"],
)
def test_lists_that_are_not_lists_of_references_are_refused(include, exclude):
    with pytest.raises(RefusedInputError):
        parse_selection(include, exclude)


def test_what_a_selection_needs_to_read_follows_its_selectors():
    names = parse_selection(["general", "id:4"], [])
    assert (names.lists_channels, names.lists_direct_messages, names.names_people) == (
        True,
        False,
        False,
    )
    direct = parse_selection(["dm:10"], ["set:direct_messages"])
    assert (
        direct.lists_channels,
        direct.lists_direct_messages,
        direct.names_people,
    ) == (
        False,
        True,
        True,
    )
