"""The user scopes Scorch asks Slack for, and the scope each request needs.

Sign-in requests ``USER_SCOPES``. A request names its ``Scope``, so a
``missing_scope`` refusal says which scope to add and what it was for. Channel
listing checks the read scope of each conversation type it lists, which the
catalog holds with the rest of that permission evidence.
"""

from typing import Annotated, Literal

from pydantic import Field

from scorch.models import Record
from scorch.values import Choice

# Every user scope Scorch asks for, in the order sign-in requests them.
type UserScope = Literal[
    "search:read",
    "chat:write",
    "files:read",
    "files:write",
    "reactions:read",
    "reactions:write",
    "users:read",
    "users:read.email",
    "channels:read",
    "groups:read",
    "im:read",
    "mpim:read",
    "channels:history",
    "groups:history",
    "im:history",
    "mpim:history",
]


class Scope(Record):
    """The user scopes a request needs, named when Slack refuses it for a
    missing one."""

    scopes: Annotated[tuple[UserScope, ...], Field(min_length=1)]
    # Any one of them is enough, as for history reads, which need the scope
    # of the conversation's type; otherwise each is needed.
    any_of: bool = False
    # What the request is for, as in "Slack message search requires ...".
    purpose: str

    def named(self) -> str:
        """The scopes as a message names them."""
        *rest, last = self.scopes
        if self.any_of and rest:
            return ", ".join(rest) + ", or " + last
        return ", ".join(self.scopes)


USER_SCOPES = Choice[UserScope](UserScope).values
# users:read.email only improves the review label, and the file and reaction
# scopes are needed only by their commands; the runtime tolerates their absence.
OPTIONAL_SCOPES: frozenset[UserScope] = frozenset(
    {
        "users:read.email",
        "files:read",
        "files:write",
        "reactions:read",
        "reactions:write",
    }
)
REQUIRED_SCOPES: tuple[UserScope, ...] = tuple(
    scope for scope in USER_SCOPES if scope not in OPTIONAL_SCOPES
)

# The reads.
MESSAGE_SEARCH = Scope(scopes=("search:read",), purpose="message search")
FILE_DISCOVERY = Scope(scopes=("files:read",), purpose="file discovery")
REACTION_DISCOVERY = Scope(scopes=("reactions:read",), purpose="reaction discovery")
MEMBER_NAMES = Scope(scopes=("users:read",), purpose="member names")
GROUP_MEMBERS = Scope(scopes=("mpim:read",), purpose="group direct message members")
# A history read needs the scope of the conversation's type.
_HISTORY_SCOPES: tuple[UserScope, ...] = (
    "channels:history",
    "groups:history",
    "im:history",
    "mpim:history",
)


def history_scope(purpose: str) -> Scope:
    """The scope of a history or replies read for ``purpose``."""
    return Scope(scopes=_HISTORY_SCOPES, any_of=True, purpose=purpose)


# The changes.
MESSAGE_DELETION = Scope(scopes=("chat:write",), purpose="message deletion")
MESSAGE_REDACTION = Scope(scopes=("chat:write",), purpose="message redaction")
FILE_DELETION = Scope(scopes=("files:write",), purpose="file deletion")
SHARE_REMOVAL = Scope(
    scopes=("chat:write",), purpose="taking files out of conversations"
)
REACTION_REMOVAL = Scope(scopes=("reactions:write",), purpose="reaction removal")
