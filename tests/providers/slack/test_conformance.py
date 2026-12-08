"""The Slack provider implements every provider protocol.

``typed_as_every_protocol`` lets ``ty check`` compare its annotated signatures
with the protocols'; ``tests/providers/test_conformance.py`` holds it to the
runtime check the registry and the engine use, as every built-in provider.
"""

from scorch.providers.slack.provider import SlackProvider
from tests.support.protocols import PROTOCOLS, typed_as_every_protocol
from tests.support.slack import mock_client


def test_the_slack_provider_is_typed_as_every_protocol():
    views = typed_as_every_protocol(SlackProvider(mock_client()))
    assert len(views) == len(PROTOCOLS)
