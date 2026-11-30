import pytest
from pydantic import ValidationError

from scorch.providers import registry
from scorch.providers.registration import Registration
from scorch.providers.sign_in import BrowserAuth, CredentialField
from tests.support.builtins import builtin_names
from tests.support.registry import (
    unreachable_authorize,
    unreachable_factory,
    unreachable_refresh,
)


def assert_refused(build) -> None:
    with pytest.raises(ValidationError) as caught:
        build()
    assert "private" not in str(caught.value)


def test_conditional_fields_need_a_callable_predicate():
    assert CredentialField(key="key", label="Key").applies({})
    assert_refused(lambda: CredentialField(key="key", label="Key", prompt_when="yes"))  # ty: ignore[invalid-argument-type]


def test_credential_field_is_frozen_and_secret_required_by_default():
    field = CredentialField(key="api_key", label="API key")
    assert field.required is True
    assert field.secret is True
    with pytest.raises(ValidationError, match="frozen"):
        setattr(field, "key", "deleted")  # noqa: B010 - exercise frozen mutation at runtime


@pytest.mark.parametrize("flag", ["required", "secret"])
def test_credential_field_flags_are_strict_booleans(flag):
    # Deliberately ill-typed, to exercise runtime validation.
    assert_refused(lambda: CredentialField(key="key", label="Key", **{flag: 1}))  # ty: ignore[invalid-argument-type]


def test_optional_auth_metadata_does_not_construct_a_provider():
    def factory(*args):
        pytest.fail("Metadata lookup must not construct a provider")

    registry.register_provider(Registration(name="manual", factory=factory))
    assert registry.registration_of("manual").credential_fields == ()
    assert registry.registration_of("manual").browser_auth is None
    assert registry.registration_of("manual").selector_help is None
    fields = (
        CredentialField(key="account", label="Account", secret=False),
        CredentialField(key="key", label="Clé d’accès"),
    )
    registry.register_provider(
        Registration(
            name="example",
            factory=factory,
            credential_fields=fields,
            selector_help=None,
        )
    )
    assert registry.registration_of("example").credential_fields == fields
    assert registry.registration_of("example").selector_help is None
    assert registry.provider_names() == tuple(
        sorted(("example", "manual", *builtin_names()))
    )


# The text rule is DisplayText's, tested in test_selector_help.py.
@pytest.mark.parametrize("attribute", ["key", "label"])
@pytest.mark.parametrize("text", ["", "private-metadata\nsuffix"])
def test_credential_field_texts_are_display_text(attribute, text):
    values = {"key": "api_key", "label": "API key"} | {attribute: text}
    assert_refused(lambda: CredentialField(key=values["key"], label=values["label"]))


def test_browser_auth_is_frozen_and_registration_is_side_effect_free():
    browser_auth = BrowserAuth(
        fields=(), authorize=unreachable_authorize, refresh=unreachable_refresh
    )
    with pytest.raises(ValidationError, match="frozen"):
        setattr(browser_auth, "fields", ())  # noqa: B010 - exercise frozen mutation
    registry.register_provider(
        Registration(
            name="browser", factory=unreachable_factory, browser_auth=browser_auth
        )
    )
    assert registry.registration_of("browser").browser_auth is browser_auth
    assert registry.registration_of("browser").credential_fields == ()


# Each case overrides one part of a valid browser sign-in. Deliberately ill-typed, to
# exercise runtime validation.
@pytest.mark.parametrize(
    "override",
    [
        {"fields": []},
        {"fields": ("private-invalid-field",)},
        {"fields": (CredentialField(key="key", label="Key"),) * 2},
        {"authorize": None},
        {"refresh": None},
        {"start_pasted": "private-invalid-hook"},
    ],
)
def test_invalid_browser_metadata_is_refused_on_construction(override):
    browser_auth = {
        "fields": (),
        "authorize": unreachable_authorize,
        "refresh": unreachable_refresh,
    } | override
    assert_refused(lambda: BrowserAuth(**browser_auth))
