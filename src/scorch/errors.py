import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, ClassVar, Literal

from pydantic import AfterValidator

from scorch.models import ReadOnlyMap, Record
from scorch.values import Choice, DisplayText, readable

_SAFE_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")


def safe_code(value: object) -> str:
    """An error code fit for output, or ``unknown_error``; never raises.

    Codes come from services and reach reports; anything that is not a short
    lowercase identifier may carry other data, so it is replaced.
    """
    if isinstance(value, str) and _SAFE_CODE.fullmatch(value):
        return value
    return "unknown_error"


# A record's error code: anything that is not a short code-shaped string
# becomes unknown_error, so the record is safe to print.
SafeCode = Annotated[str, AfterValidator(safe_code)]


class ChatError(Exception):
    """A chat operation failure with a message safe for user-facing output."""


# What a change does to an item. A definitive refusal names the one it permits
# as the fallback: redact after a refused deletion, or delete after a refused edit.
type ChangeKind = Literal["redact", "delete"]
_CHANGE_KINDS = Choice[ChangeKind](ChangeKind)

# What a failure says about the request. "refused": a definitive refusal of
# this one item, which changed nothing, and the run continues. "stopped": the
# run ends. "uncertain": a change was sent but no answer confirmed or refused
# it, so it may have happened; the run ends, and the change is never sent again.
type FailureOutcome = Literal["refused", "stopped", "uncertain"]
_OUTCOMES = Choice[FailureOutcome](FailureOutcome)


def _outcome(value: object) -> FailureOutcome:
    # Any other value may hide a change that happened.
    return _OUTCOMES.find(value) or "uncertain"


def _fallback(value: object, outcome: FailureOutcome) -> ChangeKind | None:
    # Only a definitive refusal can permit a fallback operation, and only one
    # a change can be: redaction after a refused deletion, or deletion after a
    # refused edit. Any other value permits none.
    return _CHANGE_KINDS.find(value) if outcome == "refused" else None


def _reason(message: object) -> str | None:
    # The provider's own safe words for what went wrong, when it gave any
    # that a person can read: a blank or multi-line message is not one, and
    # leaves the reason out rather than failing the failure's record.
    if not isinstance(message, str):
        return None
    return readable(message.strip().rstrip(".").strip())


# What a failure asks of the person running Scorch, in terms no provider owns,
# so a caller can advise them without knowing any provider's codes.
type FailureMeaning = Literal[
    # A sign-in or renewal was refused or did not finish.
    "sign_in_failed",
    # Credentials that renew expired during the run; the next run renews them
    # before it starts.
    "expired_during_run",
    # The provider's app, its permissions, or its settings must change.
    "setup_required",
    # The local address a browser sign-in returns to cannot be used.
    "callback_unavailable",
    # A browser sign-in never returned to that local address: it was not
    # approved in time, or the browser could not reach the address.
    "callback_not_received",
    # The request needs a date range.
    "dates_required",
    # The request needs another of the provider's sign-in methods than the
    # one the credentials came from.
    "other_sign_in_required",
    # The credentials act as another account than the one the run is for.
    "other_account",
    # A sign-in returned another account than the one being signed in.
    "sign_in_other_account",
]
_MEANINGS = Choice[FailureMeaning](FailureMeaning)

# Failure codes that mean the same for every provider, so a report, a guide,
# or a script reads them alike whichever service a run used. A provider raises
# them with its own message, in its platform's words, and adds codes of its
# own for what only its platform has.
type CommonCode = Literal[
    # Transport: a request that failed without an answer, which the engine
    # also records for a change that failed in a way no provider classified;
    # an unexpected HTTP status; an answer that could not be read; a rate
    # limit that asked for longer than Scorch waits; or a redirect, which is
    # never followed, so nothing goes to another address.
    "request_failed",
    "http_error",
    "invalid_response",
    "ratelimited",
    "redirect_rejected",
    # Listings that do not add up: pages beyond Scorch's limit, a repeated
    # page or item, inconsistent paging, a listing that changed between its
    # pages, or one the service said is incomplete.
    "pagination_limit",
    "repeated_cursor",
    "repeated_message",
    "repeated_file",
    "invalid_pagination",
    "listing_changed",
    "incomplete_listing",
    # Channel resolution: no channel or several for a name, a set or pattern
    # that matched none, channels resolved for another account, or a listing
    # of a channel the provider's latest resolution did not return.
    "channel_not_found",
    "ambiguous_channel",
    "selector_no_matches",
    "channel_identity_mismatch",
    "channel_not_resolved",
    # Checks right before a change: a file whose shares changed so that the
    # change would do what the plan did not show, an item the plan did not
    # mark as one Scorch may change, one another user owns, a share held by a
    # message Scorch does not edit, or an item a read no longer returns
    # without the service's word that it is gone, such as one that may be
    # hidden from the user, left out of an incomplete answer, or, not sent
    # yet when planned, sent since, which is refused rather than counted as
    # gone.
    "file_changed",
    "file_not_deletable",
    "message_not_changeable",
    "reaction_not_removable",
    "item_owner_mismatch",
    "share_not_removable",
    "item_unverifiable",
    # A channel, message, file, or emoji ID that is malformed, which Scorch
    # then could not have found: in a change's target, and for some, in an
    # answer.
    "invalid_channel_id",
    "invalid_message_id",
    "invalid_file_id",
    "invalid_emoji_id",
    # A message or file in an answer that Scorch could not verify: one it
    # could not read, or not the one the request asked for, such as a
    # message from another conversation than the one listed.
    "invalid_message",
    "invalid_file",
]

# What each shared code that asks something of the user means, alike from
# every provider: credentials that act as another account than the one that
# resolved the channels, or than the one that owns the item.
COMMON_MEANINGS: Mapping[str, FailureMeaning] = MappingProxyType(
    {
        "channel_identity_mismatch": "other_account",
        "item_owner_mismatch": "other_account",
    }
)


def _meaning(code: str | None, meaning: object) -> FailureMeaning | None:
    # A shared code means what COMMON_MEANINGS says from every provider,
    # whatever meaning it was given; any other code, or none, means what it
    # was given, when that is a meaning a caller could act on.
    common = None if code is None else COMMON_MEANINGS.get(code)
    return common or _MEANINGS.find(meaning)


class RefusedInputError(ChatError):
    """A refusal of the run's inputs or setup before any request.

    An unknown provider or malformed credentials, for example. Its message
    never includes raw credentials.

    A provider that refuses an input as it would refuse a request, such as
    a kind of credential its service turns away, may name its own
    ``provider_code`` for it and its ``meaning``, as a ``ProviderError``
    would carry them, so a caller reports both alike. The code is made safe
    and an unknown meaning dropped, as ``ProviderError`` does.
    """

    provider_code: str | None = None
    meaning: FailureMeaning | None = None

    def __init__(
        self,
        message: str,
        *,
        provider_code: str | None = None,
        meaning: FailureMeaning | None = None,
    ) -> None:
        super().__init__(message)
        self.provider_code = None if provider_code is None else safe_code(provider_code)
        self.meaning = _meaning(self.provider_code, meaning)


class ProviderError(ChatError):
    """A normalized operation error. Unknown or ambiguous outcomes stop cleanup.

    An optional message must already be safe for user-facing output; providers
    must never pass raw SDK errors, response text, or credentials here.

    ``outcome`` says whether the run continues and whether a change may have
    happened; only a ``refused`` item may name a ``fallback``. ``meaning``
    says what the failure asks of the user, when the provider can tell; a
    shared code's is the one ``COMMON_MEANINGS`` gives it. ``code`` stays the
    provider's own.
    """

    # The meaning an error of this class has when none is given.
    default_meaning: ClassVar[FailureMeaning | None] = None

    def __init__(
        self,
        code: str,
        *,
        outcome: FailureOutcome = "stopped",
        fallback: ChangeKind | None = None,
        message: str | None = None,
        meaning: FailureMeaning | None = None,
    ):
        self.code = safe_code(code)
        if meaning is None:
            meaning = self.default_meaning
        self.meaning = _meaning(self.code, meaning)
        self.reason = _reason(message)
        self.outcome: FailureOutcome = _outcome(outcome)
        self.fallback = _fallback(fallback, self.outcome)
        # Built from the sanitized parts only, so the text is as safe to show
        # as the record a failure becomes.
        super().__init__(
            f"{self.reason} ({self.code})."
            if self.reason
            else f"The provider reported {self.code}."
        )


class Classification(Record):
    """What a ``ProviderError`` says about a failure, read back safely.

    Its attributes are plain, so a provider may change them after raising, or
    never set them, as a subclass that skips ``__init__`` does. Each is read
    with the rule ``ProviderError`` applies when it is built: the code made
    safe, an unknown outcome uncertain, a fallback only for a refusal and
    only one a change can be, a shared code's meaning from ``COMMON_MEANINGS``
    and another's only when it is one, and a reason only when a person can
    read it.
    """

    code: SafeCode
    outcome: FailureOutcome
    fallback: ChangeKind | None = None
    meaning: FailureMeaning | None = None
    reason: DisplayText | None = None


def classification(error: ProviderError) -> Classification | None:
    """``error``'s classification, or None when its attributes cannot be read."""
    try:
        code, outcome, fallback, meaning, reason = (
            error.code,
            error.outcome,
            error.fallback,
            error.meaning,
            error.reason,
        )
    except Exception:  # noqa: BLE001 - Sanitization boundary: a provider's attributes may raise private errors.
        return None
    checked, safe = _outcome(outcome), safe_code(code)
    return Classification(
        code=safe,
        outcome=checked,
        fallback=_fallback(fallback, checked),
        meaning=_meaning(safe, meaning),
        reason=readable(reason),
    )


class AuthenticationError(ProviderError):
    """The provider refused the credentials themselves: invalid, expired, or revoked.

    Signing in again may help; nothing about the request was at fault.
    """

    default_meaning = "sign_in_failed"


class ErrorWording(Record):
    """A provider's words for the failures it reports: a message for each code
    it describes, what some of its own codes ask of the user, and its codes
    that refuse the credentials themselves. The provider owns the words; every
    error is built from them the same way, and a shared code means what
    ``COMMON_MEANINGS`` says, as every ``ProviderError`` does."""

    messages: ReadOnlyMap[str, str]
    meanings: ReadOnlyMap[str, FailureMeaning]
    authentication: frozenset[str]

    def error(
        self,
        code: str,
        *,
        message: str | None = None,
        outcome: FailureOutcome = "stopped",
        fallback: ChangeKind | None = None,
    ) -> ProviderError:
        """``code`` as an error, described by ``message`` or else by its own
        message, when it has one. A refusal of the credentials themselves is
        an ``AuthenticationError``."""
        kind = AuthenticationError if code in self.authentication else ProviderError
        return kind(
            code,
            outcome=outcome,
            fallback=fallback,
            message=message or self.messages.get(code),
            meaning=self.meanings.get(code),
        )


class BrowserUnavailableError(RefusedInputError):
    """No browser could be opened for sign-in on this machine."""
