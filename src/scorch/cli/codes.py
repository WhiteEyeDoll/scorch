"""The error codes the CLI reports, their exit statuses, and errors that name one.

docs/cli.md lists every code with its exit status; this module is the one
place that defines both.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

from scorch.application.errors import ApplicationCode
from scorch.errors import ChatError

# Each code means one thing; ``failures.failure_of`` chooses it by the type of
# the error and the provider's code, the same in every command.
type ErrorCode = (
    Literal[
        # The command line: malformed or contradictory; a change not
        # confirmed where nobody can type its word; or a value, choice, or
        # approval only a person at a terminal could give.
        "usage_error",
        "invalid_dates",
        "confirmation_required",
        "input_required",
        # The plan is larger than the cap the command was given.
        "plan_too_large",
        # The service refused or failed a request.
        "service_failed",
        # Anything else, named only by its type.
        "unexpected_error",
        # Interrupted before any change, or failed after the first one.
        "cancelled",
        "apply_incomplete",
        # Closing the provider failed or was interrupted after the outcomes
        # were recorded; the report keeps them.
        "connection_close_failed",
        # The report could not be printed; its counts went to standard error.
        "output_failed",
    ]
    # The application's refusals: local state (the configuration, the
    # recorded account, the pins), a provider that answered with something
    # Scorch could not use, options a sign-in does not take, a failed
    # sign-in or rejected credentials, and what was refused before any
    # request could change anything: the provider cannot do what was asked,
    # or the selection names nothing.
    | ApplicationCode
)

# Status 2: the command, its options, or the local configuration must change.
# Status 1: a request failed, was refused by the service, or was stopped.
EXIT_STATUS: Mapping[ErrorCode, int] = MappingProxyType(
    {
        "usage_error": 2,
        "invalid_options": 2,
        "invalid_dates": 2,
        "confirmation_required": 2,
        "input_required": 2,
        "invalid_configuration": 2,
        "identity_mismatch": 2,
        "stale_pins": 2,
        "refused_before_change": 2,
        "authentication_failed": 1,
        "plan_too_large": 1,
        "service_failed": 1,
        "invalid_provider_data": 1,
        "unexpected_error": 1,
        "cancelled": 1,
        "apply_incomplete": 1,
        "connection_close_failed": 1,
        "output_failed": 1,
    }
)


class CliError(ChatError):
    """An error the CLI reports with one of its codes, and so its exit status.

    Every error names its code. A family a caller handles alike, such as
    ``ConfigError``, is a subclass that supplies the family's code as its
    default.
    """

    def __init__(self, message: str, *, code: ErrorCode) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
