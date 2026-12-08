"""Resolve a selection to the conversations of one organisation: every
inclusion's matches, minus every exclusion's, by ID."""

from collections.abc import Sequence
from fnmatch import fnmatchcase

from pydantic import Field

from scorch.errors import RefusedInputError
from scorch.models import MutableRecord
from scorch.providers.models import Channel
from scorch.providers.resolution import subtract
from scorch.providers.zulip.catalog import (
    Conversation,
    direct_message,
    list_channels,
    list_direct_messages,
    people,
)
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.selectors import (
    ChannelSelection,
    Selector,
    parse_selection,
)
from scorch.providers.zulip.session import ZulipClient


class Catalog(MutableRecord):
    """What one resolution matches against, read once: mutable while it is
    filled, and only for the resolution that reads it."""

    user_id: int
    conversations: dict[str, Conversation] = Field(default_factory=dict)
    users: dict[int, str] = Field(default_factory=dict)


async def _catalog(
    client: ZulipClient, selection: ChannelSelection, user_id: int
) -> Catalog:
    catalog = Catalog(user_id=user_id)
    found: list[Conversation] = []
    if selection.lists_channels:
        found.extend(await list_channels(client))
    if selection.lists_direct_messages:
        found.extend(await list_direct_messages(client, user_id))
    if selection.names_people:
        catalog.users = await people(client)
    catalog.conversations = {conversation.id: conversation for conversation in found}
    return catalog


def _named(selector: Selector, catalog: Catalog) -> set[str]:
    wanted = selector.value.casefold()
    found = {
        conversation.id
        for conversation in catalog.conversations.values()
        if conversation.kind in {"public", "private"}
        and conversation.name.casefold() == wanted
    }
    if len(found) > 1:
        raise adapter_error("ambiguous_channel")
    return found


def _matches(selector: Selector, catalog: Catalog) -> set[str]:
    """The IDs ``selector`` names; a literal that names nothing fails."""
    if selector.kind in {"set", "pattern"}:
        pattern = selector.value.casefold()
        return {
            conversation.id
            for conversation in catalog.conversations.values()
            if conversation.kind in selector.kinds
            and (not selector.archived_only or conversation.archived)
            and (
                selector.kind == "set"
                or fnmatchcase(conversation.name.casefold(), pattern)
            )
        }
    if selector.kind == "name":
        found = _named(selector, catalog)
    elif selector.kind == "id":
        found = {str(selector.ids[0])} & catalog.conversations.keys()
    else:
        found = _direct_message(selector, catalog)
    if not found:
        raise adapter_error("channel_not_found")
    return found


def _direct_message(selector: Selector, catalog: Catalog) -> set[str]:
    if not set(selector.ids) <= catalog.users.keys():
        return set()
    conversation = direct_message({*selector.ids, catalog.user_id})
    catalog.conversations.setdefault(conversation.id, conversation)
    return {conversation.id}


async def resolve_channels(
    client: ZulipClient, selection: ChannelSelection, *, user_id: int
) -> list[Conversation]:
    """The final scope: inclusions minus exclusions, by ID, for the user
    ``user_id`` the provider verified."""
    catalog = await _catalog(client, selection, user_id)
    chosen = subtract(
        selection.included,
        selection.excluded,
        matches=lambda selector: _matches(selector, catalog),
        unmatched=lambda: adapter_error("selector_no_matches"),
    )
    selected = [catalog.conversations[key] for key in chosen]
    # An empty selection never means every channel (ChatProvider); the engine
    # refuses one too and stays authoritative. This says why, in Zulip's terms.
    if not selected:
        raise RefusedInputError(
            "Zulip channel selection is empty: the exclusions remove every "
            "selected conversation."
        )
    return sorted(selected, key=lambda item: (item.name.casefold(), item.id))


async def resolve_exclusions(
    client: ZulipClient, selection: ChannelSelection, *, user_id: int
) -> list[Conversation]:
    """Every conversation the selection's exclusions match, matched as
    ``resolve_channels`` subtracts them; it may be none."""
    catalog = await _catalog(client, selection, user_id)
    excluded: set[str] = set()
    for selector in selection.excluded:
        excluded |= _matches(selector, catalog)
    return sorted(
        (catalog.conversations[key] for key in excluded),
        key=lambda item: (item.name.casefold(), item.id),
    )


async def resolve_literals(
    client: ZulipClient, references: Sequence[str], *, user_id: int
) -> list[Channel | None]:
    """The one conversation each literal names, None for a set or pattern.

    Only which conversation a reference names: none of the final scope's
    rules apply. A literal that names none, or several, fails the whole call.
    """
    selection = parse_selection(list(references), [])
    catalog = await _catalog(client, selection, user_id)
    resolved: list[Channel | None] = []
    for selector in selection.included:
        if selector.kind in {"set", "pattern"}:
            resolved.append(None)
            continue
        (channel_id,) = _matches(selector, catalog)
        resolved.append(catalog.conversations[channel_id].channel())
    return resolved
