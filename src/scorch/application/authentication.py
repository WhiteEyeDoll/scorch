"""Credential preparation and the binding between a sign-in and an account."""

from collections.abc import AsyncGenerator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

from scorch.application.config import (
    ConfigError,
    WorkspaceSelection,
    directory_lock,
    stoppable_waits,
)
from scorch.application.credentials import (
    RecordedAccount,
    SignIn,
    load_sign_in,
    save_sign_in,
)
from scorch.application.errors import (
    RESET_ACCOUNT,
    SIGN_IN,
    SIGN_IN_AGAIN,
    ApplicationCode,
    ApplicationError,
)
from scorch.application.events import notify_stage
from scorch.providers.base import ChatProvider
from scorch.providers.models import Identity, OpaqueId, ProviderName
from scorch.providers.registry import create_provider, registration_of
from scorch.providers.sign_in import BrowserApproval, Grant, SignInMethod


class SupersededError(ConfigError):
    """The saved sign-in changed while a renewal was in flight."""


_OTHER_ACCOUNT = (
    "The signed-in account is not the one recorded for this workspace; sign in "
    f"to the recorded account with {SIGN_IN}, or {RESET_ACCOUNT} to switch this "
    "workspace to the new one."
)
_MOVED = "Refreshed credentials belong to a different user or workspace."


def check_identity(
    account: RecordedAccount,
    identity: Identity,
    *,
    refusal: str = _OTHER_ACCOUNT,
    code: ApplicationCode = "identity_mismatch",
    workspace_name: str | None = None,
) -> None:
    """Refuse a live account that differs from any recorded ID, with
    ``refusal`` under ``code``, and the live workspace's name when the
    refusal is about it."""
    if account.conflicts_with(RecordedAccount.of(identity)):
        raise ApplicationError(refusal, code=code, workspace_name=workspace_name)


async def live_identity(
    provider: ProviderName, credentials: Mapping[str, str], timeout: float
) -> Identity:
    """The account ``credentials`` sign in as, read from the service."""
    async with create_provider(provider, credentials, timeout=timeout) as service:
        return await service.get_identity()


def checked_grant(value: object, refusal: str) -> Grant:
    """``value`` as a provider's sign-in grant; anything else is refused."""
    if not isinstance(value, Grant):
        raise ApplicationError(refusal, code="invalid_provider_data")
    return value


NOT_SIGNED_IN = f"No saved credentials for this workspace; run {SIGN_IN} to sign in."


@asynccontextmanager
async def bound_provider(
    context: AbstractAsyncContextManager[ChatProvider],
    account: RecordedAccount,
    *,
    pinned_workspace: OpaqueId | None = None,
) -> AsyncGenerator[ChatProvider]:
    """Enter a provider context, refusing an account other than the recorded one.

    ``pinned_workspace`` is the workspace ``pins.yaml`` was verified in; pins
    from another workspace are stale and stop the run.
    """
    async with context as provider:
        if account.has_ids or pinned_workspace is not None:
            notify_stage("checking_account")
            identity = await provider.get_identity()
            check_identity(account, identity)
            if pinned_workspace is not None and pinned_workspace != (
                identity.workspace_id
            ):
                raise ConfigError(
                    "pins.yaml was written for another workspace than the one these "
                    "credentials sign in to; run 'scorch pin' again.",
                    code="stale_pins",
                )
        yield provider


async def signed_in_provider(
    selection: WorkspaceSelection,
    config_dir: Path,
    timeout: float,
    *,
    pinned_workspace: OpaqueId | None = None,
) -> AbstractAsyncContextManager[ChatProvider]:
    """The selected workspace's provider, signed in and bound to its account.

    A browser sign-in that is due is renewed, verified, and saved before this
    returns, so that much reaches the service at once; everything else waits
    until the returned context is entered.
    """
    sign_in = await prepare_sign_in(selection, config_dir, timeout)
    return bound_provider(
        create_provider(selection.provider, sign_in.credentials, timeout=timeout),
        sign_in.account,
        pinned_workspace=pinned_workspace,
    )


async def prepare_sign_in(
    selection: WorkspaceSelection, config_dir: Path, timeout: float
) -> SignIn:
    """The saved sign-in, renewed and saved first when a browser token is due.

    Refresh tokens can be single-use. Only ``credentials.yaml`` (and the
    keychain) change; a replacement saved by another sign-in meanwhile is never
    overwritten.
    """
    original = load_sign_in(config_dir, selection)
    if original is None:
        raise ConfigError(NOT_SIGNED_IN)
    method = saved_method(selection, original)
    if method is None or not isinstance(method.flow, BrowserApproval):
        return original
    flow = method.flow
    notify_stage("renewing")
    try:
        grant = await _refresh(flow, original.grant(), timeout)
    except Exception:
        # Another command may have renewed these credentials first and spent
        # the refresh token this one used; its saved renewal is then the one
        # to use, whatever this refresh failed with.
        newer = _newer_renewal(config_dir, selection, original)
        if newer is not None:
            return newer
        raise
    if grant == original.grant():
        return original
    if grant.identity is not None:
        check_identity(original.account, grant.identity, refusal=_MOVED)
    updated = original.renewed(grant)

    # The rotation has happened and the old refresh token may be spent, so
    # discarding the replacement when its account cannot be confirmed (timeout,
    # dropped connection, interruption) could force a new sign-in. Keeping it is
    # safe: it keeps the recorded account, and every command checks it against
    # the live account before use. Only a proven mismatch below is refused.
    try:
        identity = await live_identity(selection.provider, updated.credentials, timeout)
    except BaseException as error:  # noqa: BLE001 - Uncertain outcome: the rotation happened.
        return _keep_unconfirmed(
            config_dir, selection, original, updated=updated, error=error
        )
    check_identity(original.account, identity, refusal=_MOVED)
    return _save_or_adopt(config_dir, selection, original, updated=updated)


def saved_method(selection: WorkspaceSelection, sign_in: SignIn) -> SignInMethod | None:
    """The provider's sign-in method that made ``sign_in``; None for a
    provider without sign-in methods, whose credentials were written by hand
    and are never renewed. A method the provider does not offer, such as any
    sign-in saved before methods had names, is refused before anything is
    sent."""
    registered = registration_of(selection.provider)
    if not registered.sign_in:
        return None
    method = registered.method(sign_in.method)
    if method is None:
        raise ConfigError(
            "The saved sign-in was made with a sign-in method this provider does "
            "not offer, as is every sign-in saved before Scorch v0.2.0; "
            f"{SIGN_IN_AGAIN}."
        )
    return method


async def _refresh(approval: BrowserApproval, grant: Grant, timeout: float) -> Grant:
    """The renewed grant; a renewal that answers something else is refused."""
    return checked_grant(
        await approval.refresh(grant, timeout),
        f"Credential refresh returned invalid data; {SIGN_IN_AGAIN}.",
    )


def _keep_unconfirmed(
    config_dir: Path,
    selection: WorkspaceSelection,
    original: SignIn,
    *,
    updated: SignIn,
    error: BaseException,
) -> SignIn:
    """Save a rotation whose account check failed with ``error``, then raise.

    An interrupt is raised again as it was. Returns only when another command
    saved a newer renewal meanwhile, which is then the one to use.
    """
    try:
        _save_rotated(config_dir, selection, original, updated=updated)
    except ConfigError as save_error:
        if not isinstance(error, Exception):
            raise error from None
        newer = (
            _newer_renewal(config_dir, selection, original)
            if isinstance(save_error, SupersededError)
            else None
        )
        if newer is None:
            raise
        return newer
    # The rotation is saved; the failure is reported as what it was, and the
    # next run confirms the account.
    raise error


def _save_or_adopt(
    config_dir: Path,
    selection: WorkspaceSelection,
    original: SignIn,
    *,
    updated: SignIn,
) -> SignIn:
    """Save a rotation, or adopt the newer renewal another command saved."""
    try:
        _save_rotated(config_dir, selection, original, updated=updated)
    except SupersededError:
        newer = _newer_renewal(config_dir, selection, original)
        if newer is None:
            raise
        return newer
    return updated


def _newer_renewal(
    config_dir: Path, selection: WorkspaceSelection, original: SignIn
) -> SignIn | None:
    """The saved sign-in, if another command renewed this one meanwhile.

    Only a renewal of the same recorded account with a later expiry counts;
    anything else (a different sign-in, an unreadable record) is not adopted.
    """
    try:
        saved = load_sign_in(config_dir, selection)
    except ConfigError:
        return None
    if (
        saved is None
        or saved == original
        or saved.method != original.method
        or not original.account.has_ids
        or saved.account != original.account
        or saved.expires_at is None
        or original.expires_at is None
    ):
        return None
    return saved if saved.expires_at > original.expires_at else None


_UNSAVED = (
    "Renewed credentials could not be saved, and the previous refresh token may "
    f"already be spent; {SIGN_IN_AGAIN}."
)


def _save_rotated(
    config_dir: Path,
    selection: WorkspaceSelection,
    original: SignIn,
    *,
    updated: SignIn,
) -> None:
    """Save a rotation unless another sign-in replaced the record meanwhile.

    The old refresh token may already be spent, so any other failure to save
    says that signing in again is the way back, never that nothing changed.
    """
    try:
        # A stop lets this save finish however long the lock or the keychain
        # takes: once the old refresh token is spent, the rotation is the
        # only sign-in left.
        with stoppable_waits(None), directory_lock(config_dir):
            superseded = load_sign_in(config_dir, selection) != original
            if not superseded:
                save_sign_in(config_dir, selection, updated)
    except ConfigError:
        raise ConfigError(_UNSAVED) from None
    if superseded:
        raise SupersededError(
            "Saved credentials changed during refresh; retry with the current "
            "configuration."
        )
