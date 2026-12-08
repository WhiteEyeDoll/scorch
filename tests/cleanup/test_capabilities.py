"""Which provider operations a change needs, and when they are checked.

Apply checks every operation a plan's change uses, first then fallback,
before it asks for the identity or reports progress. test_subjects.py covers
each subject's own change operation being undeclared, missing, or not
callable; this module covers the message actions' other operations, every
shape of malformed capability metadata, and what is never checked.
"""

import asyncio
from typing import Literal

import pytest

from scorch.cleanup import CleanupProgress, MessageAction, MessageCleanup
from scorch.errors import ChatError
from scorch.models import Record
from scorch.providers.capabilities import ProviderCapability
from tests.support.items import GENERAL, ME, RANDOM
from tests.support.providers import (
    ALL_CAPABILITIES,
    GET_IDENTITY,
    CoreProvider,
    DeleteOnlyProvider,
    DeletingRedactingProvider,
    FakeProvider,
    FileListing,
    ReactionListing,
    RedactOnlyProvider,
    deletion,
    message_plan,
    other_parameters,
    redaction,
    refusal,
)
from tests.support.secrets import assert_sanitized
from tests.support.subjects import (
    MESSAGE_SUBJECT,
    SUBJECTS,
    Plan,
    Subject,
    planned,
    planned_messages,
    subjects,
)


class Operation(Record):
    """A message operation, as an action's refusal names it."""

    noun: Literal["deletion", "redaction"]
    capability: ProviderCapability
    method: Literal["delete_message", "redact_message"]
    # The fake that implements every message operation but this one.
    without: type[FakeProvider]


DELETION = Operation(
    noun="deletion",
    capability="message_delete",
    method="delete_message",
    without=RedactOnlyProvider,
)
REDACTION = Operation(
    noun="redaction",
    capability="message_redact",
    method="redact_message",
    without=DeleteOnlyProvider,
)

# The operations each message action uses, first then fallback. The delete
# action's one operation is checked per subject in test_subjects.py.
POLICY_OPERATIONS = [
    pytest.param(action, operation, id=f"{action}-{operation.noun}")
    for action, operations in (
        ("redact", (REDACTION,)),
        ("delete_or_redact", (DELETION, REDACTION)),
        ("redact_or_delete", (REDACTION, DELETION)),
    )
    for operation in operations
]


def lacking(operation: Operation, problem: str) -> FakeProvider:
    """A message fake that has every operation but a usable ``operation``."""
    if problem == "missing":
        provider = operation.without()
        provider.capabilities = ALL_CAPABILITIES
        return provider
    provider = DeletingRedactingProvider()
    if problem == "undeclared":
        # Every other capability, the other subjects' included, is declared.
        provider.capabilities = ALL_CAPABILITIES - {operation.capability}
    elif problem == "mismatched":
        setattr(provider, operation.method, other_parameters)
    else:
        setattr(provider, operation.method, False)
    return provider


@pytest.mark.parametrize(
    "problem", ["undeclared", "missing", "uncallable", "mismatched"]
)
@pytest.mark.parametrize(("action", "operation"), POLICY_OPERATIONS)
async def test_every_operation_a_policy_uses_is_checked_before_identity(
    action, operation, problem
):
    provider = lacking(operation, problem)
    # Were anything to run, a refused deletion would reach the fallback.
    provider.replies[deletion("a")] = refusal()
    events: list[CleanupProgress] = []
    with pytest.raises(
        ChatError, match=f"^This provider does not support message {operation.noun}\\.$"
    ) as caught:
        await MessageCleanup(provider).apply(
            message_plan(provider, "ab", action=action), on_progress=events.append
        )
    assert type(caught.value) is ChatError
    assert provider.log == events == []


# Every operation a change can use: each subject's own, and the message
# actions' redaction and fallbacks.
CHANGE_OPERATIONS = [
    *(
        pytest.param(subject, "delete", subject.change("1").operation, id=subject.name)
        for subject in SUBJECTS
    ),
    pytest.param(MESSAGE_SUBJECT, "redact", "redact_message", id="message-redact"),
    pytest.param(
        MESSAGE_SUBJECT,
        "delete_or_redact",
        "redact_message",
        id="message-redact-fallback",
    ),
    pytest.param(
        MESSAGE_SUBJECT,
        "redact_or_delete",
        "delete_message",
        id="message-delete-fallback",
    ),
]
# The refusal that names each operation.
REFUSALS = {subject.change("1").operation: subject.refusal for subject in SUBJECTS} | {
    "redact_message": "does not support message redaction"
}


async def capable(subject: Subject, action: MessageAction) -> tuple[CoreProvider, Plan]:
    """A fake that can make every change, and its plan of three items; a
    message plan changes them by ``action``."""
    if action == "delete":
        return await planned(subject)
    return await planned_messages(action)


@pytest.mark.parametrize(("subject", "action", "method"), CHANGE_OPERATIONS)
async def test_operation_lookup_errors_are_refused_without_details(
    *, subject, action, method, monkeypatch
):
    provider, plan = await capable(subject, action)
    provider.log.clear()

    def broken(self: FakeProvider) -> object:
        raise RuntimeError("private operation details")

    monkeypatch.setattr(type(provider), method, property(broken))
    events: list[CleanupProgress] = []
    with pytest.raises(ChatError, match=REFUSALS[method]) as caught:
        await subject.engine(provider).apply(plan, on_progress=events.append)
    assert type(caught.value) is ChatError
    assert_sanitized(caught.value, "private operation details")
    assert provider.log == events == []


@pytest.mark.parametrize(("subject", "action", "method"), CHANGE_OPERATIONS)
async def test_cancellation_during_an_operation_lookup_propagates_unchanged(
    *, subject, action, method, monkeypatch
):
    provider, plan = await capable(subject, action)
    provider.log.clear()
    cancellation = asyncio.CancelledError()

    def cancelled(self: FakeProvider) -> object:
        raise cancellation

    monkeypatch.setattr(type(provider), method, property(cancelled))
    events: list[CleanupProgress] = []
    with pytest.raises(asyncio.CancelledError) as caught:
        await subject.engine(provider).apply(plan, on_progress=events.append)
    assert caught.value is cancellation
    assert provider.log == events == []


@pytest.mark.parametrize(
    ("method", "action"), [("redact_message", "delete"), ("delete_message", "redact")]
)
async def test_an_operation_the_policy_does_not_use_is_never_looked_up(
    method, action, monkeypatch
):
    provider = DeletingRedactingProvider()

    def unused(self: DeletingRedactingProvider) -> object:
        raise AssertionError("An unused operation must not be looked up.")

    monkeypatch.setattr(DeletingRedactingProvider, method, property(unused))
    result = await MessageCleanup(provider).apply(
        message_plan(provider, "a", action=action)
    )
    assert (result.deleted, result.redacted, result.failed) == (
        (0, 1, 0) if action == "redact" else (1, 0, 0)
    )


async def test_operations_checked_before_identity_are_the_ones_used(monkeypatch):
    # Attributes that change while the identity is fetched do not change which
    # operations run, nor make them unusable.
    provider = DeletingRedactingProvider()

    def change_operations() -> None:
        monkeypatch.setattr(provider, "delete_message", False)
        monkeypatch.setattr(provider, "redact_message", False)

    provider.on_identity = change_operations
    provider.replies[deletion("b")] = refusal()
    result = await MessageCleanup(provider).apply(
        message_plan(provider, "ab", action="delete_or_redact")
    )
    assert (result.deleted, result.redacted, result.failed) == (1, 1, 0)
    assert provider.log == [GET_IDENTITY, deletion("a"), deletion("b"), redaction("b")]


@subjects
async def test_discovery_needs_no_change_operation(subject):
    stock = subject.provider([1, 2, 3])
    lister = {
        "message": FakeProvider,
        "file": FileListing,
        "reaction": ReactionListing,
    }[subject.name]
    provider = lister(identity=ME, channels=(GENERAL, RANDOM))
    provider.messages, provider.files, provider.reactions = (
        stock.messages,
        stock.files,
        stock.reactions,
    )
    assert provider.capabilities == frozenset()
    plan = await subject.engine(provider).discover(["C1"])
    assert len(getattr(plan, subject.items_field)) == 3
    assert GET_IDENTITY in provider.log
    assert provider.changes == []


@pytest.mark.parametrize("problem", ["metadata", "undeclared"])
@subjects
async def test_an_empty_plan_is_still_refused_without_its_operation(
    subject, problem, monkeypatch
):
    provider, plan = await planned(subject, [])
    assert getattr(plan, subject.items_field) == ()
    provider.log.clear()
    if problem == "metadata":
        # The declaration in another spelling, which names no capability.
        monkeypatch.setattr(
            provider, "capabilities", frozenset({subject.capability.upper()})
        )
        refused = "^Invalid provider capabilities\\.$"
    else:
        provider.capabilities = frozenset()
        refused = subject.refusal
    events: list[CleanupProgress] = []
    with pytest.raises(ChatError, match=refused):
        await subject.engine(provider).apply(plan, on_progress=events.append)
    assert provider.log == events == []


class _Spelled(str):
    """A string subclass that spells a capability, as another library's enum
    member might."""


class _RaisingSet(frozenset):
    """A frozenset that raises private data once iterated."""

    def __iter__(self):
        raise RuntimeError("private capability data")


# Capability metadata that is not a frozenset of ``ProviderCapability``
# members, built around the subject's own capability.
MALFORMED = {
    "raising-set": lambda capability: _RaisingSet({capability}),
    "none": lambda capability: None,
    "string": lambda capability: capability,
    "set": lambda capability: {capability},
    "list": lambda capability: [capability],
    "other-case": lambda capability: frozenset({capability.upper()}),
    "bytes": lambda capability: frozenset({capability.encode()}),
    "private-extra": lambda capability: frozenset(
        {capability, "private capability data"}
    ),
}


@subjects
async def test_a_capability_is_read_as_scorchs_own_member(subject, monkeypatch):
    _, plan = await planned(subject, [1])
    provider = subject.provider([1])
    # Not typed as a declaration: a provider's own objects can arrive.
    monkeypatch.setattr(
        provider, "capabilities", frozenset({_Spelled(subject.capability)})
    )
    result = await subject.engine(provider).apply(plan)
    assert result.deleted == 1


@pytest.mark.parametrize("problem", [*MALFORMED, "absent", "raising"])
@subjects
async def test_malformed_capability_metadata_is_refused_without_details(
    subject, problem, monkeypatch
):
    _, plan = await planned(subject, [1])
    provider = subject.provider([1])
    if problem == "absent":
        monkeypatch.delattr(provider, "capabilities")
    elif problem == "raising":

        def capabilities(self: FakeProvider) -> frozenset[ProviderCapability]:
            raise RuntimeError("private capability data")

        # A class property wins over the instance's declaration.
        monkeypatch.setattr(
            type(provider), "capabilities", property(capabilities), raising=False
        )
    else:
        monkeypatch.setattr(
            provider, "capabilities", MALFORMED[problem](subject.capability)
        )
    events: list[CleanupProgress] = []
    with pytest.raises(ChatError, match=r"^Invalid provider capabilities\.$") as caught:
        await subject.engine(provider).apply(plan, on_progress=events.append)
    assert type(caught.value) is ChatError
    assert_sanitized(caught.value, "private capability data")
    assert provider.log == events == []


@subjects
async def test_plan_checks_come_before_capability_checks(subject):
    provider, plan = await planned(subject, [1])
    provider.log.clear()
    provider.capabilities = frozenset()
    foreign = plan.model_copy(
        update={subject.items_field: (subject.item(1, "someone"),)}
    )
    events: list[CleanupProgress] = []
    with pytest.raises(ChatError, match="contains ineligible"):
        await subject.engine(provider).apply(foreign, on_progress=events.append)
    assert provider.log == events == []
