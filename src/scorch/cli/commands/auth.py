"""Sign in and save verified credentials, or check the saved ones.

``auth`` is a group: ``login`` signs in with one of the provider's sign-in
methods, its first unless ``--method`` names another, ``reset`` does the same
from nothing, and ``check`` verifies the saved sign-in. The CLI runs each
method's flow by its kind: values typed at prompts, or an approval in the
browser, here or on another device. A method's values can also be given as
options, its secrets on standard input; Scorch asks only for what is left.
"""

from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Annotated

import typer
from rich.text import Text

from scorch.application.config import ConfigError
from scorch.application.credentials import store_of
from scorch.application.errors import SIGN_IN
from scorch.application.sign_in import (
    SignInLink,
    SignInPrompts,
    SignInRequest,
    Verified,
    check_sign_in,
    sign_in,
)
from scorch.application.workspaces import SavedWorkspace, add_workspace
from scorch.cli import console as consoles
from scorch.cli._click import Command, Context, Parameter
from scorch.cli.codes import CliError
from scorch.cli.commands.setup import report_setup
from scorch.cli.console import (
    escape_controls,
    interactive,
    read_answer,
    read_line,
    run_terminable,
)
from scorch.cli.failures import Activity, guarded
from scorch.cli.invocation import CliOptions, ScorchCommand
from scorch.cli.progress import approvals_shown
from scorch.cli.provider_help import (
    SignInHelpCommand,
    SignInHelpGroup,
)
from scorch.cli.reports import SetupOutcome, SetupStatus
from scorch.cli.theme import palette
from scorch.cli.wording import option_name
from scorch.models import Record
from scorch.providers.registration import Registration
from scorch.providers.registry import provider_names, registration_of
from scorch.providers.sign_in import CredentialField


def _cannot_ask(what: str, instead: str) -> CliError:
    """The refusal of a prompt nobody can answer: what it would ask for, and
    what to give instead."""
    return CliError(
        f"Signing in cannot ask for {what} in JSON mode or without a terminal; "
        f"{instead}.",
        code="input_required",
    )


def _show_link(link: SignInLink) -> None:
    console = consoles.error_console
    minutes = max(1, round(link.valid_for / 60))
    console.print()
    console.print("Open this link in a browser on any device and approve the app:")
    console.print()
    # Never wrapped, so the whole link copies in one piece.
    console.print(Text("  " + escape_controls(link.url)), soft_wrap=True)
    console.print()
    console.print(
        Text(
            "After you approve, the browser goes to "
            f"{escape_controls(link.redirect_uri)} and says it cannot connect. "
            "That is expected. Copy the whole address from the address bar and "
            f"paste it below. The link works for {minutes} minutes."
        )
    )
    console.print()


class _Prompts(Record):
    """How the command line answers what a sign-in asks: at a terminal's
    prompts, or from what was given, refusing where nobody can be asked.

    The prompts run inside the sign-in's event loop, where ``read_answer``
    still lets a single Ctrl-C interrupt one at once.
    """

    invocation: CliOptions
    request: SignInRequest

    def prompts(self) -> SignInPrompts:
        return SignInPrompts(
            alias=self._alias,
            provider=self._provider,
            value=self._value,
            approver=self._approver,
            paste=self._paste,
            notice=self._notice,
        )

    def _can_ask(self) -> bool:
        return self.invocation.output_format != "json" and interactive()

    def _alias(self) -> str:
        if not self._can_ask():
            raise _cannot_ask("the workspace", "name it with --workspace")
        return read_answer("Workspace name")

    def _provider(self, installed: Sequence[str]) -> str:
        if not self._can_ask():
            raise _cannot_ask("the new workspace's provider", "name it with --provider")
        return read_answer(f"Provider ({', '.join(installed)})")

    def _approver(self, without_approval: Sequence[str]) -> None:
        """Refuse a browser approval no one is there for, naming the
        methods that need none."""
        if self._can_ask():
            return
        instead = "run it at a terminal"
        if without_approval:
            instead += f", or sign in with --method {' or '.join(without_approval)}"
        raise _cannot_ask("an approval in the browser", instead)

    def _value(self, field: CredentialField, kept: str | None) -> str | None:
        """A field's value: asked for, Enter keeping the saved value. A
        secret with ``--secrets-stdin`` is the next line of standard input,
        or at a terminal typed at a hidden prompt, keeping nothing saved.
        Where no one can be asked, a required field is refused, naming how
        to give it."""
        if field.secret and self.request.secrets_stdin:
            if not interactive():
                return read_line() or None
            # Typed at a terminal, a secret is never echoed: the option then
            # only starts it from no saved value.
            kept = None
        if self._can_ask():
            return self._asked(field, kept)
        if field.secret and self.request.secrets_stdin:
            raise _cannot_ask(
                "the secret values",
                "redirect standard input to give them with --secrets-stdin",
            )
        if not field.required:
            return None
        if field.secret:
            raise _cannot_ask(
                "the secret values",
                "give them on standard input with --secrets-stdin",
            )
        option = option_name(field.key)
        if option in _OWN_OPTIONS:
            raise _cannot_ask("a sign-in value", "run it at a terminal")
        raise _cannot_ask("a sign-in value", f"give it with {option}")

    @staticmethod
    def _asked(field: CredentialField, kept: str | None) -> str | None:
        """A field's value typed at its prompt; Enter keeps ``kept``."""
        label = field.label
        if kept:
            label += " (Enter to keep existing)"
        elif not field.required:
            label += " (optional)"
        shown = "" if field.secret or kept is None else kept
        answer = read_answer(label, secret=field.secret, default=shown)
        return answer or kept

    def _paste(self, link: SignInLink, check: Callable[[str], str | None]) -> None:
        """Show the link and prompt until the provider accepts a pasted address."""
        _show_link(link)
        while True:
            # Visible on purpose: the code in it is useless without this
            # attempt's PKCE verifier, and seeing the paste helps get it right.
            hint = check(read_answer("Address from the browser"))
            if hint is None:
                return
            self._notice(escape_controls(hint) + ".")

    @staticmethod
    def _notice(message: str) -> None:
        consoles.error_console.print(Text(message, style=palette().warning))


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
        f"this workspace yet. Run {SIGN_IN} again to add it."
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
            status=status,
            workspace=SavedWorkspace(
                selection=selection,
                credential_store=store_of(invocation.config_dir, selection),
            ),
            identity=verified.identity,
        ),
    )
    report_setup(invocation, outcome, activity=activity, with_credentials=True)


def _sign_in(ctx: typer.Context, request: SignInRequest) -> None:
    """Sign in as ``request`` asks, then add the workspace and report."""
    invocation: CliOptions = ctx.obj
    prompts = _Prompts(invocation=invocation, request=request).prompts()
    console = None if invocation.output_format == "json" else consoles.error_console

    def signed_in() -> Verified:
        with approvals_shown(console):
            return run_terminable(
                sign_in(
                    invocation.config_dir,
                    invocation.workspace,
                    request,
                    prompts=prompts,
                    timeout=invocation.request_timeout(),
                )
            )

    verified = guarded(invocation, _SIGN_IN, signed_in)
    guarded(
        invocation,
        _ADD_TO_CONFIG,
        lambda: add_workspace(invocation.config_dir, verified.selection),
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
                option_name(key),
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
                option_name(key),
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


def _method_options(registered: Registration | None) -> list[Parameter]:
    """``--no-browser`` and ``--secrets-stdin`` where a method takes them,
    then an option for each field that is not secret, in a panel per method.

    A field several methods share has one option, in the first one's panel.
    A field whose option would take over a command's own is only asked for.
    Without a provider, there are none.
    """
    methods = () if registered is None else registered.sign_in
    default = None if registered is None else registered.default_method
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
    # Each method's secrets by label, in the order they are read; a label
    # may hold commas, so they are joined by "then".
    secrets = [
        f"{method.name}: {' then '.join(labels)}"
        for method in methods
        if (labels := [field.label for field in method.flow.fields if field.secret])
    ]
    if secrets:
        options.append(
            _flag(
                "secrets_stdin",
                help_text=(
                    "Read the secret values from standard input instead of "
                    f"asking, one per line, in this order. {'. '.join(secrets)}."
                ),
            )
        )
    taken = {*_OWN_OPTIONS, *(option.opts[0] for option in options)}
    for method in methods:
        panel = f"{method.name} sign-in" + (" (default)" if method is default else "")
        for field in method.flow.fields:
            name = option_name(field.key)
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
    registered = None if provider is None else registration_of(provider)
    command.params.extend(_method_options(registered))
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
        guarded(
            invocation,
            _CHECK,
            lambda: run_terminable(
                check_sign_in(
                    invocation.config_dir,
                    invocation.workspace,
                    invocation.request_timeout(),
                )
            ),
        ),
        status="verified",
        activity=_CHECK,
    )
