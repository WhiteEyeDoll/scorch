"""Which of scorch's packages may import which, read from the package's source.

The rules hold for imports inside functions too, which a fresh import never
runs.
"""

from pathlib import Path

import scorch
import scorch.application
from tests.support.builtins import builtin_names, package, provider_modules
from tests.support.imports import (
    Imported,
    dynamic_imports,
    imports_in,
    reaching,
    scorch_modules,
    within,
)

# The packages a person uses Scorch through. Every other package and
# top-level module of scorch is library code, which a front end builds on and
# which never imports one; a new front end, such as a TUI, is listed here.
FRONT_ENDS = ("scorch.cli",)
# What starts a front end: ``python -m scorch`` runs the CLI.
LAUNCHERS = ("scorch.__main__",)
# What only a front end draws or parses a command line with.
TERMINAL_LIBRARIES = ("typer", "click", "rich")
# The one shared module that opens a built-in provider by its name.
REGISTRY = "scorch.providers.registry"
# What the application does for every front end: opening a provider, checking
# what it implements, and running the engine's cleanups, whose modules hold
# them; the engine's private modules are its own.
APPLICATION_WORK = (
    f"{REGISTRY}.create_provider",
    "scorch.providers.conformance",
    *(
        f"scorch.cleanup.{engine}"
        for engine in ("MessageCleanup", "FileCleanup", "ReactionCleanup")
    ),
    *(f"scorch.cleanup.{subject}" for subject in ("messages", "files", "reactions")),
    *(module for module in scorch_modules() if module.startswith("scorch.cleanup._")),
)


# The package's source, and the import root its modules resolve from.
PACKAGE = Path(scorch.__file__).parent
ROOT = PACKAGE.parent


def _overlapping(imports: list[Imported], work: tuple[str, ...]) -> list[str]:
    """The imports of one of ``work`` or something inside one, and those that
    bind a package holding one, through which it is reachable.

    The root package is the exception: binding ``scorch`` itself, as ``import
    scorch`` does to find the package's directory, names no part of it.
    """
    return [
        str(entry)
        for entry in imports
        if within(entry.module, work)
        or within(entry.binds, work)
        or (
            entry.binds != scorch.__name__
            and any(within(item, (entry.binds,)) for item in work)
        )
    ]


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
    # Forbidding the modules and the packages that hold them, not only the
    # names, so ``import scorch.cleanup as engine`` or ``from scorch.providers
    # import registry`` cannot reach them either.
    front_ends = [
        entry
        for entry in imports_in(PACKAGE, base=ROOT)
        if within(entry.importer, FRONT_ENDS)
    ]
    assert _overlapping(front_ends, APPLICATION_WORK) == []


def test_only_providers_and_the_registry_import_a_provider():
    # The engine, the application layer, the shared provider contracts, the
    # top-level modules, and every front end stay provider-neutral; a
    # built-in provider's own package, and the registry that lists it, are
    # the only code that names one.
    own = (REGISTRY, *(package(name) for name in builtin_names()))
    shared = [
        entry
        for entry in imports_in(PACKAGE, base=ROOT)
        if not within(entry.importer, own)
    ]
    assert reaching(shared, provider_modules()) == []


def test_no_module_imports_a_module_by_a_computed_name():
    # A computed name hides an import from every boundary check above.
    assert dynamic_imports(PACKAGE, base=ROOT) == []
