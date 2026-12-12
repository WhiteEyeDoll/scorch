import pytest
from pydantic import ValidationError

from scorch.providers import registry
from scorch.providers.sign_in import (
    BrowserApproval,
    CredentialField,
    EnteredValues,
    SignInMethod,
)
from tests.support.builtins import builtin_names
from tests.support.providers import FakeProvider
from tests.support.registry import (
    build_registration,
    unreachable_authorize,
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

    registry.register_provider(
        build_registration("by-hand", FakeProvider, factory=factory)
    )
    assert registry.registration_of("by-hand").sign_in == ()
    assert registry.registration_of("by-hand").method("token") is None
    assert registry.registration_of("by-hand").selector_help is None
    fields = (
        CredentialField(key="account", label="Account", secret=False),
        CredentialField(key="key", label="Clé d’accès"),
    )
    method = SignInMethod(
        name="api-key", summary="Paste the key.", flow=EnteredValues(fields=fields)
    )
    registry.register_provider(
        build_registration(
            "example",
            FakeProvider,
            factory=factory,
            sign_in=(method,),
            selector_help=None,
        )
    )
    assert registry.registration_of("example").method("api-key") is method
    assert registry.registration_of("example").selector_help is None
    assert registry.provider_names() == tuple(
        sorted(("by-hand", "example", *builtin_names()))
    )


# The text rule is DisplayText's, tested in test_selector_help.py.
@pytest.mark.parametrize("attribute", ["key", "label"])
@pytest.mark.parametrize("text", ["", "private-metadata\nsuffix"])
def test_credential_field_texts_are_display_text(attribute, text):
    values = {"key": "api_key", "label": "API key"} | {attribute: text}
    assert_refused(lambda: CredentialField(key=values["key"], label=values["label"]))


# The CLI names an option after the key, such as --client-id.
@pytest.mark.parametrize("key", ["Client ID", "client-id", "_id", "1st", "API_KEY"])
def test_a_credential_key_is_lowercase_words_joined_by_underscores(key):
    assert_refused(lambda: CredentialField(key=key, label="A value"))


def test_an_approval_is_frozen_and_registration_is_side_effect_free():
    approval = BrowserApproval(
        fields=(), authorize=unreachable_authorize, refresh=unreachable_refresh
    )
    with pytest.raises(ValidationError, match="frozen"):
        setattr(approval, "fields", ())  # noqa: B010 - exercise frozen mutation
    method = SignInMethod(name="app", summary="Approve the app.", flow=approval)
    assert method.renews
    # Approved only in this machine's browser: no pasted address to finish.
    assert not method.approves_elsewhere
    pasted = approval.model_copy(update={"start_pasted": unreachable_authorize})
    assert method.model_copy(update={"flow": pasted}).approves_elsewhere
    registry.register_provider(
        build_registration("browser", FakeProvider, sign_in=(method,))
    )
    assert registry.registration_of("browser").sign_in == (method,)


# Each case overrides one part of a valid approval. Deliberately ill-typed,
# to exercise runtime validation.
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
    approval = {
        "fields": (),
        "authorize": unreachable_authorize,
        "refresh": unreachable_refresh,
    } | override
    assert_refused(lambda: BrowserApproval(**approval))


TYPED = EnteredValues(fields=(CredentialField(key="key", label="Key"),))


@pytest.mark.parametrize(
    "name",
    ["", "App", "app_key", "-app", "app-", "a--b", "app key", "a" * 31],
)
def test_a_method_name_is_a_lowercase_slug(name):
    assert_refused(lambda: SignInMethod(name=name, summary="S.", flow=TYPED))


def test_typed_values_need_a_field_and_methods_need_unique_names():
    assert_refused(lambda: EnteredValues(fields=()))
    method = SignInMethod(name="token", summary="Paste it.", flow=TYPED)
    assert not method.renews
    assert not method.approves_elsewhere
    assert_refused(
        lambda: build_registration("twice", FakeProvider, sign_in=(method, method))
    )
    # Deliberately ill-typed: a look-alike flow is refused.
    assert_refused(
        lambda: SignInMethod(name="token", summary="S.", flow={"fields": ()})  # ty: ignore[invalid-argument-type]
    )
