"""Labels name the other members of direct and group direct messages for the
table; they never decide anything and are looked up only when asked for."""

import pytest

from scorch.errors import ProviderError
from scorch.providers.capabilities import ChannelLabeler
from scorch.providers.models import Channel
from scorch.providers.slack import people as slack_people
from scorch.providers.slack.people import shown_name
from scorch.providers.slack.provider import SlackProvider
from tests.support.slack import (
    api_error,
    catalog_response,
    conversation_row,
    info_by_id,
    mock_client,
    sdk_response,
)


def person(user_id: str, *, name: str = "", **profile: str) -> object:
    return sdk_response(
        {"ok": True, "user": {"id": user_id, "name": name, "profile": profile}}
    )


def people(**rows: dict) -> object:
    """``users.info`` answering for each user ID in ``rows``."""

    def answer(*, user):
        row = rows.get(user, {})
        return person(user, **row)

    return answer


@pytest.mark.parametrize(
    ("answer", "shown"),
    [
        (person("U1", name="ann", display_name="Ann", real_name="Ann E."), "Ann"),
        (person("U1", name="bo", display_name=" ", real_name="Bo E."), "Bo E."),
        (person("U1", name="cy"), "cy"),
        # Nothing a person can read: no label rather than a broken one.
        (person("U1", display_name="Dee\nEx"), None),
        (person("U1", real_name="   "), None),
        (person("U2", display_name="Someone else"), None),
        (api_error("user_not_found"), None),
        (sdk_response({"ok": True, "user": "U1"}), None),
    ],
)
async def test_a_shown_name_is_readable_text_or_none(answer, shown):
    client = mock_client()
    if isinstance(answer, Exception):
        client.users_info.side_effect = answer
    else:
        client.users_info.side_effect = None
        client.users_info.return_value = answer
    assert await shown_name(client, "U1") == shown


async def _resolved(client, references):
    provider = SlackProvider(client)
    channels = await provider.resolve_channels(references, exclude=[])
    return provider, channels


async def test_resolution_reads_no_names():
    client = mock_client()
    _, (channel,) = await _resolved(client, ["D123"])
    assert channel == Channel(id="D123", name="dm:U456", kind="direct")
    # Only the account's own identity is read; the other member never is.
    looked_up = [call.kwargs["user"] for call in client.users_info.await_args_list]
    assert "U456" not in looked_up
    client.users_list.assert_not_awaited()


async def test_a_direct_message_is_labelled_with_its_other_member():
    client = mock_client()
    provider, channels = await _resolved(client, ["D123"])
    assert isinstance(provider, ChannelLabeler)
    client.users_info.side_effect = people(U456={"real_name": "Bo Example"})
    assert await provider.label_channels(channels) == {"D123": "DM with Bo Example"}


async def test_a_group_dm_is_labelled_with_its_other_members_only():
    client = mock_client()
    provider, channels = await _resolved(client, _conversations(client, _group("G456")))
    client.conversations_members.return_value = sdk_response(
        {"ok": True, "members": ["U123", "U456", "U789"]}
    )
    client.users_info.side_effect = people(
        U456={"real_name": "Ann"}, U789={"display_name": "Bo"}
    )
    assert await provider.label_channels(channels) == {"G456": "Group DM with Ann, Bo"}
    # The account itself is never looked up for its own group's label.
    looked_up = [call.kwargs["user"] for call in client.users_info.await_args_list]
    assert "U123" not in looked_up[1:]


async def test_unnamed_members_and_other_channels_keep_their_own_names():
    client = mock_client()
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", "general")]
    )
    provider, channels = await _resolved(client, ["set:public_channels"])
    client.users_info.reset_mock()
    assert await provider.label_channels(channels) == {}
    client.users_info.assert_not_awaited()
    # A channel this provider did not resolve is never looked up.
    assert await provider.label_channels([Channel(id="D999", name="dm:U9")]) == {}


async def test_the_lookups_for_one_plan_are_bounded(monkeypatch):
    monkeypatch.setattr(slack_people, "LABEL_LOOKUPS", 2)
    client = mock_client()
    rows = [conversation_row(f"D{n}", kind="im", user=f"U{n}00") for n in range(1, 5)]
    client.conversations_list.return_value = catalog_response(rows, scopes="im:read")
    provider, channels = await _resolved(client, ["set:direct_messages"])
    client.users_info.reset_mock()
    client.users_info.side_effect = lambda *, user: person(user, real_name=user)
    labels = await provider.label_channels(channels)
    assert len(labels) == 2
    assert client.users_info.await_count == 2


@pytest.mark.parametrize(
    "code", ["missing_scope", "invalid_auth", "ratelimited", "internal_error"]
)
async def test_a_refusal_of_every_lookup_is_raised_not_hidden(code):
    client = mock_client()
    client.users_info.side_effect = api_error(code)
    with pytest.raises(ProviderError):
        await shown_name(client, "U1")


def _conversations(client, *rows: dict[str, object]) -> list[str]:
    """``conversations.info`` answering for each row; the rows' IDs, in order."""
    client.conversations_info.side_effect = info_by_id(*rows)
    return [str(row["id"]) for row in rows]


def _direct(count: int) -> list[dict[str, object]]:
    return [conversation_row(f"D{n}", kind="im", user=f"U{n}00") for n in range(count)]


def _group(channel_id: str) -> dict[str, object]:
    return conversation_row(channel_id, f"mpdm-{channel_id.lower()}-1", "mpim")


async def test_a_refusal_of_every_lookup_is_sent_once_and_costs_only_labels():
    client = mock_client()
    provider, channels = await _resolved(client, _conversations(client, *_direct(5)))
    client.users_info.reset_mock()
    client.users_info.side_effect = api_error("missing_scope")
    assert await provider.label_channels(channels) == {}
    assert client.users_info.await_count == 1


async def test_a_refusal_about_one_person_leaves_only_that_one_unnamed():
    client = mock_client()
    provider, channels = await _resolved(client, _conversations(client, *_direct(3)))
    client.users_info.reset_mock()

    def answer(*, user):
        if user == "U100":
            raise api_error("user_not_found")
        return person(user, real_name=user)

    client.users_info.side_effect = answer
    assert await provider.label_channels(channels) == {
        "D0": "DM with U000",
        "D2": "DM with U200",
    }


async def test_a_refused_member_list_of_every_group_ends_the_labelling():
    client = mock_client()
    provider, channels = await _resolved(
        client, _conversations(client, _group("G1"), _group("G2"))
    )
    client.conversations_members.side_effect = api_error("missing_scope")
    assert await provider.label_channels(channels) == {}
    assert client.conversations_members.await_count == 1


async def test_direct_messages_use_the_lookups_before_group_dms(monkeypatch):
    monkeypatch.setattr(slack_people, "LABEL_LOOKUPS", 2)
    client = mock_client()
    references = _conversations(client, _group("G1"), *_direct(2))
    provider, channels = await _resolved(client, references)
    client.users_info.reset_mock()
    client.users_info.side_effect = lambda *, user: person(user, real_name=user)
    labels = await provider.label_channels(channels)
    assert labels == {"D0": "DM with U000", "D1": "DM with U100"}
    # The limit is spent, so the group's members are not even read.
    client.conversations_members.assert_not_awaited()


async def test_a_group_dm_that_cannot_be_named_within_the_limit_is_skipped(
    monkeypatch,
):
    monkeypatch.setattr(slack_people, "LABEL_LOOKUPS", 2)
    client = mock_client()
    provider, channels = await _resolved(
        client, _conversations(client, _group("G1"), _group("G2"))
    )
    client.users_info.reset_mock()
    client.conversations_members.side_effect = [
        sdk_response({"ok": True, "members": ["U123", "U1", "U2", "U3"]}),
        sdk_response({"ok": True, "members": ["U123", "U4", "U5"]}),
    ]
    client.users_info.side_effect = lambda *, user: person(user, real_name=user)
    labels = await provider.label_channels(channels)
    # Three others do not fit in two lookups; the second group's two do.
    assert labels == {"G2": "Group DM with U4, U5"}
    looked_up = [call.kwargs["user"] for call in client.users_info.await_args_list]
    assert looked_up == ["U4", "U5"]
