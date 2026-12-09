"""The one request boundary: every request to the server goes through
``call`` or ``read``, run in a worker thread because the SDK blocks.

Both wait out rate limits within the shared ``RATE_LIMITS``, trace each
request they sent, and turn any failure without an answer into a sanitized
``ProviderError``.
``call`` returns what every answer holds, its result and code; ``read``
requires a successful answer and parses it into a payload model; and
``settle`` judges a change's answer by the change's rules in ``MUTATIONS``.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal

from pydantic import ValidationError

from scorch.errors import FailureOutcome, ProviderError
from scorch.models import Payload, ReadOnlyMap, Record
from scorch.providers.capabilities import ProviderCapability
from scorch.providers.events import (
    RATE_LIMITS,
    ObserverFailure,
    trace_request,
    wait_out,
)
from scorch.providers.transport import RedirectRefusedError
from scorch.providers.zulip.errors import (
    MUTATIONS,
    adapter_error,
    is_authentication,
    refusal,
    transport_failure,
)
from scorch.providers.zulip.payloads import Reply
from scorch.providers.zulip.session import CURRENT_EXCHANGE, Exchange, ZulipClient

type Method = Literal["GET", "POST", "PATCH", "DELETE"]
# How a change ended: the server made it, or the item was already gone.
type Applied = Literal["changed", "gone"]
# What a read after a refused change shows of the item: gone, still there,
# or left out by a read that cannot tell an item gone from one hidden from
# the user.
type Seen = Literal["gone", "there", "unseen"]

RATE_LIMITED = "RATE_LIMIT_HIT"


def _operation(endpoint: str, method: Method) -> str:
    """The request as a trace names it: the endpoint's parts but its IDs,
    and the method, such as ``messages.reactions.delete`` for removing a
    reaction from a message; never an ID or a parameter."""
    parts = [part for part in endpoint.split("/") if part and not part.isdigit()]
    return ".".join([*parts, method.lower()])


def _trace(
    operation: str,
    exchange: Exchange,
    *,
    started: float,
    failure: BaseException | None = None,
) -> None:
    """Trace one request that has ended, with what its answer said."""
    trace_request(
        operation,
        seconds=time.monotonic() - started,
        status=exchange.status,
        failure=failure,
        # Zulip states its waits in seconds with fractions, in the header
        # and the body alike.
        retry_after=RATE_LIMITS.seconds(exchange.retry_after),
    )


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
        _trace(operation, exchange, started=started)
        raise adapter_error("redirect_rejected", outcome=outcome) from None
    except Exception as error:  # noqa: BLE001 - Sanitization boundary: requests and SDK errors carry the address and the request.
        _trace(operation, exchange, started=started, failure=error)
        raise transport_failure(error, outcome=outcome) from None
    finally:
        CURRENT_EXCHANGE.reset(token)
    _trace(operation, exchange, started=started)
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


class _Answered(Record):
    """The server's answer to one request: what every answer holds, read
    once, and the whole JSON body, which a read parses into its model."""

    reply: Reply
    body: ReadOnlyMap[str, Any]


async def _answered(
    client: ZulipClient,
    endpoint: str,
    *,
    method: Method,
    params: Mapping[str, Any] | None,
    outcome: FailureOutcome,
) -> _Answered:
    """The server's answer to one request, after at most
    ``RATE_LIMITS.waits`` waits.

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
        if answer.code != RATE_LIMITED:
            return _Answered(reply=answer, body=body)
        delay = RATE_LIMITS.seconds(answer.retry_after)
        if delay is None or waited == RATE_LIMITS.waits:
            # The server refused it before acting, so nothing changed.
            raise adapter_error("ratelimited")
        await wait_out(delay, client.wait)
        waited += 1


async def call(
    client: ZulipClient,
    endpoint: str,
    *,
    method: Method,
    params: Mapping[str, Any] | None = None,
    outcome: FailureOutcome = "stopped",
) -> Reply:
    """The server's answer to one request, after at most
    ``RATE_LIMITS.waits`` waits; ``outcome`` is how a failure without an
    answer counts, ``uncertain`` for a change."""
    answered = await _answered(
        client, endpoint, method=method, params=params, outcome=outcome
    )
    return answered.reply


async def read[Model: Payload](
    client: ZulipClient,
    endpoint: str,
    model: type[Model],
    *,
    method: Method = "GET",
    params: Mapping[str, Any] | None = None,
) -> Model:
    """A read's successful answer, parsed into ``model``."""
    answered = await _answered(
        client, endpoint, method=method, params=params, outcome="stopped"
    )
    if answered.reply.result != "success":
        raise refusal(answered.reply.code)
    return _parsed(model, dict(answered.body), outcome="stopped")


async def settle(
    answer: Reply,
    capability: ProviderCapability,
    *,
    read_back: Callable[[], Awaitable[Seen]],
) -> Applied:
    """How the change ``answer`` answers ended, as ``MUTATIONS`` judges
    ``capability``: ``changed``, or ``gone`` for an item already gone; every
    other answer raises how it counts.

    A refusal that does not say whether the item is gone changed nothing,
    so ``read_back`` reads the item again. A read that fails counts it as
    there; one that leaves it out without telling it gone refuses it as
    ``item_unverifiable``, never already gone. Only that refusal of an item
    still there permits a fallback. The read-back comes after the change
    was sent, so a
    rate-limit observer's failure while it waits is dropped and the read
    counts as failed, as a request trace's failure is dropped
    (``notify_request``): carried past the provider, it would count a sent
    change as not attempted.
    """
    rules = MUTATIONS[capability]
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
            seen = await read_back()
        except ProviderError, ObserverFailure:
            # Observer boundary after a sent change: the read cannot tell.
            seen = "there"
        if seen == "gone":
            return "gone"
        if seen == "unseen":
            raise adapter_error("item_unverifiable", outcome="refused")
        raise adapter_error(
            "change_refused", outcome="refused", fallback=rules.fallback
        )
    # No code Scorch knows is no evidence that nothing changed.
    raise refusal(code, outcome="uncertain")
