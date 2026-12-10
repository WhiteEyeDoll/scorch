import pytest

from scorch.errors import (
    COMMON_MEANINGS,
    AuthenticationError,
    ErrorWording,
    ProviderError,
    RefusedInputError,
    classification,
)


@pytest.mark.parametrize("message", [None, "", "Reauthorize the selected account."])
def test_provider_error_keeps_code_and_outcome_policy_with_safe_guidance(message):
    error = ProviderError(
        "permission_missing", outcome="refused", fallback="redact", message=message
    )
    # Guidance leads; the code stays visible for scripts and troubleshooting.
    expected = (
        f"{message.rstrip('.')} (permission_missing)."
        if message
        else "The provider reported permission_missing."
    )
    assert str(error) == expected
    assert error.args == (expected,)
    assert error.code == "permission_missing"
    assert error.outcome == "refused"
    assert error.fallback == "redact"


# A reason is kept only when a person can read it; the engine's side of this
# is in tests/cleanup/test_provider_errors.py.
@pytest.mark.parametrize("message", ["Refused\nretry later", "...", "  ", "\x1b[2J"])
def test_a_refusal_whose_words_cannot_be_shown_has_no_reason(message):
    assert ProviderError("refused", outcome="refused", message=message).reason is None


def test_provider_guidance_does_not_bypass_code_normalization_or_stopping_policy():
    error = ProviderError(
        "private invalid code",
        fallback="redact",
        message="Check the selected account's permissions.",
    )
    assert error.code == "unknown_error"
    assert "private invalid code" not in str(error)
    assert "Check the selected account's permissions" in str(error)
    assert error.outcome != "refused"
    assert error.fallback != "redact"


# An outcome the provider does not name is a change that may have happened,
# and such a change is never followed by another.
@pytest.mark.parametrize("outcome", ["uncertain", "private text"])
def test_an_uncertain_or_unknown_outcome_stops_and_permits_no_fallback(outcome):
    error = ProviderError("code", outcome=outcome, fallback="redact")
    assert error.outcome == "uncertain"
    assert error.fallback is None


def test_a_meaning_is_kept_and_an_unknown_one_is_dropped():
    assert ProviderError("code", meaning="setup_required").meaning == "setup_required"
    assert ProviderError("code").meaning is None
    unknown = ProviderError("code", meaning="private text")  # ty: ignore[invalid-argument-type]
    assert unknown.meaning is None


@pytest.mark.parametrize(("code", "meaning"), COMMON_MEANINGS.items())
@pytest.mark.parametrize("given", [None, "setup_required"])
def test_a_shared_code_means_the_same_whatever_it_was_given(code, meaning, given):
    # A custom provider may raise a shared code without a meaning, or another.
    error = ProviderError(code, meaning=given)
    assert error.meaning == meaning
    # Read back as the error builds it, also once changed after raising.
    error.meaning = given
    classified = classification(error)
    assert classified is not None
    assert classified.meaning == meaning


def test_a_refused_input_carries_a_providers_code_and_meaning_as_a_failure_does():
    coded = RefusedInputError(
        "Refused.", provider_code="kind_unsupported", meaning="setup_required"
    )
    assert (coded.provider_code, coded.meaning) == (
        "kind_unsupported",
        "setup_required",
    )
    plain = RefusedInputError("Refused.")
    assert (plain.provider_code, plain.meaning) == (None, None)
    unsafe = RefusedInputError(
        "Refused.",
        provider_code="PRIVATE text",
        meaning="private text",  # ty: ignore[invalid-argument-type]
    )
    assert (unsafe.provider_code, unsafe.meaning) == ("unknown_error", None)
    # A shared code means the same as from a failed request.
    shared = RefusedInputError(
        "Refused.", provider_code="item_owner_mismatch", meaning="setup_required"
    )
    assert shared.meaning == "other_account"


def test_refused_credentials_mean_a_failed_sign_in_unless_told_otherwise():
    assert AuthenticationError("code").meaning == "sign_in_failed"
    other = AuthenticationError("code", meaning="other_account")
    assert other.meaning == "other_account"


def test_the_errors_text_is_built_only_from_what_is_safe_to_show():
    # A message nobody can read is no reason, so it stays out of the text too.
    error = ProviderError("refused", message="First line\nPRIVATE second line")
    assert error.reason is None
    assert str(error) == "The provider reported refused."
    assert "PRIVATE" not in repr(error)


@pytest.mark.parametrize("fallback", ["explode", "REDACT", 1])
def test_a_fallback_no_change_can_be_permits_none(fallback):
    error = ProviderError("refused", outcome="refused", fallback=fallback)
    assert error.outcome == "refused"
    assert error.fallback is None


def test_a_providers_wording_builds_each_error_alike():
    wording = ErrorWording(
        messages={"described": "What went wrong"},
        meanings={"described": "setup_required"},
        authentication=frozenset({"expired"}),
    )
    described = wording.error("described", outcome="refused", fallback="delete")
    assert (described.reason, described.meaning, described.fallback) == (
        "What went wrong",
        "setup_required",
        "delete",
    )
    assert wording.error("described", message="In other words").reason == (
        "In other words"
    )
    assert isinstance(wording.error("expired"), AuthenticationError)
    assert not isinstance(wording.error("other"), AuthenticationError)
    assert wording.error("other").reason is None
