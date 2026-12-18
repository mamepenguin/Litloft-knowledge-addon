"""Acceptance tests for SPEC-ADDON-216 step 7: how the pages of a clip are joined."""
from __future__ import annotations

import pytest

from app.services.fetcher import FetchError
from tests.clip_pages import TITLE, Page, Site, assert_published, stub_dns, text

pytestmark = pytest.mark.asyncio


@pytest.fixture()
def site(monkeypatch, knowledge_db):
    stub_dns(monkeypatch)
    return Site(monkeypatch, knowledge_db)


MENU = "Menu: Home | Business | Tech | Life | Culture | Opinion | Video | Podcasts | Archive"
DATE = "2026-12-18 09:00 by Example Reporter"
RELATED = "Related: Ten other stories you may like, chosen for you from our archive today"
COPYRIGHT = "Copyright 2026 Example News Corporation. All rights reserved worldwide here."


def _paras(*items: str) -> str:
    return "\n\n".join(items)


async def _two_pages(site: Site, name: str, md1: str, md2: str, *, title2: str = TITLE):
    base = f"https://{name}.example/articles/100"
    site.add(base, Page(md1, links=("?page=2",)))
    site.add(base + "?page=2", Page(md2, title=title2))
    return await site.clip(base)


async def test_spec_addon_216_i7_furniture_below_page_one_and_on_later_pages_goes(site):
    b1, b2 = text("Body one."), text("Body two.")
    run = await _two_pages(
        site,
        "furniture",
        _paras(MENU, DATE, b1, RELATED, COPYRIGHT),
        _paras(MENU, b2, RELATED, COPYRIGHT),
    )

    assert_published(site, run, [MENU, DATE, b1, b2], pages=2)


async def test_spec_addon_216_i7_page_one_all_common_is_kept_whole(site):
    b2 = text("Body two.")
    run = await _two_pages(
        site, "all-common", _paras(MENU, RELATED), _paras(MENU, b2, RELATED)
    )

    assert_published(site, run, [MENU, RELATED, b2], pages=2)


async def test_spec_addon_216_i7_only_paragraphs_on_every_page_are_removed(site):
    b1a, b1b = text("Body one a.", 300), text("Body one b.", 300)
    b2a, b2b = text("Body two a.", 300), text("Body two b.", 300)
    b3 = text("Body three.")
    nod = "――なるほど。"
    pair = "On pages one and two only: a subheading repeated on the first two pages."
    twice = "Said twice on page three."
    base = "https://every-page.example/articles/100"
    site.add(base, Page(_paras(b1a, nod, b1b, pair, COPYRIGHT), links=("?page=2",)))
    site.add(
        base + "?page=2",
        Page(_paras(b2a, nod, b2b, pair, COPYRIGHT), links=("?page=3",)),
    )
    site.add(base + "?page=3", Page(_paras(nod, b3, twice, twice, COPYRIGHT)))

    run = await site.clip(base, timeout=20)

    assert_published(
        site,
        run,
        [b1a, nod, b1b, pair, b2a, b2b, pair, b3, twice, twice],
        pages=3,
    )


async def test_spec_addon_216_i7_a_paragraph_repeated_at_the_page_boundary_is_dropped(
    site,
):
    b1, b2 = text("Body one."), text("Body two.")
    bridge = "This closing sentence of page one is shown again at the top of page two."
    run = await _two_pages(
        site, "boundary", _paras(b1, bridge, COPYRIGHT), _paras(bridge, b2, COPYRIGHT)
    )

    assert_published(site, run, [b1, b2], pages=2)


async def test_spec_addon_216_i7_whitespace_is_ignored_when_comparing_not_when_writing(
    site,
):
    b1 = text("Body one.")
    indented = "  Indented first line of page two\nand its second line"
    b2 = text("Body two.")
    md2 = (
        "   \n"
        + indented
        + "\n \t \n\n\n"
        + b2
        + "\n\n"
        + "  "
        + COPYRIGHT
        + "  "
    )
    run = await _two_pages(site, "whitespace", _paras(b1, COPYRIGHT), md2)

    assert_published(site, run, [b1, indented, b2], pages=2)


async def test_spec_addon_216_i7_a_fenced_block_is_one_paragraph(site):
    b1, b2 = text("Body one."), text("Body two.")
    backticks = f"Intro line before code\n```python\nx = 1\n\n{COPYRIGHT}\n```"
    tildes = "~~~\nfirst\n\n```\nstill inside the tilde fence\n~~~"
    run = await _two_pages(
        site,
        "fences",
        _paras(b1, COPYRIGHT),
        _paras(b2, backticks, tildes, COPYRIGHT),
    )

    assert_published(site, run, [b1, b2, backticks, tildes], pages=2)


async def test_spec_addon_216_i7_an_unclosed_fence_runs_to_the_end_of_the_page(site):
    b1, b2 = text("Body one."), text("Body two.")
    unclosed = f"```\ncode\n\n{COPYRIGHT}"
    run = await _two_pages(
        site, "unclosed-fence", _paras(b1, COPYRIGHT), _paras(b2, unclosed)
    )

    assert_published(site, run, [b1, COPYRIGHT, b2, unclosed], pages=2)


async def test_spec_addon_216_i5_the_title_is_page_ones(site):
    run = await _two_pages(
        site,
        "title",
        text("Body one."),
        text("Body two."),
        title2="A different title on page two",
    )

    assert run.status == "ready"
    assert run.metadata.get("pages") == 2
    assert [data.get("title") for _, data, _ in run.events] == [TITLE]
    assert run.renames == [site.title_rename]


async def test_spec_addon_217_i5_one_page_obtained_keeps_page_one_unchanged(site):
    md1 = (
        MENU
        + "\n\n\n"
        + text("Body one.")
        + "\n   \n"
        + "  indented line"
        + "\n\n"
        + RELATED
        + "\n\n"
        + COPYRIGHT
    )
    base = "https://one-page-obtained.example/articles/100"
    site.add(base, Page(md1, links=("?page=2",)))
    site.add(base + "?page=2", Page(text("Body two."), fetch_error=FetchError("503")))

    run = await site.clip(base)

    assert_published(site, run, [md1], pages=1, missing=base + "?page=2")
