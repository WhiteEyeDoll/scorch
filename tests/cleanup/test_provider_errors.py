"""A provider's error is read back safely before its failure is recorded.

``ProviderError``'s attributes are plain, so a provider may change them after
raising, or never set them. Recording the failure must never fail on them:
that would lose the outcomes the run already knows (safety contract 7). A code
is made safe, a reason kept only when a person can read it, and an error whose
attributes cannot be read is an uncertain failure nobody classified.
"""

import pytest

from scorch.cleanup import CleanupStoppedError
from scorch.errors import ProviderError
from tests.support.subjects import changes, planned, subjects


def _refused_with(reason: str) -> ProviderError:
    error = ProviderError("refused_here", outcome="refused", message="Refused")
    error.reason = reason
    return error


class _UninitializedError(ProviderError):
    """A provider's error class that never runs ``ProviderError.__init__``,
    so it has none of the attributes the engine reads."""

    def __init__(self) -> None:
        Exception.__init__(self, "private detail")


@pytest.mark.parametrize("reason", ["two\nlines", "   ", "\x1b[2Jcleared"])
@subjects
async def test_an_unreadable_reason_set_after_raising_is_dropped(subject, reason):
    provider, plan = await planned(subject)
    provider.replies[subject.change("1")] = _refused_with(reason)
    result = await subject.engine(provider).apply(plan)
    # The refusal is recorded without the reason, and the run went on.
    (failure,) = result.failures
    assert failure.code == "refused_here"
    assert failure.reason is None
    assert result.processed == len(plan.model_dump()[subject.items_field])


@subjects
async def test_a_readable_reason_is_kept(subject):
    provider, plan = await planned(subject)
    provider.replies[subject.change("1")] = _refused_with("Not allowed here")
    result = await subject.engine(provider).apply(plan)
    (failure,) = result.failures
    assert failure.reason == "Not allowed here"


@pytest.mark.parametrize("code", [42, None, "private code"])
@subjects
async def test_a_code_changed_after_raising_is_recorded_as_unknown(subject, code):
    provider, plan = await planned(subject)
    error = ProviderError("refused_here", outcome="refused")
    error.code = code
    provider.replies[subject.change("2")] = error
    result = await subject.engine(provider).apply(plan)
    assert result.failures == (subject.failure("2", "unknown_error", False),)
    assert result.processed == 3


@subjects
async def test_an_error_without_its_attributes_is_an_uncertain_unclassified_stop(
    subject,
):
    provider, plan = await planned(subject)
    provider.replies[subject.change("2")] = _UninitializedError()
    with pytest.raises(CleanupStoppedError) as caught:
        await subject.engine(provider).apply(plan)
    result = caught.value.result
    # The first change stays counted; the second may have happened.
    assert result.processed == 2
    assert result.failures == (subject.failure("2", "request_failed", True),)
    assert provider.changes == changes(subject, "1", "2")
    assert "private detail" not in str(caught.value)
