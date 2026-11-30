"""The CLI's dependency boundaries, checked on the installed package's source."""

from pathlib import Path

import scorch.cli
from tests.support.builtins import provider_modules
from tests.support.imports import imports_in, reaching
from tests.support.process import run_python

ROOT = Path(__file__).resolve().parents[2]


def test_importing_the_library_does_not_import_the_cli():
    result = run_python(
        "-c",
        "import sys; import scorch; "
        "from scorch.providers.registry import create_provider; "
        "assert 'typer' not in sys.modules; "
        "assert 'scorch.cli.main' not in sys.modules",
    )
    assert result.returncode == 0, result.stderr


def test_the_cli_reaches_providers_only_through_the_registry():
    package = Path(scorch.cli.__file__).parent
    imports = imports_in(package, base=package.parents[1])
    assert reaching(imports, provider_modules()) == []


def _cli_table() -> str:
    text = (ROOT / "docs/design/architecture.md").read_text()
    start = text.index("Inside the CLI:")
    return text[start : text.index("\n\n", text.index("| Module", start))]


def _names(relative: Path) -> list[str]:
    """How the table may name a module: by its path, or by a directory of it."""
    directories = [f"{parent.as_posix()}/" for parent in relative.parents[:-1]]
    return [relative.as_posix(), *directories]


def test_the_architecture_names_every_cli_module():
    table = _cli_table()
    package = Path(scorch.cli.__file__).parent
    unnamed = [
        relative.as_posix()
        for relative in (
            path.relative_to(package) for path in sorted(package.rglob("*.py"))
        )
        if relative.name != "__init__.py"
        and not any(f"`{name}`" in table for name in _names(relative))
    ]
    assert unnamed == [], "Describe these in docs/design/architecture.md"
