"""Owned Slack SDK sessions; callers must keep all SDK use inside the context.

Only explicit HTTP 429 responses can be retried. aiohttp may itself retry a
read-only GET on a stale connection; POST mutations and one-use OAuth exchanges
are not eligible for that implicit retry. Do not use GET for mutations.
"""

import asyncio
import logging
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from http import HTTPStatus
from types import SimpleNamespace

import aiohttp
from pydantic import Field, TypeAdapter, ValidationError
from slack_sdk.http_retry.async_handler import AsyncRetryHandler
from slack_sdk.http_retry.request import HttpRequest
from slack_sdk.http_retry.response import HttpResponse
from slack_sdk.http_retry.state import RetryState
from slack_sdk.web.async_client import AsyncWebClient
from yarl import URL

from scorch.models import Record
from scorch.providers.events import (
    ExceptionName,
    RateLimitWait,
    RequestOperation,
    RequestTrace,
    notify_rate_limit,
    notify_request,
    requests_observed,
)
from scorch.providers.slack.errors import adapter_error
from scorch.providers.transport import environment_proxy
from scorch.providers.values import DEFAULT_TIMEOUT, validate_timeout

# The longest Retry-After delay, in seconds, that Scorch waits out.
_LONGEST_DELAY = 60
# The status codes HTTP defines; anything else is not traced as one.
_STATUS_CODES = range(100, 600)

# How the adapter waits out a delay Slack asked for; tests pass one that records.
type Wait = Callable[[float], Awaitable[None]]


def _retry_delay(response: HttpResponse | None) -> int | None:
    if response is None or response.status_code != HTTPStatus.TOO_MANY_REQUESTS:
        return None
    # The SDK stores every header as a list; its annotation also allows a str.
    values: list[str] = []
    for name, entry in response.headers.items():
        if name.lower() == "retry-after":
            values.extend(entry if isinstance(entry, list) else [entry])
    return _single_delay(values)


def _single_delay(values: Sequence[str]) -> int | None:
    """The one Retry-After delay of at most 60 seconds, or None."""
    if len(values) != 1:
        return None
    (value,) = values
    # Never truncate a server deadline to our wait budget. Missing, ambiguous or
    # malformed deadlines also fail closed rather than risking an early replay.
    if not re.fullmatch(r"[0-9]{1,2}", value) or int(value) > _LONGEST_DELAY:
        return None
    return int(value)


class _RateLimitRetryHandler(AsyncRetryHandler):
    def __init__(self, wait: Wait) -> None:
        super().__init__(max_retry_count=3)
        self._wait = wait

    async def _can_retry_async(
        self,
        *,
        state: RetryState,
        request: HttpRequest,
        response: HttpResponse | None = None,
        error: Exception | None = None,
    ) -> bool:
        return error is None and _retry_delay(response) is not None

    async def prepare_for_next_attempt_async(
        self,
        *,
        state: RetryState,
        request: HttpRequest,
        response: HttpResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        delay = _retry_delay(response)
        if error is not None or delay is None:
            return
        try:
            notify_rate_limit(RateLimitWait(seconds=delay))
            await self._wait(delay)
        except BaseException:
            # Cancellation boundary: clearing the countdown must not replace
            # the original failure, even cancellation or a partially completed
            # start notification. Never replay here.
            with suppress(BaseException):
                notify_rate_limit(RateLimitWait())
            raise
        notify_rate_limit(RateLimitWait())
        state.increment_current_attempt()
        state.next_attempt_requested = True


async def _environment_proxy(
    request: aiohttp.ClientRequest, handler: aiohttp.ClientHandlerType
) -> aiohttp.ClientResponse:
    # trust_env also enables .netrc origin auth, even alongside a Bearer header.
    # Select only environment proxies here, without loading implicit credentials.
    if request.proxy is None:
        value = environment_proxy(str(request.url))
        if value is not None:
            proxy = URL(value)
            request.proxy = proxy.with_user(None)
            request.proxy_auth = aiohttp.BasicAuth.from_url(proxy)
    return await handler(request)


async def _reject_redirect(
    session: aiohttp.ClientSession,
    context: SimpleNamespace,
    params: aiohttp.TraceRequestRedirectParams,
) -> None:
    # This public trace fires before aiohttp constructs/sends a follow-up request.
    # Never include the URL, Location, headers or body in the exception.
    _record_trace(context, params.url, status=params.response.status)
    raise adapter_error("slack_redirect_rejected")


async def _reject_ambiguous_retry_after(
    session: aiohttp.ClientSession,
    context: SimpleNamespace,
    params: aiohttp.TraceRequestEndParams,
) -> None:
    # The SDK's retry response normalizes headers to a dict, losing duplicates.
    # Reject them before that conversion can turn conflicting deadlines into one.
    if (
        params.response.status == HTTPStatus.TOO_MANY_REQUESTS
        and len(params.response.headers.getall("Retry-After", [])) > 1
    ):
        raise adapter_error("slack_ambiguous_retry_after")


_OPERATION = TypeAdapter[str](RequestOperation)
_FAILURE = TypeAdapter[str](ExceptionName)


def _named(names: TypeAdapter[str], value: str) -> str:
    """``value`` if it is one of ``names``, else "unknown"."""
    try:
        return names.validate_python(value)
    except ValidationError:
        return "unknown"


def _operation(url: URL) -> str:
    """The method a Web API URL's last path segment names, such as
    search.messages, or "unknown"; nothing else of the URL is read."""
    return _named(_OPERATION, url.path.rpartition("/")[2])


async def _trace_start(
    session: aiohttp.ClientSession,
    context: SimpleNamespace,
    params: aiohttp.TraceRequestStartParams,
) -> None:
    context.started = asyncio.get_running_loop().time()
    context.traced = False


def _elapsed(context: SimpleNamespace) -> float:
    return max(0.0, asyncio.get_running_loop().time() - context.started)


def _failure_name(error: BaseException) -> str:
    return _named(_FAILURE, type(error).__name__)


def _record_trace(
    context: SimpleNamespace,
    url: URL,
    *,
    status: int | None = None,
    failure: str | None = None,
    retry_after: int | None = None,
) -> None:
    """Pass one ended request to the request observer, when one is installed.

    It runs inside aiohttp's request (aiohttp 3.14: a hook's exception becomes
    the request's own, or replaces the one it was handling), so it raises
    nothing: a confirmed change must never turn into an unknown outcome.
    """
    context.traced = True
    if not requests_observed():
        return
    try:
        trace = RequestTrace(
            operation=_operation(url),
            seconds=_elapsed(context),
            status=status,
            failure=failure,
            retry_after=retry_after,
        )
    except ValidationError:
        # Trace boundary: a record that cannot be built is left out, never
        # raised into the request it describes.
        return
    notify_request(trace)


async def _trace_end(
    session: aiohttp.ClientSession,
    context: SimpleNamespace,
    params: aiohttp.TraceRequestEndParams,
) -> None:
    # Only the status and a valid Retry-After header: never the body, the
    # URL's query, or any other header.
    status = params.response.status
    _record_trace(
        context,
        params.url,
        status=status if status in _STATUS_CODES else None,
        retry_after=(
            _single_delay(params.response.headers.getall("Retry-After", []))
            if status == HTTPStatus.TOO_MANY_REQUESTS
            else None
        ),
    )


async def _trace_exception(
    session: aiohttp.ClientSession,
    context: SimpleNamespace,
    params: aiohttp.TraceRequestExceptionParams,
) -> None:
    # A request whose answer was traced, then refused by a later hook (such as
    # an ambiguous Retry-After), is not traced twice.
    if not context.traced:
        _record_trace(context, params.url, failure=_failure_name(params.exception))


class SlackCredentials(Record):
    """What a Slack session sends: the token, and the ``d`` cookie a browser
    token needs, None when there is none; both kept out of the repr. Checked
    where they are entered (registration)."""

    token: str = Field(repr=False)
    cookie: str | None = Field(default=None, repr=False)


@asynccontextmanager
async def open_client(
    token: str | None = None,
    *,
    cookie: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    retries: bool = True,
    wait: Wait = asyncio.sleep,
) -> AsyncGenerator[AsyncWebClient]:
    """Yield the official SDK client with a lazily owned aiohttp session.

    Disable retries for one-use OAuth posts. The timeout is per HTTP attempt;
    enabled 429 retries allow at most three additional waits of at most 60s.
    Environment proxies/NO_PROXY are honored, but .netrc credentials are not used.
    Proxy authentication must be explicit in the proxy URL.
    """
    # create_provider checked it already; this client is also opened directly,
    # for the OAuth posts and by library callers, so it checks again.
    timeout = validate_timeout(timeout, label="Slack timeout")
    # An unregistered logger cannot inherit root/slack_sdk DEBUG configuration.
    # SDK debug records otherwise include cookies, request data and response bodies.
    logger = logging.Logger(  # noqa: LOG001 - intentionally not globally registered.
        "scorch.slack.session.private", level=logging.CRITICAL + 1
    )
    logger.disabled = True
    logger.propagate = False
    logger.addHandler(logging.NullHandler())
    trace = aiohttp.TraceConfig()
    trace.on_request_start.append(_trace_start)
    trace.on_request_redirect.append(_reject_redirect)
    # Traced first, so a refused answer is still traced once.
    trace.on_request_end.append(_trace_end)
    trace.on_request_end.append(_reject_ambiguous_retry_after)
    trace.on_request_exception.append(_trace_exception)
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=float(timeout)),
        cookie_jar=aiohttp.DummyCookieJar(),
        trust_env=False,
        middlewares=[_environment_proxy],
        trace_configs=[trace],
    ) as session:
        client = AsyncWebClient(
            token=token,
            headers={} if cookie is None else {"Cookie": f"d={cookie}"},
            session=session,
            logger=logger,
            retry_handlers=[_RateLimitRetryHandler(wait)] if retries else [],
        )
        # The SDK eagerly reads HTTPS_PROXY even for HTTP, ignoring NO_PROXY.
        # Let the session middleware select a proxy per scheme and bypass.
        client.proxy = None
        yield client
