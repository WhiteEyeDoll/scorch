"""The signed-in account: its organisation's UUID, a bot refused, a server
older than Zulip Server 13.0 refused, register's event queue deleted, and the
provider's identity the same."""

import json

import pytest
import requests

from scorch.errors import ProviderError
from scorch.providers.models import Identity
from scorch.providers.zulip.errors import refusal, transport_failure
from scorch.providers.zulip.identity import MINIMUM_FEATURE_LEVEL, AccountReader
from scorch.providers.zulip.session import open_client
from tests.support.wire import local_server
from tests.support.zulip import (
    EMAIL,
    REALM_UUID,
    ZulipServer,
    credentials,
    error,
    own_user,
    registered,
)


async def identity_of(server: ZulipServer) -> Identity:
    with local_server(server) as url:
        async with open_client(credentials(url), timeout=5) as client:
            return (await AccountReader(client).read()).identity


async def test_the_account_and_its_organisation_by_their_ids():
    server = ZulipServer()
    assert await identity_of(server) == Identity(
        user_id="9",
        workspace_id=REALM_UUID,
        user=EMAIL,
        workspace="Scorch Test",
    )
    [register] = [sent for sent in server.sent if sent.route == "POST /api/v1/register"]
    assert json.loads(register.params["event_types"]) == []
    assert json.loads(register.params["fetch_event_types"]) == [
        "realm",
        "realm_user_groups",
        "user_settings",
    ]
    [dropped] = [sent for sent in server.sent if sent.route == "DELETE /api/v1/events"]
    assert dropped.params == {"queue_id": "queue-1"}


@pytest.mark.parametrize(
    ("setting", "may_delete_others"),
    [
        # Not granted by the organisation, which leaves it unknown: a
        # channel's own setting may grant it. The default, administrators:
        # the test user is a full member.
        (11, None),
        # Full members, whom the test user is among.
        (13, True),
        # Named directly, or through a subgroup, in an inline group.
        ({"direct_members": [9], "direct_subgroups": []}, True),
        ({"direct_members": [], "direct_subgroups": [14]}, True),
        ({"direct_members": [8], "direct_subgroups": [10]}, None),
    ],
)
async def test_the_account_may_delete_others_messages_as_the_organisation_says(
    setting, may_delete_others
):
    server = ZulipServer(
        {
            "POST /api/v1/register": registered(
                realm_can_delete_any_message_group=setting
            )
        }
    )
    assert (await identity_of(server)).may_delete_others is may_delete_others


async def test_the_label_falls_back_to_the_name_without_an_own_email():
    server = ZulipServer({"GET /api/v1/users/me": own_user(delivery_email=None)})
    assert (await identity_of(server)).user == "Test Me"


async def test_a_queue_that_cannot_be_deleted_is_left_to_expire():
    server = ZulipServer({"DELETE /api/v1/events": error("BAD_EVENT_QUEUE_ID")})
    assert (await identity_of(server)).workspace_id == REALM_UUID
    server = ZulipServer({"POST /api/v1/register": registered(queue_id=None)})
    assert (await identity_of(server)).workspace_id == REALM_UUID
    assert "DELETE /api/v1/events" not in server.routes()


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        ({"GET /api/v1/users/me": own_user(is_bot=True)}, "bot_unsupported"),
        (
            {
                "POST /api/v1/register": registered(
                    zulip_feature_level=MINIMUM_FEATURE_LEVEL - 1, realm_uuid=None
                )
            },
            "server_too_old",
        ),
        # A 12.x server has realm_uuid, and is still older than tested.
        (
            {
                "POST /api/v1/register": registered(
                    zulip_feature_level=MINIMUM_FEATURE_LEVEL - 1
                )
            },
            "server_too_old",
        ),
        ({"POST /api/v1/register": registered(realm_uuid="")}, "invalid_response"),
    ],
    ids=["bot", "old-server", "untested-server", "no-uuid"],
)
async def test_what_scorch_cannot_serve_is_refused(answers, code):
    with pytest.raises(ProviderError) as caught:
        await identity_of(ZulipServer(answers))
    assert caught.value.code == code


@pytest.mark.parametrize(
    ("error", "described"),
    [
        (requests.exceptions.ConnectTimeout(), "did not answer"),
        (requests.exceptions.SSLError(), "TLS certificate"),
        (requests.exceptions.ConnectionError(), "Could not reach"),
        (ValueError("private"), "Unexpected ValueError"),
    ],
    ids=["timeout", "certificate", "connection", "other"],
)
def test_a_failure_without_an_answer_is_described_by_its_kind(error, described):
    failure = transport_failure(error, outcome="uncertain")
    assert (failure.code, failure.outcome) == ("request_failed", "uncertain")
    assert described in str(failure)
    assert "private" not in str(failure)


def test_zulip_codes_are_reported_lowercased_and_never_as_text():
    assert refusal("BAD_REQUEST").code == "bad_request"
    assert refusal("not a code!").code == "unknown_error"
    assert refusal(None).code == "unknown_error"


async def test_the_identity_is_the_signed_in_account(provider):
    identity = await provider.get_identity()
    assert (identity.user_id, identity.workspace) == ("9", "Scorch Test")
