"""What every provider's resolution shares: inclusions minus exclusions by
ID, and one provider instance for the one account it verified first."""

import pytest

from scorch.providers.models import Identity
from scorch.providers.resolution import AccountBinding, subtract

MATCHES = {"one": {"C1"}, "both": {"C1", "C2"}, "none": set()}


class UnmatchedError(Exception):
    """The provider's own refusal of an inclusion that matched nothing."""


def scope(included: list[str], excluded: list[str]) -> set[str]:
    return subtract(
        included,
        excluded,
        matches=lambda name: set(MATCHES[name]),
        unmatched=UnmatchedError,
    )


@pytest.mark.parametrize(
    ("included", "excluded", "expected"),
    [
        (["both"], [], {"C1", "C2"}),
        (["both"], ["one"], {"C2"}),
        (["one"], ["none"], {"C1"}),
        (["both"], ["both"], set()),
        (["one", "both"], ["one"], {"C2"}),
    ],
)
def test_the_scope_is_every_inclusion_minus_every_exclusion(
    included, excluded, expected
):
    assert scope(included, excluded) == expected


def test_an_inclusion_that_matches_nothing_is_the_providers_refusal():
    with pytest.raises(UnmatchedError):
        scope(["one", "none"], [])


class OtherAccountError(Exception):
    """The provider's own refusal of another account."""


ME = Identity(user_id="U1", workspace_id="T1", user="me")


def test_the_first_account_binds_and_another_is_refused():
    binding = AccountBinding(OtherAccountError)
    assert binding.account is None
    assert binding.check(Identity(user_id="U2", workspace_id="T1")).user_id == "U2"
    assert binding.bind(ME) is ME
    # The same account, whatever its labels say.
    assert binding.bind(Identity(user_id="U1", workspace_id="T1")).user is None
    with pytest.raises(OtherAccountError):
        binding.check(Identity(user_id="U1", workspace_id="T2"))
    assert binding.account is not None
    assert binding.account.workspace_id == "T1"
