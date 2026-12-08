"""The Zulip provider implements every provider protocol.

``typed_as_every_protocol`` lets ``ty check`` compare its annotated signatures
with the protocols'; ``tests/providers/test_conformance.py`` holds it to the
runtime check the registry and the engine use, as every built-in provider.
"""

from unittest.mock import MagicMock

from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.session import ZulipClient
from tests.support.protocols import PROTOCOLS, typed_as_every_protocol


def test_the_zulip_provider_is_typed_as_every_protocol():
    views = typed_as_every_protocol(ZulipProvider(MagicMock(spec=ZulipClient)))
    assert len(views) == len(PROTOCOLS)
