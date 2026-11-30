"""Seeding: each item recorded as pending, then confirmed, and never sent twice."""

import json
from pathlib import Path

import pytest
from slack_sdk.errors import SlackApiError

from integration.slack.seeding import (
    SHAPES,
    ChannelCount,
    Manifest,
    ManifestData,
    SeedError,
    SeedPlan,
    SlackSeeder,
    post_items,
)
from scorch.errors import ProviderError

from .support import CREATIONS, FOLLOW_UPS, IDENTITY, FakeSlack, Request


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "manifests" / "run.json"


@pytest.fixture
def slack(path: Path) -> FakeSlack:
    return FakeSlack(manifest=path)


async def _seed(slack: FakeSlack, path: Path, plan: SeedPlan, count: int = 2) -> None:
    seeder = SlackSeeder(slack.client, IDENTITY)
    channels = await seeder.resolve([ChannelCount(channel="C123", count=count)])
    data = ManifestData(
        batch="batch",
        workspace="lab",
        team_id="T123",
        user_id="U123",
        channels=tuple(channels),
        plan=plan,
        requested=plan.total(channels),
    )
    await post_items(seeder, Manifest(path, data))


def _manifest(path: Path) -> dict:
    return json.loads(path.read_text())


async def test_every_item_is_recorded_as_pending_before_it_is_sent(
    slack: FakeSlack, path: Path
):
    plan = SeedPlan(shapes=True, threads=2, files=1, reactions=("fire",))
    await _seed(slack, path, plan)

    done = _manifest(path)
    assert done["status"] == "complete"
    assert "pending" not in done
    assert len(done["confirmed"]) == done["requested"] == 2 * 2 + len(SHAPES) + 3
    assert [item["kind"] for item in done["confirmed"]] == [
        *("message", "reaction") * 2,
        *("shape",) * len(SHAPES),
        "reply",
        "reply",
        "file",
    ]
    first = done["confirmed"][0]
    assert first["user_id"] == "U123"
    assert first["timestamp"]
    assert {
        item["thread"] for item in done["confirmed"] if item["kind"] == "reply"
    } == {first["timestamp"]}
    assert done["confirmed"][-1]["file_id"] == "F0001"
    # Each creation was on disk as pending, after everything before it.
    creations = slack.sent(*CREATIONS)
    for created, request in enumerate(creations):
        assert isinstance(request.manifest, dict)
        pending = request.manifest["pending"]
        assert isinstance(pending, dict)
        assert pending["channel_id"] == request.channel
        assert request.manifest["confirmed"] == done["confirmed"][:created]
    # A follow-up repeats its created shape with the timestamp, not as unconfirmed.
    [edit] = slack.sent("chat_update")
    assert isinstance(edit.manifest, dict)
    assert isinstance(edit.manifest["pending"], dict)
    assert edit.manifest["pending"]["follow_up"] == "edit"
    assert "user_id" not in edit.manifest["pending"]
    assert [
        item.get("follow_up") for item in done["confirmed"] if "follow_up" in item
    ] == [
        "edit",
        "pin",
    ]


@pytest.mark.parametrize(
    "failure",
    [
        SlackApiError("sent, but no answer", None),
        TimeoutError(),
        KeyboardInterrupt(),
    ],
)
async def test_an_unanswered_request_stays_pending_and_nothing_follows(
    slack: FakeSlack, path: Path, failure: BaseException
):
    slack.failures[("chat_postMessage", 2)] = failure
    with pytest.raises((ProviderError, type(failure))):
        await _seed(slack, path, SeedPlan(), count=3)
    stopped = _manifest(path)
    assert stopped["status"] == "stopped"
    assert [item["number"] for item in stopped["confirmed"]] == [1]
    assert stopped["pending"]["number"] == 2
    assert len(slack.sent("chat_postMessage")) == 2


async def test_an_answer_that_cannot_be_recorded_stays_pending(
    slack: FakeSlack, path: Path
):
    moved = path.parent.with_name("moved")

    def lose_directory(request: Request) -> None:
        # The manifest's directory goes away while the first message is sent.
        if request.method == "chat_postMessage":
            path.parent.rename(moved)

    slack.on_request = lose_directory
    with pytest.raises(FileNotFoundError):
        await _seed(slack, path, SeedPlan(), count=3)
    assert len(slack.sent("chat_postMessage")) == 1
    kept = _manifest(moved / path.name)
    assert kept["confirmed"] == []
    assert kept["pending"]["number"] == 1


async def test_an_existing_manifest_or_link_is_never_replaced(
    slack: FakeSlack, path: Path
):
    path.parent.mkdir()
    target = path.parent / "other.json"
    target.write_text("kept")
    path.symlink_to(target)  # noqa: ASYNC240 - Setup before the awaited code runs.
    slack.manifest = None
    with pytest.raises(SeedError, match="already exists"):
        await _seed(slack, path, SeedPlan())
    assert target.read_text() == "kept"
    assert slack.sent(*CREATIONS, *FOLLOW_UPS) == []


async def test_a_message_by_another_author_is_recorded_and_stops_the_run(
    slack: FakeSlack, path: Path
):
    slack.answers[("chat_postMessage", 1)] = {
        "ok": True,
        "channel": "C123",
        "ts": "1700000000.000001",
        "message": {"type": "message", "user": "U999"},
    }
    with pytest.raises(SeedError, match="unexpected author"):
        await _seed(slack, path, SeedPlan(), count=3)
    stopped = _manifest(path)
    assert [item["user_id"] for item in stopped["confirmed"]] == ["U999"]
    assert "pending" not in stopped
    assert stopped["status"] == "stopped"
    assert len(slack.sent("chat_postMessage")) == 1


async def test_a_failed_follow_up_keeps_its_created_shape(slack: FakeSlack, path: Path):
    slack.failures[("chat_update", 1)] = SlackApiError("no answer", None)
    with pytest.raises(ProviderError):
        await _seed(slack, path, SeedPlan(shapes=True), count=1)
    stopped = _manifest(path)
    edited = stopped["confirmed"][-1]
    assert edited["shape"] == "edited"
    assert "follow_up" not in edited
    assert stopped["pending"] == {
        key: value for key, value in edited.items() if key != "user_id"
    } | {"follow_up": "edit"}


@pytest.mark.parametrize(
    ("method", "answer"),
    [
        (
            "chat_postMessage",
            {"channel": "C999", "ts": "1.1", "message": {"user": "U123"}},
        ),
        ("chat_postMessage", {"channel": "C123", "ts": "1.1", "message": {}}),
        (
            "chat_postMessage",
            {"channel": "C123", "ts": "1.1", "message": {"user": "U123", "ts": "1.2"}},
        ),
        ("chat_meMessage", {"channel": "C999", "ts": "1.1"}),
        ("chat_update", {"channel": "C123", "ts": "9.9"}),
        ("files_upload_v2", {"files": [{"id": "F1"}, {"id": "F2"}]}),
        ("files_upload_v2", {"files": [{"id": "not-a-file"}]}),
    ],
)
async def test_an_answer_that_does_not_confirm_the_creation_is_ambiguous(
    slack: FakeSlack, path: Path, method: str, answer: dict
):
    slack.answers[(method, 1)] = {"ok": True, **answer}
    with pytest.raises(SeedError, match="ambiguous"):
        await _seed(slack, path, SeedPlan(shapes=True, files=1), count=1)
    stopped = _manifest(path)
    assert stopped["status"] == "stopped"
    assert "pending" in stopped
    assert len(slack.sent(method)) == 1


async def test_two_references_to_one_channel_are_refused(slack: FakeSlack):
    seeder = SlackSeeder(slack.client, IDENTITY)
    with pytest.raises(SeedError, match="same channel"):
        await seeder.resolve(
            [
                ChannelCount(channel="testing", count=1),
                ChannelCount(channel="C123", count=1),
            ]
        )


@pytest.mark.parametrize(
    "flags", [{"is_archived": True}, {"is_member": False}, {"is_member": None}]
)
async def test_every_channel_must_be_joined_and_unarchived(
    slack: FakeSlack, flags: dict
):
    slack.channels["C123"] |= flags
    seeder = SlackSeeder(slack.client, IDENTITY)
    with pytest.raises(SeedError, match="unarchived channel you have joined"):
        await seeder.resolve([ChannelCount(channel="C123", count=1)])
