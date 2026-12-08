"""Wording the CLI's messages share: the commands they advise, and counts.

Every module that advises signing in again uses these clauses, so the
advice names the command the same way wherever it appears. A clause starts
in lowercase to follow a semicolon; ``sentence`` makes one stand alone.
"""

SIGN_IN_AGAIN = "run 'scorch auth login' to sign in again"
# Switching a workspace's recorded account is a deliberate step of its own.
RESET_ACCOUNT = "run 'scorch auth reset'"
# Both a sign-in and the sign-in help say it.
NO_SIGN_IN = (
    "This provider has no interactive sign-in. Write its credentials into "
    "credentials.yaml, then use auth check."
)


def sentence(clause: str) -> str:
    """``clause`` as a sentence of its own."""
    return f"{clause[0].upper()}{clause[1:]}."


def word(count: int, singular: str, plural: str) -> str:
    """``singular`` for a count of one, ``plural`` for any other."""
    return singular if count == 1 else plural


def counted(count: int, singular: str, plural: str) -> str:
    """``count``, its digits grouped, and the word for it."""
    return f"{count:,} {word(count, singular, plural)}"
