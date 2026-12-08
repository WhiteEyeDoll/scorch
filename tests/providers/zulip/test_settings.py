"""Who may delete and edit the user's messages: groups through subgroups
and inline groups, the channel's settings beside the organisation's, and the
time limits."""

from datetime import UTC, datetime, timedelta

import pytest

from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.groups import member_groups
from scorch.providers.zulip.payloads import AnonymousGroup, UserGroup
from scorch.providers.zulip.settings import (
    ARCHIVED,
    EDITING_OFF,
    NOT_PERMITTED,
    Permissions,
    past_limit,
)

NOW = datetime(2026, 1, 2, 12, tzinfo=UTC)
GROUPS = tuple(
    UserGroup.model_validate(
        {"id": group, "members": members, "direct_subgroup_ids": subgroups}
    )
    for group, members, subgroups in (
        (10, [8], []),
        (11, [], [10]),
        (14, [9], [11]),
        (15, [], [14]),
        (20, [10], []),
    )
)


def inline(members: list[int], subgroups: list[int]) -> AnonymousGroup:
    """An inline group setting, as the server sends one."""
    return AnonymousGroup.model_validate(
        {"direct_members": members, "direct_subgroups": subgroups}
    )


CHANNEL = Conversation(id="3", name="general", kind="public")


def permissions(user_id: int = 9, **changes: object) -> Permissions:
    fields: dict[str, object] = {
        "user_id": user_id,
        "groups": member_groups(user_id, GROUPS),
        "delete_own": 15,
        "delete_any": 11,
        "delete_limit": 600,
        "editing": True,
        "edit_limit": 600,
    }
    return Permissions.model_validate(fields | changes)


def test_a_user_is_in_every_group_that_includes_one_of_theirs():
    assert member_groups(9, GROUPS) == {14, 15}
    assert member_groups(8, GROUPS) == {10, 11, 14, 15}
    assert member_groups(99, GROUPS) == frozenset()


@pytest.mark.parametrize(
    ("user_id", "changes", "conversation", "age", "reason"),
    [
        (9, {}, CHANNEL, timedelta(minutes=9), None),
        (9, {}, CHANNEL, timedelta(minutes=10), past_limit(600, "delete")),
        (9, {"delete_limit": None}, CHANNEL, timedelta(days=900), None),
        # Allowed to delete anyone's: no limit, as the server does.
        (8, {}, CHANNEL, timedelta(days=900), None),
        (9, {"delete_own": 20}, CHANNEL, timedelta(0), NOT_PERMITTED),
        (
            9,
            {"delete_own": inline([9], [])},
            CHANNEL,
            timedelta(0),
            None,
        ),
        (
            9,
            {"delete_own": inline([], [14])},
            CHANNEL,
            timedelta(0),
            None,
        ),
        (
            9,
            {"delete_own": 20},
            CHANNEL.model_copy(update={"delete_own": 15}),
            timedelta(0),
            None,
        ),
        (
            9,
            {"delete_own": 20},
            CHANNEL.model_copy(update={"delete_any": 14}),
            timedelta(days=900),
            None,
        ),
        (8, {}, CHANNEL.model_copy(update={"archived": True}), timedelta(0), ARCHIVED),
    ],
    ids=[
        "within-limit",
        "at-limit",
        "no-limit",
        "deletes-any",
        "not-in-group",
        "inline-member",
        "inline-subgroup",
        "channel-own",
        "channel-any",
        "archived",
    ],
)
def test_deletion_follows_the_groups_and_the_limit(
    user_id, changes, conversation, age, reason
):
    verdict = permissions(user_id, **changes).deletion(
        conversation, sent=NOW - age, now=NOW
    )
    assert verdict == reason


@pytest.mark.parametrize(
    ("changes", "conversation", "age", "refused"),
    [
        ({}, CHANNEL, timedelta(minutes=9), None),
        ({}, CHANNEL, timedelta(minutes=10), past_limit(600, "edit")),
        ({"edit_limit": None}, CHANNEL, timedelta(days=900), None),
        ({"editing": False}, CHANNEL, timedelta(0), EDITING_OFF),
        ({}, CHANNEL.model_copy(update={"archived": True}), timedelta(0), ARCHIVED),
    ],
)
def test_editing_follows_the_setting_and_the_plain_limit(
    changes, conversation, age, refused
):
    verdict = permissions(**changes).edit_refusal(conversation, sent=NOW - age, now=NOW)
    assert verdict == refused


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [(600, "10-minute"), (3600, "1-hour"), (172800, "2-day"), (90, "90-second")],
)
@pytest.mark.parametrize(
    ("change", "doing"), [("delete", "deleting"), ("edit", "editing")]
)
def test_a_limit_is_named_as_the_organisation_sets_it(seconds, shown, change, doing):
    reason = past_limit(seconds, change)
    assert reason.code == f"{change}_time_limit"
    assert f"organization's {shown} limit for {doing}" in reason.message
