"""The signed-in account, from ``auth.test``, and what ``users.info`` adds:
its optional email label and whether it may delete others' messages."""

import re
from collections.abc import Mapping, MutableMapping
from types import MappingProxyType

from pydantic import MISSING, JsonValue, StrictBool, StrictStr
from slack_sdk.web.async_client import AsyncWebClient

from scorch.errors import ProviderError
from scorch.models import Record
from scorch.providers.models import Identity
from scorch.providers.slack.boundary import ok_response, read
from scorch.providers.slack.errors import AdapterCode, adapter_error
from scorch.providers.slack.payloads import (
    Installation,
    SlackPayload,
    TeamId,
    UserId,
    Workspaced,
    parse,
)

_EMAIL = re.compile(r"[^@\s\x00-\x1f\x7f]+@[^@\s\x00-\x1f\x7f]+")


class AccountDetails(Record):
    """What ``users.info`` says of the signed-in account; None where it does
    not say, as without the scope to read it."""

    email: str | None = None
    # A workspace's admins and owners may delete other people's messages.
    may_delete_others: bool | None = None


# The details one session has looked up, by account. They label the account
# and warn, and authorize nothing, so one lookup serves the session, while
# ``auth.test`` verifies the account on every call.
type Accounts = MutableMapping[tuple[UserId, TeamId], AccountDetails]


class _Credential(SlackPayload):
    """What marks an ``auth.test`` answer as a bot token's, read before the account."""

    # Compared, never trusted: any value but an absent or null one is a bot's.
    bot_id: JsonValue = None


class _SignedIn(Workspaced):
    """The ``auth.test`` answer: the account and workspace the credential acts as."""

    team_id: TeamId
    user_id: UserId
    # The workspace's display name: a malformed one is a malformed identity.
    team: StrictStr | MISSING = MISSING


_SIGNED_IN_CODES: Mapping[str, AdapterCode] = MappingProxyType(
    {
        "team_id": "invalid_workspace",
        "user_id": "invalid_user_id",
        "team": "invalid_identity",
    }
)


class _Profile(SlackPayload):
    email: StrictStr | None = None


class _User(SlackPayload):
    id: StrictStr
    team_id: StrictStr | MISSING = MISSING
    profile: _Profile = _Profile()
    is_admin: StrictBool | MISSING = MISSING
    is_owner: StrictBool | MISSING = MISSING


class _UserInfo(SlackPayload):
    """A ``users.info`` answer as identification reads it: the account's email
    and role.

    Labelling reads other people's names from the same method by its own
    model in ``people.py``; see there for why the two stay apart.
    """

    user: _User


async def _auth_test(client: AsyncWebClient) -> _SignedIn:
    """``auth.test``, after the Enterprise Grid and bot-token refusals; it must
    name one workspace."""
    data = (await ok_response(client.auth_test())).data
    parse(Installation, data, "invalid_workspace").reject_grid()
    # A bot token names the bot's own user; Scorch acts only as a person.
    if parse(_Credential, data, "invalid_identity").bot_id is not None:
        raise adapter_error("bot_token_unsupported")
    answer = parse(_SignedIn, data, "invalid_workspace", codes=_SIGNED_IN_CODES)
    answer.check_workspace(answer.team_id, code="invalid_workspace")
    return answer


async def account_ids(client: AsyncWebClient) -> Identity:
    """The user and workspace IDs the credential acts as; nothing else is read."""
    answer = await _auth_test(client)
    return Identity(user_id=answer.user_id, workspace_id=answer.team_id)


async def get_identity(
    client: AsyncWebClient, accounts: Accounts | None = None
) -> Identity:
    """The account, its workspace's name, its email, and whether it may
    delete others' messages; never a username.

    ``accounts``, when given, holds the details of each account already
    looked up, and gains this one's.
    """
    answer = await _auth_test(client)
    key = (answer.user_id, answer.team_id)
    if accounts is not None and key in accounts:
        details = accounts[key]
    else:
        details = await _details(client, answer.user_id, answer.team_id)
        if accounts is not None:
            accounts[key] = details
    return Identity(
        user_id=answer.user_id,
        workspace_id=answer.team_id,
        workspace=None if answer.team is MISSING else answer.team or None,
        user=details.email,
        may_delete_others=details.may_delete_others,
    )


async def _details(
    client: AsyncWebClient, user_id: UserId, workspace_id: TeamId
) -> AccountDetails:
    """The account's email and role from ``users.info``; neither when the
    app may not read them."""
    try:
        info = await read(
            client.users_info(user=user_id), _UserInfo, "invalid_identity"
        )
    except ProviderError as error:
        # Only a definitive scope refusal is optional: the details label and
        # warn, and authorize nothing.
        if error.code == "missing_scope":
            return AccountDetails()
        raise
    user = info.user
    if user.id != user_id or (
        user.team_id is not MISSING and user.team_id != workspace_id
    ):
        raise adapter_error("invalid_identity")
    email = user.profile.email or None
    if email is not None and _EMAIL.fullmatch(email) is None:
        raise adapter_error("invalid_identity")
    roles = [flag for flag in (user.is_admin, user.is_owner) if flag is not MISSING]
    return AccountDetails(email=email, may_delete_others=any(roles) if roles else None)
