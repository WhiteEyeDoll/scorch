"""Who may delete and edit the user's messages, and until when: the
organisation's settings, each channel's, and the user's groups.

Read from the ``POST /register`` answer the provider reads once, with the
first account check; ``groups`` says whom each group setting includes. Being allowed to
delete anyone's messages lifts the time limit, as it does on the server. An
archived channel refuses everyone, owners included, every change of its
messages and their reactions; only an upload can still be deleted
(docs/providers/zulip/behaviour.md).
"""

from datetime import datetime, timedelta
from typing import Literal

from scorch.models import Record
from scorch.providers.models import Ineligibility
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.groups import includes, member_groups
from scorch.providers.zulip.payloads import GroupSetting, Realm

ARCHIVED = Ineligibility(
    code="archived_channel",
    message="in archived channels, where Zulip refuses to change messages or reactions",
)
NOT_PERMITTED = Ineligibility(
    code="deletion_not_permitted",
    message="where the organization does not let you delete your messages",
)
EDITING_OFF = Ineligibility(
    code="editing_not_permitted",
    message="where the organization does not let anyone edit messages",
)


def read_only(conversation: Conversation) -> Ineligibility | None:
    """Why Zulip refuses everyone every change of a message in
    ``conversation``, and of its reactions: ``ARCHIVED`` in an archived
    channel; None otherwise."""
    return ARCHIVED if conversation.archived else None


def _duration(seconds: int) -> str:
    """A time limit as the organisation's settings show it."""
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds % size == 0:
            count = seconds // size
            return f"{count}-{unit}"
    return f"{seconds}-second"


# The changes the organisation limits in time.
type Limited = Literal["delete", "edit"]


def past_limit(seconds: int, change: Limited) -> Ineligibility:
    """Why a message older than the organisation's limit of ``seconds`` for
    ``change`` cannot be changed so."""
    doing = "deleting" if change == "delete" else "editing"
    return Ineligibility(
        code=f"{change}_time_limit",
        message=(
            f"older than the organization's {_duration(seconds)} limit for "
            f"{doing} your own messages"
        ),
    )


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
        return includes(self.user_id, self.groups, setting)

    @property
    def deletes_any(self) -> bool:
        """Whether the organisation lets the user delete anyone's messages;
        a channel's own setting may let them in that channel too."""
        return self._includes(self.delete_any)

    def deletion(
        self, conversation: Conversation, *, sent: datetime, now: datetime
    ) -> Ineligibility | None:
        """Why the user cannot delete their message sent at ``sent`` in
        ``conversation``, or None when they can."""
        refused = read_only(conversation)
        if refused is not None:
            return refused
        if self.deletes_any or self._includes(conversation.delete_any):
            return None
        if not (
            self._includes(self.delete_own) or self._includes(conversation.delete_own)
        ):
            return NOT_PERMITTED
        limit = self.delete_limit
        if limit is not None and now - sent >= timedelta(seconds=limit):
            return past_limit(limit, "delete")
        return None

    def edit_refusal(
        self, conversation: Conversation, *, sent: datetime, now: datetime
    ) -> Ineligibility | None:
        """Why the server refuses the user an edit of their message sent at
        ``sent`` in ``conversation``, or None when it accepts one. Edits are
        accepted a little past the limit; the plain limit is the safe side."""
        refused = read_only(conversation)
        if refused is not None:
            return refused
        if not self.editing:
            return EDITING_OFF
        limit = self.edit_limit
        if limit is not None and now - sent >= timedelta(seconds=limit):
            return past_limit(limit, "edit")
        return None


def permissions_in(realm: Realm, user_id: int) -> Permissions:
    """What the organisation ``realm`` lets the user ``user_id`` do."""
    return Permissions(
        user_id=user_id,
        groups=member_groups(user_id, realm.realm_user_groups),
        delete_own=realm.realm_can_delete_own_message_group,
        delete_any=realm.realm_can_delete_any_message_group,
        delete_limit=realm.realm_message_content_delete_limit_seconds,
        editing=realm.realm_allow_message_editing,
        edit_limit=realm.realm_message_content_edit_limit_seconds,
    )
