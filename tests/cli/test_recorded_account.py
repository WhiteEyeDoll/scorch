"""The account IDs recorded with a sign-in, and how they bind it."""

import pytest
from pydantic import ValidationError

from scorch.application.authentication import check_identity
from scorch.application.credentials import RecordedAccount
from scorch.application.errors import ApplicationError
from scorch.providers.models import Identity

LIVE = Identity(user_id="U1", workspace_id="T1")


@pytest.mark.parametrize(
    ("account", "mismatch"),
    [
        (RecordedAccount(), False),  # a hand-written sign-in records nothing
        (RecordedAccount(user_id="U1"), False),
        (RecordedAccount(workspace_id="T2"), True),  # a partial record is checked
        (RecordedAccount(user_id="U2", workspace_id="T1"), True),
    ],
)
def test_saved_ids_bind_the_credentials_to_their_account(account, mismatch):
    if mismatch:
        with pytest.raises(ApplicationError) as caught:
            check_identity(account, LIVE)
        assert caught.value.code == "identity_mismatch"
    else:
        check_identity(account, LIVE)


def test_an_empty_id_is_not_a_record():
    with pytest.raises(ValidationError):
        RecordedAccount(user_id="")


def test_only_a_complete_record_names_an_account():
    assert RecordedAccount.of(LIVE).identity() == LIVE
    assert RecordedAccount(user_id="U1").identity() is None
    assert not RecordedAccount().has_ids
