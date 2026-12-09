"""The modules Python files import, and scorch's own, for the boundary checks.

The architecture tests and the harness's own checks read imports from the
source, not from a running process, so an import inside a function counts as
much as one at the top of a module.
"""

import ast
from collections.abc import Iterable
from pathlib import Path

import scorch
from scorch.models import Record


def _dotted(relative: Path) -> str:
    """The module a ``.py`` file is, by its path from the import root."""
    parts = relative.with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


class Imported(Record):
    """One module or name a file imports, the line that imports it, and what
    the import binds to a name in the file.

    ``import a.b`` imports ``a.b`` and binds ``a``, through which every module
    loaded under ``a`` is reachable; ``import a.b as c`` and ``from a import
    b`` bind what they import.
    """

    path: Path
    line: int
    module: str
    binds: str

    @property
    def importer(self) -> str:
        """The module of the file that imports it."""
        return _dotted(self.path)

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.module}"


def _package(path: Path, base: Path) -> list[str]:
    """The dotted package ``path`` belongs to, as ``base`` is the import root."""
    parts = list(path.relative_to(base).with_suffix("").parts)
    return parts[:-1]


def _from_module(node: ast.ImportFrom, package: list[str]) -> str:
    """The absolute module of ``from ... import``, resolving relative imports."""
    if node.level == 0:
        return node.module or ""
    anchor = package[: len(package) - node.level + 1]
    return ".".join([*anchor, *([node.module] if node.module else [])])


def _bound(alias: ast.alias) -> str:
    """What ``import a.b`` binds: ``a``, unless it is imported as a name."""
    return alias.name if alias.asname else alias.name.split(".")[0]


def imports_in(directory: Path, *, base: Path) -> list[Imported]:
    """Every module or name each ``.py`` file under ``directory`` imports, in
    file order.

    ``base`` is the directory imports are resolved from, such as ``src``.
    ``from a import b`` records ``a.b``, since ``b`` may be a module of its
    own; it is inside ``a``, so a check of ``a`` sees it too.
    """
    found: list[Imported] = []
    for path in sorted(directory.rglob("*.py")):
        relative = path.relative_to(base)
        package = _package(path, base)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found += [
                    Imported(
                        path=relative,
                        line=node.lineno,
                        module=alias.name,
                        binds=_bound(alias),
                    )
                    for alias in node.names
                ]
            elif isinstance(node, ast.ImportFrom):
                module = _from_module(node, package)
                found += [
                    Imported(
                        path=relative,
                        line=node.lineno,
                        module=f"{module}.{alias.name}",
                        binds=f"{module}.{alias.name}",
                    )
                    for alias in node.names
                ]
    return found


# The calls that import a module by a name computed at run time, which no
# import statement shows.
_DYNAMIC = frozenset({"__import__", "import_module"})


def dynamic_imports(directory: Path, *, base: Path) -> list[str]:
    """Every call under ``directory`` that imports a module by a computed
    name, as ``path:line``."""
    found: list[str] = []
    for path in sorted(directory.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            called = node.func
            name = called.attr if isinstance(called, ast.Attribute) else None
            if isinstance(called, ast.Name):
                name = called.id
            if name in _DYNAMIC:
                found.append(f"{path.relative_to(base)}:{node.lineno}")
    return found


def within(module: str, packages: Iterable[str]) -> bool:
    """Whether ``module`` is one of ``packages`` or inside one of them."""
    return any(
        module == package or module.startswith(f"{package}.") for package in packages
    )


def reaching(imports: Iterable[Imported], packages: Iterable[str]) -> list[str]:
    """The imports of ``packages`` or their modules, as ``path:line: module``."""
    packages = tuple(packages)
    return [str(entry) for entry in imports if within(entry.module, packages)]


def modules_in(directory: Path, *, base: Path) -> list[str]:
    """Every module under ``directory``, by its dotted name from ``base``."""
    return [_dotted(path.relative_to(base)) for path in sorted(directory.rglob("*.py"))]


def scorch_modules() -> list[str]:
    """Every module of the installed ``scorch`` package, by its dotted name."""
    root = Path(scorch.__file__).parent
    return modules_in(root, base=root.parent)
