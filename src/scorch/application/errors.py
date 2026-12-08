"""The application's refusals, and the advice they give.

A refusal names its variant as a code, which a front end reports; the CLI
gives each code its exit status.
"""

from typing import Literal

from scorch.errors import ChatError

# What the application refuses: the local configuration, the account a
# workspace is recorded for, the channel pins, and what a provider's sign-in
# handed back that Scorch could not use.
type ApplicationCode = Literal[
    "invalid_configuration",
    "identity_mismatch",
    "stale_pins",
    "invalid_provider_data",
]

# The advice the refusals give. They name the CLI's commands, the one front
# end so far; every refusal that advises signing in again uses these clauses,
# so the advice names the command the same way wherever it appears. A clause
# starts in lowercase to follow a semicolon.
SIGN_IN_AGAIN = "run 'scorch auth login' to sign in again"
# Switching a workspace's recorded account is a deliberate step of its own.
RESET_ACCOUNT = "run 'scorch auth reset'"


class ApplicationError(ChatError):
    """A refusal of the application's own, with a message safe for output.

    Every error names its code. A family a caller handles alike, such as
    ``ConfigError``, is a subclass that supplies the family's code as its
    default.
    """

    def __init__(self, message: str, *, code: ApplicationCode) -> None:
        super().__init__(message)
        self.code: ApplicationCode = code
