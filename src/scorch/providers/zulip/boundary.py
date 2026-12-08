"""The one request boundary: every request to the server goes through
``call``, run in a worker thread because the SDK blocks.

``call`` returns the server's JSON answer as the SDK parsed it, after waiting
out at most ``RETRIES`` rate limits. It traces each request it sent, and turns
any failure without an answer into a sanitized ``ProviderError``. ``read``
requires a successful answer and parses it into a payload model.
"""

import asyncio
import math
import time
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import ValidationError

from scorch.errors import FailureOutcome
from scorch.models import Payload
from scorch.providers.events import (
    RateLimitWait,
    RequestTrace,
    notify_rate_limit,
    notify_request,
)
from scorch.providers.zulip.errors import adapter_error, refusal, transport_failure
from scorch.providers.zulip.session import (
    CURRENT_EXCHANGE,
    Exchange,
    RedirectRefusedError,
    ZulipClient,
)

type Method = Literal["GET", "POST", "PATCH", "DELETE"]

# The most rate-limit waits one request takes, and the longest one.
RETRIES = 3
_LONGEST_DELAY = 60
_RATE_LIMITED = "RATE_LIMIT_HIT"
# The results a Zulip answer has.
_RESULTS = frozenset({"success", "error"})


def _operation(endpoint: str, method: Method) -> str:
    """The request as a trace names it, such as ``messages.delete``: the
    endpoint's first part and the method, never an ID or a parameter."""
    return f"{endpoint.split('/', 1)[0]}.{method.lower()}"


def _trace(
    operation: str, exchange: Exchange, *, started: float, failure: str | None
) -> None:
    try:
        trace = RequestTrace(
            operation=operation,
            seconds=time.monotonic() - started,
            status=exchange.status,
            failure=failure,
            retry_after=_whole_seconds(exchange.retry_after),
        )
    except ValidationError:
        # Trace boundary: a record that cannot be built is left out, never
        # raised into the request it describes.
        return
    notify_request(trace)


def _whole_seconds(value: object) -> int | None:
    """A Retry-After or ``retry-after`` value in whole seconds, rounded up;
    None when it is not a number from 0 to the longest wait."""
    if isinstance(value, bool):
        return None
    try:
        seconds = float(value) if isinstance(value, (int, float, str)) else math.nan
    except ValueError:
        return None
    if not 0 <= seconds <= _LONGEST_DELAY:
        return None
    return math.ceil(seconds)


async def _send(
    client: ZulipClient,
    endpoint: str,
    *,
    method: Method,
    params: Mapping[str, Any] | None,
    outcome: FailureOutcome,
) -> dict[str, Any]:
    operation = _operation(endpoint, method)
    exchange = Exchange()
    token = CURRENT_EXCHANGE.set(exchange)
    started = time.monotonic()
    try:
        answer = await asyncio.to_thread(
            client.call_endpoint,
            url=endpoint,
            method=method,
            request=dict(params or {}),
            timeout=client.timeout,
        )
    except RedirectRefusedError:
        _trace(operation, exchange, started=started, failure=None)
        raise adapter_error("zulip_redirect_rejected", outcome=outcome) from None
    except Exception as error:  # noqa: BLE001 - Sanitization boundary: requests and SDK errors carry the address and the request.
        _trace(operation, exchange, started=started, failure=type(error).__name__)
        raise transport_failure(error, outcome=outcome) from None
    finally:
        CURRENT_EXCHANGE.reset(token)
    _trace(operation, exchange, started=started, failure=None)
    # The SDK answers a body that is not JSON with a result of its own,
    # "http-error", instead of raising.
    if not isinstance(answer, dict) or answer.get("result") not in _RESULTS:
        raise adapter_error("invalid_response", outcome=outcome)
    return answer


async def call(
    client: ZulipClient,
    endpoint: str,
    *,
    method: Method,
    params: Mapping[str, Any] | None = None,
    outcome: FailureOutcome = "stopped",
) -> dict[str, Any]:
    """The server's answer to one request, after at most ``RETRIES`` waits.

    ``outcome`` is how a failure without an answer counts: ``uncertain`` for a
    change. The server refuses a rate-limited request before acting on it, so
    a change is sent again after the wait too; observers hear of the wait
    before it, and once it ended, right before the request goes again.
    """
    waited = 0
    while True:
        answer = await _send(
            client, endpoint, method=method, params=params, outcome=outcome
        )
        if answer.get("code") != _RATE_LIMITED:
            return answer
        delay = _whole_seconds(answer.get("retry-after"))
        if delay is None or waited == RETRIES:
            # The server refused it before acting, so nothing changed.
            raise adapter_error("ratelimited")
        notify_rate_limit(RateLimitWait(seconds=delay))
        await client.wait(delay)
        notify_rate_limit(RateLimitWait())
        waited += 1


async def read[Model: Payload](
    client: ZulipClient,
    endpoint: str,
    model: type[Model],
    *,
    method: Method = "GET",
    params: Mapping[str, Any] | None = None,
) -> Model:
    """A read's successful answer, parsed into ``model``."""
    answer = await call(client, endpoint, method=method, params=params)
    if answer.get("result") != "success":
        raise refusal(answer.get("code"))
    try:
        return model.model_validate(answer)
    except ValidationError:
        raise adapter_error("invalid_response") from None
