"""Resolve a selection to the conversations of one organisation: every
inclusion's matches, minus every exclusion's, by ID."""

from collections.abc import Sequence

from pydantic import Field

from scorch.models import MutableRecord
from scorch.providers.models import Channel
from scorch.providers.resolution import Selected, matched, subtract
from scorch.providers.zulip.catalog import (
    Conversation,
    channel_id,
    direct_message,
    list_channels,
    list_direct_messages,
)
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.people import people
from scorch.providers.zulip.selectors import (
    CHANNEL_KINDS,
    ChannelSelection,
    Selector,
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
    if selection.names_people:
        catalog.users = await people(client)
    if selection.lists_direct_messages or any(
        not _listed(selector, catalog) for selector in selection.selectors
    ):
        found.extend(await list_direct_messages(client, user_id))
    catalog.conversations = {conversation.id: conversation for conversation in found}
    return catalog


def _listed(selector: Selector, catalog: Catalog) -> bool:
    """Whether every user a ``dm:`` selector names is among the users the
    organisation lists; any other selector names none."""
    return selector.kind != "dm" or set(selector.ids) <= catalog.users.keys()


def _named(selector: Selector, catalog: Catalog) -> set[str]:
    wanted = selector.value.casefold()
    found = {
        conversation.id
        for conversation in catalog.conversations.values()
        if conversation.kind in CHANNEL_KINDS and conversation.name.casefold() == wanted
    }
    if len(found) > 1:
        raise adapter_error("ambiguous_channel")
    return found


def _matches(selector: Selector, catalog: Catalog) -> set[str]:
    """The IDs ``selector`` names; a literal that names nothing fails."""
    if selector.broad:
        return {
            conversation.id
            for conversation in catalog.conversations.values()
            if selector.matches(conversation)
        }
    if selector.kind == "name":
        found = _named(selector, catalog)
    elif selector.kind == "id":
        found = {channel_id(selector.ids[0])} & catalog.conversations.keys()
    else:
        found = _direct_message(selector, catalog)
    if not found:
        raise adapter_error("channel_not_found")
    return found


def _direct_message(selector: Selector, catalog: Catalog) -> set[str]:
    """The direct message among the users ``selector`` names and the user:
    any such conversation when the organisation lists them all, even one
    never written in; otherwise only one in the user's history, as with
    Zulip's system bots, which the user listing leaves out."""
    conversation = direct_message({*selector.ids, catalog.user_id})
    if not _listed(selector, catalog):
        return {conversation.id} & catalog.conversations.keys()
    catalog.conversations.setdefault(conversation.id, conversation)
    return {conversation.id}


async def resolve_channels(
    client: ZulipClient, selection: ChannelSelection, *, user_id: int
) -> Selected[Conversation]:
    """The final scope: inclusions minus exclusions, by ID, for the user
    ``user_id`` the provider verified, with the first inclusion that matched
    each conversation."""
    catalog = await _catalog(client, selection, user_id)
    chosen = subtract(
        selection.included,
        selection.excluded,
        matches=lambda selector: _matches(selector, catalog),
        unmatched=lambda: adapter_error("selector_no_matches"),
    )
    return Selected.of(
        chosen,
        catalog.conversations,
        order=lambda item: (item.name.casefold(), item.id),
    )


async def resolve_exclusions(
    client: ZulipClient, selection: ChannelSelection, *, user_id: int
) -> list[Conversation]:
    """Every conversation the selection's exclusions match, matched as
    ``resolve_channels`` subtracts them; it may be none."""
    catalog = await _catalog(client, selection, user_id)
    excluded = matched(
        selection.excluded, matches=lambda selector: _matches(selector, catalog)
    )
    return sorted(
        (catalog.conversations[key] for key in excluded),
        key=lambda item: (item.name.casefold(), item.id),
    )


async def resolve_literals(
    client: ZulipClient, selectors: Sequence[Selector], *, user_id: int
) -> list[Channel | None]:
    """The one conversation each literal names, None for a set or pattern,
    in order, one for each selector.

    Only which conversation a reference names: none of the final scope's
    rules apply. A literal that names none, or several, fails the whole call.
    """
    literals = tuple(selector for selector in selectors if not selector.broad)
    catalog = await _catalog(
        client, ChannelSelection(included=literals, excluded=()), user_id
    )
    resolved: list[Channel | None] = []
    for selector in selectors:
        if selector.broad:
            resolved.append(None)
            continue
        (key,) = _matches(selector, catalog)
        resolved.append(catalog.conversations[key].channel())
    return resolved
