"""Signing a workspace in, and checking the saved sign-in.

``sign_in`` chooses the workspace and the provider's sign-in method, takes
the method's values as given, or asks the front end for the rest, runs the
method's approval, verifies the account, and saves the credentials; then
``add_workspace`` adds a new workspace to config.yaml. ``check_sign_in``
verifies the saved sign-in and changes nothing. What only the front end can
do, asking a person or showing a link, reaches them as ``SignInPrompts``.
"""

from collections.abc import Callable, Mapping, MutableMapping, Sequence
from pathlib import Path

from pydantic import Field

from scorch.application.authentication import (
    NOT_SIGNED_IN,
    check_identity,
    checked_grant,
    live_identity,
    saved_method,
)
from scorch.application.config import (
    ConfigError,
    WorkspaceSelection,
    config_file,
    load_config,
    saved_workspace,
)
from scorch.application.credentials import (
    RecordedAccount,
    SignIn,
    check_store,
    load_sign_in,
    recorded_account,
    save_sign_in,
    store_of,
)
from scorch.application.errors import (
    RESET_ACCOUNT,
    SIGN_IN_AGAIN,
    ApplicationCode,
    ApplicationError,
    SettingAdvice,
    provider_code,
)
from scorch.application.workspaces import choose_workspace
from scorch.errors import AuthenticationError, BrowserUnavailableError
from scorch.models import Record, StringMap, empty_map
from scorch.providers.models import Identity
from scorch.providers.registration import Registration
from scorch.providers.registry import registration_of
from scorch.providers.sign_in import (
    BrowserApproval,
    CredentialField,
    EnteredValues,
    Grant,
    PastedSignIn,
    SignInMethod,
)
from scorch.values import DisplayText

# The refusal of a sign-in with a provider that offers no sign-in method.
NO_SIGN_IN = (
    "This provider has no interactive sign-in. Write its credentials into "
    "credentials.yaml, then use auth check."
)


class SignInRequest(Record):
    """What one sign-in was asked for: a new workspace's provider; a method
    by name, else the provider's default; whether to approve on another
    device; whether to start over; the method's values given as options, by
    key; and whether its secrets are given apart from any prompt, which
    ``SignInPrompts.value`` then reads."""

    provider: str | None = None
    method: str | None = None
    no_browser: bool = False
    reset: bool = False
    values: StringMap = Field(default_factory=empty_map)
    secrets_stdin: bool = False


class SignInLink(Record):
    """What a person needs to approve a sign-in on another device: the
    approval link, the address the browser is sent to, and how many seconds
    the attempt lasts."""

    url: DisplayText
    redirect_uri: DisplayText
    valid_for: float = Field(gt=0, allow_inf_nan=False)


class SignInPrompts(Record):
    """What a sign-in asks of the front end.

    ``alias`` asks for the workspace's alias, when none is named or saved,
    and ``provider`` which of the installed providers a new workspace is
    for. ``value`` gives a method's field that was not given with the
    request, from the value saved before, if any: the answer, or None for
    none. ``approver`` refuses when nobody can approve a sign-in in a
    browser; it receives the provider's methods that need no approval, the
    other ways to sign in. ``paste`` shows the link of a sign-in approved on
    another device, and asks for the address the browser ends on until the
    given check, which explains why an address is unusable, returns None.
    ``notice`` tells the person something they should know before going on.
    Each raises to refuse, such as when nobody can answer.
    """

    alias: Callable[[], str]
    provider: Callable[[Sequence[str]], str]
    value: Callable[[CredentialField, str | None], str | None]
    approver: Callable[[Sequence[str]], None]
    paste: Callable[[SignInLink, Callable[[str], str | None]], None]
    notice: Callable[[str], None]


class Verified(Record):
    """A workspace and the live account its credentials were verified as."""

    selection: WorkspaceSelection
    identity: Identity


class _SignedIn(Record):
    """A verified sign-in, and the live account it verified as."""

    sign_in: SignIn
    identity: Identity


def _require_fields(
    fields: tuple[CredentialField, ...], credentials: Mapping[str, str]
) -> None:
    if any(
        field.required and field.applies(credentials) and not credentials.get(field.key)
        for field in fields
    ):
        raise ConfigError(
            "Required credentials are missing; no credentials were saved."
        )


_NOT_RENEWED = (
    "The saved access token was refused, possibly because it expired, and "
    "'auth check' does not renew it. The next command renews it automatically; "
    f"if that fails, {SIGN_IN_AGAIN}."
)


async def check_sign_in(
    config_dir: Path, workspace: str | None, timeout: float
) -> Verified:
    """Verify the saved sign-in and its recorded account; change nothing."""
    selection = saved_workspace(config_dir, workspace)
    sign_in = load_sign_in(config_dir, selection)
    if sign_in is None:
        raise ConfigError(NOT_SIGNED_IN)
    method = saved_method(selection, sign_in)
    if method is not None and isinstance(method.flow, EnteredValues):
        _require_fields(method.flow.fields, sign_in.credentials)
    try:
        identity = await live_identity(selection.provider, sign_in.credentials, timeout)
    except AuthenticationError as error:
        if method is None or not method.renews:
            raise
        # The check renews nothing by design; every other command renews a
        # browser sign-in's token first, so this is not yet a failed sign-in,
        # and the usual "sign in again" hint would be the wrong advice.
        raise ApplicationError(
            _NOT_RENEWED,
            code="authentication_failed",
            provider_code=provider_code(error),
        ) from None
    check_identity(sign_in.account, identity)
    return Verified(selection=selection, identity=identity)


def _app_settings(saved: SignIn | None, approval: BrowserApproval) -> dict[str, str]:
    """The saved values that are an approval's app settings, such as a client
    ID: never a session's secrets."""
    if saved is None:
        return {}
    kept = saved.credentials
    return {
        field.key: kept[field.key] for field in approval.fields if field.key in kept
    }


def _starting_values(
    saved: SignIn | None, method: SignInMethod, *, reset: bool
) -> dict[str, str]:
    """The saved values a sign-in starts from, before any prompt.

    Signing in again with the same method keeps its values, so a prompt can
    keep each one; an approval keeps only its app settings, also when
    starting over, never a session's secrets. Another method, or starting
    over, starts typed values from nothing: a renewing sign-in's secrets
    expire without their renewal.
    """
    flow = method.flow
    if isinstance(flow, BrowserApproval):
        return _app_settings(saved, flow)
    if saved is None or reset:
        return {}
    if saved.method == method.name:
        return dict(saved.credentials)
    return {}


def _chosen_method(registered: Registration, name: str | None) -> SignInMethod:
    """The method ``name`` names, else the provider's default."""
    default = registered.default_method
    if default is None:
        raise ConfigError(NO_SIGN_IN)
    if name is None:
        return default
    method = registered.method(name)
    if method is None:
        raise ApplicationError(
            "The workspace's provider has no sign-in method by that name; its "
            f"methods are {', '.join(method.name for method in registered.sign_in)}.",
            code="invalid_options",
        )
    return method


def _without_browser(
    problem: str,
    registered: Registration,
    method: SignInMethod,
    *,
    code: ApplicationCode,
) -> ApplicationError:
    """The refusal of ``problem`` when no browser opens for ``method``, with
    what to do instead: approve on another device, or sign in another way."""
    others = [other.name for other in registered.sign_in if other is not method]
    hints: list[str] = []
    give: list[str] = []
    if method.approves_elsewhere:
        hints.append(f"approve the {method.name} sign-in on another device")
        give.append("no_browser")
    if others:
        hints.append(f"sign in with the {' or '.join(others)} method")
        give.append("method")
    message = f"{problem} Instead, {' or '.join(hints)}." if hints else problem
    return ApplicationError(message, code=code, advice=SettingAdvice(give=tuple(give)))


def _check_values(method: SignInMethod, request: SignInRequest) -> None:
    """Refuse values given for another method, and secrets given apart for a
    method that takes none, before any prompt."""
    keys = {field.key for field in method.flow.fields}
    other = [key for key in request.values if key not in keys]
    if other:
        raise ApplicationError(
            f"The {method.name} sign-in does not take some of the values given.",
            code="invalid_options",
            advice=SettingAdvice(leave_out=tuple(other)),
        )
    if request.secrets_stdin and not any(field.secret for field in method.flow.fields):
        raise ApplicationError(
            f"The {method.name} sign-in takes no secret values.",
            code="invalid_options",
            advice=SettingAdvice(leave_out=("secrets_stdin",)),
        )


def _fill_fields(
    fields: tuple[CredentialField, ...],
    credentials: MutableMapping[str, str],
    *,
    request: SignInRequest,
    prompts: SignInPrompts,
) -> None:
    """Fill each applicable field in order, updating ``credentials`` in place.

    A value given with the request counts as it is; the front end gives the
    others. A field that no longer applies, judged by the values before it,
    loses its stale value, and a value given for it is refused.
    """
    for field in fields:
        if not field.applies(credentials):
            if field.key in request.values:
                raise ApplicationError(
                    f"{field.label} does not apply with the values given before it.",
                    code="invalid_options",
                    advice=SettingAdvice(leave_out=(field.key,)),
                )
            credentials.pop(field.key, None)
            continue
        value = request.values.get(field.key)
        if value is None:
            value = prompts.value(field, credentials.get(field.key))
        if value:
            credentials[field.key] = value
        else:
            credentials.pop(field.key, None)


def _pasted_link(attempt: PastedSignIn) -> SignInLink:
    """``attempt``'s link, or a refusal: a provider's protocol attributes are
    not checked at runtime, and they are shown to the person."""
    try:
        return SignInLink(
            url=attempt.url,
            redirect_uri=attempt.redirect_uri,
            valid_for=attempt.valid_for,
        )
    except Exception:  # noqa: BLE001 - Sanitization boundary: a provider's attributes may raise private errors.
        raise ApplicationError(
            "The provider returned an invalid sign-in link.",
            code="invalid_provider_data",
        ) from None


async def _browser_grant(
    approval: BrowserApproval,
    settings: Mapping[str, str],
    timeout: float,
    *,
    prompts: SignInPrompts,
    pasted: bool,
) -> Grant:
    """Run the provider's approval in the browser; refuse anything but a grant."""
    if pasted and approval.start_pasted is not None:
        attempt = approval.start_pasted(settings)
        prompts.paste(_pasted_link(attempt), attempt.check)
        grant = await attempt.finish(timeout)
    else:
        grant = await approval.authorize(settings, timeout)
    return checked_grant(grant, "Browser authentication returned invalid credentials.")


async def _grant(
    method: SignInMethod,
    values: Mapping[str, str],
    *,
    prompts: SignInPrompts,
    pasted: bool,
    timeout: float,
) -> Grant:
    """Approve in the browser, or take the typed values as they are."""
    flow = method.flow
    if isinstance(flow, EnteredValues):
        return Grant(credentials=values)
    return await _browser_grant(flow, values, timeout, prompts=prompts, pasted=pasted)


async def _verified_sign_in(
    selection: WorkspaceSelection,
    grant: Grant,
    *,
    method: str,
    timeout: float,
) -> _SignedIn:
    """The sign-in a grant makes, once the provider verified its account.

    The account a browser sign-in names must be the one the provider then
    verifies.
    """
    identity = await live_identity(selection.provider, grant.credentials, timeout)
    if grant.identity is not None:
        check_identity(
            RecordedAccount.of(grant.identity),
            identity,
            refusal=(
                "Browser authentication identity did not match verification; "
                "no credentials were saved."
            ),
            code="authentication_failed",
        )
    return _SignedIn(
        sign_in=SignIn(
            method=method,
            account=RecordedAccount.of(identity),
            expires_at=grant.expires_at,
            credentials=grant.credentials,
        ),
        identity=identity,
    )


def _switch_refusal(selection: WorkspaceSelection, identity: Identity) -> str:
    return (
        f"This sign-in is for another account (workspace ID "
        f"{identity.workspace_id}, user ID {identity.user_id}) than "
        f"{selection.label} was signed in to; no credentials were saved. Sign in "
        f"to the original account, or {RESET_ACCOUNT} to switch this alias."
    )


def _check_same_account(
    selection: WorkspaceSelection,
    identity: Identity,
    *,
    known: Sequence[RecordedAccount | None],
) -> None:
    """Refuse a sign-in as another account than one ``known`` for the
    workspace.

    Such as the wrong workspace approved in a browser, it would silently move
    the alias and every saved selector with it; switching takes starting
    over.
    """
    for previous in known:
        if previous is not None:
            check_identity(
                previous,
                identity,
                refusal=_switch_refusal(selection, identity),
                workspace_name=identity.workspace,
            )


def _renews(saved: SignIn, registered: Registration) -> bool:
    method = registered.method(saved.method)
    return method is not None and method.renews


async def sign_in(
    config_dir: Path,
    workspace: str | None,
    request: SignInRequest,
    *,
    prompts: SignInPrompts,
    timeout: float,
) -> Verified:
    """Take or ask for credentials, or approve in the browser, verify, and
    save them.

    Signing in comes first: ``add_workspace`` adds a new workspace to
    config.yaml once its credentials are verified and saved, and its
    channels are chosen afterwards.
    """
    config = load_config(config_file(config_dir), missing_ok=True)
    selection = choose_workspace(
        config,
        workspace,
        provider=request.provider,
        ask_alias=prompts.alias,
        ask_provider=prompts.provider,
    )
    # Fail before prompting or verifying when the chosen store is unusable.
    check_store(store_of(config_dir, selection))
    registered = registration_of(selection.provider)
    method = _chosen_method(registered, request.method)
    flow = method.flow
    _check_values(method, request)
    if request.no_browser and not method.approves_elsewhere:
        raise _without_browser(
            f"The {method.name} sign-in has no approval to move to another device.",
            registered,
            method,
            code="invalid_options",
        )
    # Secrets in an unavailable store cannot be kept; new ones replace them.
    saved = load_sign_in(config_dir, selection, missing_ok=True)
    # Read from credentials.yaml itself, so an unreadable entry still has one.
    recorded = recorded_account(config_dir, selection)
    if saved is not None and saved.method != method.name and _renews(saved, registered):
        prompts.notice(
            "The saved sign-in renews itself through its own method; signing in "
            "with another one replaces it."
        )
    # The values the prompts start from: kept settings, never an old session.
    values = _starting_values(saved, method, reset=request.reset)
    _fill_fields(flow.fields, values, request=request, prompts=prompts)
    _require_fields(flow.fields, values)
    if isinstance(flow, BrowserApproval):
        # Someone must approve, in a browser here or by pasting its address.
        prompts.approver(
            tuple(
                other.name
                for other in registered.sign_in
                if isinstance(other.flow, EnteredValues)
            )
        )
    try:
        grant = await _grant(
            method,
            values,
            prompts=prompts,
            pasted=request.no_browser,
            timeout=timeout,
        )
    except BrowserUnavailableError as error:
        raise _without_browser(
            str(error), registered, method, code="invalid_configuration"
        ) from None
    signed_in = await _verified_sign_in(
        selection, grant, method=method.name, timeout=timeout
    )
    if not request.reset:
        known = (recorded, None if saved is None else saved.account)
        _check_same_account(selection, signed_in.identity, known=known)
    save_sign_in(config_dir, selection, signed_in.sign_in)
    return Verified(selection=selection, identity=signed_in.identity)
