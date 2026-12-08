from collections.abc import Callable

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from scorch.errors import RefusedInputError
from scorch.models import STRICT_ADAPTER_CONFIG
from scorch.providers import registry
from scorch.providers.registration import Registration
from scorch.providers.selector_help import (
    PlatformLimit,
    SelectorExample,
    SelectorHelp,
    SelectorSet,
)
from scorch.values import DisplayText
from tests.support.providers import FakeProvider
from tests.support.registry import PROTECTED_EXAMPLE, unreachable_factory

_DISPLAY_TEXT = TypeAdapter(DisplayText, config=STRICT_ADAPTER_CONFIG)
_LIMIT = PlatformLimit(text="A limit.")
_HELP = SelectorHelp(
    display_name="Exemple privé",  # codespell:ignore exemple
    literals="Opaque references such as !room/one are provider-defined.",
    patterns="Provider-defined patterns, not Slack syntax.",
    sets=(SelectorSet(selector="room:*", description="A provider-defined set."),),
    platform_limits=(PlatformLimit(text="Description, not permission evidence."),),
    examples=(PROTECTED_EXAMPLE,),
)


def replace[Model: BaseModel](model: Model, **changes: object) -> Model:
    """``model`` rebuilt through validation with ``changes``."""
    return type(model)(**{**dict(model), **changes})


def assert_refused(build: Callable[[], object]) -> None:
    with pytest.raises(ValidationError) as caught:
        build()
    assert "private" not in str(caught.value)


def test_minimal_selector_help_and_example_defaults():
    metadata = SelectorHelp(
        display_name="Example",
        literals="Literal references.",
    )
    assert metadata.patterns is None
    assert metadata.sets == ()
    assert metadata.platform_limits == ()
    assert metadata.examples == ()
    example = SelectorExample(description="One target.", include=("opaque-reference",))
    assert example.exclude == ()
    registry.register_provider(
        Registration(
            provider_class=FakeProvider,
            name="example",
            factory=unreachable_factory,
            selector_help=metadata,
        )
    )
    assert registry.registration_of("example").selector_help is metadata


@pytest.mark.parametrize(
    ("metadata", "attribute", "value"),
    [
        (_HELP, "display_name", "Changed"),
        (_HELP.sets[0], "selector", "deleted"),
        (_HELP.examples[0], "include", ("deleted",)),
    ],
)
def test_selector_metadata_is_frozen(metadata: object, attribute: str, value: object):
    with pytest.raises(ValidationError, match="frozen"):
        setattr(metadata, attribute, value)


def test_provider_owned_descriptions_and_examples_are_not_interpreted():
    registry.register_provider(
        Registration(
            provider_class=FakeProvider,
            name="example",
            factory=unreachable_factory,
            selector_help=_HELP,
        )
    )
    metadata = registry.registration_of("example").selector_help
    assert metadata is not None
    assert metadata is _HELP
    assert metadata.examples == _HELP.examples
    assert registry.registration_of("example").sign_in == ()


@pytest.mark.parametrize(
    "name",
    [
        "unknown-private-value",
        "../private-token",
        "Slack",
        "",
        "private\nname",
        None,
        [],
        {},
    ],
)
def test_unknown_or_invalid_provider_lookups_are_sanitized(name):
    with pytest.raises(RefusedInputError) as caught:
        registry.registration_of(name)
    assert str(caught.value) == "Unknown provider."


@pytest.mark.parametrize(
    "build",
    [
        lambda: replace(_HELP, sets=list(_HELP.sets)),
        lambda: replace(_HELP, sets=("private-invalid-group",)),
        lambda: replace(_HELP, sets=None),
        lambda: replace(_HELP, platform_limits=list(_HELP.platform_limits)),
        lambda: replace(_HELP, platform_limits="private-invalid-limitations"),
        lambda: replace(_HELP, platform_limits=(None,)),
        lambda: replace(_HELP, platform_limits=("private-untagged-text",)),
        lambda: replace(_LIMIT, subjects=frozenset()),
        lambda: replace(_LIMIT, subjects=frozenset({"private-subject"})),
        lambda: replace(_LIMIT, subjects={"messages"}),
        lambda: replace(_HELP, examples=list(_HELP.examples)),
        lambda: replace(_HELP, examples=("private-invalid-example",)),
        lambda: replace(_HELP, examples=None),
        lambda: replace(_HELP, examples=(replace(_HELP.examples[0], include=[]),)),
        lambda: replace(_HELP, examples=(replace(_HELP.examples[0], include=()),)),
        lambda: replace(
            _HELP, examples=(replace(_HELP.examples[0], include="private-target"),)
        ),
        lambda: replace(_HELP, examples=(replace(_HELP.examples[0], include=None),)),
        lambda: replace(_HELP, examples=(replace(_HELP.examples[0], exclude=[]),)),
        lambda: replace(
            _HELP,
            examples=(replace(_HELP.examples[0], exclude="private-target"),),
        ),
        lambda: replace(_HELP, examples=(replace(_HELP.examples[0], exclude=None),)),
        lambda: replace(
            _HELP,
            sets=(_HELP.sets[0], replace(_HELP.sets[0], description="Duplicate")),
        ),
    ],
)
def test_invalid_selector_help_is_refused_on_construction(build: Callable[[], object]):
    assert_refused(build)


@pytest.mark.parametrize(
    "metadata_with_text",
    [
        pytest.param(lambda text: replace(_HELP, display_name=text), id="display-name"),
        pytest.param(lambda text: replace(_HELP, literals=text), id="literals"),
        pytest.param(lambda text: replace(_HELP, patterns=text), id="patterns"),
        pytest.param(
            lambda text: replace(_HELP, sets=(replace(_HELP.sets[0], selector=text),)),
            id="set-selector",
        ),
        pytest.param(
            lambda text: replace(
                _HELP, sets=(replace(_HELP.sets[0], description=text),)
            ),
            id="set-description",
        ),
        pytest.param(
            lambda text: replace(_HELP, platform_limits=(PlatformLimit(text=text),)),
            id="limitation",
        ),
        pytest.param(
            lambda text: replace(
                _HELP, examples=(replace(_HELP.examples[0], description=text),)
            ),
            id="example-description",
        ),
        pytest.param(
            lambda text: replace(
                _HELP, examples=(replace(_HELP.examples[0], include=(text,)),)
            ),
            id="example-channel",
        ),
        pytest.param(
            lambda text: replace(
                _HELP, examples=(replace(_HELP.examples[0], exclude=(text,)),)
            ),
            id="example-exclusion",
        ),
    ],
)
def test_every_selector_help_text_is_display_text(
    metadata_with_text: Callable[[object], SelectorHelp],
):
    assert_refused(lambda: metadata_with_text("private-metadata\nsuffix"))


@pytest.mark.parametrize(
    "text",
    [
        "",
        " ",
        123,
        False,
        *[
            f"private-metadata{control}suffix"
            for control in (
                *(chr(code) for code in range(32)),
                "\x7f",
                "\x85",
                "\u2028",
                "\u2029",
                "\u200b",
            )
        ],
    ],
)
def test_display_text_requires_nonblank_printable_strings(text: object):
    assert_refused(lambda: _DISPLAY_TEXT.validate_python(text))


def test_display_text_accepts_printable_unicode():
    assert _DISPLAY_TEXT.validate_python("Clé d’accès") == "Clé d’accès"


def test_duplicate_registration_does_not_replace_selector_help():
    registry.register_provider(
        Registration(
            provider_class=FakeProvider,
            name="example",
            factory=unreachable_factory,
            selector_help=_HELP,
        )
    )
    with pytest.raises(RefusedInputError, match=r"^Provider is already registered\.$"):
        registry.register_provider(
            Registration(
                provider_class=FakeProvider,
                name="example",
                factory=unreachable_factory,
                selector_help=SelectorHelp(
                    display_name="Changed",
                    literals="Changed literals.",
                ),
            )
        )
    assert registry.registration_of("example").selector_help is _HELP
