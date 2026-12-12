"""Literal references resolved for pins: each to its one conversation, and
sets and patterns to none."""

import pytest

from scorch.errors import ProviderError
from tests.support.zulip import ORGANISATION, ZulipServer


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer(ORGANISATION)


async def test_literals_resolve_for_pins_and_dynamic_references_stay_none(provider):
    resolved = await provider.resolve_literals(["General", "set:all", "dm:10", "x-*"])
    assert [channel.id if channel else None for channel in resolved] == [
        "id:3",
        None,
        "dm:9,10",
        None,
    ]
    with pytest.raises(ProviderError, match="channel_not_found"):
        await provider.resolve_literals(["random"])


async def test_each_reference_has_its_entry_in_order(provider):
    resolved = await provider.resolve_literals(["general", "set:all", "general"])
    assert [channel.id if channel else None for channel in resolved] == [
        "id:3",
        None,
        "id:3",
    ]
    assert await provider.resolve_literals([]) == []


async def test_only_sets_and_patterns_need_no_request(provider, zulip):
    before = len(zulip.sent)
    assert await provider.resolve_literals(["set:all", "x-*", "set:all"]) == [
        None,
        None,
        None,
    ]
    assert zulip.sent[before:] == []


async def test_each_reference_is_read_as_a_name_an_id_a_set_or_a_pattern(
    provider, zulip
):
    before = len(zulip.sent)
    references = ["general", "id:3", "dm:10", "set:all", "x-*"]
    assert await provider.reference_kinds(references) == [
        "name",
        "id",
        "id",
        "set",
        "pattern",
    ]
    assert len(zulip.sent) == before
