"""Fake providers for the setup commands: sign-in, ``auth check``, and renewal.

The provider is the engine tests' ``FakeProvider``, registered as ``fake`` (or
under another name) in the isolated registry, so the CLI reaches it only
through the registry as it reaches a real one. The browser sign-in and
renewal hooks are registered with it and record what the CLI asked of them.
"""

from collections.abc import Callable, Mapping
from datetime import datetime

from scorch.models import Record
from scorch.providers.events import ApprovalWait, notify_approval
from scorch.providers.models import Identity, ProviderName
from scorch.providers.sign_in import BrowserApproval, CredentialField, Grant
from tests.support.cli_cleanup import FactoryCheck, Served
from tests.support.cli_harness import ConfigDirCli
from tests.support.fake import FAKE, FAKE_FIELDS, check_credentials, register_fake
from tests.support.items import LABELLED_ME
from tests.support.providers import FakeProvider
from tests.support.registry import unreachable_authorize, unreachable_refresh
from tests.support.setup import SavedFiles, saved_files


class ServedSignIn(Served[FakeProvider]):
    """A ``FakeProvider`` registered under a name, and what the CLI did with it.

    ``provider.log`` shows that a sign-in reads nothing but the identity.
    """

    def fail(self, error: BaseException) -> None:
        """Make every identity check raise ``error``."""

        def raise_error() -> None:
            raise error

        self.provider.on_identity = raise_error


def assert_nothing_written(
    cli: ConfigDirCli, served: ServedSignIn, original: SavedFiles
) -> None:
    """The command left ``cli``'s configuration directory as ``original`` and
    built no provider."""
    assert saved_files(cli.config_dir) == original
    assert served.calls == []


def serve_sign_in(
    name: ProviderName = FAKE,
    *,
    fields: tuple[CredentialField, ...] = FAKE_FIELDS,
    approval: BrowserApproval | None = None,
    identity: Identity = LABELLED_ME,
    check: FactoryCheck | None = check_credentials,
) -> ServedSignIn:
    """Register a fake provider as ``name``; only inside ``isolated_registry``.

    Its factory runs ``check``, the fake's credential checks unless a test of
    other ``fields`` replaces them. It has no selector help, so
    ``config`` shows no syntax hint.
    """
    provider = FakeProvider(identity=identity, channels=())
    provider.name = name
    served = ServedSignIn(provider, check=check)
    register_fake(
        served.factory,
        provider_class=FakeProvider,
        name=name,
        fields=fields,
        approval=approval,
        selector_help=None,
    )
    return served


class SignInCall(Record):
    """The app settings and timeout one browser sign-in was started with."""

    settings: Mapping[str, str]
    timeout: float


class RenewalCall(Record):
    """The saved grant and timeout one renewal was asked for."""

    grant: Grant
    timeout: float


class FakeBrowserSignIn:
    """A provider's browser sign-in, as a test sets it up.

    A sign-in answers ``reply`` when it is set, as is, so the CLI must refuse
    anything but a grant, and otherwise a grant of ``granted`` with the app
    settings entered, for the ``claimed`` account. ``error`` is raised instead.
    A pasted sign-in (``--no-browser``) refuses the first ``paste_attempts - 1``
    addresses with a hint. Any renewal fails the test: signing in and checking
    never renew.
    """

    def __init__(self, *, fields: tuple[CredentialField, ...], granted: dict) -> None:
        self.fields = fields
        self.granted: dict[str, str] = granted
        self.claimed: Identity | None = None
        self.expires_at: datetime | None = None
        self.error: BaseException | None = None
        self.reply: object = None
        self.paste_attempts = 1
        self.authorized: list[SignInCall] = []
        self.started: list[dict[str, str]] = []
        self.pasted: list[str] = []
        self.finished: list[float] = []

    def approval(self, *, pasted: bool = True) -> BrowserApproval:
        """The registration's approval in the browser; without ``pasted``, it
        has no --no-browser."""
        return BrowserApproval(
            fields=self.fields,
            authorize=self._authorize,
            refresh=unreachable_refresh,
            start_pasted=self._start_pasted if pasted else None,
        )

    def _grant(self, settings: Mapping[str, str]) -> Grant:
        if self.error is not None:
            raise self.error
        if self.reply is not None:
            # Invalid-result tests return something other than a Grant on purpose.
            return self.reply  # ty: ignore[invalid-explicit-return]
        return Grant(
            credentials={**self.granted, **settings},
            expires_at=self.expires_at,
            identity=self.claimed,
        )

    async def _authorize(self, settings: Mapping[str, str], timeout: float) -> Grant:
        """Approved at once, after reporting a two-minute wait for it, as a
        provider's approval in the browser does."""
        self.authorized.append(SignInCall(settings=dict(settings), timeout=timeout))
        notify_approval(ApprovalWait(seconds=120))
        try:
            return self._grant(settings)
        finally:
            notify_approval(ApprovalWait())

    def _start_pasted(self, settings: Mapping[str, str]) -> PastedAttempt:
        self.started.append(dict(settings))
        return PastedAttempt(self, dict(settings))


class PastedAttempt:
    """One ``--no-browser`` attempt of a ``FakeBrowserSignIn``."""

    url = (
        "https://chat.example/authorize?client_id=1.2&state=s&scope="
        + "history%3Aread%2C" * 30
    )
    redirect_uri = "http://localhost:8765/oauth/callback"
    valid_for = 600.0

    def __init__(self, sign_in: FakeBrowserSignIn, settings: dict[str, str]) -> None:
        self._sign_in = sign_in
        self._settings = settings

    def check(self, pasted: str) -> str | None:
        self._sign_in.pasted.append(pasted)
        if len(self._sign_in.pasted) < self._sign_in.paste_attempts:
            return "That is not the address the service sent you to"
        return None

    async def finish(self, timeout: float) -> Grant:
        self._sign_in.finished.append(timeout)
        return self._sign_in._grant(self._settings)


class FakeRenewal:
    """A provider's renewal hook, as a test sets it up.

    A renewal answers ``reply`` as is, so the CLI must refuse anything but a
    grant; ``error`` is raised instead. ``on_refresh`` runs first, as another
    command could while the renewal is in flight. Signing in fails the test.
    """

    def __init__(self, reply: object) -> None:
        self.reply = reply
        self.error: BaseException | None = None
        self.on_refresh: Callable[[], None] | None = None
        self.calls: list[RenewalCall] = []

    def approval(self) -> BrowserApproval:
        return BrowserApproval(
            fields=(), authorize=unreachable_authorize, refresh=self._refresh
        )

    async def _refresh(self, grant: Grant, timeout: float) -> Grant:
        self.calls.append(RenewalCall(grant=grant, timeout=timeout))
        if self.on_refresh is not None:
            self.on_refresh()
        if self.error is not None:
            raise self.error
        # Invalid-result tests return something other than a Grant on purpose.
        return self.reply  # ty: ignore[invalid-explicit-return]
