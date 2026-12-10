"""What every provider shares when a file is taken out of the selected
channels: the listing has the provider judge only the user's own messages in
them, of a file also shared beyond them, and every other message and file
stays as listed; and before any request, a share is refused when the listing
found it cannot be taken out, or another user owns its file or message."""

import pytest

from scorch.models import Record
from scorch.providers.models import Channel, File, FileShare, ShareMessage
from scorch.providers.shares import check_share, mark_removable
from tests.support.items import file


class Room(Record):
    """A provider's own record of a selected channel."""

    id: str

    def channel(self) -> Channel:
        return Channel(id=self.id, name=self.id)


SELECTED = [Room(id="C1"), Room(id="C2")]


async def marked(files: list[File]) -> tuple[list[File], list[tuple[str, str]]]:
    """``files`` as the shared loop marks them, with a judge that refuses a
    message in C2, and each (file, channel) it was asked about."""
    asked: list[tuple[str, str]] = []

    async def judge(listed: File, message: ShareMessage, room: Room) -> bool:
        assert room.id == message.channel_id
        asked.append((listed.id, room.id))
        return room.id != "C2"

    return await mark_removable(files, SELECTED, user_id="me", judge=judge), asked


async def test_only_own_messages_in_the_selection_of_files_shared_beyond_are_judged():
    beyond = file("F1", "C1", "C2", "C9", held=True, others=("C2",))
    inside = file("F2", "C1", "C2", held=True)
    orphaned = file("F3")
    found, asked = await marked([beyond, inside, orphaned])
    # Someone else's message in C2 and the user's own in C9 are not asked about.
    assert asked == [("F1", "C1")]
    assert [message.removable for message in found[0].share_messages] == [
        True,
        None,
        None,
    ]
    assert found[1:] == [inside, orphaned]


async def test_the_judges_refusal_marks_the_message_not_removable():
    found, asked = await marked([file("F1", "C2", "C9", held=True)])
    assert asked == [("F1", "C2")]
    assert [message.removable for message in found[0].share_messages] == [
        False,
        None,
    ]


async def test_a_file_without_share_messages_is_left_as_listed():
    unnamed = file("F1", "C1", "C9")
    found, asked = await marked([unnamed])
    assert (found, asked) == ([unnamed], [])


class RefusalError(Exception):
    """A provider's refusal of a shared code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def only_mine(owner: object) -> None:
    """The owner check of a provider signed in as ``me``."""
    if owner != "me":
        raise RefusalError("item_owner_mismatch")


def share(
    *, author: str = "me", owner: str = "me", removable: bool | None = None
) -> FileShare:
    """The share of ``owner``'s file F1 in C1 by ``author``'s message, which
    the listing judged ``removable``."""
    shared = file("F1", "C1", "C9", owner=owner, held=True)
    held = ShareMessage(
        channel_id="C1", message_id="C1-1", author_id=author, removable=removable
    )
    return FileShare(
        file=shared.model_copy(
            update={"share_messages": (held, *shared.share_messages[1:])}
        ),
        message=held,
    )


@pytest.mark.parametrize(
    ("refused", "code"),
    [
        (share(removable=False), "share_not_removable"),
        (share(owner="someone"), "item_owner_mismatch"),
        (share(author="someone"), "item_owner_mismatch"),
    ],
    ids=["not-removable", "their-file", "their-message"],
)
async def test_a_share_is_refused_before_any_request(refused, code):
    with pytest.raises(RefusalError) as caught:
        await check_share(refused, check_owner=only_mine, refused=RefusalError)
    assert caught.value.code == code
    await check_share(share(), check_owner=only_mine, refused=RefusalError)
