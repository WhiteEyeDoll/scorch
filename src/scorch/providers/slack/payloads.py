"""Slack responses parsed into records where they are received.

A payload model declares only the fields the adapter reads and ignores the
rest, because Slack adds fields without notice. Its types are strict, as
Slack's JSON types are exact: a coerced value (``1`` for ``True``, ``True``
for ``1``) could move a record into scope. A field typed ``JsonValue`` is
compared, never trusted, and ``MISSING`` keeps an absent field apart from an
explicit ``null`` where the two are treated differently.

A malformed payload is refused with a ``ProviderError`` code chosen by the
first field that fails, in declaration order, so a model declares its fields
in the order the adapter checks them. Nothing of the input is reported.

Payloads are parsed where the answer is received (``boundary.read``); code past
that edge sees only these records.
"""

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Annotated, Any

from pydantic import (
    MISSING,
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    StrictInt,
    StrictStr,
    ValidationError,
    ValidatorFunctionWrapHandler,
    WrapValidator,
)

from scorch.errors import FailureOutcome, RefusedInputError
from scorch.models import Record
from scorch.providers.slack.errors import AdapterCode, adapter_error
from scorch.providers.slack.validation import (
    CHANNEL_ID,
    EPOCH,
    FILE_ID,
    TEAM_ID,
    USER_ID,
    SlackId,
    valid_timestamp,
)


class SlackPayload(BaseModel):
    """A record of a Slack response: the fields Scorch reads, strictly typed.

    Unlike ``Record``, unknown fields are ignored: Slack adds them freely.
    """

    model_config = ConfigDict(
        frozen=True, strict=True, extra="ignore", hide_input_in_errors=True
    )


def _array(value: object) -> object:
    # A JSON array, kept immutable; a strict tuple alone would refuse the list.
    if type(value) is not list:
        raise ValueError("Expected a JSON array.")
    return tuple(value)


def _shared(value: object) -> object:
    # ``{"public": {"C…": [...]}, "private": {...}}``: the conversation IDs.
    if not isinstance(value, dict) or not all(
        isinstance(scope, dict) for scope in value.values()
    ):
        raise ValueError("Expected an object of share objects.")
    return tuple(key for scope in value.values() for key in scope)


def _form(id_shape: SlackId) -> AfterValidator:
    def check(value: str) -> str:
        if not id_shape.matches(value):
            raise ValueError("Malformed Slack identifier.")
        return value

    return AfterValidator(check)


def _timestamp(value: str) -> str:
    if not valid_timestamp(value):
        raise ValueError("Malformed Slack timestamp.")
    return value


def _epoch_seconds(value: object) -> object:
    if type(value) is not int or value < 0:
        raise ValueError("Expected whole seconds since the epoch.")
    try:
        return EPOCH + timedelta(seconds=value)
    except OverflowError:
        raise ValueError("Slack time out of range.") from None


# A JSON array as an immutable tuple of its validated items.
type Array[Item] = Annotated[tuple[Item, ...], BeforeValidator(_array)]
# A non-negative JSON integer; never a boolean.
type Count = Annotated[StrictInt, Field(ge=0)]
# A message timestamp, kept as the exact string Slack sent: it is the
# message's identity and is compared, never normalized.
type SlackTimestamp = Annotated[StrictStr, AfterValidator(_timestamp)]
type ChannelId = Annotated[StrictStr, _form(CHANNEL_ID)]
type UserId = Annotated[StrictStr, _form(USER_ID)]
type FileId = Annotated[StrictStr, _form(FILE_ID)]
type TeamId = Annotated[StrictStr, _form(TEAM_ID)]
# Whole seconds since the Unix epoch, as an aware UTC instant.
type EpochSeconds = Annotated[datetime, BeforeValidator(_epoch_seconds)]
# The conversations a file's ``shares`` object names, in Slack's order.
type SharedIn = Annotated[tuple[ChannelId, ...], BeforeValidator(_shared)]


def failure_code(
    error: ValidationError, code: AdapterCode, codes: Mapping[str, AdapterCode]
) -> AdapterCode:
    """The failure code for a payload's first failing field.

    ``codes`` maps a dotted field path (``*`` for any list position) to its
    own code; the longest matching path wins, and ``code`` covers the rest.
    """
    location = error.errors(
        include_url=False, include_context=False, include_input=False
    )[0]["loc"]
    path = ["*" if isinstance(part, int) else part for part in location]
    for end in range(len(path), 0, -1):
        matched = codes.get(".".join(path[:end]))
        if matched is not None:
            return matched
    return code


def parse[Payload: SlackPayload](
    model: type[Payload],
    data: object,
    code: AdapterCode,
    *,
    codes: Mapping[str, AdapterCode] | None = None,
    outcome: FailureOutcome = "stopped",
) -> Payload:
    """``data`` as ``model``; malformed data is refused as in ``failure_code``.

    ``outcome`` is ``uncertain`` for the answer to a change, which may have
    happened even though its answer cannot be read.
    """
    try:
        return model.model_validate(data)
    except ValidationError as error:
        raise adapter_error(
            failure_code(error, code, codes or {}), outcome=outcome
        ) from None


class Malformed[Essentials: SlackPayload](Record):
    """A listed row that failed its checks, refused only if the adapter uses it.

    Some listings carry rows the adapter never acts on, such as other
    messages in a history span, and those must not stop a run. ``essentials``
    is what every row must still have, checked as the listing is parsed.
    """

    essentials: Essentials
    code: AdapterCode


def essentials[Row: SlackPayload, Essentials: SlackPayload](
    row: Row | Malformed[Essentials],
) -> Row | Essentials:
    """What a listed row has whether or not it passed its checks."""
    return row.essentials if isinstance(row, Malformed) else row


def accepted[Row: SlackPayload](row: Row | Malformed[Any]) -> Row:
    """A listed row the adapter uses, refused with its code if it failed its checks."""
    if isinstance(row, Malformed):
        raise adapter_error(row.code)
    return row


def differs(*pairs: tuple[object, object]) -> bool:
    """Whether any value Slack stated differs from the one it must equal.

    Each pair is a payload field and its expected value; an absent field
    (``MISSING``) states nothing.
    """
    return any(value is not MISSING and value != expected for value, expected in pairs)


def deferred(
    row: type[SlackPayload],
    essentials_model: type[SlackPayload],
    code: AdapterCode,
    *,
    codes: Mapping[str, AdapterCode] | None = None,
) -> WrapValidator:
    """Parse a listed row as ``row``, or keep it as ``Malformed`` with its code
    and its ``essentials_model`` fields."""

    def validate(value: object, _: ValidatorFunctionWrapHandler) -> BaseModel:
        try:
            return row.model_validate(value)
        except ValidationError as error:
            failure = failure_code(error, code, codes or {})
        return Malformed(
            essentials=essentials_model.model_validate(value), code=failure
        )

    return WrapValidator(validate)


class Workspaced(SlackPayload):
    """A response or conversation that may name the workspace it describes."""

    # Slack Connect's host and team fields need not be the request's
    # workspace; this one must be. Compared, so any other value mismatches.
    context_team_id: JsonValue | MISSING = MISSING

    def check_workspace(
        self, team_id: TeamId, *, code: AdapterCode = "channel_workspace_mismatch"
    ) -> None:
        """Refuse a context naming another workspace than ``team_id`` with ``code``.

        The default fits answers about channels; ``auth.test``, which
        describes no channel, refuses its own inconsistency as its own code.
        """
        if self.context_team_id is not MISSING and self.context_team_id != team_id:
            raise adapter_error(code)


_ENTERPRISE_GRID = (
    "Enterprise Grid organizations and org-wide installs are not supported."
)


class Installation(SlackPayload):
    """The fields that mark an Enterprise Grid answer, read before anything else.

    A Grid answer may name an organization where a workspace is expected, so
    it is refused before the answer's own fields are checked.
    """

    is_enterprise_install: JsonValue = None
    enterprise_id: JsonValue = None

    def reject_grid(self) -> None:
        """Scorch binds one workspace; Grid identities and org installs are refused."""
        if self.is_enterprise_install is True or (
            isinstance(self.enterprise_id, str) and self.enterprise_id
        ):
            raise RefusedInputError(_ENTERPRISE_GRID)
