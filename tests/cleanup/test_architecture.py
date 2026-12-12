"""The cleanup library must not load presentation or platform integrations."""

import textwrap
from pathlib import Path

import scorch.cleanup
import scorch.providers
from tests.support.builtins import provider_modules
from tests.support.imports import imports_in, reaching
from tests.support.process import run_python

# What the engine never imports: no presentation, no configuration, and no
# provider's own code. No front end either, as for every library package
# (tests/test_architecture.py).
ENGINE_FORBIDDEN = ("rich", "typer", "scorch.application", *provider_modules())


def _source(package) -> tuple[Path, Path]:
    """A package's directory, and the import root its modules resolve from."""
    directory = Path(package.__file__).parent
    return directory, directory.parents[1]


def test_core_imports_no_ui_or_provider_specific_modules():
    forbidden = ENGINE_FORBIDDEN
    completed = run_python(
        "-c",
        textwrap.dedent(f"""\
            import sys
            import scorch.cleanup
            from scorch.cleanup import CleanupProgress, MessageCleanup

            forbidden = {forbidden!r}
            leaked = [
                name for name in sys.modules
                if any(
                    name == prefix or name.startswith(prefix + ".")
                    for prefix in forbidden
                )
            ]
            assert not leaked, leaked
            """),
    )
    assert completed.returncode == 0, completed.stderr


def test_the_engine_source_imports_no_ui_or_provider_specific_modules():
    # Also inside functions and behind TYPE_CHECKING, which a fresh import
    # never runs.
    directory, base = _source(scorch.cleanup)
    assert reaching(imports_in(directory, base=base), ENGINE_FORBIDDEN) == []


def test_providers_never_import_the_application_or_presentation():
    # Providers do not load configuration, prompt, or print: no Rich or Typer,
    # and nothing of the application layer, at import time or inside
    # functions. No front end either, as for every library package
    # (tests/test_architecture.py).
    directory, base = _source(scorch.providers)
    forbidden = ("scorch.application", "rich", "typer")
    assert reaching(imports_in(directory, base=base), forbidden) == []
