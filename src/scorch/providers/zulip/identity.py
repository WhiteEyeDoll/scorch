"""The signed-in account and its organisation, and the oldest server Scorch
supports."""

import json
from collections.abc import Sequence
from contextlib import suppress

from scorch.errors import ProviderError
from scorch.providers.models import Identity
from scorch.providers.zulip.boundary import call, read
from scorch.providers.zulip.errors import adapter_error
from scorch.providers.zulip.groups import includes, member_groups
from scorch.providers.zulip.payloads import OwnUser, Queued, Registered
from scorch.providers.zulip.session import ZulipClient

# Zulip Server 13.0, the oldest release the provider was tested against
# (docs/providers/zulip/behaviour.md): its feature level, 517, as Zulip's API
# changelog gives it. ``realm_uuid``, the organisation's ID that no other
# server shares and a move between hosts keeps, arrived earlier, with 12.0.
MINIMUM_FEATURE_LEVEL = 517


async def registered[Model: Queued](
    client: ZulipClient, model: type[Model], fetch: Sequence[str]
) -> Model:
    """``POST /register``'s state of ``fetch``, the only answer that names the
    organisation's UUID and its settings. It opens an event queue even
    without events, which is deleted at once."""
    answer = await read(
        client,
        "register",
        model,
        method="POST",
        params={
            "event_types": json.dumps([]),
            "fetch_event_types": json.dumps(list(fetch)),
        },
    )
    if answer.queue_id is not None:
        # A queue left behind expires on its own, so a failure here is not one.
        with suppress(ProviderError):
            await call(
                client, "events", method="DELETE", params={"queue_id": answer.queue_id}
            )
    return answer


async def get_identity(client: ZulipClient) -> Identity:
    """The account, refused when it is a bot, and the organisation, refused
    on a server older than the minimum."""
    own = await read(client, "users/me", OwnUser)
    if own.is_bot:
        raise adapter_error("bot_unsupported")
    registered_realm = await registered(
        client, Registered, ["realm", "realm_user_groups"]
    )
    if registered_realm.zulip_feature_level < MINIMUM_FEATURE_LEVEL:
        raise adapter_error("server_too_old")
    if not registered_realm.realm_uuid:
        raise adapter_error("invalid_response")
    # The organisation's setting only: a channel's own setting may let the
    # account delete anyone's messages there too, which discovery reads.
    groups = member_groups(own.user_id, registered_realm.realm_user_groups)
    return Identity(
        user_id=str(own.user_id),
        workspace_id=registered_realm.realm_uuid,
        user=own.delivery_email or own.full_name,
        workspace=registered_realm.realm_name,
        may_delete_others=includes(
            own.user_id, groups, registered_realm.realm_can_delete_any_message_group
        ),
    )
