"""Who a group setting includes: Zulip's rule for user groups.

A group setting is a user group's ID or an inline group of members and
subgroups, and a group includes its subgroups' members. The organisation's
settings for deleting messages, and the signed-in account's identity, both
read them this way.
"""

from collections.abc import Sequence

from scorch.providers.zulip.payloads import AnonymousGroup, GroupSetting, UserGroup


def member_groups(user_id: int, groups: Sequence[UserGroup]) -> frozenset[int]:
    """Every group the user is in, directly or through a subgroup."""
    found = {group.id for group in groups if user_id in group.members}
    grew = True
    while grew:
        grew = False
        for group in groups:
            if group.id not in found and found & set(group.direct_subgroup_ids):
                found.add(group.id)
                grew = True
    return frozenset(found)


def includes(
    user_id: int, groups: frozenset[int], setting: GroupSetting | None
) -> bool:
    """Whether ``setting`` includes the user, who is in ``groups``; no
    setting includes no one."""
    if setting is None:
        return False
    if isinstance(setting, AnonymousGroup):
        return user_id in setting.direct_members or bool(
            groups & set(setting.direct_subgroups)
        )
    return setting in groups
