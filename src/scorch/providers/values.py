"""The shared provider contract's values that are not records: the request
timeout, the redaction marker, the one check for a list of references, the
refusal of one reference and how it repeats the reference, and the one
reading of a credential value.

The records and aliases that cross the provider boundary live in
``scorch.providers.models``.
"""

import math
from collections.abc import Mapping, Sequence
from typing import Annotated

from pydantic import BeforeValidator, PlainSerializer, TypeAdapter, ValidationError

from scorch.errors import RefusedInputError
from scorch.models import STRICT_ADAPTER_CONFIG
from scorch.providers.models import ChannelReference, CredentialText
from scorch.values import unique

# Seconds to wait for one request when nothing else is configured.
DEFAULT_TIMEOUT = 30.0
# What a timeout must be, completing "Timeout ..." or "--timeout ...".
TIMEOUT_RULE = "must be a finite positive number"


def validate_timeout(value: object, *, label: str = "Timeout") -> float:
    """Return a finite, positive timeout as a float; every boundary shares this rule."""
    message = f"{label} {TIMEOUT_RULE}."
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        # One exception type: callers treat any invalid timeout as configuration.
        raise ValueError(message)  # noqa: TRY004
    try:
        finite = math.isfinite(value) and value > 0
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError(message)
    return float(value)


def _seconds(timeout: float) -> float | int:
    """A timeout as files and reports write it: whole seconds as a whole
    number, as people give them, such as 30 rather than 30.0."""
    return int(timeout) if timeout.is_integer() else timeout


# Seconds to wait for one request: finite and positive, as a float.
Timeout = Annotated[
    float,
    BeforeValidator(validate_timeout),
    PlainSerializer(_seconds, return_type=float | int, when_used="json"),
]

REDACTION_TEXT = "Message content redacted by its author using Scorch."

_CHANNEL_REFERENCES: TypeAdapter[list[ChannelReference]] = TypeAdapter(
    list[ChannelReference], config=STRICT_ADAPTER_CONFIG
)


def channel_references(value: object) -> list[ChannelReference] | None:
    """``value`` as stripped channel references in first-seen order, or None.

    The one check for a list of references, whether typed, saved, or passed
    to the cleanup engine or a provider: None unless it is a sequence, such
    as a list or a tuple, of nonempty strings. A lone string is refused, as
    it would be read letter by letter.
    """
    if isinstance(value, str) or not isinstance(value, Sequence):
        return None
    try:
        return list(unique(_CHANNEL_REFERENCES.validate_python(list(value))))
    except ValidationError:
        return None


# How much of a reference a refusal repeats, and the mark of a cut.
_SHOWN = 80
_CUT = "..."


def shown_reference(reference: str) -> str:
    """``reference`` as a refusal of it repeats it: shortened to 80
    characters, quoted, and with control characters escaped, so a terminal or
    a log cannot be steered by it.

    Only for the user's own channel reference, from their configuration or
    command line, which they need to find: never for anything a service sent.
    """
    shortened = (
        reference
        if len(reference) <= _SHOWN
        else reference[: _SHOWN - len(_CUT)] + _CUT
    )
    return repr(shortened)


class RefusedReferenceError(RefusedInputError):
    """A provider's refusal of one channel reference the user gave.

    Its message repeats the reference between the provider's words
    ``before`` and ``after`` it, as ``shown_reference`` shows it, so the
    person can find it in their configuration or command line. ``problem``
    is the same words without the reference, for output that may be saved
    or shared, such as a JSON error document, where the reference, often a
    channel's name, does not belong.
    """

    def __init__(self, reference: str, *, before: str, after: str) -> None:
        self.problem = f"{before}{after}"
        super().__init__(f"{before} {shown_reference(reference)}{after}")


_CREDENTIAL_TEXT = TypeAdapter[str](CredentialText, config=STRICT_ADAPTER_CONFIG)


def credential_text(credentials: Mapping[str, str], key: str) -> str:
    """The credential ``key`` as ``CredentialText``, stripped; refused before
    any request when it is absent or outside the rule, naming the key and
    never the value."""
    try:
        return _CREDENTIAL_TEXT.validate_python(credentials.get(key))
    except ValidationError:
        raise RefusedInputError(
            f"The credentials' {key} must be nonblank text on one line."
        ) from None


def optional_credential_text(credentials: Mapping[str, str], key: str) -> str | None:
    """``credential_text`` for a value that may be left out: None when it is
    absent or blank."""
    if key not in credentials:
        return None
    value = credentials[key]
    if isinstance(value, str) and not value.strip():
        return None
    return credential_text(credentials, key)
