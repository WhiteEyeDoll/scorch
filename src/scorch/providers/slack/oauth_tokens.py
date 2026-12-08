"""Slack's one-use OAuth exchanges: an approval code or a refresh token, once.

``oauth_v2_access`` and ``AsyncTokenRotator`` require a client secret and
Basic auth. A public PKCE client instead sends its client ID in the form,
without any auth header, through one explicit ``api_call``, sent through the
request boundary's ``exchange``. Codes and refresh tokens are single-use, so
these posts are never retried.
"""

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import MISSING, AfterValidator, Field, JsonValue, StrictInt, StrictStr
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from scorch.models import Record
from scorch.providers.models import Identity
from scorch.providers.sign_in import Grant
from scorch.providers.slack.boundary import exchange
from scorch.providers.slack.errors import (
    OAUTH_REFUSALS,
    AdapterCode,
    adapter_error,
)
from scorch.providers.slack.payloads import (
    Installation,
    SlackPayload,
    TeamId,
    UserId,
    parse,
)
from scorch.providers.slack.scopes import REQUIRED_SCOPES
from scorch.providers.slack.session import open_client
from scorch.providers.slack.validation import token_shaped

_USER_TOKEN = re.compile(r"(?:xoxp-|xoxe\.xoxp-)[A-Za-z0-9-]+")


def _user_token(value: str) -> str:
    if not _USER_TOKEN.fullmatch(value):
        raise ValueError("Not a user token.")
    return value


def _secret(value: str) -> str:
    if not token_shaped(value):
        raise ValueError("Not token-shaped.")
    return value


type UserToken = Annotated[StrictStr, AfterValidator(_user_token)]
type RefreshToken = Annotated[StrictStr, AfterValidator(_secret)]
type Lifetime = Annotated[StrictInt, Field(gt=0)]


class _Token(SlackPayload):
    """A user token as ``oauth.v2.access`` states it, and its renewal, if any.

    A token rotates when either renewal field is present; then both must be.
    """

    expires_in: Lifetime | MISSING = MISSING
    refresh_token: Annotated[RefreshToken | MISSING, Field(repr=False)] = MISSING
    token_type: Literal["user"]
    access_token: Annotated[UserToken, Field(repr=False)]

    def expires_at(self, now: float) -> datetime | None:
        """When the token stops working, None if it never does."""
        if self.expires_in is MISSING and self.refresh_token is MISSING:
            return None
        if self.expires_in is MISSING or self.refresh_token is MISSING:
            raise adapter_error("oauth_invalid_rotation")
        return datetime.fromtimestamp(int(now) + self.expires_in, UTC)


_TOKEN_CODES: Mapping[str, AdapterCode] = MappingProxyType(
    {
        "expires_in": "oauth_invalid_rotation",
        "refresh_token": "oauth_invalid_rotation",
        "token_type": "oauth_invalid_user_token",
        "access_token": "oauth_invalid_user_token",
    }
)


class _Team(SlackPayload):
    id: TeamId


class _Account(SlackPayload):
    id: UserId
    scope: StrictStr


class _ApprovedAccount(SlackPayload):
    """The account an approval answer names, read before its token."""

    team: _Team
    authed_user: _Account


class _ApprovedToken(SlackPayload):
    authed_user: _Token


class _Party(SlackPayload):
    # Compared with the recorded account, never trusted.
    id: JsonValue = None


class _RenewedParties(SlackPayload):
    """The account a renewal answer names, if any, read before its token."""

    team: _Party | None = None
    authed_user: _Party | None = None


async def _post(form: Mapping[str, str], timeout: float) -> dict:
    """``oauth.v2.access``'s answer to ``form``, sent once and never retried."""

    async def send() -> AsyncSlackResponse:
        async with open_client(None, timeout=timeout, retries=False) as client:
            return await client.api_call(
                "oauth.v2.access", http_verb="POST", data=dict(form)
            )

    answer = await exchange(
        send(), refusals=OAUTH_REFUSALS, failed="oauth_request_failed"
    )
    # exchange() checked the body is an object; this tells the type checker.
    if not isinstance(answer.data, dict):
        raise adapter_error("oauth_request_failed")
    parse(Installation, answer.data, "oauth_invalid_identity").reject_grid()
    return answer.data


class CodeExchange(Record):
    """What trading an approval code sends: the app, the redirect, and the secrets."""

    client_id: str
    redirect_uri: str
    code: str = Field(repr=False)
    verifier: str = Field(repr=False)


async def exchange_code(request: CodeExchange, *, timeout: float, now: float) -> Grant:
    """Trade the one-use approval code for a user token, exactly once."""
    data = await _post(
        {
            "grant_type": "authorization_code",
            "client_id": request.client_id,
            "code": request.code,
            "code_verifier": request.verifier,
            "redirect_uri": request.redirect_uri,
        },
        timeout,
    )
    approved = parse(
        _ApprovedAccount,
        data,
        "oauth_invalid_identity",
        codes={"authed_user.scope": "oauth_missing_scopes"},
    )
    account = approved.authed_user
    if not set(REQUIRED_SCOPES).issubset(account.scope.split(",")):
        raise adapter_error("oauth_missing_scopes")
    token = parse(
        _ApprovedToken,
        data,
        "oauth_invalid_user_token",
        codes={f"authed_user.{field}": code for field, code in _TOKEN_CODES.items()},
    ).authed_user
    expires_at = token.expires_at(now)
    credentials = {
        "client_id": request.client_id,
        "redirect_uri": request.redirect_uri,
        "token": token.access_token,
        "scope": account.scope,
    }
    if token.refresh_token is not MISSING:
        credentials["refresh_token"] = token.refresh_token
    return Grant(
        credentials=credentials,
        expires_at=expires_at,
        identity=Identity(user_id=account.id, workspace_id=approved.team.id),
    )


async def exchange_refresh_token(
    grant: Grant, *, client_id: str, refresh_token: str, timeout: float, now: float
) -> Grant:
    """Rotate the grant's token once, for exactly the account it was granted to."""
    data = await _post(
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": refresh_token,
        },
        timeout,
    )
    parties = parse(_RenewedParties, data, "oauth_identity_mismatch")
    # Renewal does not normally name the account. If it does, it must not move
    # the credentials to another user or workspace (or the same user elsewhere).
    expected = grant.identity
    for party, identifier in (
        (parties.team, None if expected is None else expected.workspace_id),
        (parties.authed_user, None if expected is None else expected.user_id),
    ):
        if party is not None and party.id != identifier:
            raise adapter_error("oauth_identity_mismatch")
    renewed = parse(_Token, data, "oauth_invalid_user_token", codes=_TOKEN_CODES)
    if renewed.expires_in is MISSING or renewed.refresh_token is MISSING:
        raise adapter_error("oauth_invalid_rotation")
    return Grant(
        credentials={
            **grant.credentials,
            "token": renewed.access_token,
            "refresh_token": renewed.refresh_token,
        },
        expires_at=renewed.expires_at(now),
        identity=grant.identity,
    )
