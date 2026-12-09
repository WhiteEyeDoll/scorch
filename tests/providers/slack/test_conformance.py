"""The Slack provider implements every provider protocol but the scheduled
messages', which Slack offers no way to read.

``typed_as_every_protocol`` lets ``ty check`` compare its annotated signatures
with the protocols'; ``tests/providers/test_conformance.py`` holds it to the
runtime check the registry and the engine use, as every built-in provider.
"""

from scorch.providers.conformance import conforms
from scorch.providers.slack.provider import SlackProvider
from tests.support.protocols import PROTOCOLS, SCHEDULING, typed_as_every_protocol
from tests.support.slack import mock_client


def test_the_slack_provider_is_typed_as_every_protocol_but_scheduling():
    provider = SlackProvider(mock_client())
    views = typed_as_every_protocol(provider)
    assert len(views) == len(PROTOCOLS) - len(SCHEDULING)
    assert not any(conforms(provider, protocol) for protocol in SCHEDULING)
