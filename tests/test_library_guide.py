"""The Python examples in the library guides import and run offline."""

import re
from pathlib import Path

from scorch.cleanup import MessageCleanup
from scorch.providers.registry import create_provider, provider_names
from tests.support import registry
from tests.support.builtins import builtin_names

_DOCS = Path(__file__).resolve().parents[1] / "docs"
# The general guide first, then each built-in provider's, as a reader would go
# on; a provider need not have one.
_PROVIDER_GUIDES = [
    _DOCS / "providers" / name / "library.md" for name in builtin_names()
]
GUIDES = (
    _DOCS / "library.md",
    *[guide for guide in _PROVIDER_GUIDES if guide.exists()],
)
_PYTHON_BLOCK = re.compile(r"^```python\n(.*?)^```", re.MULTILINE | re.DOTALL)


def _examples() -> list[tuple[Path, str]]:
    return [
        (guide, example)
        for guide in GUIDES
        for example in _PYTHON_BLOCK.findall(guide.read_text(encoding="utf-8"))
    ]


async def test_the_library_guide_examples_run_and_drive_the_engine(
    isolated_registry: None,
):
    examples = _examples()
    assert {guide for guide, _ in examples} == set(GUIDES), "a guide has no examples"
    builtin = set(provider_names())
    # Later examples build on earlier ones, as the guide reads. The guide shows
    # alternative registrations of one name, so an example that registers a
    # provider starts from the built-in registrations only.
    namespace: dict[str, object] = {"__name__": "library_guide"}
    for guide, example in examples:
        if "register_provider(" in example:
            for name in set(provider_names()) - builtin:
                registry.unregister(name)
        exec(compile(example, str(guide), "exec"), namespace)  # noqa: S102

    assert "custom" in provider_names()
    async with create_provider("custom", {"api_key": "example"}) as provider:
        cleanup = MessageCleanup(provider)
        plan = await cleanup.discover(["room-one"], exclude=["room-two"])
        assert [channel.id for channel in plan.channels] == ["room-one"]
        result = await cleanup.apply(plan)
    assert result.processed == 0
