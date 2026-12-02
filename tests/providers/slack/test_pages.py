"""The two page loops every Slack listing shares."""

import pytest

from scorch.errors import ProviderError
from scorch.models import Record
from scorch.providers.slack.pages import (
    CURSOR_CODES,
    CursorPage,
    Numbering,
    cursor_pages,
    numbered_pages,
)
from scorch.providers.slack.payloads import parse


def cursor_page(data: dict) -> CursorPage:
    return parse(CursorPage, data, "invalid_pagination", codes=CURSOR_CODES)


def page(cursor: str = "") -> CursorPage:
    return cursor_page({"response_metadata": {"next_cursor": cursor}})


async def test_cursor_pages_follow_cursors_until_the_last_page():
    requested: list[str | None] = []
    pages = iter([page("a"), page("b"), page()])

    async def fetch(cursor):
        requested.append(cursor)
        return next(pages)

    assert len([listed async for listed in cursor_pages(fetch)]) == 3
    assert requested == [None, "a", "b"]


@pytest.mark.parametrize(
    "data",
    [
        {"response_metadata": {"next_cursor": "bad cursor"}},
        {"response_metadata": {"next_cursor": "é"}},
        {"response_metadata": []},
        {"has_more": 1},
    ],
)
def test_a_malformed_cursor_is_refused_as_it_is_parsed(data):
    with pytest.raises(ProviderError, match="invalid_pagination"):
        cursor_page(data)


@pytest.mark.parametrize(
    "data",
    [
        {"has_more": True},
        {"has_more": False, "response_metadata": {"next_cursor": "a"}},
    ],
)
async def test_a_cursor_that_contradicts_has_more_fails_before_its_page(data):
    async def fetch(cursor):
        return cursor_page(data)

    with pytest.raises(ProviderError, match="invalid_pagination"):
        await anext(cursor_pages(fetch))


async def test_a_repeated_cursor_fails_before_its_page_is_yielded():
    pages = iter([page("a"), page("a")])

    async def fetch(cursor):
        return next(pages)

    listing = cursor_pages(fetch)
    await anext(listing)
    with pytest.raises(ProviderError, match="repeated_cursor"):
        await anext(listing)


async def test_cursor_pages_stop_runaway_pagination():
    count = 0

    async def fetch(cursor):
        nonlocal count
        count += 1
        return page(f"c{count}")

    with pytest.raises(ProviderError, match="pagination_limit"):
        async for _ in cursor_pages(fetch):
            pass
    assert count == 1000


class Numbered(Record):
    """A numbered page that states exactly ``numbering``."""

    facts: Numbering

    def numbering(self) -> Numbering:
        return self.facts


def numbered(
    *, total, pages, on_page, number=None, size=None, exact_total=True
) -> Numbered:
    return Numbered(
        facts=Numbering(
            number=number,
            total=total,
            pages=pages,
            size=size,
            on_page=on_page,
            exact_total=exact_total,
        )
    )


async def read_all(*listing: Numbered) -> list[int]:
    requested: list[int] = []

    async def fetch(number: int) -> Numbered:
        requested.append(number)
        return listing[number - 1]

    async for _ in numbered_pages(fetch):
        pass
    return requested


async def test_numbered_pages_read_every_page_of_one_listing():
    assert await read_all(
        numbered(total=3, pages=2, on_page=2, number=1, size=2),
        numbered(total=3, pages=2, on_page=1, number=2, size=2),
    ) == [1, 2]
    assert await read_all(numbered(total=0, pages=0, on_page=0)) == [1]


@pytest.mark.parametrize(
    ("listing", "code"),
    [
        ([numbered(total=1, pages=1, on_page=1, number=2)], "invalid_pagination"),
        ([numbered(total=2, pages=3, on_page=2)], "invalid_pagination"),
        ([numbered(total=0, pages=2, on_page=0)], "invalid_pagination"),
        ([numbered(total=1, pages=1, on_page=2)], "invalid_pagination"),
        ([numbered(total=200, pages=2, on_page=101)], "invalid_pagination"),
        ([numbered(total=2, pages=1, on_page=3, size=2)], "invalid_pagination"),
        (
            [
                numbered(total=2, pages=2, on_page=2),
                numbered(total=2, pages=2, on_page=0),
            ],
            "invalid_pagination",
        ),
        ([numbered(total=2, pages=1, on_page=1)], "incomplete_listing"),
        (
            [
                numbered(total=2, pages=2, on_page=1),
                numbered(total=3, pages=2, on_page=1),
            ],
            "listing_changed",
        ),
        (
            [
                numbered(total=2, pages=2, on_page=1, size=1),
                numbered(total=2, pages=2, on_page=1, size=2),
            ],
            "listing_changed",
        ),
    ],
)
async def test_numbered_pages_must_add_up_to_one_listing(listing, code):
    with pytest.raises(ProviderError, match=code):
        await read_all(*listing)


async def test_a_bounding_total_is_read_to_the_last_page_and_never_passed():
    # Slack's files.list counts files it no longer returns and leaves their
    # places on its pages empty.
    bounded = {"total": 160, "pages": 2, "size": 100, "exact_total": False}
    assert await read_all(
        numbered(on_page=13, **bounded), numbered(on_page=7, **bounded)
    ) == [1, 2]
    with pytest.raises(ProviderError, match="invalid_pagination"):
        await read_all(numbered(total=2, pages=1, on_page=3, exact_total=False))
    with pytest.raises(ProviderError, match="listing_changed"):
        await read_all(
            numbered(on_page=13, **bounded),
            numbered(on_page=7, **{**bounded, "total": 150}),
        )


async def test_numbered_pages_stop_after_slacks_page_limit():
    with pytest.raises(ProviderError, match="pagination_limit"):
        await read_all(*[numbered(total=1000, pages=1000, on_page=1)] * 101)
