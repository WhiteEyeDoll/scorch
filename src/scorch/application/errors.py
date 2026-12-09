"""The application's refusals, and the advice they give.

A refusal names its variant as a code, which a front end reports; the CLI
gives each code its exit status. Its advice names the CLI's commands, the
one front end so far, as whole command lines; a setting the person may give
or leave out, such as which workspace, is named by its key instead, which
each front end words as its own control, such as the CLI's option.
"""

from typing import Literal

from scorch.errors import ChatError, ProviderError, classification
from scorch.models import Record

# What the application refuses: the local configuration, the account a
# workspace is recorded for, the channel pins, and what a provider's sign-in
# or lookup handed back that Scorch could not use; a sign-in asked for in a
# way the provider does not offer, or that the service refused; and what the
# provider cannot do, refused before any request could change anything.
type ApplicationCode = Literal[
    "invalid_configuration",
    "identity_mismatch",
    "stale_pins",
    "invalid_provider_data",
    "invalid_options",
    "authentication_failed",
    "refused_before_change",
]


def command(*arguments: str) -> str:
    """A Scorch command as advice quotes it, such as ``'scorch auth login'``."""
    return f"'{' '.join(('scorch', *arguments))}'"


# The advice the refusals give. Every refusal that advises signing in uses
# these, so the advice names the command the same way wherever it appears. A
# clause starts in lowercase to follow a semicolon.
SIGN_IN = command("auth", "login")
SIGN_IN_AGAIN = f"run {SIGN_IN} to sign in again"
# Switching a workspace's recorded account is a deliberate step of its own.
RESET_ACCOUNT = f"run {command('auth', 'reset')}"


def add_inclusions(alias: str) -> str:
    """The advice that saves the first channels to clean for the workspace
    ``alias``, as every step that finds none saved gives it."""
    adding = command("--workspace", alias, "config", "add", "include", "REFERENCE")
    return f"choose the channels to clean with {adding}"


class SettingAdvice(Record):
    """The settings a refusal's advice means: those to give, any one of
    them, and those to leave out.

    A setting is named by its key: ``workspace`` (the alias),
    ``config_dir`` (the configuration directory), ``provider`` (a new
    workspace's), ``method`` (the sign-in method), ``no_browser`` (approving
    a sign-in on another device), ``secrets_stdin`` (secrets read apart from
    any prompt), or a sign-in's credential field's key.
    """

    give: tuple[str, ...] = ()
    leave_out: tuple[str, ...] = ()


class ApplicationError(ChatError):
    """A refusal of the application's own, with a message safe for output.

    Every error names its code, and ``provider_code`` the provider's code
    behind it, when there is one. A family a caller handles alike, such as
    ``ConfigError``, is a subclass that supplies the family's code as its
    default.

    The message says what to do in words of no front end; ``advice`` names
    the settings it means, which a front end words as its own controls.

    ``workspace_name`` is the name the service gave the workspace a refusal
    is about, for a front end to show the person at hand: output that may be
    saved or shared, such as a JSON error document, identifies it by the IDs
    in the message only.
    """

    def __init__(
        self,
        message: str,
        *,
        code: ApplicationCode,
        provider_code: str | None = None,
        advice: SettingAdvice | None = None,
        workspace_name: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code: ApplicationCode = code
        self.provider_code = provider_code
        self.advice = advice
        self.workspace_name = workspace_name


class Declined(Exception):  # noqa: N818 - A person's answer, not an error.
    """The person declined what a front end asked them to confirm, such as a
    change: a cancellation, which changed nothing, not a failure."""


def provider_code(error: ProviderError) -> str | None:
    """The provider's own code for ``error``, None when it cannot be read."""
    classified = classification(error)
    return None if classified is None else classified.code
