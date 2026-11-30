"""The shared provider contract's values that are not records: the request
timeout, the redaction marker, and the one check for a list of references.

The records and aliases that cross the provider boundary live in
``scorch.providers.models``.
"""

import math
from typing import Annotated

from pydantic import BeforeValidator, TypeAdapter, ValidationError

from scorch.models import STRICT_ADAPTER_CONFIG
from scorch.providers.models import ChannelReference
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


# Seconds to wait for one request: finite and positive, as a float.
Timeout = Annotated[float, BeforeValidator(validate_timeout)]

REDACTION_TEXT = "Message content redacted by its author using Scorch."

_CHANNEL_REFERENCES: TypeAdapter[list[ChannelReference]] = TypeAdapter(
    list[ChannelReference], config=STRICT_ADAPTER_CONFIG
)


def channel_references(value: object) -> list[ChannelReference] | None:
    """``value`` as stripped channel references in first-seen order, or None.

    The one check for a list of references, whether typed, saved, or passed
    to the cleanup engine: None unless it is a list of nonempty strings.
    """
    try:
        return list(unique(_CHANNEL_REFERENCES.validate_python(value)))
    except ValidationError:
        return None
