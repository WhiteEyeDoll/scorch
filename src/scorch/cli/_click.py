"""The Click names Scorch subclasses or catches, from Typer's vendored copy.

Typer ships Click as ``typer._click`` since 0.26; the public ``click`` package is not
installed. Keeping the few needed names here means a Typer upgrade that moves
them fails in one obvious module instead of across the CLI.
"""

from typer._click.core import Command, Context, ParameterSource
from typer._click.exceptions import (
    BadParameter,
    NoArgsIsHelpError,
    NoSuchOption,
    UsageError,
)
from typer._click.formatting import HelpFormatter

__all__ = [
    "BadParameter",
    "Command",
    "Context",
    "HelpFormatter",
    "NoArgsIsHelpError",
    "NoSuchOption",
    "ParameterSource",
    "UsageError",
]
