"""What every provider shares when a file is taken out of the selected
channels instead of deleted: which of its share messages the listing has
the provider judge, so a share it cannot take out is left out of the plan
rather than refused when the run gets to it, and the checks before a share
is taken out that need no request.

The engine decides what is planned (``cleanup/files.py``) and checks every
share again before it is removed; this only asks the provider about the
messages a plan could take a file out with, and the provider judges each.
"""

from collections.abc import Awaitable, Callable, Sequence

from scorch.errors import CommonCode
from scorch.providers.models import File, FileShare, OpaqueId, ShareMessage
from scorch.providers.resolution import OwnerCheck, Resolved

# A provider's judgement of one of the user's messages that holds a file in
# a selected channel, as the provider's own record of that channel: whether
# it can take the file out with that message.
type Judge[Place] = Callable[[File, ShareMessage, Place], Awaitable[bool]]


async def mark_removable[Place: Resolved](
    files: Sequence[File],
    places: Sequence[Place],
    *,
    user_id: OpaqueId,
    judge: Judge[Place],
) -> list[File]:
    """``files``, each of ``user_id``'s messages that holds a file in one of
    the selected ``places``, of a file also shared beyond them, marked
    ``removable`` as ``judge`` says; every other message, and every other
    file, as it was listed."""
    selected = {place.id: place for place in places}
    marked: list[File] = []
    for file in files:
        if not file.shared_beyond(selected):
            marked.append(file)
            continue
        messages: list[ShareMessage] = []
        for message in file.share_messages:
            place = selected.get(message.channel_id)
            if place is None or message.author_id != user_id:
                messages.append(message)
                continue
            removable = await judge(file, message, place)
            messages.append(message.model_copy(update={"removable": removable}))
        marked.append(file.model_copy(update={"share_messages": tuple(messages)}))
    return marked


async def check_share(
    share: FileShare,
    *,
    check_owner: OwnerCheck,
    refused: Callable[[CommonCode], Exception],
) -> None:
    """Refuse, before any request, a share the listing found Scorch cannot
    take out (``share_not_removable``, worded by ``refused``), and one whose
    file or message another user owns."""
    if share.message.removable is False:
        raise refused("share_not_removable")
    await check_owner(share.file.owner_id)
    await check_owner(share.message.author_id)
