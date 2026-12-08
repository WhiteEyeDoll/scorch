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
