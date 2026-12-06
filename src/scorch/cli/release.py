"""Release names, one volcano per minor release; the version is in pyproject.toml."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

# Append-only, keyed by minor release: every released or releasing minor
# version and its name, never a future one. Patch releases keep the name.
RELEASE_NAMES: Final[Mapping[str, str]] = MappingProxyType(
    {"0.1": "Surtsey", "0.2": "Payachata"}
)


def release_name(version: str) -> str | None:
    """The name of the minor release ``version`` belongs to, if it has one."""
    major, _, rest = version.partition(".")
    minor = rest.partition(".")[0]
    return RELEASE_NAMES.get(f"{major}.{minor}")


def describe(version: str) -> str:
    """``scorch v0.1.0 (Surtsey)``, or without the name for an unnamed build."""
    name = release_name(version)
    return f"scorch v{version}" if name is None else f"scorch v{version} ({name})"
