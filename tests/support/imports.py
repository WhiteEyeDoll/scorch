"""The modules Python files import, and scorch's own, for the boundary checks.

The architecture tests and the harness's own checks read imports from the
source, not from a running process, so an import inside a function counts as
much as one at the top of a module.
"""

import ast
from collections.abc import Iterable
from pathlib import Path
from typing import TypeIs

import scorch
from scorch.models import Record


def _dotted(relative: Path) -> str:
    """The module a ``.py`` file is, by its path from the import root."""
    parts = relative.with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


class Imported(Record):
    """One module or name a file imports, and the line that imports it."""

    path: Path
    line: int
    module: str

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
                    Imported(path=relative, line=node.lineno, module=alias.name)
                    for alias in node.names
                ]
            elif isinstance(node, ast.ImportFrom):
                module = _from_module(node, package)
                found += [
                    Imported(
                        path=relative, line=node.lineno, module=f"{module}.{alias.name}"
                    )
                    for alias in node.names
                ]
    return found


# The functions that import a module by a name computed at run time, which no
# import statement shows.
_DYNAMIC = frozenset({"__import__", "import_module"})


def _dynamic(node: ast.AST) -> TypeIs[ast.ImportFrom | ast.Call]:
    """Whether ``node`` calls one of the functions that import by a computed
    name, or takes one by its name, which could then call it under another."""
    if isinstance(node, ast.ImportFrom):
        return any(alias.name in _DYNAMIC for alias in node.names)
    if not isinstance(node, ast.Call):
        return False
    called = node.func
    if isinstance(called, ast.Attribute):
        return called.attr in _DYNAMIC
    return isinstance(called, ast.Name) and called.id in _DYNAMIC


def dynamic_imports(directory: Path, *, base: Path) -> list[str]:
    """Every call under ``directory`` that imports a module by a computed
    name, and every import of a function that does, as ``path:line``."""
    return [
        f"{path.relative_to(base)}:{node.lineno}"
        for path in sorted(directory.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if _dynamic(node)
    ]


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
