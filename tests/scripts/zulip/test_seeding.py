"""Zulip's seeding: each item recorded as pending, then confirmed, and never
sent twice; Zulip's shapes, topics, uploads, and channel checks."""

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from integration.seeding import ChannelCount, SeedError, SeedPlan
from integration.zulip.seeding import (
    SHAPES,
    TOPIC,
    ZulipSeeder,
    channel_reference,
    valid_emoji_name,
)
from scorch.errors import ProviderError
from scorch.providers.events import RATE_LIMITS
from scorch.providers.zulip.session import ZulipClient, open_client
from tests.scripts.support import assert_every_kind_in_order, read_manifest, seed
from tests.support.wire import Answer, local_server
from tests.support.zulip import (
    USER_ID,
    attachment,
    credentials,
    own_user,
    rate_limited,
    success,
)

from .support import (
    CREATIONS,
    FOLLOW_UPS,
    REFUSED,
    Received,
    SeedingZulip,
    unanswered,
)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "manifests" / "run.json"


@pytest.fixture
def zulip(path: Path) -> SeedingZulip:
    return SeedingZulip(manifest=path)


@pytest.fixture
def url(zulip: SeedingZulip) -> Iterator[str]:
    with local_server(zulip) as address:
        yield address


@pytest.fixture
async def client(url: str) -> AsyncIterator[ZulipClient]:
    async with open_client(credentials(url), timeout=5) as opened:
        yield opened


async def _seed(
    client: ZulipClient, path: Path, plan: SeedPlan, count: int = 2
) -> None:
    seeder = await ZulipSeeder.open(client)
    await seed(seeder, path, plan, channel="general", count=count)


def _messages(zulip: SeedingZulip) -> list[dict[str, str]]:
    return [request.sent.params for request in zulip.sent("message")]


async def test_every_item_is_recorded_as_pending_before_it_is_sent(
    zulip: SeedingZulip, client: ZulipClient, path: Path
):
    plan = SeedPlan(shapes=True, threads=2, files=1, reactions=("smile",))
    await _seed(client, path, plan)

    done = assert_every_kind_in_order(path, SHAPES)
    first = done["confirmed"][0]
    assert (first["channel_id"], first["message_id"], first["user_id"]) == (
        "id:3",
        "101",
        str(USER_ID),
    )
    assert done["confirmed"][1]["message_id"] == "101"
    # Each creation was on disk as pending, after everything before it; an
    # upload's request and its message's share one pending item.
    for request in zulip.sent(*CREATIONS):
        assert isinstance(request.manifest, dict)
        before = request.manifest["confirmed"]
        assert before == done["confirmed"][: len(before)]
        pending = request.manifest["pending"]
        assert pending["kind"] == done["confirmed"][len(before)]["kind"]
    assert {request.sent.params["to"] for request in zulip.sent("message")} == {"3"}
    reactions = [request.sent.params for request in zulip.sent("reaction")]
    assert [reaction["emoji_name"] for reaction in reactions] == ["smile", "smile"]
    # Numbered messages and shapes in one topic, replies in one of their own.
    topics = [message["topic"] for message in _messages(zulip)]
    replies = [item for item in done["confirmed"] if item["kind"] == "reply"]
    assert {item["reply_to"] for item in replies} == {"101"}
    assert topics.count("scorch replies to 101") == 2
    assert topics.count(TOPIC) == len(topics) - 2


async def test_an_upload_is_shared_by_a_message_that_links_it(
    zulip: SeedingZulip, client: ZulipClient, path: Path
):
    await _seed(client, path, SeedPlan(files=1), count=1)
    file = read_manifest(path)["confirmed"][-1]
    assert (file["kind"], file["file_id"], file["message_id"]) == ("file", "1", "102")
    link = _messages(zulip)[-1]["content"]
    assert f"[{file['filename']}](/user_uploads/" in link
    assert link.startswith(file["text"])


async def test_each_shape_is_zulip_markup_and_follow_ups_keep_their_shape(
    zulip: SeedingZulip, client: ZulipClient, path: Path
):
    await _seed(client, path, SeedPlan(shapes=True), count=1)
    shaped = [message["content"] for message in _messages(zulip)[1:]]
    contents = dict(zip(SHAPES, shaped, strict=True))
    assert contents["poll"].startswith("/poll ")
    assert contents["me_message"].startswith("/me ")
    assert f"@_**Test Me|{USER_ID}** #**general**" in contents["mentions"]
    assert "```spoiler" in contents["spoiler"]
    [edit] = zulip.sent("edit")
    [flag] = zulip.sent("flag")
    shapes = {item["shape"]: item for item in read_manifest(path)["confirmed"][1:]}
    assert edit.sent.path.endswith(f"/messages/{shapes['edited']['message_id']}")
    assert json.loads(flag.sent.params["messages"]) == [
        int(shapes["starred"]["message_id"])
    ]
    assert flag.sent.params["flag"] == "starred"
    # A follow-up repeats its created shape, not as an unconfirmed one.
    for request, step in ((edit, "edit"), (flag, "star")):
        assert isinstance(request.manifest, dict)
        assert request.manifest["pending"]["follow_up"] == step
        assert "user_id" not in request.manifest["pending"]
    assert [shapes["edited"]["follow_up"], shapes["starred"]["follow_up"]] == [
        "edit",
        "star",
    ]


@pytest.mark.parametrize("answer", [unanswered(), REFUSED])
async def test_an_unanswered_or_refused_request_stays_pending_and_nothing_follows(
    zulip: SeedingZulip, client: ZulipClient, path: Path, answer: object
):
    zulip.answers["message", 2] = answer
    with pytest.raises(ProviderError):
        await _seed(client, path, SeedPlan(), count=3)
    stopped = read_manifest(path)
    assert stopped["status"] == "stopped"
    assert [item["number"] for item in stopped["confirmed"]] == [1]
    assert stopped["pending"]["number"] == 2
    assert len(zulip.sent("message")) == 2


async def test_an_answer_that_cannot_be_recorded_stays_pending(
    zulip: SeedingZulip, client: ZulipClient, path: Path
):
    moved = path.parent.with_name("moved")

    def lose_directory(request: Received) -> None:
        # The manifest's directory goes away while the first message is sent.
        if request.kind == "message":
            path.parent.rename(moved)

    zulip.on_request = lose_directory
    with pytest.raises(FileNotFoundError):
        await _seed(client, path, SeedPlan(), count=3)
    assert len(zulip.sent("message")) == 1
    kept = read_manifest(moved / path.name)
    assert kept["confirmed"] == []
    assert kept["pending"]["number"] == 1


@pytest.mark.parametrize(
    ("kind", "answer", "raised"),
    [
        ("message", success(), ProviderError),
        ("message", success(id=0), ProviderError),
        ("flag", success(messages=[]), SeedError),
        ("upload", success(url="https://elsewhere.example/a.txt"), SeedError),
        ("upload", unanswered(), SeedError),
        ("upload", Answer(status=302, headers={"Location": "/elsewhere"}), SeedError),
        ("upload", REFUSED, ProviderError),
    ],
)
async def test_an_answer_that_does_not_confirm_the_creation_stops_the_run(
    *,
    zulip: SeedingZulip,
    client: ZulipClient,
    path: Path,
    kind: str,
    answer: object,
    raised: type[Exception],
):
    zulip.answers[kind, 1] = answer
    with pytest.raises(raised):
        await _seed(client, path, SeedPlan(shapes=True, files=1), count=1)
    stopped = read_manifest(path)
    assert stopped["status"] == "stopped"
    assert "pending" in stopped
    assert len(zulip.sent(kind)) == 1


async def test_a_rate_limited_upload_is_waited_out_and_sent_again(
    zulip: SeedingZulip, client: ZulipClient, path: Path
):
    # The server refuses a rate-limited upload before storing it, so sending
    # it again adds no second upload.
    zulip.answers["upload", 1] = rate_limited(0)
    await _seed(client, path, SeedPlan(files=1), count=1)
    assert len(zulip.sent("upload")) == 2
    assert read_manifest(path)["status"] == "complete"


async def test_an_upload_still_rate_limited_after_every_wait_stops_the_run(
    zulip: SeedingZulip, client: ZulipClient, path: Path
):
    for attempt in range(1, RATE_LIMITS.waits + 2):
        zulip.answers["upload", attempt] = rate_limited(0)
    with pytest.raises(ProviderError, match="ratelimited"):
        await _seed(client, path, SeedPlan(files=1), count=1)
    assert len(zulip.sent("upload")) == RATE_LIMITS.waits + 1
    assert read_manifest(path)["status"] == "stopped"


@pytest.mark.parametrize(
    "listed",
    [
        [],
        # The upload, but not linked from the message just sent.
        [attachment(1, name="seed.txt")],
    ],
)
async def test_an_upload_the_listing_does_not_link_is_ambiguous(
    zulip: SeedingZulip, client: ZulipClient, path: Path, listed: list[dict]
):
    zulip.server.answers["GET /api/v1/attachments"] = success(attachments=listed)
    with pytest.raises(SeedError, match="ambiguous"):
        await _seed(client, path, SeedPlan(files=1), count=1)
    stopped = read_manifest(path)
    assert stopped["pending"]["kind"] == "file"
    assert len(zulip.sent("upload")) == 1
    assert len(zulip.sent(*FOLLOW_UPS)) == 0


@pytest.mark.parametrize(
    ("references", "refusal"),
    [
        (["general", "id:3"], "same channel"),
        (["random"], "unarchived channel you are subscribed to"),
        (["old"], "unarchived channel you are subscribed to"),
    ],
)
async def test_every_channel_must_be_one_subscribed_and_unarchived(
    zulip: SeedingZulip, client: ZulipClient, references: list[str], refusal: str
):
    seeder = await ZulipSeeder.open(client)
    with pytest.raises(SeedError, match=refusal):
        await seeder.resolve(
            [ChannelCount(channel=reference, count=1) for reference in references]
        )
    assert zulip.sent(*CREATIONS) == []


@pytest.mark.parametrize("channel", ["dm:3", "id:03", "3"])
async def test_nothing_is_posted_to_what_is_not_a_channel_s_id(
    zulip: SeedingZulip, client: ZulipClient, channel: str
):
    seeder = await ZulipSeeder.open(client)
    with pytest.raises(ProviderError, match="invalid_channel_id"):
        await seeder.post_message(channel, "text")
    assert zulip.sent(*CREATIONS) == []


async def test_a_subscription_without_its_archive_flag_is_refused(
    zulip: SeedingZulip, client: ZulipClient
):
    zulip.server.answers["GET /api/v1/users/me/subscriptions"] = success(
        subscriptions=[{"stream_id": 3}]
    )
    seeder = await ZulipSeeder.open(client)
    with pytest.raises(SeedError, match="subscribed"):
        await seeder.resolve([ChannelCount(channel="general", count=1)])


async def test_an_account_named_twice_differently_is_refused(
    zulip: SeedingZulip, client: ZulipClient
):
    answers = iter([own_user(), own_user(user_id=10)])
    zulip.server.answers["GET /api/v1/users/me"] = lambda _: next(answers)
    with pytest.raises(SeedError, match="two accounts"):
        await ZulipSeeder.open(client)


@pytest.mark.parametrize(
    ("reference", "channel"),
    [
        ("general", "general"),
        (" #General ", "General"),
        ("id:3", "id:3"),
        ("dm:10", None),
        ("set:all", None),
        ("project-*", None),
        ("id:x", None),
    ],
)
def test_a_channel_is_named_by_its_name_or_id(reference: str, channel: str | None):
    assert channel_reference(reference) == channel


@pytest.mark.parametrize(
    ("name", "valid"),
    [("smile", True), ("+1", True), ("thumbs_up", True), ("Smile", False), ("", False)],
)
def test_emoji_names_are_zulips(name: str, valid: bool):
    assert valid_emoji_name(name) is valid
