"""What every built-in provider says is its platform's facts, in words of its
own: it names no CLI option or command, which the CLI adds itself; it words
every code it reports, adding codes only where the shared ones fall short;
and each example of its channel syntax is one its parser accepts."""

import pytest
import typer
from typer.core import TyperGroup

from scorch.cli.main import app
from scorch.errors import CommonCode
from scorch.providers import registry
from scorch.providers.selector_help import SelectorExample
from scorch.values import Choice
from tests.support.builtins import builtin_names, profile

COMMON_CODES = Choice[CommonCode](CommonCode).values


def _command_lines() -> tuple[str, ...]:
    """What names a CLI option or command: an option's dashes, a command
    line, and every command with its subcommand, such as ``auth login``."""
    root = typer.main.get_command(app)
    assert isinstance(root, TyperGroup)
    context = root.make_context("scorch", ["--help"], resilient_parsing=True)
    paths = []
    for name in root.list_commands(context):
        group = root.get_command(context, name)
        if isinstance(group, TyperGroup):
            inner = group.make_context(name, ["--help"], resilient_parsing=True)
            paths += [f"{name} {sub}" for sub in group.list_commands(inner)]
    return ("--", "scorch ", *paths)


def _texts(name: str) -> list[str]:
    """Everything the provider registers, declares, or gives as a reason
    for people to read."""
    registered = registry.registration_of(name)
    texts = [*registered.platform_limits]
    for method in registered.sign_in:
        texts += [method.summary, *(field.label for field in method.flow.fields)]
    help_ = registered.selector_help
    if help_ is not None:
        texts += [
            help_.literals,
            *([help_.patterns] if help_.patterns else []),
            *(entry.description for entry in help_.sets),
            *(example.description for example in help_.examples),
        ]
    built = profile(name)
    texts += [limitation.message for limitation in built.offline().limitations]
    texts += [reason.message for reason in built.ineligibilities]
    return [*texts, *built.messages.values()]


@pytest.mark.parametrize("name", builtin_names())
def test_a_provider_names_no_cli_option_or_command(name):
    # The CLI states its own options and commands, the same for every
    # provider, and adds its hint to a failure from the code.
    named = _command_lines()
    assert not [text for text in _texts(name) if any(part in text for part in named)]


@pytest.mark.parametrize("name", builtin_names())
def test_a_provider_adds_codes_only_where_the_shared_ones_fall_short(name):
    assert set(profile(name).own_codes).isdisjoint(COMMON_CODES)


@pytest.mark.parametrize(
    ("name", "code"),
    [
        pytest.param(name, code, id=f"{name}-{code}")
        for name in builtin_names()
        for code in (*COMMON_CODES, *profile(name).own_codes)
    ],
)
def test_every_code_a_provider_reports_is_worded(name, code):
    built = profile(name)
    assert built.messages[code].strip()
    if code in COMMON_CODES:
        error = built.shared_error(code)
        assert error.code == code
        assert built.messages[code].rstrip(".") in str(error)


def _examples(name: str) -> tuple[SelectorExample, ...]:
    help_ = registry.registration_of(name).selector_help
    return help_.examples if help_ is not None else ()


@pytest.mark.parametrize(
    ("name", "example"),
    [
        pytest.param(name, example, id=f"{name}-{index}")
        for name in builtin_names()
        for index, example in enumerate(_examples(name))
    ],
)
def test_every_example_of_a_providers_syntax_parses(name, example):
    selection = profile(name).parse_selection(example.include, example.exclude)
    assert len(selection.included) == len(example.include)
    assert len(selection.excluded) == len(example.exclude)
