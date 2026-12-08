"""Owned Slack SDK sessions; callers must keep all SDK use inside the context.

Only explicit HTTP 429 responses can be retried. aiohttp may itself retry a
read-only GET on a stale connection; POST mutations and one-use OAuth exchanges
are not eligible for that implicit retry. Do not use GET for mutations.
"""

import asyncio
import logging
import re
from collections.abc import AsyncGenerator, Generator, Sequence
from contextlib import asynccontextmanager, contextmanager
from http import HTTPStatus
from types import SimpleNamespace

import aiohttp
from pydantic import Field
from slack_sdk.http_retry.async_handler import AsyncRetryHandler
from slack_sdk.http_retry.request import HttpRequest
from slack_sdk.http_retry.response import HttpResponse
from slack_sdk.http_retry.state import RetryState
from slack_sdk.web.async_client import AsyncWebClient
from yarl import URL

from scorch.models import Record
from scorch.providers.events import Wait, trace_request, wait_out
from scorch.providers.slack.errors import adapter_error, transport_failure
from scorch.providers.transport import RedirectRefusedError, environment_proxy
from scorch.providers.values import DEFAULT_TIMEOUT, validate_timeout

# The longest Retry-After delay, in seconds, that Scorch waits out.
_LONGEST_DELAY = 60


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
        # A wait that fails or is cancelled raises here, so nothing is sent again.
        await wait_out(delay, self._wait)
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
    raise RedirectRefusedError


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


def _operation(url: URL) -> str:
    """The method a Web API URL's last path segment names, such as
    search.messages; nothing else of the URL is read."""
    return url.path.rpartition("/")[2]


async def _trace_start(
    session: aiohttp.ClientSession,
    context: SimpleNamespace,
    params: aiohttp.TraceRequestStartParams,
) -> None:
    context.started = asyncio.get_running_loop().time()
    context.traced = False


def _elapsed(context: SimpleNamespace) -> float:
    return asyncio.get_running_loop().time() - context.started


def _record_trace(
    context: SimpleNamespace,
    url: URL,
    *,
    status: int | None = None,
    failure: BaseException | None = None,
    retry_after: int | None = None,
) -> None:
    """Trace one ended request.

    It runs inside aiohttp's request (aiohttp 3.14: a hook's exception becomes
    the request's own, or replaces the one it was handling), which is why
    ``trace_request`` never raises: a confirmed change must never turn into an
    unknown outcome.
    """
    context.traced = True
    trace_request(
        _operation(url),
        seconds=_elapsed(context),
        status=status,
        failure=failure,
        retry_after=retry_after,
    )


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
        status=status,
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
        _record_trace(context, params.url, failure=params.exception)


class SlackCredentials(Record):
    """What a Slack session sends: the token, and the ``d`` cookie a browser
    token needs, None when there is none; both kept out of the repr. Checked
    where they are entered (registration)."""

    token: str = Field(repr=False)
    cookie: str | None = Field(default=None, repr=False)


@contextmanager
def _sanitized() -> Generator[None]:
    """Translate a failure to open or close the session, which may contain
    credentials, into ``request_failed`` named by its kind."""
    try:
        yield
    except Exception as error:  # noqa: BLE001 - Sanitization boundary: session failures may contain credentials.
        raise transport_failure(error) from None


def _private_logger() -> logging.Logger:
    """A disabled logger for the SDK client: SDK debug records include
    cookies, request data, and response bodies."""
    # An unregistered logger cannot inherit root/slack_sdk DEBUG configuration.
    logger = logging.Logger(  # noqa: LOG001 - intentionally not globally registered.
        "scorch.slack.session.private", level=logging.CRITICAL + 1
    )
    logger.disabled = True
    logger.propagate = False
    logger.addHandler(logging.NullHandler())
    return logger


def _session(timeout: float) -> aiohttp.ClientSession:
    """The aiohttp session behind a client, with Scorch's safeguards."""
    trace = aiohttp.TraceConfig()
    trace.on_request_start.append(_trace_start)
    trace.on_request_redirect.append(_reject_redirect)
    # Traced first, so a refused answer is still traced once.
    trace.on_request_end.append(_trace_end)
    trace.on_request_end.append(_reject_ambiguous_retry_after)
    trace.on_request_exception.append(_trace_exception)
    return aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=timeout),
        cookie_jar=aiohttp.DummyCookieJar(),
        trust_env=False,
        middlewares=[_environment_proxy],
        trace_configs=[trace],
    )


@asynccontextmanager
async def open_client(
    credentials: SlackCredentials | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: bool = True,
    wait: Wait = asyncio.sleep,
) -> AsyncGenerator[AsyncWebClient]:
    """Yield the official SDK client with a lazily owned aiohttp session,
    signed in with ``credentials``, or with none for the OAuth posts.

    Disable retries for one-use OAuth posts. The timeout is per HTTP attempt;
    enabled 429 retries allow at most three additional waits of at most 60s.
    Environment proxies/NO_PROXY are honored, but .netrc credentials are not used.
    Proxy authentication must be explicit in the proxy URL.

    A failure to open or close the session is ``request_failed``, without
    anything it said; an exception raised inside the context is the
    caller's, and passes through unchanged while the session still closes.
    """
    # create_provider checked it already; this client is also opened directly,
    # for the OAuth posts and by library callers, so it checks again.
    timeout = validate_timeout(timeout, label="Slack timeout")
    with _sanitized():
        session = _session(timeout)
    try:
        with _sanitized():
            client = AsyncWebClient(
                token=None if credentials is None else credentials.token,
                headers=(
                    {}
                    if credentials is None or credentials.cookie is None
                    else {"Cookie": f"d={credentials.cookie}"}
                ),
                session=session,
                logger=_private_logger(),
                retry_handlers=[_RateLimitRetryHandler(wait)] if retries else [],
            )
            # The SDK eagerly reads HTTPS_PROXY even for HTTP, ignoring
            # NO_PROXY. Let the session middleware select a proxy per scheme
            # and bypass.
            client.proxy = None
        yield client
    finally:
        with _sanitized():
            await session.close()
