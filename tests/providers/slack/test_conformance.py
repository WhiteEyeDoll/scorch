"""The Slack provider implements every provider protocol.

``typed_as_protocols`` lets ``ty check`` compare the annotated signatures; the
test checks the same with ``conforms``, which the registry and the engine use.
"""

from scorch.providers.conformance import conforms
from scorch.providers.slack.provider import SlackProvider
from tests.support.protocols import PROTOCOLS, typed_as_protocols
from tests.support.slack import mock_client


def test_the_slack_provider_implements_every_protocol():
    provider = SlackProvider(mock_client())
    views = typed_as_protocols(
        chat=provider,
        message_lister=provider,
        deleter=provider,
        redactor=provider,
        file_lister=provider,
        file_deleter=provider,
        share_remover=provider,
        reaction_lister=provider,
        reaction_deleter=provider,
        resolver=provider,
        exclusions=provider,
        labeler=provider,
    )
    assert len(views) == len(PROTOCOLS)
    for protocol in PROTOCOLS:
        assert conforms(provider, protocol), protocol.__name__
