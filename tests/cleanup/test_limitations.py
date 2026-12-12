"""A provider's declared limitations reach every plan of their subjects.

A limitation can be a warning a user must see before a change (safety
contract 8 for files), so a malformed or missing declaration refuses
discovery rather than reading as none, and apply refuses a plan that does not
state what the provider declares then (contract 4).
"""

import pytest
from pydantic import ValidationError

from scorch.cleanup import MessageCleanup, MessageRequest
from scorch.cleanup.models import MessageAction
from scorch.errors import ChatError
from scorch.providers.models import Limitation, Message, SubjectName
from tests.support.items import message
from tests.support.providers import (
    Bypass,
    DeletingRedactingProvider,
    SchedulingProvider,
    bypass_validation,
)
from tests.support.subjects import Subject, subjects

_SUBJECTS: frozenset[SubjectName] = frozenset({"messages", "files", "reactions"})


def _own(subject: Subject) -> SubjectName:
    (name,) = [name for name in _SUBJECTS if name == f"{subject.name}s"]
    return name


@subjects
async def test_a_plan_carries_only_the_limitations_declared_for_its_subject(subject):
    provider = subject.provider([1, 2, 3])
    own = Limitation(
        code="own_limit",
        message="This subject has a limit",
        subjects=frozenset({_own(subject)}),
        at_confirmation=True,
    )
    other = Limitation(
        code="other_limit",
        message="Another subject has a limit",
        subjects=_SUBJECTS - {_own(subject)},
    )
    provider.limitations = (other, own)
    plan = await subject.engine(provider).discover(["C1"])
    assert plan.limitations == (own,)


def _own_limitation(subject: Subject) -> Limitation:
    return Limitation(
        code="own_limit",
        message="This subject has a limit",
        subjects=frozenset({_own(subject)}),
        at_confirmation=True,
    )


@pytest.mark.parametrize("bypass", ["copy", "construct"])
@subjects
async def test_apply_refuses_a_plan_that_dropped_its_limitations(
    subject, bypass: Bypass
):
    provider = subject.provider([1, 2, 3])
    provider.limitations = (_own_limitation(subject),)
    plan = await subject.engine(provider).discover(["C1"])
    provider.log.clear()
    silent = bypass_validation(plan, {"limitations": ()}, bypass)
    with pytest.raises(ChatError, match="does not state this provider's limitations"):
        await subject.engine(provider).apply(silent)
    assert provider.log == []


@subjects
async def test_apply_refuses_a_plan_whose_provider_now_declares_more(subject):
    provider = subject.provider([1, 2, 3])
    plan = await subject.engine(provider).discover(["C1"])
    provider.log.clear()
    provider.limitations = (_own_limitation(subject),)
    with pytest.raises(ChatError, match="does not state this provider's limitations"):
        await subject.engine(provider).apply(plan)
    assert provider.log == []


class _RaisingTuple(tuple):
    """A tuple that raises private data once iterated."""

    def __iter__(self):
        raise RuntimeError("PRIVATE_DETAIL")


def _unreadable(self: object) -> tuple[Limitation, ...]:
    raise RuntimeError("PRIVATE_DETAIL")


def _missing(self: object) -> tuple[Limitation, ...]:
    raise AttributeError("PRIVATE_DETAIL")


@pytest.mark.parametrize(
    "declared",
    [
        ["not a tuple"],
        ("Some shares are not reported",),
        (None,),
        _RaisingTuple(),
        _unreadable,
        _missing,
    ],
    ids=["list", "text", "none", "raising-tuple", "unreadable", "missing"],
)
@subjects
async def test_a_malformed_declaration_refuses_discovery_privately_before_any_request(
    subject, declared, monkeypatch
):
    provider = subject.provider([1, 2, 3])
    if callable(declared):
        monkeypatch.setattr(type(provider), "limitations", property(declared))
    else:
        provider.limitations = declared
    with pytest.raises(ChatError, match="Invalid provider limitations") as caught:
        await subject.engine(provider).discover(["C1"])
    assert "PRIVATE_DETAIL" not in str(caught.value)
    assert provider.log == []


@subjects
async def test_apply_refuses_a_declaration_that_cannot_be_read(subject, monkeypatch):
    provider = subject.provider([1, 2, 3])
    plan = await subject.engine(provider).discover(["C1"])
    provider.log.clear()
    monkeypatch.setattr(type(provider), "limitations", property(_unreadable))
    with pytest.raises(ChatError, match="Invalid provider limitations") as caught:
        await subject.engine(provider).apply(plan)
    assert "PRIVATE_DETAIL" not in str(caught.value)
    assert provider.log == []


# Message limitations whose condition depends on the plan's action and on the
# provider's marks: each by its condition, on a deletable and editable message.
_DELETES = Limitation(
    code="deletes_limit",
    message="Deleting has a limit",
    subjects=frozenset({"messages"}),
    condition="deletes",
)
_REDACTS = Limitation(
    code="redacts_limit",
    message="Redacting has a limit",
    subjects=frozenset({"messages"}),
    condition="redacts",
)
_MARKED = Limitation(
    code="marked_limit",
    message="Deleting a marked message has a limit",
    subjects=frozenset({"messages"}),
    condition="deletes_marked",
)
_BY_ACTION = (_DELETES, _REDACTS, _MARKED)


def _message_provider(*listed: Message) -> DeletingRedactingProvider:
    provider = DeletingRedactingProvider(messages=listed)
    provider.limitations = _BY_ACTION
    return provider


@pytest.mark.parametrize(
    ("action", "stated"),
    [
        ("delete", (_DELETES, _MARKED)),
        ("redact", (_REDACTS,)),
        ("delete_or_redact", _BY_ACTION),
        ("redact_or_delete", _BY_ACTION),
    ],
)
async def test_a_message_plan_states_the_limitations_its_action_meets(
    action: MessageAction, stated
):
    provider = _message_provider(message("1", marks=frozenset({"marked_limit"})))
    plan = await MessageCleanup(provider).discover(
        ["C1"], request=MessageRequest(action=action)
    )
    assert plan.limitations == stated
    result = await MessageCleanup(provider).apply(plan)
    assert result.eligible == 1


@pytest.mark.parametrize(
    ("listed", "stated"),
    [
        # Not marked, or marked for another limitation.
        (message("1"), (_DELETES, _REDACTS)),
        (message("1", marks=frozenset({"other_limit"})), (_DELETES, _REDACTS)),
        # Marked, but the service lets the user only edit it: the plan starts
        # with the redaction and never deletes it.
        (
            message(
                "1", deletable=False, editable=True, marks=frozenset({"marked_limit"})
            ),
            (_REDACTS,),
        ),
        # Marked, and only deletable: never redacted.
        (
            message("1", editable=False, marks=frozenset({"marked_limit"})),
            (_DELETES, _MARKED),
        ),
    ],
    ids=["unmarked", "other-mark", "only-editable", "only-deletable"],
)
async def test_a_message_plan_states_what_its_messages_meet(listed: Message, stated):
    provider = _message_provider(listed)
    plan = await MessageCleanup(provider).discover(
        ["C1"], request=MessageRequest(action="delete_or_redact")
    )
    assert plan.limitations == stated


async def test_a_scheduled_message_meets_no_limitation_of_a_sent_messages_change():
    # A scheduled message is only ever deleted, through its own operation:
    # a plan whose only message is one states neither the deletion's nor the
    # redaction's limitations, even where the provider says it could be
    # edited and marks it.
    scheduled = message(
        "1", editable=True, marks=frozenset({"marked_limit"}), scheduled=True
    )
    provider = SchedulingProvider(messages=[scheduled])
    provider.limitations = _BY_ACTION
    plan = await MessageCleanup(provider).discover(
        ["C1"],
        request=MessageRequest(
            action="delete_or_redact", messages_scope="sent_and_scheduled"
        ),
    )
    assert plan.messages == (scheduled,)
    assert plan.limitations == ()


async def test_an_empty_message_plan_states_no_action_limitation():
    provider = _message_provider()
    plan = await MessageCleanup(provider).discover(
        ["C1"], request=MessageRequest(action="delete_or_redact")
    )
    assert plan.limitations == ()


@pytest.mark.parametrize("bypass", ["copy", "construct"])
@pytest.mark.parametrize(
    ("action", "updates"),
    [
        # Each dropped limitation, and a plan whose action or marks changed
        # after the limitations were stated.
        ("delete", {"limitations": (_MARKED,)}),
        ("redact", {"limitations": ()}),
        ("delete", {"limitations": (_DELETES,)}),
        ("redact", {"action": "redact_or_delete"}),
        ("delete", {"messages": (message("1"),)}),
    ],
    ids=["deletes", "redacts", "deletes-marked", "action", "marks"],
)
async def test_apply_refuses_a_message_plan_that_misstates_what_it_meets(
    action: MessageAction, updates, bypass: Bypass
):
    provider = _message_provider(message("1", marks=frozenset({"marked_limit"})))
    plan = await MessageCleanup(provider).discover(
        ["C1"], request=MessageRequest(action=action)
    )
    provider.log.clear()
    changed = bypass_validation(plan, updates, bypass)
    with pytest.raises(ChatError, match="does not state this provider's limitations"):
        await MessageCleanup(provider).apply(changed)
    assert provider.log == []


@pytest.mark.parametrize("condition", ["deletes", "redacts", "deletes_marked"])
def test_only_a_message_limitation_can_depend_on_a_message_change(condition):
    with pytest.raises(ValidationError):
        Limitation(
            code="message_gap",
            message="A change misses something",
            subjects=frozenset({"messages", "files"}),
            condition=condition,
        )
