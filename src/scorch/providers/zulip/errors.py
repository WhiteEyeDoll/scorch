"""Every ``ProviderError`` Zulip's provider reports: its code and its message,
how a failed request is described, and how Zulip's answer to each change is
judged (``MUTATIONS``).

Scorch's own codes are ``AdapterCode``: the codes every provider shares
(``CommonCode``) and Zulip's own (``ZulipOnlyCode``), each with one message in
``MESSAGES``. Zulip's own error codes are upper case, such as ``BAD_REQUEST``;
they are reported lowercased, as plain identifiers. A message never names a
CLI command or option: the CLI adds that hint from the code.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

import requests
import zulip
from pydantic import Field

from scorch.errors import (
    ChangeKind,
    CommonCode,
    ErrorWording,
    FailureMeaning,
    FailureOutcome,
    ProviderError,
)
from scorch.models import ReadOnlyMap, Record, empty_map
from scorch.providers.capabilities import ProviderCapability

# Zulip's refusals of the credentials themselves, lowercased.
_AUTHENTICATION = frozenset(
    {"unauthorized", "invalid_api_key", "user_deactivated", "realm_deactivated"}
)

type ZulipOnlyCode = Literal[
    # The server is older than the first release Scorch supports.
    "server_too_old",
    # The credentials belong to a bot, which acts for itself, not the user.
    "bot_unsupported",
    # The server refused a change, and the item is still there.
    "change_refused",
    # The message was edited since the plan, or a scheduled one set to be
    # sent at another time, so it was not changed.
    "message_changed",
    # The message was moved to another conversation since the plan, or a
    # scheduled one set to be sent to another, so it was not changed.
    "message_moved",
    # The channel listing named one channel twice.
    "repeated_channel",
]
type AdapterCode = CommonCode | ZulipOnlyCode

MESSAGES: Mapping[str, str] = MappingProxyType(
    {
        "request_failed": "The request to the Zulip server failed",
        "http_error": "The Zulip server answered with an unexpected HTTP status",
        "invalid_response": "The Zulip server's answer could not be read",
        "ratelimited": (
            "The Zulip server's rate limit asked for a longer wait than Scorch "
            "waits, or for more waits"
        ),
        "pagination_limit": (
            "A Zulip message listing ran past the most pages Scorch reads; "
            "narrow the channels or the dates"
        ),
        "invalid_pagination": (
            "A page of a Zulip message listing did not follow the one before"
        ),
        "incomplete_listing": "The Zulip server said a listing is incomplete",
        "listing_changed": "A Zulip listing changed while it was read; run again",
        "repeated_channel": "The Zulip channel listing named one channel twice",
        "repeated_cursor": "A Zulip listing returned a page it had returned already",
        "repeated_message": "A Zulip message listing returned one message twice",
        "repeated_file": "The Zulip upload listing returned one upload twice",
        "file_changed": (
            "The upload's links changed since the plan: it is linked from a "
            "channel the plan did not show, or from more messages you cannot see, "
            "or more of your messages not sent yet, than it counted, or, for a "
            "message that holds nothing but its link, from nowhere else, so "
            "deleting the message would delete it; it was left as it is"
        ),
        "redirect_rejected": (
            "The Zulip server answered with a redirect; check the server address"
        ),
        "file_not_deletable": "The plan did not mark this Zulip upload deletable",
        "message_not_changeable": (
            "The plan did not mark this Zulip message as one Scorch may change"
        ),
        "reaction_not_removable": (
            "The plan did not mark this Zulip reaction as one Scorch may remove"
        ),
        "item_owner_mismatch": (
            "The item belongs to another Zulip user than the one signed in"
        ),
        "share_not_removable": (
            "The message that links this upload there does not link it in a way "
            "Scorch can edit out; the upload was kept there"
        ),
        "change_refused": "The Zulip server refused the change; nothing was changed",
        "item_unverifiable": (
            "Zulip no longer shows you the message, so Scorch cannot tell whether "
            "it is gone or hidden from you, such as in a private channel you left, "
            "or, for a scheduled message, sent; nothing was changed"
        ),
        "message_changed": (
            "The message was edited after the plan was made, or a scheduled one "
            "set to be sent at another time; it was left as it is"
        ),
        "message_moved": (
            "The message was moved to another conversation after the plan was "
            "made, or a scheduled one set to be sent to another; it was left as "
            "it is"
        ),
        "channel_not_found": (
            "No Zulip channel, or no user of a direct message, matches a name or "
            "ID; private channels you are not in are not listed"
        ),
        "ambiguous_channel": "Several Zulip channels match one name",
        "selector_no_matches": "A Zulip set or pattern matches no conversation",
        "channel_identity_mismatch": (
            "The Zulip credentials now act as another account than the one the "
            "channels were resolved for"
        ),
        "channel_not_resolved": (
            "The conversation is not one this connection to the Zulip server "
            "resolved last"
        ),
        "server_too_old": (
            "The Zulip server is older than Zulip Server 13.0, the first release "
            "Scorch supports"
        ),
        "bot_unsupported": (
            "These credentials are a bot's; a bot can neither find nor change "
            "your own messages. Use your own account's API key"
        ),
        "invalid_channel_id": "A Zulip conversation ID is malformed",
        "invalid_file_id": "A Zulip upload ID is malformed",
        "invalid_message_id": "A Zulip message ID is malformed",
        "invalid_emoji_id": (
            "A reaction's emoji ID is not a Zulip reaction type and emoji code"
        ),
        "invalid_message": (
            "The Zulip server returned a message that does not fit the request, "
            "such as one from another conversation"
        ),
        "invalid_file": (
            "The Zulip server listed another upload than the one the plan found"
        ),
        "unauthorized": "The Zulip server refused the email and API key",
        "invalid_api_key": "The Zulip server refused the API key",
        "user_deactivated": "The Zulip account is deactivated",
        "realm_deactivated": "The Zulip organization is deactivated",
    }
)

# What each Zulip code that asks something of the user means; the shared
# codes mean what COMMON_MEANINGS says.
_MEANINGS: Mapping[str, FailureMeaning] = MappingProxyType(
    {
        "bot_unsupported": "setup_required",
        "server_too_old": "setup_required",
    }
)


_WORDING = ErrorWording(
    messages=MESSAGES, meanings=_MEANINGS, authentication=_AUTHENTICATION
)

# Zulip refuses alike an item that is gone and one the user may not change,
# and tells them apart only in its translated words, which Scorch never reads
# (docs/providers/zulip/behaviour.md).
_AMBIGUOUS = frozenset({"BAD_REQUEST"})
# The message was edited since it was read: Zulip refuses an edit whose
# ``prev_content_sha256`` no longer matches. Only edits send it; to any other
# change, the answer is one Scorch does not expect, and uncertain.
_EDITED: Mapping[str, AdapterCode] = MappingProxyType(
    {"EXPECTATION_MISMATCH": "message_changed"}
)


class MutationRules(Record):
    """How Zulip's answers to one change are judged, by Zulip's own codes.

    A success is the change made; a refusal of the credentials stops the
    run; any code not named here leaves the change uncertain.
    """

    # Refusals that mean the item was already gone.
    gone: frozenset[str] = frozenset()
    # Refusals that left the item unchanged, each reported as Scorch's code;
    # the run continues, without a fallback.
    denials: ReadOnlyMap[str, AdapterCode] = Field(default_factory=empty_map)
    # Refusals that do not say whether the item is gone: it is read back,
    # and one still there was refused (``change_refused``).
    ambiguous: frozenset[str] = _AMBIGUOUS
    # The fallback such a refusal of an item still there permits.
    fallback: ChangeKind | None = None


MUTATIONS: Mapping[ProviderCapability, MutationRules] = MappingProxyType(
    {
        "message_delete": MutationRules(fallback="redact"),
        "message_redact": MutationRules(denials=_EDITED, fallback="delete"),
        "file_delete": MutationRules(),
        # Deleting a scheduled message that is gone, sent or deleted, or that
        # is someone else's, is refused as any other request is.
        "scheduled_message_delete": MutationRules(),
        # The upload stays linked there; no other change takes it out.
        "file_share_remove": MutationRules(denials=_EDITED),
        # Removing a reaction that is gone; on a message that is gone, Zulip
        # answers as for any change of the message.
        "reaction_delete": MutationRules(gone=frozenset({"REACTION_DOES_NOT_EXIST"})),
    }
)


def adapter_error(
    code: AdapterCode,
    *,
    outcome: FailureOutcome = "stopped",
    fallback: ChangeKind | None = None,
) -> ProviderError:
    """One of Scorch's own failures, with its message from ``MESSAGES``; only
    a refusal may name a ``fallback``."""
    return _WORDING.error(
        code, message=MESSAGES[code], outcome=outcome, fallback=fallback
    )


def is_authentication(code: object) -> bool:
    """Whether Zulip's error ``code`` refuses the credentials themselves."""
    return isinstance(code, str) and code.lower() in _AUTHENTICATION


def refusal(code: object, *, outcome: FailureOutcome = "stopped") -> ProviderError:
    """Zulip's own error ``code``, lowercased, and described when ``MESSAGES``
    knows it; ``ProviderError`` replaces any code that is not a plain
    identifier with ``unknown_error``, so answer text never reaches output."""
    lowered = code.lower() if isinstance(code, str) else "unknown_error"
    return _WORDING.error(lowered, outcome=outcome)


def _transport_description(error: BaseException) -> str:
    """Describe a failure without an answer by its kind and class name only.

    The exception's message holds the server's address and may hold more, so
    it is never used.
    """
    name = type(error).__qualname__
    cause = error.__cause__ if isinstance(error, zulip.ZulipError) else error
    if isinstance(cause, requests.exceptions.Timeout):
        return f"The Zulip server did not answer ({name}) within the request timeout"
    if isinstance(cause, requests.exceptions.SSLError):
        return (
            f"Could not verify the Zulip server's TLS certificate ({name}); give "
            "the CA certificate of a self-hosted server with the credentials"
        )
    if isinstance(cause, requests.exceptions.ConnectionError):
        return f"Could not reach the Zulip server ({name}); check its address"
    if isinstance(error, zulip.ConfigNotFoundError):
        # The SDK checks the certificate files before any request.
        return (
            f"A certificate file the credentials or ZULIP_CERT name does not "
            f"exist ({name})"
        )
    return f"Unexpected {name} while talking to the Zulip server"


def transport_failure(
    error: BaseException, *, outcome: FailureOutcome = "stopped"
) -> ProviderError:
    """``request_failed`` for a request the server never answered, by kind.

    ``outcome`` is ``uncertain`` for a change that may have happened before the
    answer was lost.
    """
    return _WORDING.error(
        "request_failed", message=_transport_description(error), outcome=outcome
    )
