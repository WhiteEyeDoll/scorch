"""Sign in and save verified credentials, or check the saved ones.

``auth`` is a group: ``check`` verifies the saved sign-in, and every other
subcommand is one of the selected provider's sign-in methods, such as
Slack's ``app``. Without a subcommand it signs in with the provider's first
method. The CLI runs each method's flow by its kind: values typed at
prompts, or an approval in the browser, here or on another device.
"""

import asyncio
from collections.abc import Callable, Mapping, MutableMapping
from pathlib import Path
from types import MappingProxyType
from typing import Annotated

import typer
from pydantic import Field
from rich.text import Text

from scorch.cli import console as consoles
from scorch.cli._click import Command, Context, HelpFormatter
from scorch.cli.authentication import (
    NOT_SIGNED_IN,
    check_identity,
    checked_grant,
    live_identity,
    saved_method,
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
    check_store,
    load_sign_in,
    recorded_account,
    save_sign_in,
    store_of,
)
from scorch.cli.failures import Activity, guarded, provider_code, report_error
from scorch.cli.invocation import CliOptions, ScorchCommand, ScorchGroup
from scorch.cli.reports import SetupOutcome, SetupStatus
from scorch.cli.theme import palette
from scorch.cli.wording import RESET_ACCOUNT, SIGN_IN_AGAIN
from scorch.errors import (
    AuthenticationError,
    BrowserUnavailableError,
)
from scorch.models import Record
from scorch.providers.models import Identity
from scorch.providers.registration import Registration
from scorch.providers.registry import provider_names, registration_of
from scorch.providers.sign_in import (
    BrowserApproval,
    CredentialField,
    EnteredValues,
    Grant,
    PastedSignIn,
    SignInMethod,
)
from scorch.values import DisplayText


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


_NOT_RENEWED = (
    "The saved access token was refused, possibly because it expired, and "
    "'auth check' does not renew it. The next command renews it automatically; "
    f"if that fails, {SIGN_IN_AGAIN}."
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
    approval: BrowserApproval,
    settings: Mapping[str, str],
    timeout: float,
    *,
    pasted: bool,
) -> Grant:
    """Run the provider's approval in the browser; refuse anything but a grant."""
    if pasted and approval.start_pasted is not None:
        attempt = _paste(approval.start_pasted, settings)
        grant = asyncio.run(attempt.finish(timeout))
    else:
        grant = asyncio.run(approval.authorize(settings, timeout))
    return checked_grant(grant, "Browser authentication returned invalid credentials.")


def _verified_sign_in(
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
    method = saved_method(selection, sign_in)
    if method is not None and isinstance(method.flow, EnteredValues):
        _require_fields(method.flow.fields, sign_in.credentials)
    timeout = invocation.request_timeout(selection)
    try:
        identity = asyncio.run(
            live_identity(selection.provider, sign_in.credentials, timeout)
        )
    except AuthenticationError as error:
        if method is None or not method.renews:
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

    Signing in again with the same method keeps its values, so Enter keeps
    each one; an approval keeps only its app settings, also with --reset,
    never a session's secrets. Another method, or --reset, starts typed
    values from nothing: a renewing sign-in's secrets expire without their
    renewal.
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
    """The method ``name`` names, else the provider's first."""
    if not registered.sign_in:
        raise ConfigError(
            "This provider has no interactive sign-in. Write its credentials into "
            "credentials.yaml, then use auth check."
        )
    if name is None:
        return registered.sign_in[0]
    method = registered.method(name)
    if method is None:
        raise CliError(
            "The workspace's provider has no sign-in method by that name; its "
            f"methods are {_method_names(registered)}.",
            code="invalid_options",
        )
    return method


def _method_names(registered: Registration) -> str:
    return ", ".join(method.name for method in registered.sign_in)


def _grant(
    registered: Registration,
    method: SignInMethod,
    values: Mapping[str, str],
    *,
    pasted: bool,
    timeout: float,
) -> Grant:
    """Approve in the browser, or take the typed values as they are."""
    flow = method.flow
    if isinstance(flow, EnteredValues):
        return Grant(credentials=values)
    try:
        return _browser_grant(flow, values, timeout, pasted=pasted)
    except BrowserUnavailableError as error:
        raise ConfigError(f"{error} {_without_browser(registered, method)}") from None


def _without_browser(registered: Registration, method: SignInMethod) -> str:
    """What to do when no browser opens: approve elsewhere, or another method."""
    others = [other.name for other in registered.sign_in if other is not method]
    hints = []
    if _approves_elsewhere(method):
        hints.append(
            f"run 'scorch auth login --method {method.name} --no-browser' to "
            "approve on another device"
        )
    if others:
        hints.append(f"sign in with --method {' or '.join(others)}")
    return f"Instead, {' or '.join(hints)}." if hints else ""


class SignInRequest(Record):
    """What one sign-in was asked for: a method by name, else the provider's
    first; whether to approve on another device; and whether to start over."""

    method: str | None = None
    no_browser: bool = False
    reset: bool = False


def _sign_in_and_save(invocation: CliOptions, request: SignInRequest) -> Verified:
    """Ask for credentials or approve in the browser, verify, and save them."""
    require_terminal(
        "Credential entry requires an interactive terminal; use auth check to "
        "verify credentials already saved."
    )
    # Signing in comes first: auth adds a new workspace to config.yaml once
    # its credentials are verified and saved, and config chooses its
    # channels afterwards.
    config = load_config(config_file(invocation.config_dir), missing_ok=True)
    selection = choose_workspace(config, invocation, may_prompt=True)
    # Fail before prompting or verifying when the chosen store is unusable.
    check_store(store_of(invocation.config_dir, selection))
    registered = registration_of(selection.provider)
    method = _chosen_method(registered, request.method)
    flow = method.flow
    if request.no_browser and not (
        isinstance(flow, BrowserApproval) and flow.start_pasted is not None
    ):
        raise CliError(
            f"The {method.name} sign-in has no approval to move to another device. "
            f"{_without_browser(registered, method)}",
            code="invalid_options",
        )
    # Secrets in an unavailable store cannot be kept; new ones replace them.
    saved = load_sign_in(invocation.config_dir, selection, missing_ok=True)
    # Read from credentials.yaml itself, so an unreadable entry still has one.
    recorded = recorded_account(invocation.config_dir, selection)
    if saved is not None and saved.method != method.name and _renews(saved, registered):
        consoles.error_console.print(
            Text(
                "The saved sign-in renews itself through its own method; signing "
                "in with another one replaces it.",
                style=palette().warning,
            )
        )
    # The values the prompts start from: kept settings, never an old session.
    values = _starting_values(saved, method, reset=request.reset)
    _prompt_fields(flow.fields, values)
    _require_fields(flow.fields, values)
    timeout = invocation.request_timeout(selection)
    grant = _grant(
        registered, method, values, pasted=request.no_browser, timeout=timeout
    )
    signed_in = _verified_sign_in(selection, grant, method=method.name, timeout=timeout)
    # A sign-in for another account than the one recorded, such as the wrong
    # workspace approved in a browser, would silently move the alias and every
    # saved selector with it; switching takes --reset.
    account = signed_in.sign_in.account
    known = (recorded, None if saved is None else saved.account)
    if not request.reset and any(
        previous is not None and previous.conflicts_with(account) for previous in known
    ):
        raise CliError(
            _switch_refusal(selection, signed_in.identity), code="identity_mismatch"
        )
    save_sign_in(invocation.config_dir, selection, signed_in.sign_in)
    return Verified(selection=selection, identity=signed_in.identity)


def _renews(saved: SignIn, registered: Registration) -> bool:
    method = registered.method(saved.method)
    return method is not None and method.renews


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


_NoBrowser = Annotated[
    bool,
    typer.Option(
        "--no-browser",
        help=(
            "Approve in a browser on any device, then paste the address it ends "
            "on; for machines without a browser, and only for a method approved "
            "in a browser that allows it."
        ),
    ),
]


def _sign_in(ctx: typer.Context, request: SignInRequest) -> None:
    """Sign in as ``request`` asks, then add the workspace and report."""
    invocation: CliOptions = ctx.obj
    if invocation.output_format == "json":
        report_error(
            invocation.output_format,
            "interactive_auth_required",
            "In JSON mode, auth only checks the saved sign-in: use auth check, or "
            "--output-format table in an interactive terminal to enter "
            "credentials or open a browser.",
        )
    verified = guarded(
        invocation, _SIGN_IN, lambda: _sign_in_and_save(invocation, request)
    )
    guarded(
        invocation,
        _ADD_TO_CONFIG,
        lambda: _add_to_config(invocation.config_dir, verified.selection),
    )
    _report(invocation, verified, status="authenticated", activity=_SIGNED_IN)


def _offered(provider: str | None) -> tuple[SignInMethod, ...]:
    """The sign-in methods help names: the provider's, or without one every
    installed provider's, each name once."""
    if provider is not None:
        return registration_of(provider).sign_in
    found: dict[str, SignInMethod] = {}
    for name in provider_names():
        for method in registration_of(name).sign_in:
            found.setdefault(method.name, method)
    return tuple(found.values())


def _approves_elsewhere(method: SignInMethod) -> bool:
    return (
        isinstance(method.flow, BrowserApproval)
        and method.flow.start_pasted is not None
    )


# What login and reset do: reset starts over and may switch the account.
_SIGN_IN_COMMANDS = MappingProxyType(
    {
        "login": "Sign in with one of the provider's sign-in methods.",
        "reset": (
            "Sign in again from nothing: ignore the saved credentials, and let "
            "this alias switch to another account."
        ),
    }
)


def _sign_in_command(name: str, provider: str | None) -> Command:
    """``auth login`` or ``auth reset`` for ``provider``, or for every
    installed provider when none is selected: ``--method`` names the methods
    it offers, and ``--no-browser`` is there only when one of them can be
    approved on another device."""
    methods = _offered(provider)
    default = (
        f"the default is {methods[0].name}"
        if provider is not None and methods
        else "the default is the provider's first"
    )
    method_option = typer.Option(
        "--method",
        metavar="|".join(method.name for method in methods) or "METHOD",
        help=f"The sign-in method; {default}.",
        show_default=False,
    )
    reset = name == "reset"
    app = typer.Typer(add_completion=False)
    register = app.command(
        name,
        help=_SIGN_IN_COMMANDS[name],
        epilog=_methods_text(provider),
        cls=ScorchCommand,
    )
    if any(_approves_elsewhere(method) for method in methods):

        def approve(
            ctx: typer.Context,
            *,
            method: Annotated[str | None, method_option] = None,
            no_browser: _NoBrowser = False,
        ) -> None:
            request = SignInRequest(method=method, no_browser=no_browser, reset=reset)
            _sign_in(ctx, request)

        register(approve)
    else:

        def enter(
            ctx: typer.Context, *, method: Annotated[str | None, method_option] = None
        ) -> None:
            _sign_in(ctx, SignInRequest(method=method, reset=reset))

        register(enter)
    return typer.main.get_command(app)


def _provider_of(ctx: Context) -> str | None:
    invocation = ctx.find_object(CliOptions)
    return None if invocation is None else invocation.provider


def _methods_text(provider: str | None) -> str:
    """What ``auth``'s help ends with: the sign-in methods, by provider."""
    if provider is not None:
        registered = registration_of(provider)
        if not registered.sign_in:
            return "This provider has no interactive sign-in."
        # One paragraph each: help keeps paragraphs apart.
        return "\n\n".join(
            [
                "Sign-in methods, the first the default:",
                *(f"{method.name}: {method.summary}" for method in registered.sign_in),
            ]
        )
    listed = "; ".join(
        f"{name}: {_method_names(registration_of(name))}"
        for name in provider_names()
        if registration_of(name).sign_in
    )
    return (
        f"Sign-in methods, the first each provider's default: {listed}. Put "
        "--provider NAME before auth for a provider's methods and options."
    )


class _AuthGroup(ScorchGroup):
    """``auth``: ``login``, ``reset``, and ``check``. The first two are built
    for the provider --provider selects, so their options are that
    provider's; without one, they offer every installed provider's. Help never
    reads the configuration."""

    def get_command(self, ctx: Context, cmd_name: str) -> Command | None:
        if cmd_name in _SIGN_IN_COMMANDS:
            return _sign_in_command(cmd_name, _provider_of(ctx))
        return super().get_command(ctx, cmd_name)

    def list_commands(self, ctx: Context) -> list[str]:
        return [*_SIGN_IN_COMMANDS, *super().list_commands(ctx)]

    def format_help(self, ctx: Context, formatter: HelpFormatter) -> None:
        # Read before any help is written, so an unknown provider is refused
        # first.
        text = _methods_text(_provider_of(ctx))
        super().format_help(ctx, formatter)
        formatter.write_paragraph()
        formatter.write_text(text)


auth_app = typer.Typer(
    cls=_AuthGroup,
    no_args_is_help=True,
    add_completion=False,
    help=(
        "Sign in to a workspace with one of its provider's sign-in methods, start "
        "over, or check the saved sign-in."
    ),
)


@auth_app.command("check", cls=ScorchCommand)
def check(ctx: typer.Context) -> None:
    """Check that the saved credentials work; change nothing."""
    invocation: CliOptions = ctx.obj
    _report(
        invocation,
        guarded(invocation, _CHECK, lambda: _check_saved(invocation)),
        status="verified",
        activity=_CHECK,
    )
