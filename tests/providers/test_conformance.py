"""Built-in providers and the shared fakes conform to the protocols they implement.

``typed_as_protocols`` lets ``ty check``, which covers this module, compare the
fakes' annotated signatures; each provider's own tests do the same for it. The
tests check the same with ``conforms``, which the registry and the engine use
at runtime.
"""

import pytest

from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import (
    READ_PROTOCOLS,
    ChannelLabeler,
    LiteralResolver,
)
from scorch.providers.conformance import conforms, declared_capabilities, implements
from tests.support.builtins import builtin_names, profile
from tests.support.cli_cleanup import PinningProvider, RedactingCleanupProvider
from tests.support.protocols import PROTOCOLS, typed_as_protocols


@pytest.mark.parametrize("name", builtin_names())
def test_every_builtin_provider_conforms_to_what_it_declares_and_reads(name):
    # Each provider's own tests type-check it against the protocols it
    # implements; this holds every built-in to the runtime check as well.
    provider = profile(name).offline()
    assert conforms(provider, ChatProvider)
    declared = declared_capabilities(provider)
    assert declared is not None
    for capability in declared:
        assert implements(provider, capability), capability
    for protocol in READ_PROTOCOLS:
        if isinstance(provider, protocol):
            assert conforms(provider, protocol), protocol.__name__


def test_the_shared_fakes_implement_the_protocols_they_stand_in_for():
    redacting, pinning = RedactingCleanupProvider(), PinningProvider()
    redacting_views = typed_as_protocols(
        chat=redacting,
        message_lister=redacting,
        deleter=redacting,
        redactor=redacting,
        file_lister=redacting,
        file_deleter=redacting,
        share_remover=redacting,
        reaction_lister=redacting,
        reaction_deleter=redacting,
        exclusions=redacting,
    )
    assert typed_as_protocols(chat=pinning, resolver=pinning) == (pinning, pinning)
    for protocol in PROTOCOLS:
        expected = protocol not in {LiteralResolver, ChannelLabeler}
        assert conforms(redacting, protocol) is expected, protocol.__name__
    assert len(redacting_views) == len(PROTOCOLS) - 2
    assert conforms(pinning, ChatProvider)
    assert conforms(pinning, LiteralResolver)
