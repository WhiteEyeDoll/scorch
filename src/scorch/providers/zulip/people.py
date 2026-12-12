"""The organisation's users by name, and the names of the other participants
of direct and group direct messages, which label them."""

from collections.abc import Sequence

from scorch.errors import ProviderError
from scorch.providers.models import OpaqueId
from scorch.providers.zulip.boundary import read
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.payloads import Members
from scorch.providers.zulip.session import ZulipClient


async def people(client: ZulipClient) -> dict[int, str]:
    """The organisation's users by ID, with their full names."""
    listed = await read(client, "users", Members)
    return {member.user_id: member.full_name for member in listed.members}


async def participant_names(
    client: ZulipClient, conversations: Sequence[Conversation], *, me: int
) -> dict[OpaqueId, tuple[str, ...]]:
    """The other participants' names for each direct message among
    ``conversations``, or the user's own, ``me``, for a message to themselves.

    One listing names everyone, so a refusal of it ends the naming with no
    names.
    """
    direct = [
        conversation for conversation in conversations if conversation.participants
    ]
    if not direct:
        return {}
    try:
        names = await people(client)
    except ProviderError:
        # Labels are display only: the refusal costs the labels, never the
        # run.
        return {}
    labels: dict[OpaqueId, tuple[str, ...]] = {}
    for conversation in direct:
        participants = conversation.participants
        others = [user_id for user_id in participants if user_id != me] or list(
            participants
        )
        if all(user_id in names for user_id in others):
            labels[conversation.id] = tuple(names[user_id] for user_id in others)
    return labels
