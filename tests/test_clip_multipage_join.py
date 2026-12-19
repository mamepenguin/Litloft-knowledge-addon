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


TITLE_1 = "# 記事のタイトル（1/2 ページ）"
TITLE_2 = "# 記事のタイトル（2/2 ページ）"


async def test_spec_addon_216_i7_a_later_pages_title_with_a_page_counter_goes(site):
    b1, b2 = text("Body one."), text("Body two.")
    run = await _two_pages(
        site,
        "title-counter",
        _paras(DATE, TITLE_1, b1, COPYRIGHT),
        _paras(TITLE_2, b2, COPYRIGHT),
    )

    assert_published(site, run, [DATE, TITLE_1, b1, b2], pages=2)


async def test_spec_addon_216_i7_the_title_goes_from_every_later_page_wherever_it_is(
    site,
):
    b1 = text("Body one.")
    b2a, b2b = text("Body two a.", 400), text("Body two b.", 400)
    b3 = text("Body three.")
    base = "https://title-three-pages.example/articles/100"
    site.add(
        base,
        Page(_paras(MENU, "# Long read（1/3 ページ）", b1, COPYRIGHT), links=("?page=2",)),
    )
    site.add(
        base + "?page=2",
        Page(
            _paras(MENU, "# Long read（1/3 ページ）", b2a, "# Long read（2/3 ページ）", b2b),
            links=("?page=3",),
        ),
    )
    site.add(base + "?page=3", Page(_paras(MENU, "  # Long read（3/3 ページ）  ", b3)))

    run = await site.clip(base, timeout=20)

    assert_published(
        site, run, [MENU, "# Long read（1/3 ページ）", b1, COPYRIGHT, b2a, b2b, b3], pages=3
    )


_DIGIT_RUNS = [
    ("one-run-one-zero", "# Story (1/12)", "# Story (12/12)", True),
    ("fullwidth-digits", "# Story（１/２）", "# Story（2/2）", True),
    ("arabic-indic-digits", "# Story 1", "# Story ٢", True),
    ("stripped", "# Story 1", "   # Story 2   ", True),
    ("digits-gone", "# Story 1", "# Story", False),
    ("digits-not-a-run", "# Story (1/2)", "# Story (/2)", False),
    ("extra-run", "# Story 1", "# Story 1 2", False),
    ("circled-digit-not-nd", "# Story 1 ①", "# Story 1 ②", False),
    ("superscript-not-nd", "# Story 1¹", "# Story 1²", False),
    ("other-words", "# Story A 1", "# Story B 2", False),
    ("section-level", "# Story 1", "## Story 2", False),
    ("two-lines", "# Story 1", "# Story 2\nby Example Reporter", False),
]


def _repeat_of(title: str) -> str:
    return title.translate(str.maketrans("1１", "9９"))


@pytest.mark.parametrize(
    ("title", "other", "removed"),
    [pytest.param(t, o, r, id=i) for i, t, o, r in _DIGIT_RUNS],
)
async def test_spec_addon_216_i7_a_repeat_is_equal_once_each_digit_run_is_one_zero(
    site, request, title, other, removed
):
    b1, b2 = text("Body one."), text("Body two.")
    repeat = _repeat_of(title)
    assert repeat != title
    run = await _two_pages(
        site,
        f"digits-{request.node.callspec.id}",
        _paras(DATE, title, b1, COPYRIGHT),
        _paras(repeat, other, b2, COPYRIGHT),
    )

    kept_on_two = [b2] if removed else [other, b2]
    assert_published(site, run, [DATE, title, b1, *kept_on_two], pages=2)


async def test_spec_addon_216_i7_only_page_ones_first_level_one_heading_is_the_title(
    site,
):
    b1, b2 = text("Body one."), text("Body two.")
    md1 = _paras(
        DATE,
        "## 第1章",
        "#### Section 1",
        "#NoSpace 1",
        "    # Indented code 1",
        "# Two lines 1\nsubtitle",
        "   # Real title 1",
        b1,
        "# Real title 7",
        "# Appendix 1",
        COPYRIGHT,
    )
    md2 = _paras(
        "# Real title 2",
        "## 第2章",
        "#### Section 2",
        "#NoSpace 2",
        "# Indented code 2",
        "# Two lines 2",
        "# Appendix 2",
        b2,
        COPYRIGHT,
    )
    run = await _two_pages(site, "first-level-one", md1, md2)

    assert_published(
        site,
        run,
        [
            DATE,
            "## 第1章",
            "#### Section 1",
            "#NoSpace 1",
            "    # Indented code 1",
            "# Two lines 1\nsubtitle",
            "   # Real title 1",
            b1,
            "# Real title 7",
            "# Appendix 1",
            "## 第2章",
            "#### Section 2",
            "#NoSpace 2",
            "# Indented code 2",
            "# Two lines 2",
            "# Appendix 2",
            b2,
        ],
        pages=2,
    )


async def test_spec_addon_216_i7_a_bare_hash_line_is_a_title_heading(site):
    b1, b2, b3 = text("Body one."), text("Body two."), text("Body three.")
    base = "https://bare-hash.example/articles/100"
    site.add(base, Page(_paras(DATE, "#", b1), links=("?page=2",)))
    site.add(base + "?page=2", Page(_paras("#", b2), links=("?page=3",)))
    site.add(base + "?page=3", Page(b3))

    run = await site.clip(base, timeout=20)

    assert_published(site, run, [DATE, "#", b1, b2, b3], pages=3)
