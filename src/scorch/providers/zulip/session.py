"""The official ``zulip`` SDK client, with the session Scorch configures.

``zulip.Client`` fills anything it is not given from ``ZULIP_*`` variables and
``~/.zuliprc``, builds a ``requests`` session that trusts the environment, and
reads the server's settings while it is constructed. ``ZulipClient``
overrides the SDK's public ``ensure_session`` so that even that first request
goes out through Scorch's own session, and passes everything else
explicitly (docs/providers/zulip/sdk-integration.md).
"""

import asyncio
import logging
import ssl
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from http.cookiejar import DefaultCookiePolicy
from pathlib import Path
from typing import Any, override

import requests
import requests.adapters
import requests.auth
import requests.certs
import zulip
from pydantic import Field

from scorch.models import MutableRecord, Record
from scorch.providers.events import Wait
from scorch.providers.transport import RedirectRefusedError, environment_proxy
from scorch.providers.values import validate_timeout
from scorch.providers.zulip.errors import adapter_error, transport_failure

# A path that never exists, so the SDK never reads ~/.zuliprc or ZULIP_CONFIG.
_NO_CONFIG_FILE = "/nonexistent/scorch/zuliprc"
# What every request names itself as; the SDK's own adds the operating
# system's distribution and version.
USER_AGENT = "Scorch"
# The HTTP statuses of a redirect.
_REDIRECTS = range(300, 400)
# A cookie policy that allows no domain, so no cookie is stored or sent.
_NO_COOKIES = DefaultCookiePolicy(allowed_domains=())


class ZulipCredentials(Record):
    """What a Zulip session sends: the server's address, the account's email
    and API key, and the CA certificate file that verifies the server, None for
    the default trust. Checked where they are entered (registration)."""

    site: str
    email: str
    api_key: str = Field(repr=False)
    ca_file: Path | None = None


class Exchange(MutableRecord):
    """What one request's answer said that the SDK does not return: its HTTP
    status and Retry-After. Mutable: the response hook fills it in the worker
    thread, and the request boundary reads it once the thread returns."""

    status: int | None = None
    retry_after: str | None = None


# The request in flight. The boundary sets it before it hands the request to
# a worker thread, which runs in a copy of this context.
CURRENT_EXCHANGE: ContextVar[Exchange | None] = ContextVar(
    "zulip_exchange", default=None
)


def _on_response(response: requests.Response, *args: Any, **kwargs: Any) -> None:
    """Record the answer for the boundary, and refuse a redirect before the
    session follows it: credentials and changes never go to another address."""
    del args, kwargs
    exchange = CURRENT_EXCHANGE.get()
    if exchange is not None:
        exchange.status = response.status_code
        exchange.retry_after = response.headers.get("Retry-After")
    if response.status_code in _REDIRECTS:
        # Its connection is never used again.
        response.close()
        raise RedirectRefusedError


class _Trust(requests.adapters.HTTPAdapter):
    """Verifies the server with Python's default context: the system's
    trusted certificates, as Slack's session does, or the given CA file
    alone. ``requests`` would otherwise trust ``certifi``'s bundle."""

    def __init__(self, ca_file: Path | None) -> None:
        # Set first: the adapter builds its pool manager while it is built.
        self._context = ssl.create_default_context(
            cafile=None if ca_file is None else str(ca_file)
        )
        super().__init__()

    def init_poolmanager(
        self, connections: int, maxsize: int, block: bool = False, **pool_kwargs: Any
    ) -> None:
        super().init_poolmanager(
            connections, maxsize, block, ssl_context=self._context, **pool_kwargs
        )

    def proxy_manager_for(self, proxy: str, **proxy_kwargs: Any) -> Any:
        return super().proxy_manager_for(
            proxy, ssl_context=self._context, **proxy_kwargs
        )

    @override
    def cert_verify(self, conn: Any, url: str, verify: Any, cert: Any) -> None:
        super().cert_verify(conn, url, verify, cert)
        # ``requests`` names its own bundle here, which the connection would
        # add to the context's trust.
        conn.ca_certs = None
        conn.ca_cert_dir = None


def _silence_sdk_logger() -> None:
    """Disable the SDK's ``zulip`` logger, which it warns through, and keep
    its records from the root logger a caller may configure. The logger is
    the process's own, the SDK's module-level one, so this holds for every
    client in the process."""
    logger = logging.getLogger("zulip")
    logger.disabled = True
    logger.propagate = False


class ZulipClient(zulip.Client):
    """``zulip.Client`` whose session is Scorch's, and whose construction
    request waits ``timeout`` seconds like every other. ``wait`` waits out a
    rate limit for the request boundary."""

    def __init__(
        self,
        credentials: ZulipCredentials,
        *,
        timeout: float,
        wait: Wait = asyncio.sleep,
    ) -> None:
        # Read by ensure_session and get_server_settings, which the SDK's
        # constructor calls.
        self.credentials = credentials
        self.timeout = timeout
        self.wait = wait
        self.session = None
        _silence_sdk_logger()
        try:
            super().__init__(
                email=credentials.email,
                api_key=credentials.api_key,
                site=credentials.site,
                config_file=_NO_CONFIG_FILE,
                insecure=False,
                # Always one, as an unset bundle reads ZULIP_CERT_BUNDLE; the
                # session's own trust (_Trust) is what verifies the server.
                cert_bundle=str(credentials.ca_file or requests.certs.where()),
                retry_on_errors=False,
                verbose=False,
                client=USER_AGENT,
            )
        except BaseException:
            # The constructor's request failed: its connections close with it.
            if self.session is not None:
                self.session.close()
            raise

    def ensure_session(self) -> None:
        if self.session is not None:
            return
        session = requests.Session()
        # No .netrc, REQUESTS_CA_BUNDLE, or proxy variables of its own.
        session.trust_env = False
        session.auth = requests.auth.HTTPBasicAuth(
            self.credentials.email, self.credentials.api_key
        )
        session.verify = True
        session.mount("https://", _Trust(self.credentials.ca_file))
        # No client certificate, whatever ZULIP_CERT says.
        session.cert = None
        # The API key authenticates every request: no cookie is kept, as one
        # a proxy in front of the server set would be sent back.
        session.cookies.set_policy(_NO_COOKIES)
        session.headers["User-Agent"] = USER_AGENT
        proxy = environment_proxy(self.credentials.site)
        if proxy is not None:
            scheme = self.credentials.site.split(":", 1)[0]
            session.proxies = {scheme: proxy}
        session.hooks["response"] = [_on_response]
        self.session = session

    def get_server_settings(self) -> dict[str, Any]:
        return self.call_endpoint(
            url="server_settings", method="GET", timeout=self.timeout
        )


@asynccontextmanager
async def open_client(
    credentials: ZulipCredentials, *, timeout: float, wait: Wait = asyncio.sleep
) -> AsyncGenerator[ZulipClient]:
    """The configured client, built in a worker thread because the SDK reads
    the server's settings while it is built; its session closes on exit.

    A failure to open or close the session is sanitized, as ``request_failed``
    named by its kind; an exception raised inside the context is the
    caller's, and passes through unchanged while the session still closes.
    """
    # create_provider checked it already; library callers open this client
    # directly too, so it checks again.
    timeout = validate_timeout(timeout, label="Zulip timeout")
    try:
        client = await asyncio.to_thread(
            ZulipClient, credentials, timeout=timeout, wait=wait
        )
    except RedirectRefusedError:
        raise adapter_error("redirect_rejected") from None
    except Exception as error:  # noqa: BLE001 - Sanitization boundary: SDK failures carry the address and its configuration.
        raise transport_failure(error) from None
    try:
        yield client
    finally:
        if client.session is not None:
            try:
                client.session.close()
            except Exception as error:  # noqa: BLE001 - Sanitization boundary: a session's failure may carry the address.
                # Reported as every provider reports a failure to close, so
                # a run says that closing failed after its outcomes.
                raise transport_failure(error) from None
