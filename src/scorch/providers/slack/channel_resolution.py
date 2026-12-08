"""Resolve channel selectors to concrete conversations of one workspace."""

from collections.abc import Mapping, Sequence

from slack_sdk.web.async_client import AsyncWebClient

from scorch.errors import RefusedInputError
from scorch.providers.models import Channel
from scorch.providers.resolution import subtract
from scorch.providers.slack.catalog import (
    Conversation,
    add_conversation,
    described_conversation,
    enumerate_conversations,
)
from scorch.providers.slack.errors import adapter_error
from scorch.providers.slack.payloads import TeamId
from scorch.providers.slack.selectors import (
    ChannelSelection,
    Selector,
    parse_selection,
)
from scorch.providers.slack.validation import CHANNEL_ID
from scorch.values import unique


def _matches(selector: Selector, catalog: Mapping[str, Conversation]) -> set[str]:
    if selector.kind != "literal":
        members = [
            conversation
            for conversation in catalog.values()
            if selector.matches(conversation.name, conversation.conversation_type)
        ]
        if selector.archived is None:
            return {conversation.id for conversation in members}
        if any(conversation.archived is None for conversation in members):
            # An unknown state could select too few channels, or exclude too few.
            raise adapter_error("archived_state_unknown")
        return {
            conversation.id
            for conversation in members
            if conversation.archived == selector.archived
        }
    if CHANNEL_ID.matches(selector.value):
        return {selector.value}
    found = {
        conversation.id
        for conversation in catalog.values()
        if conversation.name == selector.value
    }
    if not found:
        raise adapter_error("channel_not_found")
    if len(found) != 1:
        raise adapter_error("ambiguous_channel")
    return found


async def _catalog(
    client: AsyncWebClient, selection: ChannelSelection, team_id: TeamId
) -> dict[str, Conversation]:
    """Every conversation of the workspace the selection's selectors can match.

    IDs are described one by one; names, sets, and patterns are listed. A
    broad selection lists every conversation of its types and proves the read
    scopes; a literal-only one looks up only the names it gives.
    """
    catalog: dict[str, Conversation] = {}
    literals = {
        selector.value for selector in selection.selectors if selector.kind == "literal"
    }
    for entry in sorted(literals):
        if CHANNEL_ID.matches(entry):
            add_conversation(
                catalog, await described_conversation(client, entry, team_id=team_id)
            )
    types = selection.types
    if types:
        await enumerate_conversations(
            client,
            catalog,
            types=types,
            team_id=team_id,
            names=None
            if selection.broad
            else frozenset(
                entry for entry in literals if not CHANNEL_ID.matches(entry)
            ),
        )
    return catalog


async def resolve_channels(
    client: AsyncWebClient, selection: ChannelSelection, *, team_id: TeamId
) -> list[Conversation]:
    """The final cleanup scope in workspace ``team_id``: inclusions minus exclusions.

    ``team_id`` must be the workspace ``auth.test`` verified for this client.
    """
    catalog = await _catalog(client, selection, team_id)
    selected = [
        catalog[channel_id]
        for channel_id in subtract(
            selection.included,
            selection.excluded,
            matches=lambda selector: _matches(selector, catalog),
            unmatched=lambda: adapter_error("selector_no_matches"),
        )
    ]
    # An empty selection never means every channel (ChatProvider); the engine
    # refuses one too and stays authoritative. This says why, in Slack's terms.
    if not selected:
        raise RefusedInputError(
            "Slack channel selection is empty: the exclusions remove every "
            "selected conversation."
        )
    return sorted(
        selected, key=lambda conversation: (conversation.name, conversation.id)
    )


async def resolve_exclusions(
    client: AsyncWebClient, selection: ChannelSelection, *, team_id: TeamId
) -> list[Conversation]:
    """Every conversation of workspace ``team_id`` the selection's exclusions
    match, matched as ``resolve_channels`` subtracts them; it may be none."""
    catalog = await _catalog(client, selection, team_id)
    excluded: set[str] = set()
    for selector in selection.excluded:
        excluded |= _matches(selector, catalog)
    return sorted(
        (catalog[channel_id] for channel_id in excluded),
        key=lambda conversation: (conversation.name, conversation.id),
    )


async def resolve_literals(
    client: AsyncWebClient, selectors: Sequence[Selector], *, team_id: TeamId
) -> list[Channel | None]:
    """Resolve literal names/IDs to conversations; dynamic selectors stay None.

    This only says which conversation a reference names, so none of the
    final-scope rules apply: a protected group DM resolves like any other
    conversation. Literals share one lookup so names are enumerated
    once. The result is positional: a missing or ambiguous literal fails the
    whole call.
    """
    literals = list(
        unique(selector.value for selector in selectors if selector.kind == "literal")
    )
    if not literals:
        return [None] * len(selectors)
    catalog = await _catalog(client, parse_selection(literals), team_id)
    resolved: list[Channel | None] = []
    for selector in selectors:
        if selector.kind != "literal":
            resolved.append(None)
            continue
        (channel_id,) = _matches(selector, catalog)
        resolved.append(catalog[channel_id].channel())
    return resolved
