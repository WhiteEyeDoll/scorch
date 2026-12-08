"""The one boundary between the adapter and Slack's Web API.

Every request goes through ``ok_response``, ``read``, ``change``, or, for a
sign-in's single-use exchange, ``exchange``. Each awaits the SDK method, turns
any failure into a sanitized ``ProviderError``, and returns only a definitive
``ok`` answer. Only the SDK request is inside the boundary:
a failure of Scorch's own code afterwards is a bug, not a Slack failure, and
propagates unchanged.
"""

from collections.abc import Awaitable, Callable, Mapping
from collections.abc import Set as AbstractSet
from http import HTTPStatus
from types import MappingProxyType
from typing import Literal

import aiohttp
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from scorch.errors import FailureOutcome, ProviderError, safe_code
from scorch.models import Record
from scorch.providers.capabilities import ProviderCapability
from scorch.providers.models import DeleteOutcome, RedactionOutcome, RemovalOutcome
from scorch.providers.slack.errors import (
    MUTATIONS,
    AdapterCode,
    adapter_error,
    refusal,
    scope_refusal,
    transport_failure,
)
from scorch.providers.slack.payloads import SlackPayload, parse
from scorch.providers.slack.scopes import Scope
from scorch.providers.transport import RedirectRefusedError

# How a change ended: Slack confirmed it, or the item was already gone.
type Applied = Literal["changed", "gone"]
# The outcome each ending reports, for a deletion, a redaction, and the
# removal of a file's share.
DELETED: Mapping[Applied, DeleteOutcome] = MappingProxyType(
    {
        "changed": "deleted",
        "gone": "already_gone",
    }
)
REDACTED: Mapping[Applied, RedactionOutcome] = MappingProxyType(
    {
        "changed": "redacted",
        "gone": "already_gone",
    }
)
REMOVED: Mapping[Applied, RemovalOutcome] = MappingProxyType(
    {
        "changed": "removed",
        "gone": "already_gone",
    }
)


class Echo[Answer: SlackPayload](Record):
    """How the answer to a change must name its target.

    An answer that does not parse as ``model`` or that ``confirms`` rejects
    leaves the outcome unknown, and fails with the uncertain ``code``.
    """

    model: type[Answer]
    confirms: Callable[[Answer], bool]
    code: AdapterCode


def definitive(response: object, *, ok: bool) -> AsyncSlackResponse | None:
    """``response`` if it is a definitive Slack answer whose ``ok`` is ``ok``.

    Definitive means an SDK response with HTTP 200 and a JSON object body.
    With ``ok=False`` it is a refusal, and only a refusal's ``error`` code may
    permit a fallback. ``response.get()`` is not used: the SDK response also
    supports binary bodies.
    """
    if (
        not isinstance(response, AsyncSlackResponse)
        or type(response.status_code) is not int
        or response.status_code != HTTPStatus.OK
        or not isinstance(response.data, dict)
        or response.data.get("ok") is not ok
    ):
        return None
    return response


def _refused_code(response: object) -> str | None:
    """The code of a definitive refusal, made safe for output; None for any
    other answer."""
    refused = definitive(response, ok=False)
    # definitive() checked the body is an object; this tells the type checker.
    if refused is None or not isinstance(refused.data, dict):
        return None
    return safe_code(refused.data.get("error"))


def _status(response: object) -> int | None:
    """The HTTP status of the response a ``SlackApiError`` carries.

    The SDK raises with its own response, or with aiohttp's when a body
    labelled JSON does not parse (slack_sdk 3.48.0, ``async_internal_utils``).
    """
    if isinstance(response, AsyncSlackResponse):
        status = response.status_code
    elif isinstance(response, aiohttp.ClientResponse):
        status = response.status
    else:
        return None
    return status if type(status) is int else None


def _sanitized_failure(
    error: Exception, capability: ProviderCapability | None
) -> ProviderError:
    """A sanitized error for a failed request; for a change, judged by its rules.

    A failure without a definitive answer leaves a change uncertain.
    """
    unanswered: FailureOutcome = "stopped" if capability is None else "uncertain"
    if isinstance(error, RedirectRefusedError):
        # The session refused to follow it (session.py); a redirect answers a
        # request already sent, so a change's outcome is unknown.
        return adapter_error("redirect_rejected", outcome=unanswered)
    if isinstance(error, ProviderError):
        # The session's own refusal of conflicting waits, which came with a
        # 429, a refusal.
        return error
    if not isinstance(error, SlackApiError):
        return transport_failure(error, outcome=unanswered)
    response = error.response
    if _status(response) == HTTPStatus.TOO_MANY_REQUESTS:
        # Refused before Slack acted on it, whatever the body says.
        return adapter_error("ratelimited")
    if not isinstance(response, AsyncSlackResponse):
        return adapter_error("invalid_response", outcome=unanswered)
    code = _refused_code(response)
    if code is None:
        return adapter_error("http_error", outcome=unanswered)
    if capability is None:
        return refusal(code)
    return MUTATIONS[capability].refused(code)


async def ok_response(
    request: Awaitable[AsyncSlackResponse], *, scope: Scope | None = None
) -> AsyncSlackResponse:
    """Slack's definitive ``ok`` answer to a read.

    A ``missing_scope`` refusal names ``scope`` when it is given.
    """
    try:
        response = await request
    except Exception as error:  # noqa: BLE001 - Sanitization boundary: SDK failures may hold credentials.
        failure = _sanitized_failure(error, None)
        if scope is not None and failure.code == "missing_scope":
            raise scope_refusal(scope) from None
        raise failure from None
    answer = definitive(response, ok=True)
    if answer is None:
        raise adapter_error("invalid_response")
    return answer


async def read[Payload: SlackPayload](
    request: Awaitable[AsyncSlackResponse],
    model: type[Payload],
    code: AdapterCode,
    *,
    codes: Mapping[str, AdapterCode] | None = None,
    scope: Scope | None = None,
) -> Payload:
    """``ok_response``'s answer parsed as ``model``; see ``parse`` for the
    codes."""
    answer = await ok_response(request, scope=scope)
    return parse(model, answer.data, code, codes=codes)


async def change[Answer: SlackPayload](
    request: Awaitable[AsyncSlackResponse],
    capability: ProviderCapability,
    *,
    echo: Echo[Answer] | None = None,
) -> Applied:
    """Send one change once and judge Slack's answer by the change's rules.

    A definitive "already gone" refusal is an outcome. A missing scope stops
    with the scope to add. A definitive refusal stops or continues as the
    rules say, with any fallback they permit. Anything without a definitive
    answer, or an answer that does not confirm the target, is uncertain: the
    change may have happened, so it is never sent again.
    """
    try:
        response = await request
    except Exception as error:  # noqa: BLE001 - Uncertain-outcome boundary: SDK failures may hold credentials.
        failure = _sanitized_failure(error, capability)
        rules = MUTATIONS[capability]
        if failure.code in rules.gone:
            return "gone"
        if failure.code == "missing_scope":
            raise scope_refusal(rules.scope) from None
        raise failure from None
    answer = definitive(response, ok=True)
    if answer is None:
        raise adapter_error("invalid_response", outcome="uncertain")
    if echo is not None:
        confirmed = parse(echo.model, answer.data, echo.code, outcome="uncertain")
        if not echo.confirms(confirmed):
            raise adapter_error(echo.code, outcome="uncertain")
    return "changed"


async def exchange(
    request: Awaitable[AsyncSlackResponse],
    *,
    refusals: AbstractSet[str],
    failed: AdapterCode,
) -> AsyncSlackResponse:
    """Slack's definitive ``ok`` answer to a single-use exchange, such as
    trading an OAuth code, which ``request`` sends once and never retries.

    Only a definitive refusal whose code is in ``refusals`` is reported as
    Slack's. The session's own refusals (``session.py``) and a network or
    certificate failure are named by kind; anything else is ``failed``, which
    claims nothing about Slack's side, because after a timeout the outcome is
    unknown. ``request`` may open its own session: the boundary covers it.
    """
    try:
        response = await request
    except Exception as error:
        # Sanitization boundary: SDK and session failures may hold credentials.
        code = (
            _refused_code(error.response) if isinstance(error, SlackApiError) else None
        )
        if code is not None and code in refusals:
            raise refusal(code) from None
        if isinstance(error, RedirectRefusedError):
            raise adapter_error("redirect_rejected") from None
        if isinstance(error, ProviderError):
            raise error from None
        if isinstance(error, (aiohttp.ClientError, OSError)):
            raise transport_failure(error) from None
        raise adapter_error(failed) from None
    answer = definitive(response, ok=True)
    if answer is None:
        raise adapter_error(failed)
    return answer
