"""Typer's vendored Click is imported in exactly one Scorch module."""

from pathlib import Path

import typer
from typer.core import TyperCommand

from scorch.cli import _click


def test_the_shim_names_the_classes_typer_itself_uses():
    # Catching or subclassing a look-alike would silently miss Typer's own.
    assert issubclass(typer.Context, _click.Context)
    assert issubclass(_click.NoArgsIsHelpError, _click.UsageError)
    assert issubclass(_click.NoSuchOption, _click.UsageError)
    assert issubclass(TyperCommand, _click.Command)


def test_no_other_module_imports_the_private_click_package():
    root = Path(__file__).resolve().parents[2] / "src"
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if "typer._click" in path.read_text() and path.name != "_click.py"
    ]
    assert offenders == []
