"""Builders for Zulip's provider tests: a scripted server on the local HTTP
server (tests/support/wire.py) and the answers Zulip sends."""

import json
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from scorch.providers.zulip.session import ZulipCredentials
from tests.support.wire import Answer, Request

API_KEY = "zulip-test-api-key-0123456789abcd"
EMAIL = "me@example.test"
REALM_UUID = "c1fcc03f-b2e2-4922-bb4b-032d62500778"
USER_ID = 9
# When the test messages were sent: 2023-11-14 22:13:20 UTC, plus their ID
# in seconds.
SENT = 1700000000


def json_answer(body: object, status: int = 200, **headers: str) -> Answer:
    return Answer(
        status=status,
        headers={"Content-Type": "application/json", **headers},
        body=json.dumps(body).encode(),
    )


def success(**fields: object) -> dict[str, object]:
    return {"result": "success", "msg": "", **fields}


def error(code: str, msg: str = "private server text") -> dict[str, object]:
    return {"result": "error", "code": code, "msg": msg}


def rate_limited(retry_after: object = 0) -> Answer:
    return json_answer(
        {**error("RATE_LIMIT_HIT"), "retry-after": retry_after},
        429,
        **{"Retry-After": str(retry_after)},
    )


def own_user(**fields: object) -> dict[str, object]:
    """``GET /users/me`` for the test account, with ``fields`` changed."""
    defaults = {
        "user_id": USER_ID,
        "is_bot": False,
        "full_name": "Test Me",
        "delivery_email": EMAIL,
        "email": "user9@zulip.localhost",
    }
    return success(**(defaults | fields))


# The role groups as Zulip creates them: owners (10) inside administrators
# (11), inside moderators (12), and so on up to everyone (15); the test user
# is a full member.
ROLE_GROUPS = [
    {"id": 10, "members": [8], "direct_subgroup_ids": []},
    {"id": 11, "members": [], "direct_subgroup_ids": [10]},
    {"id": 12, "members": [], "direct_subgroup_ids": [11]},
    {"id": 13, "members": [USER_ID, 10], "direct_subgroup_ids": [12]},
    {"id": 14, "members": [USER_ID, 10], "direct_subgroup_ids": [13]},
    {"id": 15, "members": [], "direct_subgroup_ids": [14]},
]


def registered(**fields: object) -> dict[str, object]:
    """``POST /register`` for the test organisation, with ``fields`` changed:
    its identity, and Zulip's default settings for deleting and editing."""
    defaults = {
        "queue_id": "queue-1",
        "zulip_feature_level": 517,
        "realm_name": "Scorch Test",
        "realm_uuid": REALM_UUID,
        "realm_can_delete_own_message_group": 15,
        "realm_can_delete_any_message_group": 11,
        "realm_message_content_delete_limit_seconds": None,
        "realm_allow_message_editing": True,
        "realm_message_content_edit_limit_seconds": None,
        "realm_user_groups": ROLE_GROUPS,
    }
    return success(**(defaults | fields))


ANSWERS: Mapping[str, object] = {
    "GET /api/v1/server_settings": success(
        zulip_version="13.3", zulip_feature_level=517
    ),
    "GET /api/v1/users/me": own_user(),
    "POST /api/v1/register": registered(),
    "DELETE /api/v1/events": success(),
}


class Sent:
    """One request the scripted server received, decoded."""

    def __init__(self, request: Request) -> None:
        self.method = request.method
        self.headers = request.headers
        parts = urlsplit(request.path)
        self.path = parts.path
        query = parse_qs(parts.query) | parse_qs(request.body.decode())
        self.params = {key: values[-1] for key, values in query.items()}

    @property
    def route(self) -> str:
        return f"{self.method} {self.path}"


class ZulipServer:
    """Answers each route from ``answers``, ANSWERS for the rest, and records
    what it received. An answer may be an ``Answer``, a JSON body, or a
    callable taking the request, for answers that change."""

    def __init__(self, answers: Mapping[str, object] | None = None) -> None:
        self.answers = {**ANSWERS, **(answers or {})}
        self.sent: list[Sent] = []

    def __call__(self, request: Request) -> Answer:
        sent = Sent(request)
        self.sent.append(sent)
        answer = self.answers.get(sent.route, error("BAD_REQUEST", "no route"))
        if callable(answer):
            answer = answer(sent)
        return answer if isinstance(answer, Answer) else json_answer(answer)

    def routes(self) -> list[str]:
        return [sent.route for sent in self.sent]


def credentials(url: str, *, ca_file: Path | None = None) -> ZulipCredentials:
    """Credentials for the scripted server at ``url``."""
    return ZulipCredentials(
        site=url.rstrip("/"), email=EMAIL, api_key=API_KEY, ca_file=ca_file
    )


class RecordedWaits:
    """Records the delays a client was asked to wait, and waits none."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def stream(
    stream_id: int, name: str, *, private: bool = False, archived: bool = False
) -> dict[str, object]:
    """One channel of ``GET /streams``."""
    return {
        "stream_id": stream_id,
        "name": name,
        "invite_only": private,
        "is_archived": archived,
    }


def streams(*listed: dict[str, object]) -> dict[str, object]:
    return success(streams=list(listed))


def members(names: Mapping[int, str]) -> dict[str, object]:
    return success(
        members=[{"user_id": key, "full_name": value} for key, value in names.items()]
    )


def dm_row(message_id: int, *participants: int) -> dict[str, object]:
    """A direct message among ``participants``, the user among them."""
    return {
        "id": message_id,
        "type": "private",
        "timestamp": SENT + message_id,
        "display_recipient": [{"id": user_id} for user_id in participants],
    }


def pages(rows: list[dict[str, object]], *, size: int) -> object:
    """``GET /messages`` serving ``rows`` from its anchor, ``size`` at a time,
    as Zulip pages: after the anchor unless it asks for the anchor too."""

    def answer(sent: Sent) -> dict[str, object]:
        anchor = sent.params["anchor"]
        start = 0
        if anchor != "oldest":
            after = int(anchor)
            start = next(
                (
                    index
                    for index, row in enumerate(rows)
                    if int(str(row["id"])) > after
                ),
                len(rows),
            )
        page = rows[start : start + size]
        return success(messages=page, found_newest=start + size >= len(rows))

    return answer


def message_row(
    message_id: int,
    *,
    stream_id: int | None = 3,
    participants: tuple[int, ...] = (),
    sender: int = USER_ID,
    content: str = "private message text",
) -> dict[str, object]:
    """One message of a ``sender`` narrow: in channel ``stream_id``, or, with
    ``participants``, a direct message among them."""
    row: dict[str, object] = {
        "id": message_id,
        "sender_id": sender,
        "timestamp": SENT + message_id,
        "content": content,
    }
    if participants:
        recipients = [{"id": user_id} for user_id in participants]
        return row | {"type": "private", "display_recipient": recipients}
    return row | {
        "type": "stream",
        "stream_id": stream_id,
        "display_recipient": "general",
    }


def by_narrow(rows: Mapping[str, list[dict[str, object]]]) -> object:
    """``GET /messages`` answering each narrow's rows in one page, keyed by
    the narrow's last operand as JSON: a channel's ID or a direct message's
    other participants."""

    def answer(sent: Sent) -> dict[str, object]:
        narrow = json.loads(sent.params["narrow"])
        key = json.dumps(narrow[-1]["operand"])
        return success(messages=rows.get(key, []), found_newest=True)

    return answer


def attachment(
    attachment_id: int,
    *message_ids: int,
    name: str = "private-name.pdf",
    create_time: int = SENT,
) -> dict[str, object]:
    """One upload of ``GET /attachments``, linked from ``message_ids``; its
    address is ``upload_path``'s."""
    return {
        "id": attachment_id,
        "name": name,
        "size": 35,
        "create_time": create_time,
        "message_ids": list(message_ids),
        "path_id": upload_path(attachment_id, name),
    }


def upload_path(attachment_id: int, name: str = "private-name.pdf") -> str:
    """Where upload ``attachment_id`` is stored, after ``/user_uploads/``."""
    return f"2/ab/{attachment_id}/{name}"


def attachments(*listed: dict[str, object]) -> dict[str, object]:
    return success(attachments=list(listed))


def by_ids(rows: list[dict[str, object]]) -> object:
    """``GET /messages`` by ID: the rows among those asked for, as the
    messages the user can see."""
    known = {row["id"]: row for row in rows}

    def answer(sent: Sent) -> dict[str, object]:
        asked = json.loads(sent.params["message_ids"])
        return success(messages=[known[key] for key in asked if key in known])

    return answer
