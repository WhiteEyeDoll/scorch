"""Sign in and save verified credentials, or check the saved ones.

``auth`` is a group: ``login`` signs in with one of the provider's sign-in
methods, its first unless ``--method`` names another, ``reset`` does the same
from nothing, and ``check`` verifies the saved sign-in. The CLI runs each
method's flow by its kind: values typed at prompts, or an approval in the
browser, here or on another device. A method's values can also be given as
options, its secrets on standard input; Scorch asks only for what is left.
"""

import asyncio
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import Annotated

import typer
from pydantic import Field
from rich.text import Text

from scorch.application.authentication import (
    NOT_SIGNED_IN,
    check_identity,
    checked_grant,
    live_identity,
    saved_method,
)
from scorch.application.config import (
    ConfigError,
    WorkspaceConfig,
    WorkspaceSelection,
    config_file,
    directory_lock,
    load_config,
    matching_workspaces,
    save_config,
    upsert_workspace,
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
from scorch.application.errors import RESET_ACCOUNT, SIGN_IN_AGAIN
from scorch.cli import console as consoles
from scorch.cli._click import Command, Context, Parameter
from scorch.cli.codes import CliError
from scorch.cli.commands.setup import choose_workspace, report_setup
from scorch.cli.console import escape_controls, interactive, read_answer, read_line
from scorch.cli.failures import Activity, guarded, provider_code
from scorch.cli.invocation import CliOptions, ScorchCommand
from scorch.cli.provider_help import (
    SignInHelpCommand,
    SignInHelpGroup,
)
from scorch.cli.reports import SetupOutcome, SetupStatus
from scorch.cli.theme import palette
from scorch.cli.wording import NO_SIGN_IN
from scorch.errors import (
    AuthenticationError,
    BrowserUnavailableError,
)
from scorch.models import Record, StringMap, empty_map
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
    timeout = invocation.request_timeout()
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
        raise ConfigError(NO_SIGN_IN)
    if name is None:
        return registered.sign_in[0]
    method = registered.method(name)
    if method is None:
        raise CliError(
            "The workspace's provider has no sign-in method by that name; its "
            f"methods are {', '.join(method.name for method in registered.sign_in)}.",
            code="invalid_options",
        )
    return method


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
    if method.approves_elsewhere:
        hints.append(
            f"run 'scorch auth login --method {method.name} --no-browser' to "
            "approve on another device"
        )
    if others:
        hints.append(f"sign in with --method {' or '.join(others)}")
    return f"Instead, {' or '.join(hints)}." if hints else ""


class SignInRequest(Record):
    """What one sign-in was asked for: a new workspace's provider; a method
    by name, else the provider's first; whether to approve on another
    device; whether to start over; the method's values given as options, by
    key; and whether its secrets come on standard input."""

    provider: str | None = None
    method: str | None = None
    no_browser: bool = False
    reset: bool = False
    values: StringMap = Field(default_factory=empty_map)
    secrets_stdin: bool = False


# What a sign-in that cannot ask says instead.
_CANNOT_ASK = (
    "Signing in can ask for nothing in JSON mode or without a terminal: name "
    "the workspace with --workspace and give the sign-in values as options "
    "('auth login --provider NAME --help' lists them), or use auth check to "
    "verify the saved sign-in."
)


def _can_ask(invocation: CliOptions) -> bool:
    return invocation.output_format != "json" and interactive()


def _check_can_ask(invocation: CliOptions) -> None:
    """Refuse before a prompt, or a browser approval, that no one can answer."""
    if not _can_ask(invocation):
        raise CliError(_CANNOT_ASK, code="interactive_auth_required")


def _ask(
    invocation: CliOptions, label: str, *, default: str = "", secret: bool = False
) -> str:
    _check_can_ask(invocation)
    return read_answer(label, default=default, secret=secret)


def _check_values(method: SignInMethod, request: SignInRequest) -> None:
    """Refuse values given for another method, and secrets on standard input
    for a method that takes none, before any prompt."""
    keys = {field.key for field in method.flow.fields}
    other = [_option_name(key) for key in request.values if key not in keys]
    if other:
        raise CliError(
            f"The {method.name} sign-in does not take {', '.join(other)}.",
            code="invalid_options",
        )
    if request.secrets_stdin and not any(field.secret for field in method.flow.fields):
        raise CliError(
            f"The {method.name} sign-in takes no secret values; leave out "
            "--secrets-stdin.",
            code="invalid_options",
        )


def _sign_in_and_save(invocation: CliOptions, request: SignInRequest) -> Verified:
    """Take or ask for credentials, or approve in the browser, verify, and
    save them."""
    # Signing in comes first: auth adds a new workspace to config.yaml once
    # its credentials are verified and saved, and config chooses its
    # channels afterwards.
    config = load_config(config_file(invocation.config_dir), missing_ok=True)
    selection = choose_workspace(
        config, invocation, provider=request.provider, ask=partial(_ask, invocation)
    )
    # Fail before prompting or verifying when the chosen store is unusable.
    check_store(store_of(invocation.config_dir, selection))
    registered = registration_of(selection.provider)
    method = _chosen_method(registered, request.method)
    flow = method.flow
    _check_values(method, request)
    if request.no_browser and not method.approves_elsewhere:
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
    _fill_fields(invocation, flow.fields, values, request=request)
    _require_fields(flow.fields, values)
    if isinstance(flow, BrowserApproval):
        # Someone must approve, in a browser here or by pasting its address.
        _check_can_ask(invocation)
    timeout = invocation.request_timeout()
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
            if matching_workspaces(latest, selection.workspace):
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


def _fill_fields(
    invocation: CliOptions,
    fields: tuple[CredentialField, ...],
    credentials: MutableMapping[str, str],
    *,
    request: SignInRequest,
) -> None:
    """Fill each applicable field in order, updating ``credentials`` in place.

    A field that no longer applies, judged by the values before it, loses
    its stale value, and a value given for it is refused.
    """
    for field in fields:
        if not field.applies(credentials):
            if field.key in request.values:
                raise CliError(
                    f"{_option_name(field.key)} does not apply with the values "
                    "given before it.",
                    code="invalid_options",
                )
            credentials.pop(field.key, None)
            continue
        value = _field_value(invocation, field, credentials, request=request)
        if value:
            credentials[field.key] = value
        else:
            credentials.pop(field.key, None)


def _field_value(
    invocation: CliOptions,
    field: CredentialField,
    credentials: Mapping[str, str],
    *,
    request: SignInRequest,
) -> str:
    """A field's value: given as an option; for a secret with
    ``--secrets-stdin``, the next line of standard input; else asked for,
    Enter keeping the saved value. Where no one can be asked, only a given
    value counts, and a required field not given is refused."""
    if field.key in request.values:
        return request.values[field.key]
    if field.secret and request.secrets_stdin:
        return read_line()
    if _can_ask(invocation):
        return _prompt(invocation, field, credentials) or credentials.get(field.key, "")
    if field.required:
        _check_can_ask(invocation)
    return ""


def _prompt(
    invocation: CliOptions, field: CredentialField, credentials: Mapping[str, str]
) -> str:
    label = field.label
    if credentials.get(field.key):
        label += " (Enter to keep existing)"
    elif not field.required:
        label += " (optional)"
    return _ask(
        invocation,
        label,
        secret=field.secret,
        default="" if field.secret else credentials.get(field.key, ""),
    )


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


def _sign_in(ctx: typer.Context, request: SignInRequest) -> None:
    """Sign in as ``request`` asks, then add the workspace and report."""
    invocation: CliOptions = ctx.obj
    verified = guarded(
        invocation, _SIGN_IN, lambda: _sign_in_and_save(invocation, request)
    )
    guarded(
        invocation,
        _ADD_TO_CONFIG,
        lambda: _add_to_config(invocation.config_dir, verified.selection),
    )
    _report(invocation, verified, status="authenticated", activity=_SIGNED_IN)


# What login and reset do: reset starts over and may switch the account.
_SIGN_IN_COMMANDS = MappingProxyType(
    {
        "login": "Sign in and save the credentials.",
        "reset": "Sign in from scratch, possibly as another account.",
    }
)

_Method = Annotated[
    str | None,
    typer.Option(
        "--method",
        metavar="METHOD",
        help="The sign-in method; without it, the provider's default.",
        show_default=False,
    ),
]
_Provider = Annotated[
    str | None,
    typer.Option(
        "--provider",
        metavar="NAME",
        help="A new workspace's provider; a saved one keeps its own.",
        autocompletion=lambda: list(provider_names()),
        show_default=False,
    ),
]


# Where a sign-in command's provider-specific options leave their values:
# they differ by provider, so the command's own signature cannot declare them.
_GIVEN = "scorch.auth.given"


def _option_name(key: str) -> str:
    """The option that gives a credential field's value, such as
    ``--client-id`` for ``client_id``."""
    return "--" + key.replace("_", "-")


def _keep(ctx: typer.Context, param: Parameter, value: str | bool | None) -> None:
    """A provider-specific option's callback: keep its value, when given,
    under the option's name, the key it was built for."""
    if param.name is not None and value is not None and value is not False:
        ctx.meta.setdefault(_GIVEN, {})[param.name] = value


def _only_option(app: typer.Typer, key: str) -> Parameter:
    """The one option ``app``'s holder declares, named ``key``. Every holder
    names its parameter alike, and Click parses each option into its name,
    so each needs its own."""
    (option,) = typer.main.get_command(app).params
    option.name = key
    return option


def _value_option(key: str, *, label: str, panel: str) -> Parameter:
    """A text option for one field, built by Typer so its help is drawn
    like the others; its holder only declares it."""
    app = typer.Typer(add_completion=False)

    @app.command()
    def holder(
        value: Annotated[
            str | None,
            typer.Option(
                _option_name(key),
                metavar="TEXT",
                help=label,
                rich_help_panel=panel,
                show_default=False,
                expose_value=False,
                callback=_keep,
            ),
        ] = None,
    ) -> None:
        """Declares the option; the callback keeps its value."""

    return _only_option(app, key)


def _flag(key: str, *, help_text: str) -> Parameter:
    """A flag, built and kept like a field's option."""
    app = typer.Typer(add_completion=False)

    @app.command()
    def holder(
        value: Annotated[
            bool,
            typer.Option(
                _option_name(key),
                help=help_text,
                expose_value=False,
                callback=_keep,
            ),
        ] = False,
    ) -> None:
        """Declares the flag; the callback keeps its value."""

    return _only_option(app, key)


# The options every sign-in command declares itself, which no field's may
# take over.
_OWN_OPTIONS = frozenset({"--provider", "--method", "--help"})


def _method_options(methods: Sequence[SignInMethod]) -> list[Parameter]:
    """``--no-browser`` and ``--secrets-stdin`` where a method takes them,
    then an option for each field that is not secret, in a panel per method.

    A field several methods share has one option, in the first one's panel.
    A field whose option would take over a command's own is only asked for.
    """
    options: list[Parameter] = []
    if any(method.approves_elsewhere for method in methods):
        options.append(
            _flag(
                "no_browser",
                help_text=(
                    "Approve on another device, then paste the address the "
                    "browser ends on."
                ),
            )
        )
    secrets = [
        f"{method.name}: {', '.join(keys)}"
        for method in methods
        if (keys := [field.key for field in method.flow.fields if field.secret])
    ]
    if secrets:
        options.append(
            _flag(
                "secrets_stdin",
                help_text=(
                    "Read the secret values from standard input, one per line "
                    f"({'; '.join(secrets)})."
                ),
            )
        )
    taken = {*_OWN_OPTIONS, *(option.opts[0] for option in options)}
    for index, method in enumerate(methods):
        panel = f"{method.name} sign-in" + (" (default)" if index == 0 else "")
        for field in method.flow.fields:
            name = _option_name(field.key)
            if field.secret or name in taken:
                continue
            taken.add(name)
            options.append(_value_option(field.key, label=field.label, panel=panel))
    return options


def _sign_in_request(ctx: typer.Context, request: SignInRequest) -> SignInRequest:
    """``request`` with what the provider-specific options gave."""
    given: Mapping[str, str | bool] = ctx.meta.get(_GIVEN, {})
    return request.model_copy(
        update={
            "no_browser": given.get("no_browser") is True,
            "secrets_stdin": given.get("secrets_stdin") is True,
            "values": {
                key: value for key, value in given.items() if isinstance(value, str)
            },
        }
    )


def _sign_in_command(name: str, provider: str | None) -> Command:
    """``auth login`` or ``auth reset`` for ``provider``'s methods, with the
    options they take; without a provider, none of a provider's own."""
    reset = name == "reset"
    app = typer.Typer(add_completion=False)

    @app.command(name, help=_SIGN_IN_COMMANDS[name], cls=SignInHelpCommand)
    def sign_in(
        ctx: typer.Context,
        *,
        provider: _Provider = None,
        method: _Method = None,
    ) -> None:
        _sign_in(
            ctx,
            _sign_in_request(
                ctx, SignInRequest(provider=provider, method=method, reset=reset)
            ),
        )

    command = typer.main.get_command(app)
    methods = () if provider is None else registration_of(provider).sign_in
    command.params.extend(_method_options(methods))
    return command


def _named_provider(args: Sequence[str]) -> str | None:
    """The provider ``--provider`` names among a sign-in command's
    arguments, read before Click parses them: the options depend on it."""
    for index, arg in enumerate(args):
        if arg == "--":
            break
        if arg.startswith("--provider="):
            return arg.removeprefix("--provider=")
        if arg == "--provider" and index + 1 < len(args):
            return args[index + 1]
    return None


def _saved_provider(ctx: Context) -> str | None:
    """The saved workspace's provider, for a run that names none; None for
    a new workspace, several without a default, or a configuration the run
    then reports itself. Never read for help."""
    invocation = ctx.find_object(CliOptions)
    if invocation is None:
        return None
    try:
        return invocation.saved_workspace().provider
    except ConfigError:
        return None


class _AuthGroup(SignInHelpGroup):
    """``auth``: ``login``, ``reset``, and ``check``. The first two are built
    for the provider ``--provider`` names, else for a run the saved
    workspace's, so they offer only that provider's options; help without
    ``--provider`` offers none of a provider's own."""

    def resolve_command(
        self, ctx: Context, args: list[str]
    ) -> tuple[str | None, Command | None, list[str]]:
        name, rest = args[0], args[1:]
        if name not in _SIGN_IN_COMMANDS:
            return super().resolve_command(ctx, args)
        provider = _named_provider(rest)
        if provider is None and not any(arg in ctx.help_option_names for arg in rest):
            provider = _saved_provider(ctx)
        return name, _sign_in_command(name, provider), rest

    def get_command(self, ctx: Context, cmd_name: str) -> Command | None:
        if cmd_name in _SIGN_IN_COMMANDS:
            return _sign_in_command(cmd_name, None)
        return super().get_command(ctx, cmd_name)

    def list_commands(self, ctx: Context) -> list[str]:
        return [*_SIGN_IN_COMMANDS, *super().list_commands(ctx)]


auth_app = typer.Typer(
    cls=_AuthGroup,
    no_args_is_help=True,
    add_completion=False,
    help="Sign in, start over, or check the saved sign-in.",
)


@auth_app.command("check", cls=ScorchCommand)
def check(ctx: typer.Context) -> None:
    """Check that the saved sign-in works."""
    invocation: CliOptions = ctx.obj
    _report(
        invocation,
        guarded(invocation, _CHECK, lambda: _check_saved(invocation)),
        status="verified",
        activity=_CHECK,
    )
