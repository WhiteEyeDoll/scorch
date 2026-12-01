"""Sign in and save verified credentials, or check the saved ones."""

import asyncio
from collections.abc import Callable, Mapping, MutableMapping
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import Field
from rich.text import Text

from scorch.cli import console as consoles
from scorch.cli.authentication import (
    NOT_SIGNED_IN,
    check_identity,
    checked_grant,
    live_identity,
)
from scorch.cli.codes import CliError
from scorch.cli.commands.setup import (
    choose_workspace,
    report_setup,
    require_terminal,
)
from scorch.cli.config import (
    ConfigError,
    WorkspaceConfig,
    WorkspaceSelection,
    config_file,
    directory_lock,
    load_config,
    save_config,
    upsert_workspace,
)
from scorch.cli.console import escape_controls, read_answer
from scorch.cli.credentials import (
    RecordedAccount,
    SignIn,
    SignInMethod,
    check_store,
    load_sign_in,
    recorded_account,
    save_sign_in,
    store_of,
)
from scorch.cli.failures import Activity, guarded, provider_code, report_error
from scorch.cli.invocation import CliOptions
from scorch.cli.reports import SetupOutcome, SetupStatus
from scorch.cli.theme import palette
from scorch.cli.wording import RESET_ACCOUNT, SIGN_IN_AGAIN
from scorch.errors import (
    AuthenticationError,
    BrowserUnavailableError,
)
from scorch.models import Record
from scorch.providers.models import Identity
from scorch.providers.registry import registration_of
from scorch.providers.sign_in import BrowserAuth, CredentialField, Grant, PastedSignIn
from scorch.values import DisplayText

# How auth signs in: the browser flow, the browser flow with the final address
# pasted (--no-browser), or pasted credentials (--manual). The saved
# ``SignInMethod`` records only whether the sign-in renews: browser or manual.
type SignInFlow = Literal["browser", "pasted", "manual"]


class Verified(Record):
    """A workspace and the live account its credentials were verified as."""

    selection: WorkspaceSelection
    identity: Identity


class _PastedLink(Record):
    """What auth shows of a pasted sign-in: the approval link, the address the
    browser is sent to, and how many seconds the attempt lasts."""

    url: DisplayText
    redirect_uri: DisplayText
    valid_for: float = Field(gt=0, allow_inf_nan=False)


class _SignedIn(Record):
    """A verified sign-in, and the live account it verified as."""

    sign_in: SignIn
    identity: Identity


_NO_BROWSER_SIGN_IN = "This provider has no browser sign-in; use auth --manual."
_NO_PASTED_SIGN_IN = (
    "This provider cannot finish a browser sign-in on another device; sign in on "
    "a machine with a browser, or use auth --manual."
)
_NOT_RENEWED = (
    "The saved access token was refused, possibly because it expired, and --check "
    "does not renew it. The next command renews it automatically; if that fails, "
    f"{SIGN_IN_AGAIN}."
)


def _pasted_link(attempt: PastedSignIn) -> _PastedLink:
    """``attempt``'s link, or ``CliError``: a provider's protocol attributes
    are not checked at runtime, and they are shown to the user."""
    try:
        return _PastedLink(
            url=attempt.url,
            redirect_uri=attempt.redirect_uri,
            valid_for=attempt.valid_for,
        )
    except Exception:  # noqa: BLE001 - Sanitization boundary: a provider's attributes may raise private errors.
        raise CliError(
            "The provider returned an invalid sign-in link.",
            code="invalid_provider_data",
        ) from None


def _show_link(attempt: _PastedLink) -> None:
    console = consoles.error_console
    minutes = max(1, round(attempt.valid_for / 60))
    console.print()
    console.print("Open this link in a browser on any device and approve the app:")
    console.print()
    # Never wrapped, so the whole link copies in one piece.
    console.print(Text("  " + escape_controls(attempt.url)), soft_wrap=True)
    console.print()
    console.print(
        Text(
            "After you approve, the browser goes to "
            f"{escape_controls(attempt.redirect_uri)} and says it cannot connect. "
            "That is expected. Copy the whole address from the address bar and "
            f"paste it below. The link works for {minutes} minutes."
        )
    )
    console.print()


def _paste(
    start: Callable[[Mapping[str, str]], PastedSignIn], settings: Mapping[str, str]
) -> PastedSignIn:
    """Show the link and prompt until the provider accepts a pasted address.

    The prompts run before the event loop starts, so Python's own SIGINT
    handler is in place and a single Ctrl-C interrupts the prompt at once.
    """
    attempt = start(settings)
    _show_link(_pasted_link(attempt))
    while True:
        # Visible on purpose: the code in it is useless without this attempt's
        # PKCE verifier, and seeing the paste helps get it right.
        hint = attempt.check(read_answer("Address from the browser"))
        if hint is None:
            return attempt
        consoles.error_console.print(
            Text(escape_controls(hint) + ".", style=palette().warning)
        )


def _browser_grant(
    browser_auth: BrowserAuth,
    settings: Mapping[str, str],
    timeout: float,
    *,
    pasted: bool,
) -> Grant:
    """Run the provider's browser sign-in; refuse anything but a grant."""
    if pasted and browser_auth.start_pasted is not None:
        attempt = _paste(browser_auth.start_pasted, settings)
        grant = asyncio.run(attempt.finish(timeout))
    else:
        grant = asyncio.run(browser_auth.authorize(settings, timeout))
    return checked_grant(grant, "Browser authentication returned invalid credentials.")


def _verified_sign_in(
    selection: WorkspaceSelection,
    grant: Grant,
    *,
    method: SignInMethod,
    timeout: float,
) -> _SignedIn:
    """The sign-in a grant makes, once the provider verified its account.

    The account a browser sign-in names must be the one the provider then
    verifies.
    """
    identity = asyncio.run(
        live_identity(selection.provider, grant.credentials, timeout)
    )
    verified = RecordedAccount.of(identity)
    if grant.identity is not None and verified.conflicts_with(
        RecordedAccount.of(grant.identity)
    ):
        raise CliError(
            "Browser authentication identity did not match verification; "
            "no credentials were saved.",
            code="authentication_failed",
        )
    return _SignedIn(
        sign_in=SignIn(
            method=method,
            account=verified,
            expires_at=grant.expires_at,
            credentials=grant.credentials,
        ),
        identity=identity,
    )


def _check_saved(invocation: CliOptions) -> Verified:
    """Verify the saved sign-in and its recorded account; change nothing."""
    selection = invocation.saved_workspace()
    sign_in = load_sign_in(invocation.config_dir, selection)
    if sign_in is None:
        raise ConfigError(NOT_SIGNED_IN)
    _require_fields(
        registration_of(selection.provider).credential_fields, sign_in.credentials
    )
    timeout = invocation.request_timeout(selection)
    try:
        identity = asyncio.run(
            live_identity(selection.provider, sign_in.credentials, timeout)
        )
    except AuthenticationError as error:
        if sign_in.method != "browser":
            raise
        # --check renews nothing by design; every other command renews a
        # browser sign-in's token first, so this is not yet a failed sign-in,
        # and the usual "sign in again" hint would be the wrong advice.
        raise CliError(
            _NOT_RENEWED,
            code="authentication_failed",
            provider_code=provider_code(error),
        ) from None
    check_identity(sign_in.account, identity)
    return Verified(selection=selection, identity=identity)


def _app_settings(
    saved: SignIn | None, browser_auth: BrowserAuth | None
) -> dict[str, str]:
    """The saved values that are the browser sign-in's app settings: never a
    session's secrets."""
    if saved is None or browser_auth is None:
        return {}
    kept = saved.credentials
    return {
        field.key: kept[field.key] for field in browser_auth.fields if field.key in kept
    }


def _browser_auth_for(
    selection: WorkspaceSelection, flow: SignInFlow
) -> BrowserAuth | None:
    """The browser sign-in the flow uses; None for a manual sign-in."""
    browser_auth = registration_of(selection.provider).browser_auth
    if flow == "pasted" and browser_auth is None:
        raise ConfigError(_NO_BROWSER_SIGN_IN)
    if (
        flow == "pasted"
        and browser_auth is not None
        and browser_auth.start_pasted is None
    ):
        raise ConfigError(_NO_PASTED_SIGN_IN)
    return None if flow == "manual" else browser_auth


def _grant(
    browser_auth: BrowserAuth | None,
    values: Mapping[str, str],
    *,
    flow: SignInFlow,
    timeout: float,
) -> Grant:
    """Sign in through the browser, or take the entered values as they are."""
    if browser_auth is None:
        return Grant(credentials=values)
    try:
        return _browser_grant(browser_auth, values, timeout, pasted=flow == "pasted")
    except BrowserUnavailableError as error:
        hint = (
            "Run auth --no-browser to approve on another device, or auth --manual "
            "to paste credentials."
            if browser_auth.start_pasted is not None
            else "Run auth --manual to paste credentials."
        )
        raise ConfigError(f"{error} {hint}") from None


def _sign_in_and_save(
    invocation: CliOptions, *, flow: SignInFlow, reset: bool
) -> Verified:
    """Ask for credentials or sign in through the browser, verify, and save them."""
    require_terminal(
        "Credential entry requires an interactive terminal; use auth --check "
        "to verify credentials already saved."
    )
    # Signing in comes first: auth adds a new workspace to config.yaml once
    # its credentials are verified and saved, and config chooses its
    # channels afterwards.
    config = load_config(config_file(invocation.config_dir), missing_ok=True)
    selection = choose_workspace(config, invocation, may_prompt=True)
    # Fail before prompting or verifying when the chosen store is unusable.
    check_store(store_of(invocation.config_dir, selection))
    browser_auth = _browser_auth_for(selection, flow)
    registered = registration_of(selection.provider)
    fields = (
        browser_auth.fields
        if browser_auth is not None
        else registered.credential_fields
    )
    if not fields and browser_auth is None:
        raise ConfigError(
            "This provider has no interactive credential schema. Write its "
            "credentials into credentials.yaml, then use auth --check."
        )
    # Secrets in an unavailable store cannot be kept; new ones replace them.
    saved = load_sign_in(invocation.config_dir, selection, missing_ok=True)
    # Read from credentials.yaml itself, so an unreadable entry still has one.
    recorded = recorded_account(invocation.config_dir, selection)
    # The values the prompts start from: kept settings, never an old session.
    if browser_auth is None:
        values = _manual_values(saved, registered.browser_auth, reset=reset)
    else:
        values = _app_settings(saved, browser_auth)
    _prompt_fields(fields, values)
    _require_fields(fields, values)
    timeout = invocation.request_timeout(selection)
    grant = _grant(browser_auth, values, flow=flow, timeout=timeout)
    signed_in = _verified_sign_in(
        selection,
        grant,
        method="manual" if browser_auth is None else "browser",
        timeout=timeout,
    )
    # A sign-in for another account than the one recorded, such as the wrong
    # workspace approved in a browser, would silently move the alias and every
    # saved selector with it; switching takes --reset.
    account = signed_in.sign_in.account
    known = (recorded, None if saved is None else saved.account)
    if not reset and any(
        previous is not None and previous.conflicts_with(account) for previous in known
    ):
        raise CliError(
            _switch_refusal(selection, signed_in.identity), code="identity_mismatch"
        )
    save_sign_in(invocation.config_dir, selection, signed_in.sign_in)
    return Verified(selection=selection, identity=signed_in.identity)


def _add_to_config(config_dir: Path, selection: WorkspaceSelection) -> None:
    """Add a newly signed-in workspace to config.yaml, with nothing selected yet.

    Runs after the credentials are saved, so a failed sign-in leaves no
    workspace behind. Re-read so workspaces edited meanwhile survive.
    """
    path = config_file(config_dir)
    try:
        with directory_lock(config_dir):
            latest = load_config(path, missing_ok=True)
            if selection.workspace in latest.aliases(selection.provider):
                return
            save_config(
                path,
                upsert_workspace(
                    latest,
                    selection.provider,
                    selection.workspace,
                    settings=WorkspaceConfig(),
                ),
            )
    except ConfigError as error:
        # The credentials are saved: say so, whatever stopped config.yaml.
        raise ConfigError(
            "The credentials were saved, but the workspace could not be added "
            f"to config.yaml: {error}"
        ) from None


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


def _switch_refusal(selection: WorkspaceSelection, identity: Identity) -> str:
    alias = f"{selection.provider}/{selection.workspace}"
    signed_in = identity.workspace or identity.workspace_id
    return (
        f"This sign-in is for another account ({signed_in}, workspace ID "
        f"{identity.workspace_id}, user ID {identity.user_id}) than {alias} was "
        "signed in to; no credentials were saved. Sign in to the original "
        f"account, or {RESET_ACCOUNT} to switch this alias."
    )


def _manual_values(
    saved: SignIn | None, browser_auth: BrowserAuth | None, *, reset: bool
) -> dict[str, str]:
    """The saved values a manual sign-in starts from, before any prompt.

    A manual sign-in keeps its own saved values, so Enter keeps each one. From
    a browser sign-in, or with --reset, only the browser's app settings stay,
    for a later browser sign-in: a renewing sign-in's secrets expire without
    their renewal, which a manual sign-in does not do.
    """
    if saved is None:
        return {}
    if saved.method == "manual" and not reset:
        return dict(saved.credentials)
    if saved.method == "browser":
        consoles.error_console.print(
            Text(
                "The saved sign-in renews itself only through the app; enter new "
                "credentials to replace it.",
                style=palette().warning,
            )
        )
    return _app_settings(saved, browser_auth)


def _prompt_fields(
    fields: tuple[CredentialField, ...], credentials: MutableMapping[str, str]
) -> None:
    """Ask for each applicable field in order, updating ``credentials`` in place.

    Enter keeps a saved value; a field that no longer applies, judged by what
    was entered before it, loses its stale value.
    """
    for field in fields:
        if not field.applies(credentials):
            credentials.pop(field.key, None)
            continue
        label = field.label
        if credentials.get(field.key):
            label += " (Enter to keep existing)"
        elif not field.required:
            label += " (optional)"
        value = read_answer(
            label,
            secret=field.secret,
            default="" if field.secret else credentials.get(field.key, ""),
        )
        if value:
            credentials[field.key] = value


_SIGN_IN = Activity(
    label="Sign-in", cancelled_message="Cancelled; no credentials were saved."
)
_CHECK = Activity(
    label="The sign-in check", cancelled_message="Cancelled; nothing was changed."
)
# Once the credentials are saved, a failure can no longer say nothing was.
_SIGNED_IN = Activity(
    label="The credentials were saved, but showing them",
    cancelled_message="Cancelled after the credentials were saved.",
)
_ADD_TO_CONFIG = Activity(
    label="The credentials were saved, but adding the workspace to config.yaml",
    cancelled_message=(
        "Cancelled after the credentials were saved; config.yaml may not list "
        "this workspace yet. Run 'scorch config' for it next."
    ),
)


def _report(
    invocation: CliOptions,
    verified: Verified,
    *,
    status: SetupStatus,
    activity: Activity,
) -> None:
    selection = verified.selection
    outcome = guarded(
        invocation,
        activity,
        lambda: SetupOutcome(
            selection=selection,
            status=status,
            credential_store=store_of(invocation.config_dir, selection),
            identity=verified.identity,
        ),
    )
    report_setup(invocation, outcome, activity=activity, with_credentials=True)


def _check_flags(
    invocation: CliOptions, *, check: bool, reset: bool, manual: bool, no_browser: bool
) -> None:
    conflicts = (
        (check and reset, "--check and --reset"),
        (check and manual, "--check and --manual"),
        (no_browser and check, "--no-browser and --check"),
        (no_browser and manual, "--no-browser and --manual"),
    )
    for conflicting, flags in conflicts:
        if conflicting:
            report_error(
                invocation.output_format,
                "invalid_options",
                f"{flags} cannot be used together.",
            )


def auth(
    ctx: typer.Context,
    *,
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Only check that the saved credentials work; change nothing.",
        ),
    ] = False,
    reset: Annotated[
        bool,
        typer.Option(
            "--reset",
            help=(
                "Start over: ignore the saved credentials, and let this alias "
                "switch to another account."
            ),
        ),
    ] = False,
    manual: Annotated[
        bool,
        typer.Option(
            "--manual",
            help="Paste credentials instead of signing in through the browser.",
        ),
    ] = False,
    no_browser: Annotated[
        bool,
        typer.Option(
            "--no-browser",
            help=(
                "Approve the app in a browser on any device, then paste the address "
                "it ends on; for machines without a browser."
            ),
        ),
    ] = False,
) -> None:
    """Sign in through the browser or paste credentials, or check the saved ones."""
    invocation: CliOptions = ctx.obj
    _check_flags(
        invocation, check=check, reset=reset, manual=manual, no_browser=no_browser
    )
    if check:
        _report(
            invocation,
            guarded(invocation, _CHECK, lambda: _check_saved(invocation)),
            status="verified",
            activity=_CHECK,
        )
        return
    if invocation.output_format == "json":
        report_error(
            invocation.output_format,
            "interactive_auth_required",
            "JSON authentication requires --check; use --output-format table "
            "in an interactive terminal to enter credentials or open a browser.",
        )
    if manual:
        flow: SignInFlow = "manual"
    elif no_browser:
        flow = "pasted"
    else:
        flow = "browser"
    verified = guarded(
        invocation,
        _SIGN_IN,
        lambda: _sign_in_and_save(invocation, flow=flow, reset=reset),
    )
    guarded(
        invocation,
        _ADD_TO_CONFIG,
        lambda: _add_to_config(invocation.config_dir, verified.selection),
    )
    _report(invocation, verified, status="authenticated", activity=_SIGNED_IN)
