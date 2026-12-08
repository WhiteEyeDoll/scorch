"""The organisation's users by name, and the labels of direct and group
direct messages made from them."""

from collections.abc import Sequence

from scorch.errors import ProviderError
from scorch.providers.models import Channel, OpaqueId
from scorch.providers.zulip.boundary import read
from scorch.providers.zulip.catalog import participants_of
from scorch.providers.zulip.payloads import Members
from scorch.providers.zulip.session import ZulipClient


async def people(client: ZulipClient) -> dict[int, str]:
    """The organisation's users by ID, with their full names."""
    listed = await read(client, "users", Members)
    return {member.user_id: member.full_name for member in listed.members}


async def channel_labels(
    client: ZulipClient, channels: Sequence[Channel], *, me: int | None
) -> dict[OpaqueId, str]:
    """The other participants' names for each direct message among
    ``channels``, or the user's own, ``me``, for a message to themselves.

    One listing names everyone, so a refusal of it ends the labelling with
    no labels.
    """
    direct = {
        channel.id: participants
        for channel in channels
        if (participants := participants_of(channel.id)) is not None
    }
    if not direct:
        return {}
    try:
        names = await people(client)
    except ProviderError:
        # Labels are display only: the refusal costs the labels, never the
        # run.
        return {}
    labels: dict[OpaqueId, str] = {}
    for channel_id, participants in direct.items():
        others = [user_id for user_id in participants if user_id != me] or list(
            participants
        )
        if all(user_id in names for user_id in others):
            labels[channel_id] = ", ".join(names[user_id] for user_id in others)
    return labels
