"""Acceptance tests for SPEC-ADDON-216: which links a clip follows, and when it stops."""
from __future__ import annotations

import asyncio
import logging

import pytest

from tests.clip_pages import (
    Page,
    Site,
    assert_published,
    same_url,
    stub_dns,
    text,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture()
def site(monkeypatch, knowledge_db):
    stub_dns(monkeypatch)
    return Site(monkeypatch, knowledge_db)


P1 = text("Page one body.")
P2 = text("Page two body.")
P3 = text("Page three body.")


def _host(name: str) -> str:
    return f"https://{name}.example"


# ---------------------------------------------------------------------------
# Step 4: the shapes a page-2 link may take
# ---------------------------------------------------------------------------

# (id, page 1 URL path, href on page 1, the page-2 URL that must be fetched)
_FOLLOWED = [
    ("query-added", "/articles/100", "/articles/100?page=2", "/articles/100?page=2"),
    ("query-relative", "/articles/100", "?page=2", "/articles/100?page=2"),
    (
        "query-added-to-existing",
        "/articles/100?read_more=1",
        "?read_more=1&page=2",
        "/articles/100?read_more=1&page=2",
    ),
    ("query-value-changed", "/a?page=1&id=7", "/a?id=7&page=2", "/a?id=7&page=2"),
    ("query-any-order", "/a?x=1&y=2", "/a?y=2&page=2&x=1", "/a?y=2&page=2&x=1"),
    ("query-base-trailing-slash", "/articles/100/", "/articles/100?p=2", "/articles/100?p=2"),
    ("query-fragment-removed", "/articles/100", "/articles/100?page=2#comments", "/articles/100?page=2"),
    ("segment-page2", "/articles/100", "/articles/100/page2", "/articles/100/page2"),
    ("segment-bare", "/articles/100", "/articles/100/2", "/articles/100/2"),
    ("segment-p2-slash", "/articles/100", "/articles/100/p2/", "/articles/100/p2/"),
    ("segment-html", "/articles/100", "/articles/100/2.html", "/articles/100/2.html"),
    ("segment-htm", "/articles/100", "/articles/100/page-2.htm", "/articles/100/page-2.htm"),
    ("segment-8-letters", "/articles/100", "/articles/100/abcdefgh2", "/articles/100/abcdefgh2"),
    ("segment-underscore", "/articles/100", "/articles/100/_2", "/articles/100/_2"),
    ("segment-base-trailing-slash", "/articles/100/", "/articles/100/2", "/articles/100/2"),
    ("segment-same-query", "/articles/100?id=5", "/articles/100/2?id=5", "/articles/100/2?id=5"),
    ("segment-empty-query", "/articles/100?id=5", "/articles/100/2", "/articles/100/2"),
    ("file-underscore", "/news/news041.html", "/news/news041_2.html", "/news/news041_2.html"),
    ("file-dash-p", "/news/news041.html", "news041-p2.html", "/news/news041-p2.html"),
    ("file-5-char-ext", "/news/story.shtml", "/news/story_2.shtml", "/news/story_2.shtml"),
    ("file-2-char-ext", "/news/story.md", "/news/story_p2.md", "/news/story_p2.md"),
    ("file-digit-ext", "/news/story.php5", "/news/story-2.php5", "/news/story-2.php5"),
]


@pytest.mark.parametrize(
    ("p1_path", "href", "p2_path"),
    [pytest.param(p, h, q, id=i) for i, p, h, q in _FOLLOWED],
)
async def test_spec_addon_216_page_two_of_each_shape_is_followed_and_joined(
    site, request, p1_path, href, p2_path
):
    h = _host("shape-" + request.node.callspec.id)
    site.add(h + p1_path, Page(P1, links=(href,)))
    site.add(h + p2_path, Page(P2))

    run = await site.clip(h + p1_path)

    assert run.fetched == [h + p1_path, h + p2_path]
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_216_link_rel_next_element_is_a_candidate(site):
    h = _host("link-rel-next")
    site.add(
        h + "/articles/100",
        Page(P1, head='<link rel="next" href="/articles/100?page=2">'),
    )
    site.add(h + "/articles/100?page=2", Page(P2))

    run = await site.clip(h + "/articles/100")

    assert run.fetched == [h + "/articles/100", h + "/articles/100?page=2"]
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_216_canonical_on_the_host_is_a_base(site):
    h = _host("canonical-base")
    site.add(
        h + "/amp/100",
        Page(
            P1,
            head=f'<link rel="canonical" href="{h}/articles/100">',
            links=("/articles/100?page=2",),
        ),
    )
    site.add(
        h + "/articles/100?page=2",
        Page(P2, links=("/articles/100?page=3",)),
    )
    site.add(h + "/articles/100?page=3", Page(P3))

    run = await site.clip(h + "/amp/100", timeout=20)

    assert run.fetched == [
        h + "/amp/100",
        h + "/articles/100?page=2",
        h + "/articles/100?page=3",
    ]
    assert_published(site, run, [P1, P2, P3], pages=3)


async def test_spec_addon_216_canonical_on_another_host_is_not_a_base(site):
    h = _host("canonical-offhost")
    head = '<link rel="canonical" href="https://mirror.example/articles/100">'
    site.add(
        h + "/amp/100",
        Page(
            P1,
            head=head,
            # Page 2 of the canonical only; then page 2 of the final URL.
            links=("/articles/100?page=2", "/amp/100?page=2"),
        ),
    )
    site.add(h + "/articles/100?page=2", Page(text("Wrong page.")))
    site.add(h + "/amp/100?page=2", Page(P2))

    run = await site.clip(h + "/amp/100")

    assert run.fetched == [h + "/amp/100", h + "/amp/100?page=2"]
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_216_only_the_first_canonical_is_a_base(site):
    h = _host("canonical-first")
    head = (
        f'<link rel="canonical" href="{h}/first/100">'
        f'<link rel="canonical" href="{h}/second/100">'
    )
    site.add(
        h + "/amp/100",
        Page(P1, head=head, links=("/second/100?page=2", "/first/100?page=2")),
    )
    site.add(h + "/second/100?page=2", Page(text("Wrong page.")))
    site.add(h + "/first/100?page=2", Page(P2))

    run = await site.clip(h + "/amp/100")

    assert run.fetched == [h + "/amp/100", h + "/first/100?page=2"]
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_216_page_one_redirect_makes_its_final_url_the_base(site):
    h = _host("final-base")
    site.add(
        h + "/s/abc",
        Page(P1, final=h + "/articles/100", links=("/articles/100?page=2",)),
    )
    site.add(h + "/articles/100?page=2", Page(P2))

    run = await site.clip(h + "/s/abc")

    assert run.fetched == [h + "/s/abc", h + "/articles/100?page=2"]
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_216_host_case_and_scheme_are_not_compared(site):
    h = _host("host-case")
    href = "http://HOST-CASE.example/articles/100?page=2"
    site.add(h + "/articles/100", Page(P1, links=(href,)))
    site.add("http://host-case.example/articles/100?page=2", Page(P2))

    run = await site.clip(h + "/articles/100")

    assert len(run.fetched) == 2
    assert same_url(run.fetched[1], href)
    assert run.fetched[1].lower().startswith("http://")
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_216_xml_declaration_does_not_hide_the_links(site):
    h = _host("xml-decl")
    site.add(
        h + "/articles/100",
        Page(P1, links=("/articles/100?page=2",), xml_declaration=True),
    )
    site.add(h + "/articles/100?page=2", Page(P2))

    run = await site.clip(h + "/articles/100")

    assert run.fetched == [h + "/articles/100", h + "/articles/100?page=2"]
    assert_published(site, run, [P1, P2], pages=2)


# Every decoy comes before the real page-2 link in document order, so a
# worker that took one for page 2 would fetch it instead. ``{host}`` is the
# test's own host name.
# (id, page 1 path, decoy HTML, real page-2 href)
_DECOYS = [
    (
        "query-base",
        "/articles/100",
        '<link rel="next" href="/articles/101">'
        '<link rel="alternate" href="/articles/100/2">'
        '<link rel="stylesheet" href="/articles/100/page2">',
        '<a name="top">anchor</a>'
        '<a href="">empty</a>'
        '<a href="mailto:desk@other.example">mail</a>'
        '<a href="javascript:void(0)">script</a>'
        '<a href="#top">fragment only</a>'
        '<a rel="next" href="/articles/101">next</a>'
        '<a href="https://other.example/articles/100?page=2">off host</a>'
        '<a href="https://www.{host}/articles/100?page=2">subdomain</a>'
        '<a href="/articles/100?page=3">page three</a>'
        '<a href="/articles/100?page=1">page one</a>'
        '<a href="/articles/100?page=02">leading zero</a>'
        '<a href="/articles/100?page=2&amp;x=1">two pairs added</a>'
        '<a href="/articles/101?page=2">other path</a>'
        '<a href="/articles/1002">longer path</a>',
        "/articles/100?page=2",
    ),
    (
        "two-values-changed",
        "/a?a=1&b=1",
        "",
        '<a href="/a?a=2&amp;b=2">two values changed</a>',
        "/a?a=1&b=2",
    ),
    (
        "query-pair-renamed",
        "/a?a=1&b=1",
        "",
        '<a href="/a?a=1&amp;c=2">one pair renamed</a>',
        "/a?a=1&b=2",
    ),
    (
        "segment-base",
        "/articles/100",
        "",
        '<a href="/articles/100/paginatio2">nine letters</a>'
        '<a href="/articles/100/page/2">two levels</a>'
        '<a href="/articles/100/2.php">php</a>'
        '<a href="/articles/100/2?ref=x">other query</a>'
        '<a href="/articles/100/v1-2">digit in prefix</a>'
        '<a href="/articles/100/2x">trailing letter</a>'
        '<a href="/articles/100_2">no extension to insert before</a>',
        "/articles/100/2",
    ),
    (
        "file-base",
        "/news/news041.html",
        "",
        '<a href="/news/news041_02.html">leading zero</a>'
        '<a href="/news/news041__2.html">two separators</a>'
        '<a href="/news/news041_x2.html">other letter</a>'
        '<a href="/news/news041_2.php">other extension</a>'
        '<a href="/news/news0412.html">no separator</a>',
        "/news/news041_2.html",
    ),
    (
        "six-char-extension",
        "/news/story.abcdef",
        "",
        '<a href="/news/story_2.abcdef">six-character extension</a>',
        "/news/story.abcdef/2",
    ),
]


@pytest.mark.parametrize(
    ("p1_path", "head", "decoys", "good"),
    [pytest.param(p, hd, d, g, id=i) for i, p, hd, d, g in _DECOYS],
)
async def test_spec_addon_216_i2_a_link_of_another_shape_is_never_fetched(
    site, request, p1_path, head, decoys, good
):
    name = "decoy-" + request.node.callspec.id
    h = _host(name)
    site.add(
        h + p1_path,
        Page(
            P1,
            head=head,
            body_html=decoys.replace("{host}", f"{name}.example"),
            links=(good,),
        ),
    )
    site.add(h + good, Page(P2))

    run = await site.clip(h + p1_path)

    assert run.fetched == [h + p1_path, h + good]
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_216_a_link_whose_words_say_next_is_not_followed(site):
    h = _host("words")
    site.add(
        h + "/articles/100",
        Page(
            P1,
            body_html=(
                '<a class="next" id="next" rel="next" href="/articles/200">次へ</a>'
                '<a href="/articles/300">次のページ »</a>'
            ),
            links=("/articles/100/2",),
        ),
    )
    site.add(h + "/articles/100/2", Page(P2))

    run = await site.clip(h + "/articles/100")

    assert run.fetched == [h + "/articles/100", h + "/articles/100/2"]


async def test_spec_addon_216_a_candidate_over_2048_bytes_is_not_followed(site):
    h = _host("long-url")
    base_path = "/articles/100?q="
    p1_path = base_path + "x" * (2048 - len(h + base_path))
    assert len((h + p1_path).encode("utf-8")) == 2048
    too_long = p1_path + "&page=2"
    site.add(h + p1_path, Page(P1, links=(too_long, "/articles/100/2")))
    site.add(h + too_long, Page(text("Wrong page.")))
    site.add(h + "/articles/100/2", Page(P2))

    run = await site.clip(h + p1_path)

    assert run.fetched == [h + p1_path, h + "/articles/100/2"]


async def test_spec_addon_216_a_candidate_of_exactly_2048_bytes_is_followed(site):
    h = _host("edge-url")
    base_path = "/articles/100?q="
    p1_path = base_path + "x" * (2048 - len(h + base_path) - len("&page=2"))
    p2_path = p1_path + "&page=2"
    assert len((h + p2_path).encode("utf-8")) == 2048
    site.add(h + p1_path, Page(P1, links=(p2_path,)))
    site.add(h + p2_path, Page(P2))

    run = await site.clip(h + p1_path)

    assert run.fetched == [h + p1_path, h + p2_path]


# ---------------------------------------------------------------------------
# Step 3: the registry extractors and an oversized page 1 follow nothing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("job_url", "final", "href"),
    [
        pytest.param(
            "https://x.com/i/status/2131308011285061721",
            None,
            "https://x.com/i/status/2131308011285061721?page=2",
            id="x-job-url",
        ),
        pytest.param(
            "https://zenn.dev/user/articles/abc123",
            None,
            "https://zenn.dev/user/articles/abc123?page=2",
            id="zenn-job-url",
        ),
        pytest.param(
            "https://short-link.example/s/1",
            "https://zenn.dev/user/articles/abc123",
            "https://zenn.dev/user/articles/abc123?page=2",
            id="zenn-final-url",
        ),
    ],
)
async def test_spec_addon_216_i1_a_registry_extractor_url_follows_nothing(
    site, job_url, final, href
):
    generic = "https://generic-registry-control.example/articles/100"
    site.add(generic, Page(P1, links=("?page=2",)))
    site.add(generic + "?page=2", Page(P2))
    site.add(job_url, Page(P1, links=(href,), final=final))
    site.add(href, Page(P2))

    control = await site.clip(generic)
    assert control.fetched == [generic, generic + "?page=2"]

    run = await site.clip(job_url)

    assert run.fetched == [job_url]
    assert_published(site, run, [P1], pages=None)


async def test_spec_addon_216_i1_page_one_over_the_size_limit_with_a_note_follows_nothing(
    site,
):
    import app.config as config

    limit = config.CLIP_MAX_BODY_BYTES
    room = limit - 2 - _longest_note()
    h = _host("big-page-one")

    at_limit = text("Page one at the limit.", room)
    site.add(h + "/fits", Page(at_limit, links=("/fits?page=2",)))
    site.add(h + "/fits?page=2", Page(P2))
    fits = await site.clip(h + "/fits")
    assert fits.fetched == [h + "/fits", h + "/fits?page=2"]

    over = text("Page one over the limit.", room + 1)
    site.add(h + "/over", Page(over, links=("/over?page=2",)))
    site.add(h + "/over?page=2", Page(P2))

    run = await site.clip(h + "/over")

    assert run.fetched == [h + "/over"]
    assert_published(site, run, [over], pages=None)


def _longest_note() -> int:
    from tests.clip_pages import longest_note_bytes

    return longest_note_bytes()


# ---------------------------------------------------------------------------
# Steps 4 and 6: the walk, and the stops that end a clip complete
# ---------------------------------------------------------------------------


async def test_spec_addon_216_page_three_may_have_another_shape_than_page_two(site):
    h = _host("mixed-shapes")
    site.add(h + "/articles/100", Page(P1, links=("?page=2",)))
    site.add(h + "/articles/100?page=2", Page(P2, links=("/articles/100/3",)))
    site.add(h + "/articles/100/3", Page(P3))

    run = await site.clip(h + "/articles/100", timeout=20)

    assert run.fetched == [
        h + "/articles/100",
        h + "/articles/100?page=2",
        h + "/articles/100/3",
    ]
    assert_published(site, run, [P1, P2, P3], pages=3)


async def test_spec_addon_216_later_links_are_shaped_against_page_one_not_page_two(site):
    h = _host("page-one-bases")
    site.add(h + "/articles/100", Page(P1, links=("/articles/100/2",)))
    site.add(h + "/articles/100/2", Page(P2, links=("/articles/100/2/3", "/articles/100/2?page=3")))
    site.add(h + "/articles/100/2/3", Page(text("Wrong page three.")))
    site.add(h + "/articles/100/2?page=3", Page(text("Wrong page three again.")))

    run = await site.clip(h + "/articles/100", timeout=20)

    assert run.fetched == [h + "/articles/100", h + "/articles/100/2"]
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_216_the_first_page_two_in_document_order_is_followed(site):
    h = _host("doc-order")
    site.add(
        h + "/articles/100",
        Page(
            P1,
            head='<link rel="next" href="/articles/100?page=2">',
            links=("/articles/100/2",),
        ),
    )
    site.add(h + "/articles/100?page=2", Page(P2))
    site.add(h + "/articles/100/2", Page(text("Second link.")))

    run = await site.clip(h + "/articles/100")

    assert run.fetched == [h + "/articles/100", h + "/articles/100?page=2"]


async def test_spec_addon_216_a_pager_without_the_next_page_ends_the_article_complete(site):
    h = _host("pager")
    p1 = h + "/articles/100"
    site.add(p1, Page(P1, links=("?page=2", "?page=3", "?page=4")))
    site.add(
        p1 + "?page=2",
        Page(P2, links=(p1, "?page=1", "?page=2", "?page=4")),
    )
    site.add(p1 + "?page=4", Page(text("Last page of the pager.")))

    run = await site.clip(p1, timeout=20)

    assert run.fetched == [p1, p1 + "?page=2"]
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_216_i10_clipped_page_three_linking_to_page_two_holds_itself_alone(
    site,
):
    h = _host("repeat-of-job-url")
    canonical = f'<link rel="canonical" href="{h}/articles/100">'
    job = h + "/articles/100?page=3"
    site.add(job, Page(P1, head=canonical, links=("/articles/100?page=2",)))
    site.add(
        h + "/articles/100?page=2",
        Page(P2, links=("/articles/100/?page=3",)),
    )

    run = await site.clip(job, timeout=20)

    assert run.fetched == [job]
    assert_published(site, run, [P1], pages=None)


@pytest.mark.parametrize(
    ("job_path", "p1_final_path", "p2_path", "p3_href"),
    [
        pytest.param(
            "/articles/100?page=3",
            "/articles/100",
            "/articles/100?page=2",
            "/articles/100/?page=3",
            id="query",
        ),
        pytest.param(
            "/articles/100/3",
            "/articles/100",
            "/articles/100/2",
            "/articles/100/3/",
            id="segment",
        ),
    ],
)
async def test_spec_addon_216_i10_page_k_already_handed_over_ends_the_article_complete(
    site, request, job_path, p1_final_path, p2_path, p3_href
):
    # The job's URL was handed to fetch_html and redirected; page 3 is that
    # handed URL (not its final URL), written with a trailing slash.
    h = _host("handed-over-" + request.node.callspec.id)
    job = h + job_path
    site.add(job, Page(P1, final=h + p1_final_path, links=(p2_path,)))
    site.add(h + p2_path, Page(P2, links=(p3_href,)))
    site.add(h + p3_href, Page(P3))

    run = await site.clip(job, timeout=20)

    assert run.fetched == [job, h + p2_path]
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_216_i10_a_job_redirected_to_page_two_linking_to_itself_holds_it_alone(
    site,
):
    h = _host("redirect-to-page-two")
    canonical = f'<link rel="canonical" href="{h}/articles/100">'
    page_two = h + "/articles/100?page=2"
    site.add(
        h + "/s/abc",
        Page(P2, final=page_two, head=canonical, links=("/articles/100?page=2",)),
    )
    site.add(page_two, Page(P2, head=canonical, links=("/articles/100?page=2",)))

    run = await site.clip(h + "/s/abc")

    assert run.fetched == [h + "/s/abc"]
    assert_published(site, run, [P2], pages=None)


async def test_spec_addon_216_i10_a_job_redirected_to_page_three_holds_it_alone(site):
    h = _host("final-is-page-three")
    canonical = f'<link rel="canonical" href="{h}/articles/100">'
    page_three = h + "/articles/100?page=3"
    site.add(
        h + "/s/abc",
        Page(P1, final=page_three, head=canonical, links=("?page=2",)),
    )
    site.add(
        h + "/articles/100?page=2",
        Page(P2, head=canonical, links=("?page=1", "?page=3")),
    )
    site.add(page_three, Page(P3, head=canonical))

    run = await site.clip(h + "/s/abc", timeout=20)

    assert run.fetched == [h + "/s/abc"]
    assert_published(site, run, [P1], pages=None)


async def test_spec_addon_216_i10_page_k_equal_to_page_ones_final_url_ends_complete(site):
    # Page 1's final URL is page 3 of the canonical under the pair ``p``, but
    # its page-2 link adds ``page``, so page 1 is not a later page.
    h = _host("final-is-page-three-of-p")
    canonical = f'<link rel="canonical" href="{h}/articles/100">'
    final = h + "/articles/100?p=3"
    site.add(
        h + "/s/abc",
        Page(P1, final=final, head=canonical, links=("/articles/100?page=2",)),
    )
    site.add(
        h + "/articles/100?page=2",
        Page(P2, head=canonical, links=("/articles/100/?p=3",)),
    )
    site.add(h + "/articles/100/?p=3", Page(P3, head=canonical))

    run = await site.clip(h + "/s/abc", timeout=20)

    assert run.fetched == [h + "/s/abc", h + "/articles/100?page=2"]
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_216_i10_page_k_equal_to_a_later_pages_final_url_ends_complete(
    site,
):
    h = _host("page-two-final")
    base = h + "/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2, final=base + "?page=3", links=("?page=3",)))
    site.add(base + "?page=3", Page(P3))

    run = await site.clip(base, timeout=20)

    assert run.fetched == [base, base + "?page=2"]
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_216_clipping_page_two_holds_that_page_alone(site):
    h = _host("from-page-two")
    canonical = f'<link rel="canonical" href="{h}/articles/100">'
    links = ("/articles/100?page=2", "/articles/100?page=3")
    site.add(h + "/articles/100", Page(P1, head=canonical, links=links))
    site.add(h + "/articles/100?page=2", Page(P2, head=canonical, links=links))
    site.add(h + "/articles/100?page=3", Page(P3, head=canonical))

    control = await site.clip(h + "/articles/100", timeout=25)
    assert control.fetched[:2] == [h + "/articles/100", h + "/articles/100?page=2"]

    run = await site.clip(h + "/articles/100?page=2")

    assert run.fetched == [h + "/articles/100?page=2"]
    assert_published(site, run, [P2], pages=None)


async def test_spec_addon_216_i3_at_most_ten_pages_are_fetched(site):
    h = _host("ten-pages")
    base = h + "/articles/100"
    bodies = [text(f"Body of page {k}.") for k in range(1, 12)]
    site.add(base, Page(bodies[0], links=("?page=2",)))
    for k in range(2, 12):
        site.add(f"{base}?page={k}", Page(bodies[k - 1], links=(f"?page={k + 1}",)))

    run = await site.clip(base, timeout=40)

    assert run.fetched == [base] + [f"{base}?page={k}" for k in range(2, 11)]
    assert_published(site, run, bodies[:10], pages=10, missing=f"{base}?page=11")


async def test_spec_addon_216_i3_no_fetch_after_the_follow_deadline(site, monkeypatch):
    monkeypatch.setattr("app.config.CLIP_FOLLOW_DEADLINE_SEC", 3, raising=False)
    h = _host("deadline")
    base = h + "/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2, links=("?page=3",)))
    site.add(base + "?page=3", Page(P3))

    run = await site.clip(base, timeout=20)

    assert run.fetched == [base, base + "?page=2"]
    assert_published(site, run, [P1, P2], pages=2, missing=base + "?page=3")


# ---------------------------------------------------------------------------
# Step 5: spacing and the host lock
# ---------------------------------------------------------------------------


async def test_spec_addon_216_i4_later_pages_are_fetched_two_seconds_apart(site):
    h = _host("spacing")
    base = h + "/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2, links=("?page=3",)))
    site.add(base + "?page=3", Page(P3))

    run = await site.clip(base, timeout=20)

    assert len(run.fetch_times) == 3
    gaps = [b - a for a, b in zip(run.fetch_times, run.fetch_times[1:])]
    assert all(g >= 1.99 for g in gaps), gaps


async def test_spec_addon_216_i4_another_clip_of_the_host_waits_for_the_whole_chain(site):
    h = _host("host-lock")
    base = h + "/articles/100"
    other = h + "/articles/200"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2, links=("?page=3",)))
    site.add(base + "?page=3", Page(P3))
    site.add(other, Page(text("Another article.")))

    first = site.insert_job(base)
    second = site.insert_job(other)
    w = site.worker()
    await w.enqueue(first)
    w.start()
    try:
        for _ in range(100):
            if site.fetched:
                break
            await asyncio.sleep(0.02)
        await w.enqueue(second)
        await site.wait_done([first, second], timeout=25)
    finally:
        await w.stop()

    assert site.fetched == [base, base + "?page=2", base + "?page=3", other]
    times = site.fetch_times
    assert all(b - a >= 1.99 for a, b in zip(times, times[1:])), times


async def test_spec_addon_216_i4_spacing_and_lock_are_the_job_hosts_when_page_one_moves(
    site,
):
    job_host = _host("job-host-short")
    page_host = _host("job-host-article")
    job = job_host + "/s/1"
    base = page_host + "/articles/100"
    other = job_host + "/s/2"
    site.add(job, Page(P1, final=base, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2, links=("?page=3",)))
    site.add(base + "?page=3", Page(P3))
    site.add(other, Page(text("Another article.")))
    await site.calibrate()

    first = site.insert_job(job)
    second = site.insert_job(other)
    w = site.worker()
    await w.enqueue(first)
    w.start()
    try:
        for _ in range(100):
            if site.fetched:
                break
            await asyncio.sleep(0.02)
        await w.enqueue(second)
        await site.wait_done([first, second], timeout=25)
    finally:
        await w.stop()

    assert site.fetched == [job, base + "?page=2", base + "?page=3", other]
    times = site.fetch_times
    assert all(b - a >= 1.99 for a, b in zip(times, times[1:])), times
    assert_published(site, site.run_of(first), [P1, P2, P3], pages=3)


# ---------------------------------------------------------------------------
# Reading candidates that cannot be parsed
# ---------------------------------------------------------------------------


async def test_spec_addon_216_a_page_whose_links_cannot_be_read_ends_the_walk(
    site, caplog
):
    caplog.set_level(logging.INFO)
    h = _host("unreadable")
    base = h + "/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    # A document lxml refuses outright: nothing but a comment.
    site.add(base + "?page=2", Page(P2, raw_html="{marker}"))

    run = await site.clip(base)

    assert run.fetched == [base, base + "?page=2"]
    assert_published(site, run, [P1, P2], pages=2)
    assert any(
        r.levelno >= logging.WARNING and base + "?page=2" in r.getMessage()
        for r in caplog.records
    )


# ---------------------------------------------------------------------------
# Step 6: a clipped page that is itself a later page of its article
# ---------------------------------------------------------------------------

# (id, job path, canonical path or None, page-2 href on the clipped page)
_LATER_PAGES = [
    ("query-changed-no-canonical", "/a?page=3", None, "/a?page=2"),
    ("query-added-to-canonical", "/a?page=2&utm_source=x", "/a", "/a?page=2"),
    ("query-two-digits", "/a?page=10", None, "/a?page=2"),
    ("segment-page-three", "/articles/9/3", "/articles/9", "/articles/9/2"),
    ("segment-page-three-query-link", "/articles/9/3", "/articles/9", "/articles/9?page=2"),
    ("segment-own-path-tracked", "/articles/9/2?utm_source=x", "/articles/9", "/articles/9/2"),
    ("segment-two-digits", "/articles/9/10", "/articles/9", "/articles/9/2"),
    ("segment-trailing-slashes", "/articles/9/3/", "/articles/9/", "/articles/9/2/"),
    ("segment-trailing-slash-on-page", "/articles/9/3/", "/articles/9", "/articles/9/2"),
    ("segment-canonical-query-ignored", "/articles/9/3", "/articles/9?ref=feed", "/articles/9/2"),
    ("file-name", "/n/x_3.html", "/n/x.html", "/n/x_2.html"),
    (
        "percent-escape-case",
        "/articles/%E6%97%A5/3",
        "/articles/%e6%97%a5",
        "/articles/%e6%97%a5/2",
    ),
    ("percent-escape-vs-raw", "/articles/%E6%97%A5/3", "/articles/日", "/articles/日/2"),
]


@pytest.mark.parametrize(
    ("job_path", "canonical_path", "href"),
    [pytest.param(j, c, h, id=i) for i, j, c, h in _LATER_PAGES],
)
async def test_spec_addon_216_i10_a_clipped_later_page_follows_nothing(
    site, request, job_path, canonical_path, href
):
    h = _host("later-" + request.node.callspec.id)
    head = (
        f'<link rel="canonical" href="{h}{canonical_path}">' if canonical_path else ""
    )
    site.add(h + job_path, Page(P1, head=head, links=(href,)))
    site.add(h + href, Page(P2, head=head))

    run = await site.clip(h + job_path)

    assert run.fetched == [h + job_path]
    assert_published(site, run, [P1], pages=None)


# (id, job path, canonical path or None, page-2 href on page 1)
_NOT_LATER_PAGES = [
    ("other-name-has-a-number", "/a?id=12345", None, "/a?id=12345&page=2"),
    ("page-one", "/a?page=1", None, "/a?page=2"),
    ("read-more-page-added", "/a?read_more=1", None, "/a?read_more=1&page=2"),
    ("read-more-value-changed", "/a?read_more=1", None, "/a?read_more=2"),
    ("not-an-integer", "/a?page=2a", None, "/a?page=2"),
    ("tracking-canonical-own-path", "/a?utm_source=x", "/a", "/a?page=2"),
    ("tracking-segment", "/articles/9?utm_source=x", "/articles/9", "/articles/9/2"),
    ("amp-path", "/amp/articles/9", "/articles/9", "/articles/9/2"),
    ("smartphone-path", "/sp/articles/9", "/articles/9", "/articles/9/2"),
    ("amp-path-query", "/amp/articles/9", "/articles/9", "/articles/9?page=2"),
    ("segment-page-one", "/articles/9/1", "/articles/9", "/articles/9/2"),
    (
        "percent-escape-case-same-page",
        "/articles/%E6%97%A5",
        "/articles/%e6%97%a5",
        "/articles/%e6%97%a5/2",
    ),
]


@pytest.mark.parametrize(
    ("job_path", "canonical_path", "href"),
    [pytest.param(j, c, h, id=i) for i, j, c, h in _NOT_LATER_PAGES],
)
async def test_spec_addon_216_i1b_a_clipped_page_that_is_not_a_later_page_follows_page_two(
    site, request, job_path, canonical_path, href
):
    h = _host("not-later-" + request.node.callspec.id)
    head = (
        f'<link rel="canonical" href="{h}{canonical_path}">' if canonical_path else ""
    )
    site.add(h + job_path, Page(P1, head=head, links=(href,)))
    site.add(h + href, Page(P2, head=head))

    run = await site.clip(h + job_path)

    assert run.fetched == [h + job_path, h + href]
    assert_published(site, run, [P1, P2], pages=2)


# ---------------------------------------------------------------------------
# Step 6: a URL that was handed to fetch_html and redirected
# ---------------------------------------------------------------------------


async def test_spec_addon_216_i10_page_two_equal_to_the_redirected_job_url_is_not_fetched(
    site,
):
    h = _host("handed-page-two")
    job = h + "/articles/100?page=2"
    site.add(job, Page(P1, final=h + "/articles/100", links=("?page=2",)))

    run = await site.clip(job)

    assert run.fetched == [job]
    assert_published(site, run, [P1], pages=None)


async def test_spec_addon_217_i10_a_redirect_back_to_the_redirected_job_url_is_missing(
    site,
):
    h = _host("back-to-job-url")
    job = h + "/s/1"
    site.add(job, Page(P1, final=h + "/articles/100", links=("/articles/100?page=2",)))
    site.add(h + "/articles/100?page=2", Page(P2, final=h + "/s/1/"))

    run = await site.clip(job)

    assert run.fetched == [job, h + "/articles/100?page=2"]
    assert_published(site, run, [P1], pages=1, missing=h + "/articles/100?page=2")


async def test_spec_addon_217_i10_a_redirect_back_to_a_redirected_page_twos_url_is_missing(
    site,
):
    base = _host("back-to-page-two-url") + "/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(
        base + "?page=2",
        Page(P2, final=base + "?page=2&from=r", links=("?page=3",)),
    )
    site.add(base + "?page=3", Page(P3, final=base + "?page=2"))

    run = await site.clip(base, timeout=20)

    assert run.fetched == [base, base + "?page=2", base + "?page=3"]
    assert_published(site, run, [P1, P2], pages=2, missing=base + "?page=3")
