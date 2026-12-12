"""Typer's vendored Click is imported in exactly one Scorch module, and the
public ``click`` package in none."""

import ast
from pathlib import Path

import typer
from typer.core import TyperCommand

import scorch
from scorch.cli import _click
from tests.support.imports import imports_in, reaching


def test_the_shim_names_the_classes_typer_itself_uses():
    # Catching or subclassing a look-alike would silently miss Typer's own.
    assert issubclass(typer.Context, _click.Context)
    assert issubclass(_click.NoSuchOption, _click.UsageError)
    assert issubclass(TyperCommand, _click.Command)


def test_every_name_the_shim_exports_is_typer_s_own():
    assert _click.__all__
    for name in _click.__all__:
        assert getattr(_click, name).__module__.startswith("typer._click."), name


def test_only_the_shim_imports_click_and_never_the_public_package():
    # One provider's SDK installs the public ``click``, whose classes are not
    # Typer's: catching or subclassing them would silently miss Typer's own.
    source = Path(scorch.__file__).parent
    imports = imports_in(source, base=source.parent)
    assert reaching(imports, ("click",)) == []
    others = [entry for entry in imports if entry.importer != _click.__name__]
    assert reaching(others, ("typer._click",)) == []


def test_no_other_module_reaches_typer_s_click_by_attribute():
    # ``typer._click.core.Context`` needs no import of its own beside ``import
    # typer``; the shim exists so that a Typer upgrade moving a name fails in
    # one module instead of across the CLI.
    source = Path(scorch.__file__).parent
    shim = Path(_click.__file__)
    reached = [
        f"{path.relative_to(source)}:{node.lineno}"
        for path in sorted(source.rglob("*.py"))
        if path != shim
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Attribute) and node.attr == "_click"
    ]
    assert reached == []
