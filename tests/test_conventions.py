"""Conventions that ruff cannot check; docs/conventions.md explains each.

Ruff bans the record types pydantic replaces and dataclasses (TID251), and
limits complexity and arguments; pylint finds copied blocks. This module checks
the rest by reading the sources, and checks that the shared pydantic bases set
what every model inherits from them.
"""

import importlib
import re
from pathlib import Path

import pytest
from pydantic import BaseModel

from scorch.cli.config import ConfigModel
from scorch.models import STRICT_ADAPTER_CONFIG, Record
from scorch.providers.slack.payloads import SlackPayload
from tests.support.imports import scorch_modules

ROOT = Path(__file__).resolve().parents[1]
# Every model inherits its configuration from one of these.
SHARED_BASES = (Record, ConfigModel, SlackPayload)
SOURCES = ("src/scorch", "scripts", "integration")

# Never written in Scorch's own code.
BANNED = {
    # A field pydantic cannot validate means the class is not a record.
    "arbitrary_types_allowed": "arbitrary_types_allowed",
    # Frozen models are never mutated, and inheritance is not patched up.
    "object.__setattr__": "object.__setattr__",
    "__pydantic_init_subclass__": "__pydantic_init_subclass__",
}
# Configuration comes from the shared bases alone.
CONFIG_MODULES = {
    "src/scorch/models.py",
    "src/scorch/cli/config.py",
    "src/scorch/providers/slack/payloads.py",
}


def _sources() -> list[Path]:
    return [
        path for source in SOURCES for path in sorted((ROOT / source).rglob("*.py"))
    ]


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


@pytest.mark.parametrize("needle", BANNED.values(), ids=BANNED)
def test_banned_escape_hatches_appear_nowhere(needle: str) -> None:
    found = [_relative(path) for path in _sources() if needle in path.read_text()]
    assert found == [], f"{needle} breaks docs/conventions.md#pydantic"


def test_only_the_shared_bases_declare_model_configuration() -> None:
    found = {
        _relative(path) for path in _sources() if "ConfigDict(" in path.read_text()
    }
    assert found == CONFIG_MODULES


@pytest.mark.parametrize(
    ("base", "extra"),
    list(zip(SHARED_BASES, ("forbid", "forbid", "ignore"), strict=True)),
    ids=[base.__name__ for base in SHARED_BASES],
)
def test_every_shared_base_is_frozen_and_hides_input(
    base: type[BaseModel], extra: str
) -> None:
    config = base.model_config
    assert config.get("frozen") is True
    assert config.get("hide_input_in_errors") is True
    assert config.get("extra") == extra


def _scorch_models() -> list[type[BaseModel]]:
    """Every model class scorch defines, with every scorch module imported."""
    for name in scorch_modules():
        importlib.import_module(name)
    found: list[type[BaseModel]] = []
    pending = list(BaseModel.__subclasses__())
    while pending:
        model = pending.pop()
        pending += model.__subclasses__()
        if model.__module__.split(".")[0] == "scorch" and model not in found:
            found.append(model)
    return found


def test_every_model_inherits_a_shared_base_and_its_settings() -> None:
    models = _scorch_models()
    assert set(SHARED_BASES) <= set(models)
    strays = [
        model.__qualname__
        for model in models
        if model not in SHARED_BASES and not issubclass(model, SHARED_BASES)
    ]
    assert strays == [], "Subclass a shared base (docs/conventions.md#pydantic)."
    for model in models:
        config = model.model_config
        assert config.get("hide_input_in_errors") is True, model.__qualname__
        # A mutable model validates every assignment and says why it changes.
        if config.get("frozen") is not True:
            assert config.get("validate_assignment") is True, model.__qualname__
            assert (model.__doc__ or "").strip(), model.__qualname__


def test_the_strict_adapter_configuration_hides_input() -> None:
    assert STRICT_ADAPTER_CONFIG == {"strict": True, "hide_input_in_errors": True}


_LIMITS = ("C901", "PLR0913", "PLR0915", "PLR0917")
_TYPER_EXEMPTION = "# noqa: PLR0913 - Typer declares one parameter per option."


def test_only_typer_commands_skip_the_size_limits() -> None:
    skipped = [
        f"{_relative(path)}:{number}"
        for path in _sources()
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if "noqa" in line
        and any(rule in line for rule in _LIMITS)
        and not (line.endswith(_TYPER_EXEMPTION) and line.lstrip().startswith("def "))
    ]
    assert skipped == [], (
        "Split these functions instead of silencing the limit; only a Typer "
        "command may exceed the argument count (docs/conventions.md)."
    )


# pylint honours a disable only for a whole module, so any pragma would hide
# every copy in its file.
_PYLINT_PRAGMA = re.compile(r"#\s*pylint\s*:")


def test_no_module_switches_off_the_duplicate_check():
    pragmas = [
        f"{_relative(path)}:{number}"
        for path in [*_sources(), *sorted((ROOT / "tests").rglob("*.py"))]
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if _PYLINT_PRAGMA.search(line)
    ]
    assert pragmas == [], (
        "Remove the copy instead of disabling pylint (docs/conventions.md)."
    )


def test_only_choice_reads_the_members_of_a_literal() -> None:
    readers = {
        _relative(path)
        for path in [*_sources(), *sorted((ROOT / "tests").rglob("*.py"))]
        if "get_args(" in path.read_text() and path != Path(__file__)
    }
    assert readers == {"src/scorch/values.py"}, (
        "Read a Literal alias's members through Choice (docs/conventions.md)."
    )
