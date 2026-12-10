"""The one request boundary: every request to the server goes through
``read`` or ``change``, run in a worker thread because the SDK blocks.

Both wait out rate limits within the shared ``RATE_LIMITS``, trace each
request they sent, and turn any failure without an answer into a sanitized
``ProviderError``. ``read`` requires a successful answer and parses it into
a payload model; ``change`` judges a change's answer by the change's rules
in ``MUTATIONS``, and judges the item again before the change is sent again
after a rate-limit wait.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal

from pydantic import Field, ValidationError

from scorch.errors import FailureOutcome, ProviderError
from scorch.models import Payload, ReadOnlyMap, Record, StringMap, empty_map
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


async def _once(
    client: ZulipClient,
    endpoint: str,
    *,
    method: Method,
    params: Mapping[str, Any] | None,
    outcome: FailureOutcome,
) -> _Answered:
    """The server's answer to one request, sent once."""
    body = await _send(client, endpoint, method=method, params=params, outcome=outcome)
    return _Answered(reply=_parsed(Reply, body, outcome=outcome), body=body)


async def _wait(client: ZulipClient, reply: Reply, *, waited: int) -> None:
    """Wait out the rate limit ``reply`` names, after ``waited`` waits for
    the same request; one Scorch does not take stops. Observers hear of the
    wait before it, and once it ended, right before the request goes
    again."""
    delay = RATE_LIMITS.seconds(reply.retry_after)
    if delay is None or waited == RATE_LIMITS.waits:
        # The server refused it before acting, so nothing changed.
        raise adapter_error("ratelimited")
    await wait_out(delay, client.wait)


async def read[Model: Payload](
    client: ZulipClient,
    endpoint: str,
    model: type[Model],
    *,
    method: Method = "GET",
    params: Mapping[str, Any] | None = None,
) -> Model:
    """A read's successful answer, parsed into ``model``, after at most
    ``RATE_LIMITS.waits`` waits."""
    waited = 0
    while True:
        answered = await _once(
            client, endpoint, method=method, params=params, outcome="stopped"
        )
        if answered.reply.code != RATE_LIMITED:
            break
        await _wait(client, answered.reply, waited=waited)
        waited += 1
    if answered.reply.result != "success":
        raise refusal(answered.reply.code)
    return _parsed(model, dict(answered.body), outcome="stopped")


class Request(Record):
    """One change's request: its endpoint, method, and parameters."""

    endpoint: str
    method: Method
    params: StringMap = Field(default_factory=empty_map)


class Rereads(Record):
    """How a change's item is read again: ``recheck`` before the change is
    sent again after a rate-limit wait, and ``read_back`` after a refusal
    that does not say whether the item is gone."""

    recheck: Callable[[], Awaitable[Seen]]
    read_back: Callable[[], Awaitable[Seen]]


async def change(
    client: ZulipClient,
    request: Request,
    capability: ProviderCapability,
    *,
    rereads: Rereads,
) -> Applied:
    """Make one change, after at most ``RATE_LIMITS.waits`` waits, and say
    how it ended, as ``MUTATIONS`` judges ``capability``'s answers:
    ``changed``, or ``gone`` for an item already gone; every other answer
    raises how it counts. A failure without an answer is uncertain.

    The server refuses a rate-limited request before acting on it, so the
    change is sent again after the wait; the item may have moved or changed
    meanwhile, so ``rereads.recheck`` judges it again first, as the change's
    own reads judged it right before the first request. It answers
    ``there`` for the item as the plan has it, and ``gone`` for one already
    gone, which is then not sent again; anything else it refuses by
    raising, and ``unseen`` refuses the change as ``item_unverifiable``.
    """
    waited = 0
    while True:
        answered = await _once(
            client,
            request.endpoint,
            method=request.method,
            params=request.params,
            outcome="uncertain",
        )
        if answered.reply.code != RATE_LIMITED:
            return await _settle(
                answered.reply, capability, read_back=rereads.read_back
            )
        await _wait(client, answered.reply, waited=waited)
        waited += 1
        seen = await rereads.recheck()
        if seen == "gone":
            return "gone"
        if seen == "unseen":
            raise adapter_error("item_unverifiable", outcome="refused")


async def _settle(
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
    was sent, so a rate-limit observer's failure while it waits is dropped
    and the read counts as failed, as a request trace's failure is dropped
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
