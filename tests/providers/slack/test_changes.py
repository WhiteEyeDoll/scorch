"""What every change does with Slack's answer: messages, files, and reactions alike.

Each subject is one row of ``SUBJECTS``: the capability, the provider
operation, the SDK method it sends once, and the targets it must refuse
before sending anything.
Behaviour specific to one subject (the redaction echo, the file re-read)
stays in that subject's own module.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest

from scorch.errors import ProviderError
from scorch.models import Record
from scorch.providers.capabilities import ProviderCapability
from scorch.providers.models import (
    File,
    FileShare,
    Reaction,
)
from scorch.providers.slack.errors import MUTATIONS, adapter_error
from scorch.providers.slack.provider import SlackProvider
from scorch.providers.transport import RedirectRefusedError
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    FIRST,
    api_error,
    file_info,
    file_row,
    history_response,
    history_row,
    message,
    mock_client,
    redaction_request,
    sdk_response,
    share_of,
)

CREATED = datetime(2024, 1, 1, 12, tzinfo=UTC)


# The targets each change is given. They are validated like any record, so a
# target a test refuses is malformed only by Slack's own rules.
def file(*, id: str = "F1", owner_id: str = "U123", deletable: bool = True) -> File:
    return File(
        id=id,
        owner_id=owner_id,
        created_at=CREATED,
        channel_ids=(),
        deletable=deletable,
    )


def reaction(
    *,
    channel_id: str = "C123",
    message_id: str = FIRST,
    user_id: str = "U123",
    name: str = "fire",
    emoji_id: str | None = None,
    deletable: bool = True,
) -> Reaction:
    return Reaction(
        channel_id=channel_id,
        message_id=message_id,
        user_id=user_id,
        emoji_id=emoji_id or name,
        name=name,
        created_at=datetime.fromtimestamp(float(FIRST), UTC),
        deletable=deletable,
    )


def file_share(*, id: str = "F1", **changes: Any) -> FileShare:
    """The user's share of ``id`` in C123; see ``share_of`` for ``changes``."""
    return share_of(id, **changes)


def _file_unchanged(client: AsyncMock) -> None:
    # The re-read before deleting: the planned file, shared nowhere.
    client.files_info.return_value = file_info(file_row("F1", (), shares={}))


def _share_unchanged(client: AsyncMock) -> None:
    # The re-reads before taking the file out: the file still shared by the
    # message, which keeps its text.
    client.files_info.return_value = file_info(file_row("F1", ("C123", "C999")))
    client.conversations_history.return_value = history_response(
        [history_row("1.0", text="see this", files=[{"id": "F1"}])]
    )


class Subject(Record):
    """One kind of change, as the provider exposes it."""

    capability: ProviderCapability
    operation: str
    sdk_method: str
    target: Callable[..., Any]
    sent: Mapping[str, object]
    changed: object
    gone: object
    # Targets refused before any request, as changes to ``target``, each
    # with the code that refuses it.
    refused: tuple[tuple[dict[str, Any], str], ...]
    # The target's fields naming a user it belongs to.
    owners: tuple[str, ...]
    prepare: Callable[[AsyncMock], None] | None = None


_MESSAGE_REFUSALS = (
    ({"timestamp": "1e9"}, "invalid_message_id"),
    ({"timestamp": "0.000000"}, "invalid_message_id"),
    ({"timestamp": "1.1234567"}, "invalid_message_id"),
    ({"timestamp": "9999999999999999999999.000001"}, "invalid_message_id"),
    ({"channel_id": "C123 "}, "invalid_channel_id"),
    ({"author_id": "B123"}, "invalid_user_id"),
    ({"deletable": False}, "message_not_changeable"),
    ({"scheduled": True}, "message_not_changeable"),
)
SUBJECTS = (
    Subject(
        capability="message_delete",
        operation="delete_message",
        sdk_method="chat_delete",
        target=message,
        sent={"channel": "C123", "ts": FIRST},
        changed="deleted",
        gone="already_gone",
        refused=_MESSAGE_REFUSALS,
        owners=("author_id",),
    ),
    Subject(
        capability="message_redact",
        operation="redact_message",
        sdk_method="chat_update",
        target=message,
        sent=redaction_request(),
        changed="redacted",
        gone="already_gone",
        refused=_MESSAGE_REFUSALS,
        owners=("author_id",),
    ),
    Subject(
        capability="file_delete",
        operation="delete_file",
        sdk_method="files_delete",
        target=file,
        sent={"file": "F1"},
        changed="deleted",
        gone="already_gone",
        refused=(
            ({"id": "not-a-file"}, "invalid_file_id"),
            ({"id": "f1"}, "invalid_file_id"),
            ({"owner_id": "B123"}, "invalid_user_id"),
            ({"deletable": False}, "file_not_deletable"),
        ),
        owners=("owner_id",),
        prepare=_file_unchanged,
    ),
    Subject(
        capability="file_share_remove",
        operation="remove_file_share",
        sdk_method="chat_update",
        target=file_share,
        sent={
            "channel": "C123",
            "ts": "1.0",
            "text": "see this",
            "file_ids": [],
            "blocks": None,
        },
        changed="removed",
        gone="already_gone",
        refused=(
            ({"message_id": "1e9"}, "invalid_message_id"),
            ({"channel_id": "not-a-channel"}, "invalid_channel_id"),
            ({"author_id": "B123"}, "invalid_user_id"),
            ({"id": "not-a-file"}, "invalid_file_id"),
            ({"owner_id": "B123"}, "invalid_user_id"),
            ({"deletable": False}, "file_not_deletable"),
            # The listing found Scorch cannot take the file out with it.
            ({"removable": False}, "share_not_removable"),
        ),
        owners=("owner_id", "author_id"),
        prepare=_share_unchanged,
    ),
    Subject(
        capability="reaction_delete",
        operation="delete_reaction",
        sdk_method="reactions_remove",
        target=reaction,
        sent={"name": "fire", "channel": "C123", "timestamp": FIRST},
        changed="deleted",
        gone="already_gone",
        refused=(
            ({"channel_id": "not-a-channel"}, "invalid_channel_id"),
            ({"message_id": "1e9"}, "invalid_message_id"),
            ({"user_id": "B123"}, "invalid_user_id"),
            ({"name": "fire:face"}, "invalid_emoji_id"),
            # Slack's emoji is its name; another provider's key is not one.
            ({"emoji_id": "unicode_emoji:1f525"}, "invalid_emoji_id"),
            ({"deletable": False}, "reaction_not_removable"),
        ),
        owners=("user_id",),
    ),
)


@pytest.fixture(params=SUBJECTS, ids=lambda subject: subject.capability)
def subject(request) -> Subject:
    return request.param


def client_for(subject: Subject, answer: object = None) -> AsyncMock:
    """A client whose change method answers ``answer``: ok when None, or raises."""
    client = mock_client()
    if subject.prepare is not None:
        subject.prepare(client)
    method = getattr(client, subject.sdk_method)
    if answer is None:
        # mock_client's edit and deletion answers echo their target, as
        # Slack's do; see test_redaction.
        if method.side_effect is None:
            method.return_value = sdk_response({"ok": True})
    elif isinstance(answer, BaseException):
        method.side_effect = answer
    else:
        method.side_effect = None
        method.return_value = answer
    return client


async def apply(subject: Subject, client: AsyncMock, **changes: Any) -> object:
    provider = SlackProvider(client)
    return await getattr(provider, subject.operation)(subject.target(**changes))


async def test_an_acknowledged_change_is_sent_once_and_reported(subject):
    client = client_for(subject)
    assert await apply(subject, client) == subject.changed
    getattr(client, subject.sdk_method).assert_awaited_once_with(**subject.sent)


async def test_every_gone_answer_is_already_gone(subject):
    for code in MUTATIONS[subject.capability].gone:
        client = client_for(subject, api_error(code))
        assert await apply(subject, client) == subject.gone


async def test_a_missing_scope_stops_with_the_scope_to_add(subject):
    client = client_for(subject, api_error("missing_scope"))
    with pytest.raises(ProviderError) as caught:
        await apply(subject, client)
    # Still a stopping missing_scope error, so cleanup records that code.
    assert caught.value.code == "missing_scope"
    assert caught.value.outcome == "stopped"
    assert caught.value.fallback is None
    scopes = MUTATIONS[subject.capability].scope.scopes
    assert all(name in str(caught.value) for name in scopes)
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (TimeoutError("private"), "request_failed"),
        (RuntimeError("private"), "request_failed"),
        (api_error("internal_error", status=500), "http_error"),
        (sdk_response({"ok": False, "error": "message_not_found"}), "invalid_response"),
        (sdk_response({"ok": "true"}), "invalid_response"),
        (RedirectRefusedError(), "redirect_rejected"),
    ],
    ids=["timeout", "unexpected", "http_500", "unraised_refusal", "not_ok", "redirect"],
)
async def test_a_change_without_a_definitive_answer_is_uncertain_and_not_resent(
    subject, answer, code
):
    client = client_for(subject, answer)
    with pytest.raises(ProviderError) as caught:
        await apply(subject, client)
    assert caught.value.code == code
    assert caught.value.outcome == "uncertain"
    assert caught.value.fallback is None
    getattr(client, subject.sdk_method).assert_awaited_once()
    assert_sanitized(caught.value, "private")


async def test_a_rate_limit_refusal_with_conflicting_waits_is_not_uncertain(subject):
    client = client_for(subject, adapter_error("slack_ambiguous_retry_after"))
    with pytest.raises(ProviderError) as caught:
        await apply(subject, client)
    assert caught.value.code == "slack_ambiguous_retry_after"
    assert caught.value.outcome == "stopped"
    getattr(client, subject.sdk_method).assert_awaited_once()


@pytest.mark.parametrize(
    ("code", "uncertain"),
    [
        # Turned away before Slack attempted the change, so nothing changed.
        ("ratelimited", False),
        ("not_in_channel", False),
        ("invalid_auth", False),
        # Slack's method reference: part of the operation may have succeeded.
        ("internal_error", True),
        ("fatal_error", True),
        # No evidence either way.
        ("request_timeout", True),
        ("future_slack_error", True),
        ("confidential_codename", True),
    ],
)
async def test_an_unclassified_refusal_stops_without_fallback(subject, code, uncertain):
    client = client_for(subject, api_error(code))
    with pytest.raises(ProviderError) as caught:
        await apply(subject, client)
    assert caught.value.code == code
    assert caught.value.outcome == ("uncertain" if uncertain else "stopped")
    assert caught.value.fallback is None
    getattr(client, subject.sdk_method).assert_awaited_once()
    assert_sanitized(caught.value)


async def test_a_malformed_target_is_refused_before_any_request(subject):
    for changes, code in subject.refused:
        client = client_for(subject)
        with pytest.raises(ProviderError) as caught:
            await apply(subject, client, **changes)
        assert (caught.value.code, caught.value.outcome) == (code, "stopped"), changes
        assert client.mock_calls == []


async def test_another_users_item_is_refused_before_any_change(subject):
    # A token with admin rights could change it, so the provider checks the
    # owner itself, against the account the credential signs in as.
    for owner in subject.owners:
        client = client_for(subject)
        with pytest.raises(ProviderError) as caught:
            await apply(subject, client, **{owner: "U999"})
        assert caught.value.code == "item_owner_mismatch", owner
        assert caught.value.outcome == "stopped"
        assert caught.value.meaning == "other_account"
        assert [call[0] for call in client.mock_calls] == ["auth_test"]


async def test_a_bound_provider_checks_the_owner_without_asking_again(subject):
    client = client_for(subject)
    provider = SlackProvider(client)
    await provider.resolve_channels(["C123"])
    for owner in subject.owners:
        client.reset_mock()
        with pytest.raises(ProviderError, match="item_owner_mismatch"):
            await getattr(provider, subject.operation)(
                subject.target(**{owner: "U999"})
            )
        assert client.mock_calls == [], owner
