"""The signed-in account and its organisation, what the organisation lets it
do with its messages, and the oldest server Scorch supports."""

import json
from contextlib import suppress

from scorch.errors import ProviderError
from scorch.models import Record
from scorch.providers.models import Identity
from scorch.providers.zulip.boundary import read
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.payloads import OwnUser, Realm, Reply
from scorch.providers.zulip.session import ZulipClient
from scorch.providers.zulip.settings import Permissions, permissions_in

# Zulip Server 13.0, the oldest release the provider was tested against
# (docs/providers/zulip/behaviour.md): its feature level, 517, as Zulip's API
# changelog gives it. ``realm_uuid``, the organisation's ID that no other
# server shares and a move between hosts keeps, arrived earlier, with 12.0.
MINIMUM_FEATURE_LEVEL = 517


class Account(Record):
    """The signed-in account as one read found it: who it is, and what the
    organisation lets it do with its messages."""

    identity: Identity
    permissions: Permissions


async def _organisation(client: ZulipClient) -> Realm:
    """``POST /register``'s organisation, the only answer that names its UUID
    and its settings, with the user's own. It opens an event queue even
    without events, which is deleted at once."""
    realm = await read(
        client,
        "register",
        Realm,
        method="POST",
        params={
            "event_types": json.dumps([]),
            "fetch_event_types": json.dumps(
                ["realm", "realm_user_groups", "user_settings"]
            ),
        },
    )
    if realm.queue_id is not None:
        # A queue left behind expires on its own, so a failure here is not one.
        with suppress(ProviderError):
            await read(
                client,
                "events",
                Reply,
                method="DELETE",
                params={"queue_id": realm.queue_id},
            )
    return realm


class AccountReader:
    """Reads the signed-in account each time it is asked, and its
    organisation once.

    Every read asks ``GET /users/me`` who the credentials act as, so each
    identity check compares the user as the server names it now. The
    organisation is the one the client's site serves, which the client
    never changes, so its ID, version, settings, and groups, and the bound
    user's own settings, are read once and kept: each ``register`` costs a
    request and an event queue to delete. A failed read keeps nothing.
    """

    def __init__(self, client: ZulipClient) -> None:
        self._client = client
        self._organisation: Realm | None = None

    async def read(self) -> Account:
        """The account, refused when it is a bot, and the organisation,
        refused on a server older than the minimum."""
        own = await read(self._client, "users/me", OwnUser)
        if own.is_bot:
            raise adapter_error("bot_unsupported")
        realm = await self._realm()
        if realm.zulip_feature_level < MINIMUM_FEATURE_LEVEL:
            raise adapter_error("server_too_old")
        if not realm.realm_uuid:
            raise adapter_error("invalid_response")
        permissions = permissions_in(realm, own.user_id)
        return Account(
            identity=Identity(
                user_id=str(own.user_id),
                workspace_id=realm.realm_uuid,
                user=own.delivery_email or own.full_name,
                workspace=realm.realm_name,
                # Granted by the organisation, or unknown: a channel's own
                # setting may let the account delete anyone's messages
                # there, and which channels a run covers is not known yet.
                may_delete_others=True if permissions.deletes_any else None,
            ),
            permissions=permissions,
        )

    async def drafts_synced(self) -> bool:
        """Whether the server keeps the user's drafts, which it then lists;
        read with the organisation, once."""
        realm = await self._realm()
        return realm.user_settings.enable_drafts_synchronization

    async def _realm(self) -> Realm:
        if self._organisation is None:
            self._organisation = await _organisation(self._client)
        return self._organisation
