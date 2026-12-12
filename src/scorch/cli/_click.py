"""The Click names Scorch subclasses or catches, from Typer's vendored copy.

Typer ships Click as ``typer._click`` since 0.26. One provider's SDK installs the
public ``click`` package as well, but its classes are not Typer's, so Scorch never
imports it. Keeping the few needed names here means a Typer upgrade that moves
them fails in one obvious module instead of across the CLI.
"""

from typer._click.core import Command, Context, Parameter, ParameterSource
from typer._click.exceptions import (
    BadOptionUsage,
    BadParameter,
    MissingParameter,
    NoSuchOption,
    UsageError,
)
from typer._click.formatting import HelpFormatter
from typer._click.termui import getchar

__all__ = [
    "BadOptionUsage",
    "BadParameter",
    "Command",
    "Context",
    "HelpFormatter",
    "MissingParameter",
    "NoSuchOption",
    "Parameter",
    "ParameterSource",
    "UsageError",
    "getchar",
]
