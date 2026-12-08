"""The one request boundary: every request to the server goes through
``call`` or ``read``, run in a worker thread because the SDK blocks.

Both wait out at most ``RETRIES`` rate limits, trace each request they sent,
and turn any failure without an answer into a sanitized ``ProviderError``.
``call`` returns what every answer holds, its result and code; ``read``
requires a successful answer and parses it into a payload model; and
``settle`` judges a change's answer by the change's rules in ``MUTATIONS``.
"""

import asyncio
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal

from pydantic import ValidationError

from scorch.errors import FailureOutcome, ProviderError
from scorch.models import Payload
from scorch.providers.events import (
    RateLimitWait,
    RequestTrace,
    notify_rate_limit,
    notify_request,
)
from scorch.providers.zulip.errors import (
    MUTATIONS,
    Mutation,
    adapter_error,
    is_authentication,
    refusal,
    transport_failure,
)
from scorch.providers.zulip.payloads import Reply
from scorch.providers.zulip.session import (
    CURRENT_EXCHANGE,
    Exchange,
    RedirectRefusedError,
    ZulipClient,
)

type Method = Literal["GET", "POST", "PATCH", "DELETE"]
# How a change ended: the server made it, or the item was already gone.
type Applied = Literal["changed", "gone"]

# The most rate-limit waits one request takes, and the longest one.
RETRIES = 3
_LONGEST_DELAY = 60
_RATE_LIMITED = "RATE_LIMIT_HIT"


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
    return answer


def _parsed[Model: Payload](
    model: type[Model], body: object, *, outcome: FailureOutcome
) -> Model:
    # The SDK answers a body that is not JSON with a result of its own,
    # "http-error", instead of raising; ``Reply`` refuses it.
    try:
        return model.model_validate(body)
    except ValidationError:
        raise adapter_error("invalid_response", outcome=outcome) from None


async def _answered(
    client: ZulipClient,
    endpoint: str,
    *,
    method: Method,
    params: Mapping[str, Any] | None,
    outcome: FailureOutcome,
) -> dict[str, Any]:
    """The server's JSON answer to one request, after at most ``RETRIES``
    waits, once ``Reply`` reads it.

    ``outcome`` is how a failure without an answer counts: ``uncertain`` for a
    change. The server refuses a rate-limited request before acting on it, so
    a change is sent again after the wait too; observers hear of the wait
    before it, and once it ended, right before the request goes again.
    """
    waited = 0
    while True:
        body = await _send(
            client, endpoint, method=method, params=params, outcome=outcome
        )
        answer = _parsed(Reply, body, outcome=outcome)
        if answer.code != _RATE_LIMITED:
            return body
        delay = _whole_seconds(answer.retry_after)
        if delay is None or waited == RETRIES:
            # The server refused it before acting, so nothing changed.
            raise adapter_error("ratelimited")
        notify_rate_limit(RateLimitWait(seconds=delay))
        await client.wait(delay)
        notify_rate_limit(RateLimitWait())
        waited += 1


async def call(
    client: ZulipClient,
    endpoint: str,
    *,
    method: Method,
    params: Mapping[str, Any] | None = None,
    outcome: FailureOutcome = "stopped",
) -> Reply:
    """The server's answer to one request, after at most ``RETRIES`` waits;
    ``outcome`` is how a failure without an answer counts, ``uncertain`` for
    a change."""
    body = await _answered(
        client, endpoint, method=method, params=params, outcome=outcome
    )
    return _parsed(Reply, body, outcome=outcome)


async def read[Model: Payload](
    client: ZulipClient,
    endpoint: str,
    model: type[Model],
    *,
    method: Method = "GET",
    params: Mapping[str, Any] | None = None,
) -> Model:
    """A read's successful answer, parsed into ``model``."""
    body = await _answered(
        client, endpoint, method=method, params=params, outcome="stopped"
    )
    answer = _parsed(Reply, body, outcome="stopped")
    if answer.result != "success":
        raise refusal(answer.code)
    return _parsed(model, body, outcome="stopped")


async def settle(
    answer: Reply, mutation: Mutation, *, gone: Callable[[], Awaitable[bool]]
) -> Applied:
    """How the change ``answer`` answers ended, as ``MUTATIONS`` judges
    ``mutation``: ``changed``, or ``gone`` for an item already gone; every
    other answer raises how it counts.

    A refusal that does not say whether the item is gone changed nothing,
    so ``gone`` reads the item back; a read that fails cannot tell, and
    counts it as there. Only that refusal of an item still there permits a
    fallback.
    """
    rules = MUTATIONS[mutation]
    code = answer.code
    if answer.result == "success":
        return "changed"
    if code in rules.gone:
        return "gone"
    if is_authentication(code):
        # The credentials were refused before anything was attempted.
        raise refusal(code)
    denial = None if code is None else rules.denials.get(code)
    if denial is not None:
        raise adapter_error(denial, outcome="refused")
    if code in rules.ambiguous:
        try:
            already = await gone()
        except ProviderError:
            already = False
        if already:
            return "gone"
        raise adapter_error(
            "change_refused", outcome="refused", fallback=rules.fallback
        )
    # No code Scorch knows is no evidence that nothing changed.
    raise refusal(code, outcome="uncertain")
