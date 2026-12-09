"""Slack public-client OAuth sign-in and renewal; manual token auth stays separate.

Enable PKCE in the Slack app's OAuth & Permissions settings and explicitly
register DEFAULT_REDIRECT_URI (or the configured fixed localhost URI). Desktop
PKCE requests use only user scopes and never require or transmit a client secret.
The listener lives in ``oauth_callback`` and the token exchanges in
``oauth_tokens``.
"""

import asyncio
import base64
import hashlib
import math
import re
import secrets
import time
import webbrowser
from collections.abc import Callable, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field
from slack_sdk.oauth.authorize_url_generator import AuthorizeUrlGenerator

from scorch.errors import BrowserUnavailableError, RefusedInputError
from scorch.models import Record
from scorch.providers.events import ApprovalWait, notify_approval
from scorch.providers.sign_in import Grant
from scorch.providers.slack.errors import adapter_error
from scorch.providers.slack.oauth_callback import (
    Redirect,
    listening,
    loopback_host,
    redirect_query,
)
from scorch.providers.slack.oauth_tokens import (
    CodeExchange,
    exchange_code,
    exchange_refresh_token,
)
from scorch.providers.slack.scopes import USER_SCOPES
from scorch.providers.slack.validation import token_shaped
from scorch.providers.values import DEFAULT_TIMEOUT, validate_timeout

# A loopback callback port a user's process may bind.
_UNPRIVILEGED_PORTS = range(1024, 65536)

DEFAULT_REDIRECT_URI: str = "http://localhost:8765/oauth/callback"
_NO_BROWSER = "Could not open a browser for the Slack sign-in on this machine."
# Renew this long before expiry, so a run that starts just before it keeps its
# token for its first minutes. Nothing renews during a run: one that outlasts
# the token stops with token_expired.
RENEWAL_MARGIN = 600
# A redirect address is short; anything longer is not one.
_PASTE_LIMIT = 2048


def _client_id(value: object) -> str:
    # Slack OAuth client IDs are a pair of decimal components, not app IDs (A...).
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+", value):
        raise RefusedInputError("Slack OAuth requires a numeric.numeric client_id.")
    return value


def _timeout(value: object, *, label: str) -> float:
    # A sign-in runs before any provider exists, so create_provider has not
    # checked these; the shared rule does, in its own words.
    try:
        return validate_timeout(value, label=label)
    except ValueError as error:
        raise RefusedInputError(str(error)) from None


# What each timeout is called when it is refused.
_REQUEST = "Slack OAuth timeout"
_APPROVAL = "Slack OAuth authorization timeout"


class _RedirectUri(Record):
    """A registered loopback redirect URI, and the port and path it listens on."""

    uri: str
    port: int
    path: str


def _redirect(value: object) -> _RedirectUri:
    message = (
        "Slack OAuth redirect_uri must be an explicitly registered http://localhost "
        "URI with a fixed port from 1024 to 65535 and an absolute callback path; "
        "dot path segments, query, fragment and userinfo are not allowed."
    )
    if not isinstance(value, str) or not value.isascii():
        raise RefusedInputError(message)
    # Match before urlsplit, which otherwise silently strips some control characters.
    match = re.fullmatch(
        r"http://localhost:([1-9][0-9]{3,4})"
        r"(/(?:[A-Za-z0-9._~!$&'()*+,;=:@/-]|%[0-9A-Fa-f]{2})*)",
        value,
    )
    if match is None or match[2].startswith("//"):
        raise RefusedInputError(message)
    # Browsers remove dot segments; reject them without rewriting the registered URI.
    if re.search(r"/(?:\.|%2[eE]){1,2}(?:/|$)", match[2]):
        raise RefusedInputError(message)
    port = int(match[1])
    if port not in _UNPRIVILEGED_PORTS:
        raise RefusedInputError(message)
    return _RedirectUri(uri=value, port=port, path=match[2])


class _Attempt(Record):
    """One authorization attempt: where Slack sends the browser, and its secrets."""

    client_id: str
    registered_redirect: _RedirectUri
    state: str = Field(repr=False)
    verifier: str = Field(repr=False)
    # The approval link carries the state.
    url: str = Field(repr=False)

    async def exchange(self, code: str, timeout: float, *, now: float) -> Grant:
        """Trade the attempt's one-use code for a user token, exactly once.

        ``now`` is the wall-clock time a renewing token's lifetime counts from.
        """
        return await exchange_code(
            CodeExchange(
                client_id=self.client_id,
                redirect_uri=self.registered_redirect.uri,
                code=code,
                verifier=self.verifier,
            ),
            timeout=timeout,
            now=now,
        )


def _attempt(credentials: Mapping[str, str]) -> _Attempt:
    client_id = _client_id(credentials.get("client_id"))
    redirect = _redirect(credentials.get("redirect_uri", DEFAULT_REDIRECT_URI))
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    generated = urlsplit(
        AuthorizeUrlGenerator(client_id=client_id, user_scopes=USER_SCOPES).generate(
            state
        )
    )
    # The SDK concatenates redirect_uri without encoding it. Add it only after
    # parsing the generated query, then encode every value (including PKCE).
    query = parse_qsl(generated.query, keep_blank_values=True)
    query.extend(
        [
            ("redirect_uri", redirect.uri),
            ("code_challenge", challenge),
            ("code_challenge_method", "S256"),
        ]
    )
    url = urlunsplit(generated._replace(query=urlencode(query)))
    return _Attempt(
        client_id=client_id,
        registered_redirect=redirect,
        state=state,
        verifier=verifier,
        url=url,
    )


async def _open_browser(url: str, opener: Callable[[str], bool] | None) -> None:
    try:
        # Injected openers run inline (tests drive the callback from them);
        # the real launcher can block on xdg-open, so it leaves the loop.
        opened = (
            await asyncio.to_thread(webbrowser.open, url)
            if opener is None
            else opener(url)
        )
    except Exception:  # noqa: BLE001 - Sanitization boundary: launch errors may contain the private URL.
        raise BrowserUnavailableError(_NO_BROWSER) from None
    if not opened:
        raise BrowserUnavailableError(_NO_BROWSER)


async def authorize(
    credentials: Mapping[str, str],
    timeout: float = DEFAULT_TIMEOUT,
    *,
    browser_opener: Callable[[str], bool] | None = None,
    authorization_timeout: float = 180.0,
    clock: Callable[[], float] = time.time,
) -> Grant:
    """Authorize a Slack user in the browser using public-client PKCE (no cookie).

    ``clock`` is the wall clock a renewing token's expiry is computed from.
    """
    attempt = _attempt(credentials)
    timeout = _timeout(timeout, label=_REQUEST)
    authorization_timeout = _timeout(authorization_timeout, label=_APPROVAL)
    async with listening(
        attempt.registered_redirect.path,
        attempt.registered_redirect.port,
        attempt.state,
    ) as callback:
        await _open_browser(attempt.url, browser_opener)
        notify_approval(ApprovalWait(seconds=math.ceil(authorization_timeout)))
        try:
            async with asyncio.timeout(authorization_timeout):
                redirect = await callback.result
        except TimeoutError:
            raise adapter_error("oauth_callback_timeout") from None
        finally:
            notify_approval(ApprovalWait())
    # The listener is closed before the code is exchanged.
    if redirect.denied or redirect.code is None:
        raise adapter_error("oauth_authorization_denied")
    return await attempt.exchange(redirect.code, timeout, now=clock())


def _pasted_result(text: str, attempt: _Attempt) -> Redirect | None:
    """This attempt's redirect in a pasted address; None if it is not one.

    A missing or cut-off ``state``, or one with characters stuck to its end,
    is a copying mistake and may be pasted again. A redirect for another
    attempt (a different ``state``) is refused outright: it is never sent to
    Slack and cannot be retried.
    """
    text = text.strip()
    if len(text) > _PASTE_LIMIT or not token_shaped(text) or "#" in text:
        return None
    try:
        parsed = urlsplit(text)
        if (
            parsed.scheme != "http"
            or parsed.netloc != loopback_host(attempt.registered_redirect.port)
            or parsed.path != attempt.registered_redirect.path
        ):
            return None
        redirect = redirect_query(parsed.query)
    except ValueError, UnicodeError:
        return None
    if redirect is None:
        return None
    supplied_state = redirect.state
    # A copy cut short, or with anything stuck to its end, is a copying mistake
    # to paste again. Another attempt's state cannot start with this one's (43
    # random characters), so only a state that does not is another attempt.
    if supplied_state != attempt.state and (
        attempt.state.startswith(supplied_state)
        or supplied_state.startswith(attempt.state)
    ):
        return None
    if not secrets.compare_digest(supplied_state.encode(), attempt.state.encode()):
        raise adapter_error("oauth_state_mismatch")
    return redirect


class PastedAuthorization:
    """One sign-in approved on another device and finished from a pasted address.

    Implements the shared ``PastedSignIn`` contract. Nothing listens locally:
    the browser's redirect fails to load, and the user pastes the address it
    tried to open. ``check`` runs synchronously, so the CLI can prompt outside
    the event loop; ``finish`` exchanges the accepted code once. The code is
    useless without this attempt's PKCE verifier, and Slack's codes last ten
    minutes, so a paste after that is refused before any request.

    ``deadline_clock`` measures that deadline; ``clock`` is the wall clock a
    renewing token's expiry is computed from.
    """

    def __init__(
        self,
        credentials: Mapping[str, str],
        *,
        authorization_timeout: float = 600.0,
        deadline_clock: Callable[[], float] = time.monotonic,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._attempt = _attempt(credentials)
        self.valid_for = _timeout(authorization_timeout, label=_APPROVAL)
        self.url = self._attempt.url
        self.redirect_uri = self._attempt.registered_redirect.uri
        self._deadline_clock = deadline_clock
        self._clock = clock
        self._deadline = deadline_clock() + self.valid_for
        self._code: str | None = None
        self._finished = False

    def _check_deadline(self) -> None:
        if self._deadline_clock() > self._deadline:
            raise adapter_error("oauth_authorization_timeout")

    def check(self, pasted: str) -> str | None:
        """None once ``pasted`` is this attempt's redirect; otherwise a hint."""
        self._check_deadline()
        redirect = _pasted_result(pasted, self._attempt)
        if redirect is None:
            return (
                "That is not exactly the address Slack sent you to; paste only "
                f"the whole address, starting with {self.redirect_uri}"
            )
        if redirect.denied or redirect.code is None:
            raise adapter_error("oauth_authorization_denied")
        self._code = redirect.code
        return None

    async def finish(self, timeout: float) -> Grant:
        if self._code is None or self._finished:
            raise RefusedInputError("No usable redirect address was accepted.")
        # Check everything local before the attempt is used up.
        timeout = _timeout(timeout, label=_REQUEST)
        self._check_deadline()
        self._finished = True
        return await self._attempt.exchange(self._code, timeout, now=self._clock())


async def refresh(
    grant: Grant,
    timeout: float = DEFAULT_TIMEOUT,
    *,
    clock: Callable[[], float] = time.time,
) -> Grant:
    """Rotate a due user token once, for exactly the account it was granted to.

    ``clock`` is the wall clock the token's expiry is compared with.
    """
    if grant.expires_at is None:
        return grant
    current = clock()
    if grant.expires_at.timestamp() > current + RENEWAL_MARGIN:
        return grant
    client_id = _client_id(grant.credentials.get("client_id"))
    refresh_token = grant.credentials.get("refresh_token")
    if not refresh_token or not token_shaped(refresh_token):
        raise RefusedInputError(
            "The Slack OAuth token is due for renewal but has no valid renewal "
            "token; sign in again."
        )
    return await exchange_refresh_token(
        grant,
        client_id=client_id,
        refresh_token=refresh_token,
        timeout=_timeout(timeout, label=_REQUEST),
        now=current,
    )
