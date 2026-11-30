"""The signed-in account, from ``auth.test``, and its optional email label."""

import re
from collections.abc import Mapping, MutableMapping
from types import MappingProxyType

from pydantic import MISSING, JsonValue, StrictStr
from slack_sdk.web.async_client import AsyncWebClient

from scorch.errors import ProviderError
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

# The emails one session has looked up, by account. An email only labels the
# account and authorizes nothing, so one lookup serves the session, while
# ``auth.test`` verifies the account on every call.
type Emails = MutableMapping[tuple[UserId, TeamId], str | None]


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


class _UserInfo(SlackPayload):
    """A ``users.info`` answer as identification reads it: the account's email.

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
    client: AsyncWebClient, emails: Emails | None = None
) -> Identity:
    """The account, its workspace's name, and its email; never a username.

    ``emails``, when given, holds the email of each account already looked
    up, and gains this one's.
    """
    answer = await _auth_test(client)
    key = (answer.user_id, answer.team_id)
    if emails is not None and key in emails:
        email = emails[key]
    else:
        email = await _email(client, answer.user_id, answer.team_id)
        if emails is not None:
            emails[key] = email
    return Identity(
        user_id=answer.user_id,
        workspace_id=answer.team_id,
        workspace=None if answer.team is MISSING else answer.team or None,
        user=email,
    )


async def _email(
    client: AsyncWebClient, user_id: UserId, workspace_id: TeamId
) -> str | None:
    """The account's email from ``users.info``; None when the app may not read it."""
    try:
        info = await read(
            client.users_info(user=user_id), _UserInfo, "invalid_identity"
        )
    except ProviderError as error:
        # Only a definitive scope refusal is optional: the label is a courtesy.
        if error.code == "missing_scope":
            return None
        raise
    user = info.user
    if user.id != user_id or (
        user.team_id is not MISSING and user.team_id != workspace_id
    ):
        raise adapter_error("invalid_identity")
    email = user.profile.email
    if not email:
        return None
    if _EMAIL.fullmatch(email) is None:
        raise adapter_error("invalid_identity")
    return email
