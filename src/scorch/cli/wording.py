"""Wording the CLI's messages share: clauses made sentences, options, and
counts.

The advice the application's refusals give, such as signing in again, is
the application's (``scorch.application.errors``); ``sentence`` makes one of
its clauses stand alone, and ``option_name`` names the option of a setting
it names by its key.
"""


def sentence(clause: str) -> str:
    """``clause`` as a sentence of its own."""
    return f"{clause[0].upper()}{clause[1:]}."


def option_name(key: str) -> str:
    """The option of a setting or a credential field, by its key: such as
    ``--workspace`` for ``workspace``, ``--client-id`` for ``client_id``."""
    return "--" + key.replace("_", "-")


def word(count: int, singular: str, plural: str) -> str:
    """``singular`` for a count of one, ``plural`` for any other."""
    return singular if count == 1 else plural


def counted(count: int, singular: str, plural: str) -> str:
    """``count``, its digits grouped, and the word for it."""
    return f"{count:,} {word(count, singular, plural)}"
