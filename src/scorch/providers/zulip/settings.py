"""Who may delete and edit the user's messages, and until when: the
organisation's settings, each channel's, and the user's groups.

Read once per discovery from ``POST /register``. A group setting is a user
group's ID or an inline group of members and subgroups; a group includes its
subgroups' members. Being allowed to delete anyone's messages lifts the time
limit, as it does on the server (docs/providers/zulip/behaviour.md).
"""

from datetime import datetime, timedelta

from scorch.models import Record
from scorch.providers.models import Ineligibility
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.identity import registered
from scorch.providers.zulip.payloads import (
    AnonymousGroup,
    GroupSetting,
    RealmSettings,
    UserGroup,
)
from scorch.providers.zulip.session import ZulipClient

ARCHIVED = Ineligibility(
    code="archived_channel",
    message="in archived channels, where Zulip refuses to delete or edit messages",
)
NOT_PERMITTED = Ineligibility(
    code="deletion_not_permitted",
    message="where the organization does not let you delete your messages",
)


def _duration(seconds: int) -> str:
    """A time limit as the organisation's settings show it."""
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds % size == 0:
            count = seconds // size
            return f"{count}-{unit}"
    return f"{seconds}-second"


def past_limit(seconds: int) -> Ineligibility:
    return Ineligibility(
        code="delete_time_limit",
        message=(
            f"older than the organization's {_duration(seconds)} limit for "
            "deleting your own messages"
        ),
    )


def member_groups(user_id: int, groups: tuple[UserGroup, ...]) -> frozenset[int]:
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


class Permissions(Record):
    """What the user may do with their own messages."""

    user_id: int
    groups: frozenset[int]
    delete_own: GroupSetting
    delete_any: GroupSetting
    # Seconds a message stays deletable or editable; None is no limit.
    delete_limit: int | None
    editing: bool
    edit_limit: int | None

    def _includes(self, setting: GroupSetting | None) -> bool:
        if setting is None:
            return False
        if isinstance(setting, AnonymousGroup):
            return self.user_id in setting.direct_members or bool(
                self.groups & set(setting.direct_subgroups)
            )
        return setting in self.groups

    def deletion(
        self, conversation: Conversation, *, sent: datetime, now: datetime
    ) -> Ineligibility | None:
        """Why the user cannot delete their message sent at ``sent`` in
        ``conversation``, or None when they can."""
        if conversation.archived:
            return ARCHIVED
        if self._includes(self.delete_any) or self._includes(conversation.delete_any):
            return None
        if not (
            self._includes(self.delete_own) or self._includes(conversation.delete_own)
        ):
            return NOT_PERMITTED
        limit = self.delete_limit
        if limit is not None and now - sent >= timedelta(seconds=limit):
            return past_limit(limit)
        return None

    def editable(
        self, conversation: Conversation, *, sent: datetime, now: datetime
    ) -> bool:
        """Whether the server lets the user edit their message. Edits are
        accepted a little past the limit; the plain limit is the safe side."""
        if conversation.archived or not self.editing:
            return False
        limit = self.edit_limit
        return limit is None or now - sent < timedelta(seconds=limit)


async def read_permissions(client: ZulipClient, user_id: int) -> Permissions:
    settings = await registered(client, RealmSettings, ["realm", "realm_user_groups"])
    return Permissions(
        user_id=user_id,
        groups=member_groups(user_id, settings.realm_user_groups),
        delete_own=settings.realm_can_delete_own_message_group,
        delete_any=settings.realm_can_delete_any_message_group,
        delete_limit=settings.realm_message_content_delete_limit_seconds,
        editing=settings.realm_allow_message_editing,
        edit_limit=settings.realm_message_content_edit_limit_seconds,
    )
