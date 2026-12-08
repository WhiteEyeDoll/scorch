"""Which of scorch's packages may import which, read from the package's source.

The rules hold for imports inside functions too, which a fresh import never
runs.
"""

from pathlib import Path

import scorch
import scorch.application
from tests.support.imports import imports_in, reaching, within

# The packages a person uses Scorch through. Every other package and
# top-level module of scorch is library code, which a front end builds on and
# which never imports one; a new front end, such as a TUI, is listed here.
FRONT_ENDS = ("scorch.cli",)
# What starts a front end: ``python -m scorch`` runs the CLI.
LAUNCHERS = ("scorch.__main__",)
# What only a front end draws or parses a command line with.
TERMINAL_LIBRARIES = ("typer", "click", "rich")
# What the application does for every front end: opening a provider, checking
# what it implements, and running the engine's cleanups.
APPLICATION_WORK = (
    "scorch.providers.registry.create_provider",
    "scorch.providers.conformance",
    *(
        f"scorch.cleanup{module}.{engine}"
        for module in ("", ".messages", ".files", ".reactions")
        for engine in ("MessageCleanup", "FileCleanup", "ReactionCleanup")
    ),
)


# The package's source, and the import root its modules resolve from.
PACKAGE = Path(scorch.__file__).parent
ROOT = PACKAGE.parent


def test_no_library_package_imports_a_front_end():
    library = [
        entry
        for entry in imports_in(PACKAGE, base=ROOT)
        if not within(entry.importer, (*FRONT_ENDS, *LAUNCHERS))
    ]
    assert reaching(library, FRONT_ENDS) == []


def test_the_application_imports_no_terminal_library():
    directory = Path(scorch.application.__file__).parent
    assert reaching(imports_in(directory, base=ROOT), TERMINAL_LIBRARIES) == []


def test_front_ends_reach_providers_and_the_engine_through_the_application():
    front_ends = [
        entry
        for entry in imports_in(PACKAGE, base=ROOT)
        if within(entry.importer, FRONT_ENDS)
    ]
    assert reaching(front_ends, APPLICATION_WORK) == []
