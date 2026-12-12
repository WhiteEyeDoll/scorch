"""Every ``ProviderError`` the Slack adapter reports: its code, its message,
and its kind; how each change's refusals are judged; and how a failed
request is described. The scopes each request needs are in ``scopes``.

A refusal of the run's inputs or setup before any request
(``RefusedInputError``), such as malformed credentials or an unsupported
installation, is worded where it is raised. A bot token is the exception: its
prefix refuses it before any request with ``refused_input``, worded, coded,
and meaning what ``bot_token_unsupported`` does when ``auth.test`` reports
it for one without that prefix.

Scorch's own codes are ``AdapterCode``: the codes every provider shares
(``CommonCode``) and Slack's own (``SlackOnlyCode``), each with one message in
``MESSAGES``; the same table describes the Slack codes a user is likely to
see. A message never names a CLI command or option: the CLI adds that hint
from the code.
"""

import ssl
from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

import aiohttp

from scorch.errors import (
    ChangeKind,
    CommonCode,
    ErrorWording,
    FailureMeaning,
    FailureOutcome,
    ProviderError,
    RefusedInputError,
)
from scorch.models import Record
from scorch.providers.capabilities import ProviderCapability
from scorch.providers.slack.scopes import (
    FILE_DELETION,
    MESSAGE_DELETION,
    MESSAGE_REDACTION,
    REACTION_REMOVAL,
    SHARE_REMOVAL,
    Scope,
)

# is_inactive: chat.update refuses edits in archived, frozen, or deleted channels.
_EDIT_DENIALS = frozenset({"cant_update_message", "edit_window_closed", "is_inactive"})
# files.delete: a missing file is already gone.
FILE_GONE = frozenset({"file_not_found", "file_deleted", "file_is_deleted"})

# Refusals of the credentials themselves rather than of a request.
_AUTHENTICATION = frozenset(
    {"invalid_auth", "not_authed", "token_revoked", "token_expired", "account_inactive"}
)

# Refusals Slack sends before it attempts a change: the credentials, a
# permission, a rate limit, or the workspace's settings turned the request
# away, so nothing changed. Any other code on a change is uncertain: Slack's
# method reference says of internal_error and fatal_error that "some aspect of
# the operation" may have succeeded, and an unknown code is no better evidence.
REFUSED_BEFORE_CHANGE = _AUTHENTICATION | frozenset(
    {
        "missing_scope",
        "ratelimited",
        "two_factor_setup_required",
        "not_allowed_token_type",
        "not_in_channel",
        "no_permission",
        "restricted_action",
        "file_deleting_disabled",
        "delete_not_allowed",
    }
)


class MutationRules(Record):
    """How Slack's answers to one change are judged."""

    # Refusals that left the item unchanged; the run continues.
    denials: frozenset[str]
    # Refusals that mean the item was already gone.
    gone: frozenset[str]
    # Deletion refusals that permit the redaction fallback.
    redactable: frozenset[str] = frozenset()
    # Edit refusals that permit the deletion fallback.
    deletable: frozenset[str] = frozenset()
    # What a missing_scope refusal asks for: the scope, and the change it blocked.
    scope: Scope

    def refused(self, code: str) -> ProviderError:
        """Slack's definitive refusal ``code`` of this change, as these rules
        judge it: whether the run continues, and any fallback it permits."""
        return refusal(code, outcome=self._outcome(code), fallback=self._fallback(code))

    def _outcome(self, code: str) -> FailureOutcome:
        """A denial or an already-gone item continues; a refusal Slack sends
        before it acts stops; any other answer to a change leaves it uncertain."""
        if code in self.denials | self.gone:
            return "refused"
        if code in REFUSED_BEFORE_CHANGE:
            return "stopped"
        return "uncertain"

    def _fallback(self, code: str) -> ChangeKind | None:
        """The fallback a definitive refusal of this change permits, if any."""
        if code in self.redactable:
            return "redact"
        if code in self.deletable:
            return "delete"
        return None


MUTATIONS: Mapping[ProviderCapability, MutationRules] = MappingProxyType(
    {
        "message_delete": MutationRules(
            denials=frozenset(
                {
                    "cant_delete_message",
                    "compliance_exports_prevent_deletion",
                    "message_too_old",
                    "edit_window_closed",
                }
            ),
            gone=frozenset({"message_not_found"}),
            # chat.delete documents compliance_exports_prevent_deletion: the
            # workspace's exports keep the message, which may still be edited.
            redactable=frozenset(
                {
                    "cant_delete_message",
                    "compliance_exports_prevent_deletion",
                    "message_too_old",
                }
            ),
            scope=MESSAGE_DELETION,
        ),
        "message_redact": MutationRules(
            denials=_EDIT_DENIALS,
            gone=frozenset({"message_not_found"}),
            # Each leaves the message untouched; Slack may still allow deleting it.
            deletable=_EDIT_DENIALS,
            scope=MESSAGE_REDACTION,
        ),
        "file_delete": MutationRules(
            # A definitive refusal continues.
            denials=frozenset({"cant_delete_file"}),
            gone=FILE_GONE,
            scope=FILE_DELETION,
        ),
        "file_share_remove": MutationRules(
            # The message keeps the file; the run continues.
            denials=_EDIT_DENIALS,
            gone=frozenset({"message_not_found"}),
            scope=SHARE_REMOVAL,
        ),
        "reaction_delete": MutationRules(
            denials=frozenset(),
            # A reaction or message that is already gone is not a failure.
            gone=frozenset({"no_reaction", "message_not_found"}),
            scope=REACTION_REMOVAL,
        ),
    }
)

# Codes only Slack's adapter raises, for what only Slack has.
type SlackOnlyCode = Literal[
    "archived_state_unknown",
    "bot_token_unsupported",
    "channel_metadata_changed",
    "channel_scopes_unverified",
    "channel_workspace_mismatch",
    "incomplete_channel_list",
    "invalid_channel",
    "invalid_channel_list",
    "invalid_channel_type",
    "invalid_delete_response",
    "invalid_file_list",
    "invalid_identity",
    "invalid_message_list",
    "invalid_reaction",
    "invalid_user",
    "invalid_user_list",
    "invalid_reaction_list",
    "invalid_search_results",
    "invalid_search_target",
    "invalid_timestamp",
    "invalid_update_response",
    "invalid_user_id",
    "invalid_workspace",
    "message_metadata_unverified",
    "oauth_authorization_denied",
    "oauth_authorization_timeout",
    "oauth_callback_timeout",
    "oauth_callback_unavailable",
    "oauth_identity_mismatch",
    "oauth_invalid_identity",
    "oauth_invalid_rotation",
    "oauth_invalid_user_token",
    "oauth_missing_scopes",
    "oauth_request_failed",
    "oauth_state_mismatch",
    "reaction_scan_needs_dates",
    "search_result_limit",
    "slack_ambiguous_retry_after",
]
# Every code Scorch's Slack adapter raises itself, the shared ones included.
# Each has a message in MESSAGES, in Slack's terms.
type AdapterCode = CommonCode | SlackOnlyCode


_SIGN_IN_AGAIN = "Slack rejected the saved credentials; sign in again"
_TRY_LATER = "Slack is having trouble right now; try again later"
_TIME_LIMIT = "The workspace's time limit for changing this message has passed"
_UNVERIFIED_SIGN_IN = "Slack returned sign-in data Scorch could not verify"
# Any listing whose pages do not add up. Search words its own, after the
# restarts it makes for Slack's index lag: see search_inconsistency().
_INCONSISTENT = (
    "Slack returned pages that do not add up to one listing: the listing changed "
    "or was malformed; run again"
)

# The message for each of Scorch's codes, and a plain description of the
# Slack codes a user is likely to see. The code stays in the rendered
# message; a description never changes how a refusal is judged.
MESSAGES: Mapping[str, str] = MappingProxyType(
    {
        # Scorch's own codes.
        "ambiguous_channel": "More than one channel has this name; use the channel ID",
        "archived_state_unknown": (
            "Slack did not say whether a channel is archived, so set:archived cannot "
            "be applied"
        ),
        "bot_token_unsupported": (
            "This is a Slack bot token, which acts as the app rather than as you; "
            "sign in with the Slack app or a browser session"
        ),
        "channel_identity_mismatch": (
            "The channels were resolved, or the listing asked, for another Slack "
            "account or workspace than the one signed in"
        ),
        "channel_metadata_changed": "Slack described one channel in two different ways",
        "channel_not_found": (
            "No channel with this name or ID is visible to this account"
        ),
        "channel_not_resolved": "The channel was not resolved on this connection",
        "channel_scopes_unverified": (
            "Slack did not confirm the read permissions that channel sets and patterns "
            "need, as with a browser session; use channel names or IDs, or sign in "
            "with a Slack app"
        ),
        "channel_workspace_mismatch": "Slack described a channel of another workspace",
        "file_changed": (
            "The file was shared somewhere else, or changed, after the preview; it was "
            "not deleted"
        ),
        "file_not_deletable": "The file is not one Scorch may delete",
        "http_error": "Slack answered with an unexpected HTTP status",
        "incomplete_channel_list": "Slack said its channel list is incomplete",
        "incomplete_listing": _INCONSISTENT,
        "invalid_channel": "Slack returned channel details Scorch could not verify",
        "invalid_channel_id": "A channel ID is malformed",
        "invalid_channel_list": "Slack returned a channel list Scorch could not verify",
        "invalid_channel_type": "Slack returned conflicting or missing channel types",
        "invalid_emoji_id": (
            "A reaction's emoji name is malformed, or its emoji ID is not that name"
        ),
        "invalid_delete_response": (
            "Slack's answer to a deletion did not name the message; it may be deleted"
        ),
        "invalid_file": "Slack returned file details Scorch could not verify",
        "invalid_file_id": "A file ID is malformed",
        "invalid_file_list": "Slack returned a file list Scorch could not verify",
        "invalid_identity": "Slack returned account details Scorch could not verify",
        "invalid_message": "Slack returned a message Scorch could not verify",
        "invalid_message_id": "A message timestamp, its ID, is malformed",
        "invalid_message_list": "Slack returned a message list Scorch could not verify",
        "invalid_user": "Slack returned member details Scorch could not verify",
        "invalid_user_list": "Slack returned a member list Scorch could not verify",
        "invalid_pagination": _INCONSISTENT,
        "invalid_reaction": "Slack returned a reaction Scorch could not verify",
        "invalid_reaction_list": (
            "Slack returned a reaction list Scorch could not verify"
        ),
        "invalid_response": "Slack returned a response Scorch could not read",
        "invalid_search_results": (
            "Slack returned search results Scorch could not verify"
        ),
        "invalid_search_target": "A search target is malformed",
        "invalid_timestamp": "Slack returned a message timestamp Scorch could not read",
        "invalid_update_response": (
            "Slack's answer to an edit did not confirm it; the message may be changed"
        ),
        "invalid_user_id": "A user ID is malformed",
        "invalid_workspace": "Slack returned workspace details Scorch could not verify",
        "item_owner_mismatch": (
            "The item belongs to another Slack user than the one signed in"
        ),
        "item_unverifiable": (
            "Slack no longer lists this share of the file, but does not show it "
            "gone, so the file may still be there; nothing was changed"
        ),
        "listing_changed": "Slack's listing changed between its pages; run again",
        "message_metadata_unverified": (
            "A search hit could not be confirmed, because the workspace hides older "
            "history"
        ),
        "message_not_changeable": "The message is not one Scorch may change",
        "missing_scope": "The Slack app lacks a permission this needs",
        "oauth_authorization_denied": "The browser sign-in was cancelled or denied",
        "oauth_authorization_timeout": "The sign-in was not completed in time",
        "oauth_callback_timeout": (
            "The browser sign-in did not return to this computer in time"
        ),
        "oauth_callback_unavailable": (
            "The local sign-in callback port is busy; free it or register another "
            "localhost redirect URL"
        ),
        "oauth_identity_mismatch": (
            "The renewed credentials belong to another account; sign in again"
        ),
        "oauth_invalid_identity": _UNVERIFIED_SIGN_IN,
        "oauth_invalid_rotation": _UNVERIFIED_SIGN_IN,
        "oauth_invalid_user_token": _UNVERIFIED_SIGN_IN,
        "oauth_missing_scopes": (
            "The Slack app did not grant every permission Scorch needs; see the "
            "sign-in guide"
        ),
        "oauth_request_failed": "Slack did not complete the sign-in exchange",
        "oauth_state_mismatch": "That address belongs to a different sign-in attempt",
        "pagination_limit": "A listing ran past Scorch's page limit",
        # After the waits Scorch allows, or at once when Slack gives no usable
        # wait, and for Slack's own ratelimited answer.
        "ratelimited": (
            "Slack is limiting how fast requests may be sent; try again later"
        ),
        "redirect_rejected": "Slack's answer redirected elsewhere; Scorch refused it",
        "reaction_not_removable": "The reaction is not one Scorch may remove",
        "reaction_scan_needs_dates": (
            "Scanning channel history for reactions needs a date limit"
        ),
        "repeated_cursor": "Slack repeated a page of a listing",
        "repeated_file": "Slack listed the same file twice",
        "repeated_message": "Slack listed the same message twice",
        "request_failed": "The request to Slack failed",
        "search_result_limit": (
            "Slack's search result is larger than Slack returns; narrow the dates or "
            "channels"
        ),
        "share_not_removable": (
            "The message that shares this file there is one Scorch does not edit, "
            "such as a thread reply or one with other files and no text; the file "
            "was kept there"
        ),
        "selector_no_matches": (
            "A set or pattern in the channel list matched no channel"
        ),
        "slack_ambiguous_retry_after": "Slack sent conflicting rate-limit waits",
        # Slack's codes.
        "invalid_auth": _SIGN_IN_AGAIN,
        "not_authed": _SIGN_IN_AGAIN,
        "token_revoked": _SIGN_IN_AGAIN,
        # Only renewing (Slack-app) tokens expire; its meaning says what to do.
        "token_expired": "The Slack-app token expired during the run",
        "account_inactive": "This Slack account is deactivated",
        "two_factor_setup_required": "Slack requires two-factor setup for this account",
        "not_allowed_token_type": "This kind of Slack token cannot do this",
        "not_in_channel": "You are not a member of this channel",
        "no_permission": "The workspace's settings do not allow this",
        "restricted_action": "The workspace's settings do not allow this",
        "cant_delete_message": "Slack refused to delete this message",
        "compliance_exports_prevent_deletion": (
            "The workspace's compliance exports prevent deleting messages"
        ),
        "cant_update_message": "Slack refused to edit this message",
        "message_too_old": _TIME_LIMIT,
        "edit_window_closed": _TIME_LIMIT,
        "is_inactive": (
            "The channel is archived, frozen, or deleted, so Slack refuses edits there"
        ),
        "cant_delete_file": "Slack refused to delete this file",
        "file_deleting_disabled": (
            "The workspace's settings do not allow deleting files"
        ),
        "delete_not_allowed": (
            "The workspace's settings do not allow deleting this file"
        ),
        # Slack's name for a POST whose data arrived missing or truncated.
        "request_timeout": "Slack received the request incomplete; try again later",
        "service_unavailable": _TRY_LATER,
        "internal_error": _TRY_LATER,
        "fatal_error": _TRY_LATER,
        "unknown_error": "Slack returned an error that is not a plain code",
        # Slack's refusals of a sign-in or renewal (oauth.v2.access): definitive
        # answers, so each names the fix.
        "invalid_client_id": (
            "Slack does not know this Client ID; copy it from the app's Basic "
            "Information page and sign in again"
        ),
        "bad_client_secret": (
            "Slack expected a client secret, so the app does not use PKCE; create the "
            "app from the documented manifest"
        ),
        "bad_redirect_uri": (
            "The redirect URL is not registered in the Slack app; add it under OAuth "
            "& Permissions, or use the default"
        ),
        "oauth_authorization_url_mismatch": (
            "The redirect URL does not match the one used to approve; sign in again"
        ),
        "invalid_code": (
            "The approval code was invalid, expired, or already used; sign in again"
        ),
        "invalid_grant_type": (
            "Slack refused the kind of sign-in request; sign in again"
        ),
        "invalid_refresh_token": (
            "The saved renewal token is no longer valid (it lasts 30 days and works "
            "once); sign in again"
        ),
    }
)

# Refusal codes oauth.v2.access documents; others stay oauth_request_failed.
OAUTH_REFUSALS = frozenset(
    {
        "invalid_client_id",
        "bad_client_secret",
        "bad_redirect_uri",
        "oauth_authorization_url_mismatch",
        "invalid_code",
        "invalid_grant_type",
        "invalid_refresh_token",
    }
)


# What each Slack code that asks something of the user means, in Scorch's
# shared terms; the shared codes mean what COMMON_MEANINGS says, and a refusal
# of the credentials is an AuthenticationError, which means sign_in_failed by
# itself.
_MEANINGS: Mapping[str, FailureMeaning] = MappingProxyType(
    {
        # Only renewing (Slack-app) tokens expire.
        "token_expired": "expired_during_run",
        **dict.fromkeys(
            (
                "invalid_code",
                "invalid_refresh_token",
                "invalid_grant_type",
                "oauth_authorization_denied",
                "oauth_authorization_timeout",
                "oauth_authorization_url_mismatch",
                "oauth_invalid_identity",
                "oauth_invalid_rotation",
                "oauth_invalid_user_token",
                "oauth_request_failed",
                "oauth_state_mismatch",
            ),
            "sign_in_failed",
        ),
        **dict.fromkeys(
            (
                "invalid_client_id",
                "bad_client_secret",
                "bad_redirect_uri",
                "bot_token_unsupported",
                "missing_scope",
                "oauth_missing_scopes",
            ),
            "setup_required",
        ),
        "oauth_callback_unavailable": "callback_unavailable",
        "oauth_callback_timeout": "callback_not_received",
        "reaction_scan_needs_dates": "dates_required",
        "channel_scopes_unverified": "other_sign_in_required",
        "oauth_identity_mismatch": "sign_in_other_account",
    }
)


_WORDING = ErrorWording(
    messages=MESSAGES, meanings=_MEANINGS, authentication=_AUTHENTICATION
)


def adapter_error(
    code: AdapterCode, *, outcome: FailureOutcome = "stopped"
) -> ProviderError:
    """One of Scorch's own failures, with its message from ``MESSAGES``."""
    return _WORDING.error(code, message=MESSAGES[code], outcome=outcome)


def refused_input(code: AdapterCode) -> RefusedInputError:
    """One of Scorch's own failures as a refusal of the run's inputs before
    any request: its message, code, and meaning those ``adapter_error``
    gives it, so a caller reports both alike."""
    error = adapter_error(code)
    return RefusedInputError(
        str(error), provider_code=error.code, meaning=error.meaning
    )


def refusal(
    code: str,
    *,
    outcome: FailureOutcome = "stopped",
    fallback: ChangeKind | None = None,
) -> ProviderError:
    """Slack's own refusal ``code``, described when ``MESSAGES`` knows it.

    ``ProviderError`` replaces a code that is not a plain identifier with
    ``unknown_error``, so response text never reaches output.
    """
    return _WORDING.error(code, outcome=outcome, fallback=fallback)


def search_inconsistency(code: str) -> ProviderError:
    """Search's listing failure ``code`` after its last restart.

    Right after deletions Slack's search returns pages that do not add up for
    about half a minute (docs/providers/slack/behaviour.md); only search says
    so, because Slack's other listings do not lag that way.
    """
    return _WORDING.error(
        code,
        message="Slack's search kept returning pages that do not add up to one result; "
        "right after deletions it can take a minute to settle",
        outcome="stopped",
    )


def scope_refusal(scope: Scope) -> ProviderError:
    """A definitive ``missing_scope`` refusal: the user scope a request needs.

    It stops the run. Cleanup records it against an item whose change Slack
    refused, which nothing changed.
    """
    return _WORDING.error(
        "missing_scope",
        message=(
            f"Slack {scope.purpose} requires the {scope.named()} user scope; add it "
            "to the Slack app and sign in again"
        ),
        outcome="stopped",
    )


def _transport_description(error: BaseException) -> str:
    """Describe a non-Slack failure by its kind and class name only.

    The exception's message or payload may hold secrets, so it is never used.
    """
    name = type(error).__qualname__
    if isinstance(error, TimeoutError):
        return f"Slack did not answer ({name}) within the request timeout"
    if isinstance(
        error, (aiohttp.ClientConnectorCertificateError, ssl.SSLCertVerificationError)
    ):
        return (
            f"Could not verify Slack's TLS certificate ({name}); this Python "
            "installation may lack trusted CA certificates, or a proxy is "
            "intercepting HTTPS"
        )
    if isinstance(error, aiohttp.ClientConnectorError):
        return f"Could not connect to Slack ({name}); check the network connection"
    if isinstance(error, aiohttp.ClientConnectionError):
        return f"The connection to Slack was lost ({name}) before it answered"
    return f"Unexpected {name} while talking to Slack"


def transport_failure(
    error: BaseException, *, outcome: FailureOutcome = "stopped"
) -> ProviderError:
    """``request_failed`` for a request Slack never answered: the failure's kind.

    ``outcome`` is ``uncertain`` for a change that may have happened before the
    answer was lost.
    """
    return _WORDING.error(
        "request_failed", message=_transport_description(error), outcome=outcome
    )
