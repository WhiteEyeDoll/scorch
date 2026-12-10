"""Which of scorch's packages may import which, read from the package's source.

The rules hold for imports inside functions too, which a fresh import never
runs.
"""

import importlib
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
# The modules whose every function is the application's work: checking what a
# provider implements.
WHOLLY_WORK = ("scorch.providers.conformance",)
# What the application does for every front end: opening a provider, checking
# what it implements, and running the engine's cleanups, whose modules hold
# them; the engine's private modules are its own.
APPLICATION_WORK = (
    f"{REGISTRY}.create_provider",
    *WHOLLY_WORK,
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
    """The imports of one of ``work`` or something inside one, and those of a
    package holding one, through which it is reachable.

    The root package is the exception: ``import scorch``, as a front end
    does to find the package's directory, names no part of it.
    """
    return [
        str(entry)
        for entry in imports
        if within(entry.module, work)
        or (
            entry.module != scorch.__name__
            and any(within(item, (entry.module,)) for item in work)
        )
    ]


def _resolved(name: str) -> object:
    """The module ``name`` is, or the object its module holds under it."""
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError:
        module, _, attribute = name.rpartition(".")
        return getattr(importlib.import_module(module), attribute)


def _passed_on(imports: list[Imported], work: tuple[str, ...]) -> list[str]:
    """The imports of a piece of ``work`` that another library module holds
    under its own name, such as ``create_provider`` taken from an application
    module that imports it."""
    pieces = [_resolved(item) for item in work]
    library = [
        entry
        for entry in imports
        if within(entry.module, (scorch.__name__,))
        and not within(entry.module, FRONT_ENDS)
    ]
    return [
        str(entry)
        for entry in library
        if any(_resolved(entry.module) is piece for piece in pieces)
        or getattr(_resolved(entry.module), "__module__", None) in WHOLLY_WORK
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
    # names, so ``import scorch.cleanup``, ``import scorch.cleanup as
    # engine``, or ``from scorch.providers import registry`` cannot reach them
    # either, nor a name taken from an application module that imports it.
    # What only an attribute reaches, such as ``scorch.cleanup`` after
    # ``import scorch``, is beyond what the imports show.
    front_ends = [
        entry
        for entry in imports_in(PACKAGE, base=ROOT)
        if within(entry.importer, FRONT_ENDS)
    ]
    assert _overlapping(front_ends, APPLICATION_WORK) == []
    assert _passed_on(front_ends, APPLICATION_WORK) == []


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


def test_no_provider_imports_another():
    # A provider's package is its own: one built-in provider never reaches
    # another's code or SDK, so either can change or go without the other.
    imports = imports_in(PACKAGE, base=ROOT)
    for name in builtin_names():
        own = [entry for entry in imports if within(entry.importer, (package(name),))]
        assert reaching(own, provider_modules(besides=name)) == [], name


def test_no_module_imports_a_module_by_a_computed_name():
    # A computed name hides an import from every boundary check above.
    assert dynamic_imports(PACKAGE, base=ROOT) == []
