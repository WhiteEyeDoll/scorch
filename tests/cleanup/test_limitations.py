"""A provider's declared limitations reach every plan of their subjects.

A limitation can be a warning a user must see before a change (safety
contract 8 for files), so a malformed or missing declaration refuses
discovery rather than reading as none, and apply refuses a plan that does not
state what the provider declares then (contract 4).
"""

import pytest

from scorch.errors import ChatError
from scorch.providers.models import Limitation, SubjectName
from tests.support.providers import Bypass, bypass_validation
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
