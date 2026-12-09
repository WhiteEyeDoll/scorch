"""Zulip's provider: the official ``zulip`` SDK, run in worker threads.

docs/providers/zulip/design.md is its design.
"""

from scorch.providers.zulip.provider import ZulipProvider

__all__ = ["ZulipProvider"]
