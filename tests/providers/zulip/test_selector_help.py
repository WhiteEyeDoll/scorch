"""Zulip's selector help agrees with its own channel syntax."""

from scorch.providers.zulip.selector_help import SELECTOR_HELP
from scorch.providers.zulip.selectors import parse_selection


def test_zulip_examples_are_selector_data_and_agree_with_parser():
    selections = [
        parse_selection(example.include, example.exclude)
        for example in SELECTOR_HELP.examples
    ]
    assert [
        (
            [selector.kind for selector in selection.included],
            [selector.kind for selector in selection.excluded],
        )
        for selection in selections
    ] == [(["name", "id"], []), (["dm"], []), (["set"], ["set"])]
