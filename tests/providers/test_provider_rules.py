"""Rules every built-in provider keeps beyond what ``conforms`` checks.

Each provider's real SDK runs against a local server (tests/support/wire.py)
that its harness in ``tests/support/<name>.py`` answers: a change is one
write; an answer to it the provider cannot read leaves its outcome unknown,
and it is not sent again; a request observer's failure never alters an
outcome; a rate-limit
observer is told before the request is sent again, never after a write, so
its failure leaves the change unsent; a file whose shares are not reported
in full is never deletable; a resolved channel's ID selects that channel
again, as a pin sends it; a resolution tells the first inclusion that
matched each channel; and a code every provider shares means the same
from each.
"""

import pytest

from scorch.errors import COMMON_MEANINGS, CommonCode, ProviderError
from scorch.providers.capabilities import (
    CHANGES,
    FileLister,
    InclusionMatcher,
    LiteralResolver,
)
from scorch.providers.conformance import implements
from scorch.providers.events import observe_rate_limits, observe_requests
from scorch.providers.models import Channel
from scorch.values import Choice
from tests.support.builtins import ChangeCase, builtin_names, profile
from tests.support.wire import Answer, Request, local_server

CASES = [
    pytest.param(name, case, id=f"{name}-{case.capability}")
    for name in builtin_names()
    for case in profile(name).changes
]


class ObserverError(Exception):
    """An observer's own failure, which the provider must carry, not count."""


# What a proxy in front of the service may answer: no answer of the service.
UNREADABLE = Answer(status=502, body=b"<html>Bad Gateway</html>")


class Writes:
    """Answers a change case, counting its writes; the first write is
    answered with ``first`` when given, such as the case's rate limit."""

    def __init__(self, case: ChangeCase, *, first: Answer | None = None) -> None:
        self.case = case
        self.first = first
        self.count = 0

    def __call__(self, request: Request) -> Answer:
        if self.case.is_write(request):
            self.count += 1
            if self.first is not None and self.count == 1:
                return self.first
        return self.case.respond(request)


async def _change(name: str, writes: Writes) -> object:
    with local_server(writes) as url:
        async with profile(name).open_at(url) as provider:
            return await writes.case.change(provider)


@pytest.mark.parametrize("name", builtin_names())
def test_every_supported_change_and_file_listing_has_a_case(name):
    built = profile(name)
    assert {case.capability for case in built.changes} == {
        capability for capability in CHANGES if implements(built.offline(), capability)
    }
    lists_files = isinstance(built.offline(), FileLister)
    assert (built.unreadable_shares is not None) is lists_files


@pytest.mark.parametrize(("name", "case"), CASES)
async def test_a_change_is_one_write(name, case):
    writes = Writes(case)
    assert await _change(name, writes) == case.changed
    assert writes.count == 1


@pytest.mark.parametrize(("name", "case"), CASES)
async def test_an_answer_the_provider_cannot_read_leaves_the_change_unknown(name, case):
    writes = Writes(case, first=UNREADABLE)
    with pytest.raises(ProviderError) as caught:
        await _change(name, writes)
    assert caught.value.outcome == "uncertain"
    assert writes.count == 1


@pytest.mark.parametrize(("name", "case"), CASES)
async def test_a_request_observer_failure_never_alters_an_outcome(name, case):
    def fail(trace):
        raise ObserverError

    writes = Writes(case)
    with observe_requests(fail):
        assert await _change(name, writes) == case.changed
    assert writes.count == 1


@pytest.mark.parametrize(("name", "case"), CASES)
async def test_a_rate_limited_change_is_sent_again_after_the_wait(name, case):
    writes = Writes(case, first=case.rate_limited)
    assert await _change(name, writes) == case.changed
    assert writes.count == 2


@pytest.mark.parametrize(("name", "case"), CASES)
async def test_a_rate_limit_observer_failure_leaves_the_change_unsent(name, case):
    def fail(wait):
        raise ObserverError

    writes = Writes(case, first=case.rate_limited)
    with pytest.raises(ObserverError), observe_rate_limits(fail):
        await _change(name, writes)
    assert writes.count == 1


@pytest.mark.parametrize(
    "name", [name for name in builtin_names() if profile(name).unreadable_shares]
)
async def test_a_file_whose_shares_are_not_all_placed_is_deletable_only_counting_them(
    name,
):
    built = profile(name)
    shares = built.unreadable_shares
    assert shares is not None
    with local_server(shares.respond) as url:
        async with built.open_at(url) as provider:
            listed = await shares.listing(provider)
    assert listed
    assert all(not file.deletable or file.hidden_shares for file in listed)


@pytest.mark.parametrize("name", builtin_names())
async def test_a_resolved_channels_id_resolves_to_that_channel(name):
    built = profile(name)
    case = built.resolution
    with local_server(case.respond) as url:
        async with built.open_at(url) as provider:
            for reference in case.references:
                [channel] = await provider.resolve_channels([reference], exclude=[])
                again = await provider.resolve_channels([channel.id], exclude=[])
                assert again == [channel], reference
                if isinstance(provider, LiteralResolver):
                    assert await provider.resolve_literals([channel.id]) == [channel]


@pytest.mark.parametrize("name", builtin_names())
async def test_a_resolution_tells_the_first_inclusion_that_matched_each_channel(name):
    built = profile(name)
    case = built.resolution
    with local_server(case.respond) as url:
        async with built.open_at(url) as provider:
            assert isinstance(provider, InclusionMatcher)
            alone = [
                channel
                for reference in case.references
                for channel in await provider.resolve_channels([reference], exclude=[])
            ]
            # The first channel is matched again, as written before the rest
            # and by its ID after them: its first match counts, and the
            # others keep their own positions.
            include = [case.references[0], *case.references, alone[0].id]
            resolved = await provider.resolve_channels(include, exclude=[])
            expected = {
                channel.id: position + 1 for position, channel in enumerate(alone)
            }
            expected[alone[0].id] = 0
            unresolved = Channel(id="unresolved", name="unresolved")
            assert await provider.first_inclusions([*resolved, unresolved]) == expected


@pytest.mark.parametrize("name", builtin_names())
@pytest.mark.parametrize("code", Choice[CommonCode](CommonCode).values)
def test_a_shared_code_asks_the_same_of_the_user_from_every_provider(name, code):
    # What a failure asks of the user decides the CLI's code and advice.
    assert profile(name).shared_error(code).meaning == COMMON_MEANINGS.get(code)
