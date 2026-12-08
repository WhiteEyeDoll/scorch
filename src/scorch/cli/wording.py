"""Wording the CLI's messages share: clauses made sentences, and counts.

The advice the application's refusals give, such as signing in again, is
the application's (``scorch.application.errors``); ``sentence`` makes one of
its clauses stand alone.
"""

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
