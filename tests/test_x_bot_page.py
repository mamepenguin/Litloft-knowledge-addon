"""SPEC-ADDON-223 and SPEC-ADDON-225: what a Web Clip of an X post writes, and when it fails instead.

Every test runs the real worker, extractor and publisher against fixtures
measured on 2026-12-21 (``tests/x_pages.py`` says which pages are synthetic).
The expected Markdown is written by hand against what each page says; bodies
are compared after rendering with the preview's configuration, so an escape
choice that renders the same is not pinned.
"""
from __future__ import annotations

import logging
import re
from urllib.parse import quote

import pytest

from tests.x_pages import (
    AMP_REPLY,
    AMP_TEXT,
    ARTICLE,
    EMPTY_BODY,
    GENERIC_MARK,
    LONG,
    ONE,
    ONE_IMAGE,
    REAL_EXTRACT_ARTICLE,
    REPLY,
    TITLES,
    TWITTERBOT,
    TWO,
    TWO_IMAGES,
    X_OWN_WORDS,
    XSite,
    clipped,
    drop_field,
    drop_router,
    edit_router,
    failed_events,
    fixture,
    get_image_url,
    golden,
    image_lines,
    js,
    links,
    media_url,
    photo_page,
    ready_events,
    render,
    set_description,
    set_field,
    set_flag,
    set_image_url,
    set_screen_name,
    set_text,
    split_images,
    visible,
    with_entry_before,
    with_furniture,
    with_own_entry_twice,
    with_router_of,
)

@pytest.fixture()
def site(monkeypatch, knowledge_db):
    return XSite(monkeypatch, knowledge_db)


def _assert_only_http_urls(markdown: str) -> None:
    for href, _ in links(markdown):
        assert href.startswith(("https://", "http://")), href


def _assert_no_x_own_text(markdown: str) -> None:
    for word in X_OWN_WORDS:
        assert word not in markdown, word
    for fragment in ("$R[", "focalTweetId", "__typename", "function", "{\""):
        assert fragment not in markdown, fragment


# ---------------------------------------------------------------------------
# The measured posts, as their goldens
# ---------------------------------------------------------------------------

_POSTS = [
    pytest.param(ONE, "x_one.md", "ONE", id="one-photo"),
    pytest.param(TWO, "x_two.md", None, id="two-photos"),
    pytest.param(LONG, "x_bot_long.md", None, id="long-post-two-photos"),
    pytest.param(REPLY, "x_reply.md", "REPLY", id="reply"),
    pytest.param(AMP_TEXT, "x_bot_amp_text.md", "AMP_TEXT", id="amp-in-text-card-link-kept"),
    pytest.param(AMP_REPLY, "x_bot_amp_reply.md", "AMP_REPLY", id="amp-in-author-name"),
]


@pytest.mark.parametrize("post, golden_name, title_key", _POSTS)
async def test_spec_addon_223_i2_i4_i7_post_is_clipped_as_its_golden(
    site, post, golden_name, title_key
):
    url = site.serve_post(post)

    run = await site.clip(url)

    md = clipped(run)
    assert render(md) == render(golden(golden_name))
    _assert_no_x_own_text(md)
    _assert_only_http_urls(md)  # I10
    assert GENERIC_MARK not in md
    # The frontmatter is the one every clip has.
    assert run.metadata["url"] == url
    assert set(run.metadata) == {"url", "origin", "created"}
    if title_key:
        assert [e["title"] for e in ready_events(run)] == [TITLES[title_key]]


@pytest.mark.parametrize(
    "post, expected_images",
    [
        pytest.param(ONE, [ONE_IMAGE], id="one-photo"),
        pytest.param(TWO, TWO_IMAGES, id="two-photos"),
    ],
)
async def test_spec_addon_223_i4_images_are_adjacent_lines_after_one_blank_line(
    site, post, expected_images
):
    url = site.serve_post(post)

    md = clipped(await site.clip(url))

    text, images = split_images(md)
    assert images == expected_images
    assert md.endswith("\n\n" + "\n".join(f"![]({u})" for u in expected_images))
    assert text and not text.endswith("\n\n\n")


async def test_spec_addon_223_i4_every_post_text_stays_above_its_images(site):
    url = site.serve_post(TWO)

    md = clipped(await site.clip(url))

    assert md.startswith("今季2回頼んだ、ふるさと納税返礼品！")
    assert "https://t.co" not in md and "<https://t.co" not in md


async def test_spec_addon_223_title_is_the_entrys_author_not_the_page_titles(site):
    # SYNTHETIC: the entry's author fields are rewritten; <title> still names
    # the original author.
    html = set_field(REPLY.status_page, "authorName", js("別名の作者"))
    html = set_screen_name(html, "another_name")
    url = "https://x.com/i/status/" + REPLY.post_id
    site.serve(url, with_furniture(html))

    run = await site.clip(url)

    assert [e["title"] for e in ready_events(run)] == ["別名の作者 (@another_name) on X"]


# ---------------------------------------------------------------------------
# The post of the URL, never another entry
# ---------------------------------------------------------------------------


def _two_entries_a():
    # SYNTHETIC: the reply's entry comes first, the one-photo post's second.
    return with_entry_before(ONE.status_page, REPLY.status_page, 1000)


def _two_entries_b():
    # SYNTHETIC: the one-photo post's entry comes first, the reply's second.
    return with_entry_before(REPLY.status_page, ONE.status_page, 2000)


@pytest.mark.parametrize(
    "page, post, golden_name, title_key",
    [
        pytest.param(_two_entries_a, ONE, "x_one.md", "ONE", id="own-entry-second-one"),
        pytest.param(_two_entries_a, REPLY, "x_reply.md", "REPLY", id="own-entry-first-reply"),
        pytest.param(_two_entries_b, ONE, "x_one.md", "ONE", id="own-entry-first-one"),
        pytest.param(_two_entries_b, REPLY, "x_reply.md", "REPLY", id="own-entry-second-reply"),
    ],
)
async def test_spec_addon_223_i3_the_entry_of_the_urls_id_is_clipped(
    site, page, post, golden_name, title_key
):
    html = page()
    assert ONE.post_id in html and REPLY.post_id in html
    url = post.url
    site.serve(url, with_furniture(html))
    for n, photo in enumerate(post.photo_pages, start=2):
        site.serve(post.photo_url(n), photo)

    run = await site.clip(url)

    md = clipped(run)
    assert render(md) == render(golden(golden_name))
    assert [e["title"] for e in ready_events(run)] == [TITLES[title_key]]
    # Neither another entry's text nor the author's bio is used.
    assert "簡単激うまレシピ" not in md
    other = REPLY if post is ONE else ONE
    assert ("Delicious sashimi" in md) == (post is REPLY)
    assert ("飲み友に" in md) == (post is ONE)
    assert other.post_id not in md


async def test_spec_addon_223_i3_with_two_entries_of_the_same_id_the_first_is_used(site):
    # SYNTHETIC: a copy of the post's entry with another text, placed first.
    html = with_own_entry_twice(ONE.status_page, "FIRST ENTRY TEXT")
    url = site.serve_post(ONE)
    site.serve(url, with_furniture(html))

    md = clipped(await site.clip(url))

    assert split_images(md)[0] == "FIRST ENTRY TEXT"


async def test_spec_addon_223_i3_a_post_page_under_another_id_is_not_clipped(site):
    # The one-photo post's page, fetched for a URL naming another post.
    url = "https://x.com/mtmtharb/status/2131308011285061721"
    site.serve(url, with_furniture(ONE.status_page))
    site.serve(ONE.photo_url(2), ONE.photo_pages[0])

    run = await site.clip(url)

    _assert_failed_without_a_post(site, run, [url])


# ---------------------------------------------------------------------------
# The earlier format, and a page with both
#
# The measured 205 fixtures carry the stream AND the GraphQL results. A page
# whose results carry the post is read by the 205 reader and costs no photo
# request; the stream is read only when no results document carries the post.
# ---------------------------------------------------------------------------

_EARLIER = [
    pytest.param("x_one.html", ONE.url, "x_one.md", TITLES["ONE"], id="one"),
    pytest.param("x_two.html", TWO.url, "x_two.md", TITLES["ONE"], id="two-photos"),
    pytest.param("x_long.html", LONG.url, "x_long.md", TITLES["ONE"], id="long-note-text"),
    pytest.param(
        "x_reply.html",
        "https://x.com/i/status/" + REPLY.post_id,
        "x_reply.md",
        "Auskyn⛩️ (@auskyn) on X",
        id="reply",
    ),
]


@pytest.mark.parametrize("name, url, golden_name, title", _EARLIER)
async def test_spec_addon_223_i9_a_measured_205_page_reads_as_before_without_a_photo_request(
    site, name, url, golden_name, title
):
    # The unmodified 205 fixture carries the stream and the results.
    page = fixture(name)
    assert "$_TSR.router=" in page and "__typename" in page
    site.serve(url, with_furniture(page))

    run = await site.clip(url)

    assert site.fetched == [url]
    assert site.user_agents == [TWITTERBOT]
    assert render(clipped(run)) == render(golden(golden_name))
    assert [e["title"] for e in ready_events(run)] == [title]


@pytest.mark.parametrize("name, url, golden_name, title", _EARLIER)
async def test_spec_addon_223_i9_a_page_with_results_and_no_stream_reads_as_before(
    site, name, url, golden_name, title
):
    # SYNTHETIC: the measured 205 page with its stream removed.
    page = drop_router(fixture(name))
    assert "$_TSR.router=" not in page and "__typename" in page
    site.serve(url, with_furniture(page))

    run = await site.clip(url)

    assert site.fetched == [url]
    assert site.user_agents == [TWITTERBOT]
    assert render(clipped(run)) == render(golden(golden_name))
    assert [e["title"] for e in ready_events(run)] == [title]


@pytest.mark.parametrize("stream", [True, False], ids=["with-stream", "no-stream"])
async def test_spec_addon_223_i9_an_article_in_the_results_keeps_the_generic_body(site, stream):
    page = fixture("x_article.html")
    if not stream:
        page = drop_router(page)  # SYNTHETIC
    page = with_furniture(page)
    url = ARTICLE.url
    site.serve(url, page)

    run = await site.clip(url)

    assert site.user_agents == [TWITTERBOT]
    assert site.fetched == [url]
    generic = REAL_EXTRACT_ARTICLE(page, "https://example.com/someone/status/" + ARTICLE.post_id)
    assert generic.markdown.strip()
    assert clipped(run) == generic.markdown.strip()
    assert GENERIC_MARK in clipped(run)


async def test_spec_addon_223_i9_an_article_copy_in_the_results_wins_over_a_readable_stream(site):
    # SYNTHETIC: the measured 205 article page whose stream is made readable
    # (hasArticle false). The results still carry the article copy of the post.
    page = set_flag(fixture("x_article.html"), "hasArticle", False)
    assert "$_TSR.router=" in page and "__typename" in page
    page = with_furniture(page)
    url = ARTICLE.url
    site.serve(url, page)

    run = await site.clip(url)

    assert site.fetched == [url]
    assert site.user_agents == [TWITTERBOT]
    generic = REAL_EXTRACT_ARTICLE(page, "https://example.com/someone/status/" + ARTICLE.post_id)
    assert generic.markdown.strip()
    assert clipped(run) == generic.markdown.strip()
    assert GENERIC_MARK in clipped(run)


async def test_spec_addon_223_i9_a_post_not_found_in_the_results_keeps_the_generic_body(site):
    # SYNTHETIC: the 205 page with its stream removed, fetched for another id.
    page = with_furniture(drop_router(fixture("x_one.html")))
    url = "https://x.com/mtmtharb/status/1234567890"
    site.serve(url, page)

    run = await site.clip(url)

    assert site.user_agents == [TWITTERBOT]
    generic = REAL_EXTRACT_ARTICLE(page, "https://example.com/someone/status/1234567890")
    assert clipped(run) == generic.markdown.strip()
    assert GENERIC_MARK in clipped(run)


async def test_spec_addon_223_i9_results_that_carry_the_post_win_over_the_stream(site):
    # SYNTHETIC: the measured 205 page carries both; its stream's text is
    # rewritten so that the two sources can be told apart.
    html = set_text(fixture("x_one.html"), "STREAM TEXT")
    html = set_description(html, "STREAM TEXT")
    assert "飲み友に" in html  # the results still say the original
    url = ONE.url
    site.serve(url, with_furniture(html))
    site.serve(ONE.photo_url(2), ONE.photo_pages[0])

    run = await site.clip(url)

    md = clipped(run)
    assert "STREAM TEXT" not in md
    assert render(md) == render(golden("x_one.md"))
    assert site.fetched == [url]  # no photo request for a page the 205 reader read
    assert site.user_agents == [TWITTERBOT]
    assert [e["title"] for e in ready_events(run)] == [TITLES["ONE"]]


async def test_spec_addon_223_i9_the_stream_is_read_when_the_results_do_not_carry_the_post(site):
    # SYNTHETIC: the results of the two-photo post (another post than the
    # URL's), with the stream of the one-photo post.
    page = with_router_of(drop_router(fixture("x_two.html")), ONE.status_page)
    assert page.count("$_TSR.router=") == 1 and "__typename" in page
    assert ONE.post_id not in drop_router(page)
    url = ONE.url
    site.serve(url, with_furniture(page))
    site.serve(ONE.photo_url(2), ONE.photo_pages[0])

    run = await site.clip(url)

    assert site.fetched == [url, ONE.photo_url(2)]
    assert site.user_agents == [TWITTERBOT] * 2
    assert render(clipped(run)) == render(golden("x_one.md"))
    assert [e["title"] for e in ready_events(run)] == [TITLES["ONE"]]


# ---------------------------------------------------------------------------
# The text
# ---------------------------------------------------------------------------

_T = "https://t.co/"

# (id, text, description (None: absent), isQuoteOrReply, visible text, link hrefs)
_TEXT_RULES = [
    ("mid-text-link-is-an-autolink", f"前 {_T}aaa 後", f"前 {_T}aaa 後", False, f"前 {_T}aaa 後", [_T + "aaa"]),
    ("trailing-link-dropped-when-description-is-the-text-without-it", f"本文 {_T}bbb", "本文", False, "本文", []),
    ("trailing-link-kept-when-description-keeps-it", f"AT&T 本文 {_T}ccc", f"AT&T 本文 {_T}ccc", False, f"AT&T 本文 {_T}ccc", [_T + "ccc"]),
    ("trailing-link-kept-when-description-differs", f"A {_T}ddd", "B", False, f"A {_T}ddd", [_T + "ddd"]),
    ("trailing-link-kept-when-description-is-absent", f"A {_T}eee", None, False, f"A {_T}eee", [_T + "eee"]),
    ("trailing-whitespace-is-ignored", f"本文 {_T}fff \n", "本文  ", False, "本文", []),
    ("two-links-are-two-autolinks", f"a {_T}g1 b {_T}g2 c", f"a {_T}g1 b {_T}g2 c", False, f"a {_T}g1 b {_T}g2 c", [_T + "g1", _T + "g2"]),
    ("reply-mentions-dropped", "@alice @bob\t@carol\nhello world", "@alice @bob\t@carol\nhello world", True, "hello world", []),
    ("reply-mentions-dropped-over-line-breaks", "@alice\n\n@bob \n hello", "@alice\n\n@bob \n hello", True, "hello", []),
    ("mentions-kept-when-not-a-reply", "@alice hello", "@alice hello", False, "@alice hello", []),
    ("mentions-kept-when-nothing-follows", "@alice @bob", "@alice @bob", True, "@alice @bob", []),
    ("mention-inside-the-text-kept", "hello @bob", "hello @bob", True, "hello @bob", []),
    ("link-drop-then-mention-drop", f"@bob look {_T}hhh", "@bob look", True, "look", []),
    ("literal-entities-stay", "R&amp;D と &lt;b&gt; & <i> &copy;", "R&amp;D と &lt;b&gt; & <i> &copy;", False, "R&amp;D と &lt;b&gt; & <i> &copy;", []),
    ("raw-ampersand-stays", "AT&T and A&B", "AT&T and A&B", False, "AT&T and A&B", []),
    ("line-breaks-are-hard-breaks", "1行目\n2行目\n\n3行目", "1行目\n2行目\n\n3行目", False, "1行目\n2行目\n\n3行目", []),
]


def _text_page(text, description, quote):
    # SYNTHETIC: the measured reply (an avatar, no photo) with these fields.
    html = set_text(REPLY.status_page, text)
    html = set_description(html, description)
    return set_flag(html, "isQuoteOrReply", quote)


@pytest.mark.parametrize(
    "text, description, quote, shown, hrefs",
    [pytest.param(*row[1:], id=row[0]) for row in _TEXT_RULES],
)
async def test_spec_addon_223_i7_text_rules(site, text, description, quote, shown, hrefs):
    url = "https://x.com/i/status/" + REPLY.post_id
    site.serve(url, with_furniture(_text_page(text, description, quote)))

    md = clipped(await site.clip(url))

    assert visible(md) == shown
    assert [h for h, _ in links(md)] == hrefs
    assert image_lines(md) == []
    assert site.fetched == [url]  # an avatar is not photo 1: no photo request


_LITERAL_TEXTS = [
    "# 見出しではない",
    "- 箇条書きではない\n+ これも\n* これも",
    "1. 番号ではない\n2) これも",
    "> 引用ではない\n>> これも",
    "見出しではない\n===",
    "見出しではない\n---",
    "**太字** __太字__ *斜体* _斜体_ ~~取消~~",
    "`コード` ``二重``",
    "```\nフェンス\n```",
    "[リンク](https://example.com) ![画像](https://example.com/a.png)",
    "<b>タグ</b> <https://example.com/> <div>\nブロック\n</div>",
    "a | b\n--- | ---\nc | d",
    "C:\\Users\\name \\* \\_ \\\\ \\#",
    "&copy; &#169; &#xA9; &amp; &nbsp;",
    "1 < 2 > 0 & 3",
    "途中の #タグ と @user",
    "本文\n    四字下げ",
    "  先頭の字下げ\n次の行",
]


def _normalised(shown: str) -> str:
    lines = [line.rstrip() for line in shown.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")


@pytest.mark.parametrize("text", _LITERAL_TEXTS)
async def test_spec_addon_223_i7_post_text_renders_as_its_literal_characters(site, text):
    url = "https://x.com/i/status/" + REPLY.post_id
    site.serve(url, with_furniture(_text_page(text, text, False)))

    md = clipped(await site.clip(url))

    assert visible(md) == _normalised(text)


async def test_spec_addon_223_i7_post_text_with_a_line_break_is_a_hard_break(site):
    url = "https://x.com/i/status/" + REPLY.post_id
    site.serve(url, with_furniture(_text_page("行1\n行2", "行1\n行2", False)))

    md = clipped(await site.clip(url))

    assert "行1  \n行2" in md


async def test_spec_addon_223_i7_a_text_that_is_only_a_link_is_kept_without_a_photo(site):
    url = "https://x.com/i/status/" + REPLY.post_id
    site.serve(url, with_furniture(_text_page(_T + "n1", None, False)))

    md = clipped(await site.clip(url))

    assert [h for h, _ in links(md)] == [_T + "n1"]
    assert image_lines(md) == []


# Photo-only posts (they need photo 1, so the clip walks once)
_PHOTO_ONLY = [
    pytest.param(_T + "m1", None, False, id="link-only-no-description"),
    pytest.param(_T + "m2", "", False, id="link-only-empty-description"),
    pytest.param("  \n ", "", False, id="whitespace-only"),
    pytest.param(f"@bob {_T}m3", None, True, id="reply-mention-then-link"),
]


@pytest.mark.parametrize("text, description, quote", _PHOTO_ONLY)
async def test_spec_addon_223_i7_photo_only_post_has_empty_text_and_keeps_the_image(
    site, text, description, quote
):
    # SYNTHETIC: the measured one-photo post with these fields.
    html = set_text(ONE.status_page, text)
    html = set_description(html, description)
    html = set_flag(html, "isQuoteOrReply", quote)
    url = ONE.url
    site.serve(url, with_furniture(html))
    site.serve(ONE.photo_url(2), ONE.photo_pages[0])

    md = clipped(await site.clip(url))

    assert md == f"![]({ONE_IMAGE})"


# ---------------------------------------------------------------------------
# Which image is photo 1
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "post",
    [pytest.param(REPLY, id="avatar"), pytest.param(AMP_TEXT, id="card-image"), pytest.param(AMP_REPLY, id="avatar-png")],
)
async def test_spec_addon_223_i5_a_measured_non_photo_image_is_never_written(site, post):
    url = site.serve_post(post)

    md = clipped(await site.clip(url))

    assert "![" not in md
    assert "pbs.twimg.com" not in md
    assert GENERIC_MARK not in md and visible(md)
    assert site.fetched == [url]
    assert site.user_agents == [TWITTERBOT]


@pytest.mark.parametrize(
    "image_url",
    [
        "https://pbs.twimg.com/ext_tw_video_thumb/1/pu/img/POSTER.jpg",
        "https://pbs.twimg.com/tweet_video_thumb/GIFPOSTER.jpg",
        "https://pbs.twimg.com/amplify_video_thumb/1/img/THUMB.jpg",
        "http://pbs.twimg.com/media/PLAIN?format=webp&name=large",
        "https://pbs.twimg.com.evil.example/media/SPOOF?format=webp",
        "https://evilpbs.twimg.com/media/SPOOF?format=webp",
        "https://example.com/media/SPOOF.jpg",
        "https://pbs.twimg.com/profile_images/1/x_400x400.jpg",
        "javascript:alert(1)",
    ],
)
async def test_spec_addon_223_i5_only_a_pbs_media_photo_is_photo_1(site, image_url):
    # SYNTHETIC: the measured one-photo post with another image.url.
    html = set_image_url(ONE.status_page, image_url)
    assert get_image_url(html) == image_url
    url = ONE.url
    site.serve(url, with_furniture(html))
    site.serve(ONE.photo_url(2), ONE.photo_pages[0])

    md = clipped(await site.clip(url))

    assert "![" not in md
    assert split_images(md)[0].startswith("飲み友に")
    assert site.fetched == [url]  # no photo request without photo 1


async def test_spec_addon_223_image_url_absent_counts_as_no_image(site):
    # SYNTHETIC: the key removed from the measured one-photo post.
    html = set_image_url(ONE.status_page, None)
    url = ONE.url
    site.serve(url, with_furniture(html))
    site.serve(ONE.photo_url(2), ONE.photo_pages[0])

    md = clipped(await site.clip(url))

    assert "![" not in md
    assert split_images(md)[0].startswith("飲み友に")
    assert site.fetched == [url]
    assert site.user_agents == [TWITTERBOT]


@pytest.mark.parametrize(
    "image_url, written",
    [
        ("https://pbs.twimg.com/media/ABC-def_1?format=webp&name=large", "ABC-def_1"),
        ("https://pbs.twimg.com/media/ABC-def_2.png?name=large", "ABC-def_2"),
        ("https://pbs.twimg.com/media/ABC-def_3.jpg", "ABC-def_3"),
    ],
)
async def test_spec_addon_223_step5_photo_1_is_the_jpg_of_the_id_before_the_first_dot_or_query(
    site, image_url, written
):
    # SYNTHETIC: the measured one-photo post with another image.url.
    html = set_image_url(ONE.status_page, image_url)
    url = ONE.url
    site.serve(url, with_furniture(html))
    site.serve(ONE.photo_url(2), ONE.photo_pages[0])

    md = clipped(await site.clip(url))

    assert image_lines(md) == [f"https://pbs.twimg.com/media/{written}.jpg"]


async def test_spec_addon_223_a_post_without_text_keeps_only_its_image_lines(site):
    # SYNTHETIC: the one-photo post's text emptied, with a second photo.
    html = set_description(set_text(ONE.status_page, ""), "")
    url = ONE.url
    site.serve(url, with_furniture(html))
    second = media_url("SECONDPHOTO")
    site.serve(ONE.photo_url(2), photo_page("mtmtharb", ONE.post_id, 2, second))
    site.serve(ONE.photo_url(3), photo_page("mtmtharb", ONE.post_id, 3, None))

    md = clipped(await site.clip(url))

    assert md == f"![]({ONE_IMAGE})\n![]({second})"


# ---------------------------------------------------------------------------
# A fetched X status page that holds no readable post
# ---------------------------------------------------------------------------


def _assert_failed_without_a_post(site, run, expected_fetches):
    """The clip failed with the existing empty-body failure and nothing else."""
    assert run.status == "failed", (run.status, run.content)
    assert run.content is None  # no body published: the placeholder stays
    assert site.fetched == expected_fetches  # no photo request, no retry yet
    assert run.failures == [EMPTY_BODY]
    assert [e["error"] for e in failed_events(run)] == [EMPTY_BODY]
    assert ready_events(run) == []
    assert site.job_row(run.job_id) == ("failed", 0, EMPTY_BODY)  # not retried


_LOGIN_WALL = (
    "<!DOCTYPE html><html><head><title>X</title></head><body>"
    "<main><h1>Log in to X</h1><p>Don't miss what's happening. People on X are "
    "the first to know. Sign in or create an account to see this post and the "
    "conversation around it.</p></main></body></html>"
)
_ERROR_PAGE = (
    "<!DOCTYPE html><html><head><title>Error / X</title></head><body>"
    "<main><h1>Something went wrong</h1><p>Try reloading. This page answered "
    "200 and holds no post, nothing at all about any post.</p></main></body></html>"
)


def _unreadable_cases():
    one = ONE.status_page
    return [
        pytest.param(fixture("x_bot_shell.html"), ONE.url, id="browser-shell"),
        pytest.param(_LOGIN_WALL, ONE.url, id="login-wall"),
        pytest.param(_ERROR_PAGE, ONE.url, id="error-page-that-answers-200"),
        pytest.param(ARTICLE.status_page, ARTICLE.url, id="x-article"),
        pytest.param(one, "https://x.com/mtmtharb/status/1234567890", id="focal-id-is-not-the-urls"),
        pytest.param(set_field(one, "status", js("not_found")), ONE.url, id="status-not-found"),
        pytest.param(set_field(one, "status", js("suspended")), ONE.url, id="status-suspended"),
        pytest.param(set_field(one, "status", js("")), ONE.url, id="status-empty"),
        pytest.param(set_flag(one, "hasArticle", True), ONE.url, id="has-article-flag"),
        pytest.param(drop_field(one, "authorName"), ONE.url, id="author-name-missing"),
        pytest.param(drop_field(one, "screenName", after=r",status:"), ONE.url, id="screen-name-missing"),
        pytest.param(drop_field(one, "text"), ONE.url, id="text-missing"),
        pytest.param(drop_field(one, "status"), ONE.url, id="status-missing"),
        pytest.param(drop_field(one, "hasArticle"), ONE.url, id="has-article-missing"),
        pytest.param(drop_field(one, "focalTweetId"), ONE.url, id="focal-id-missing"),
        pytest.param(set_field(one, "text", '"x\\x41"'), ONE.url, id="text-does-not-decode"),
        pytest.param(set_field(one, "authorName", '"bad\\q"'), ONE.url, id="author-name-does-not-decode"),
        pytest.param(set_field(one, "status", '"avail\\u00"'), ONE.url, id="status-does-not-decode"),
        pytest.param(set_field(one, "hasArticle", '"no"'), ONE.url, id="has-article-is-not-a-flag"),
        pytest.param(set_field(one, "text", "$R[40]"), ONE.url, id="text-is-a-reference"),
        pytest.param(set_field(one, "authorName", "$R[41]"), ONE.url, id="author-name-is-a-reference"),
        pytest.param(set_field(one, "screenName", "$R[42]", after=r",status:"), ONE.url, id="screen-name-is-a-reference"),
        pytest.param(set_field(one, "status", "$R[43]"), ONE.url, id="status-is-a-reference"),
        pytest.param(set_field(one, "hasArticle", "$R[44]"), ONE.url, id="has-article-is-a-reference"),
        pytest.param(set_field(one, "focalTweetId", "$R[45]"), ONE.url, id="focal-id-is-a-reference"),
        pytest.param(
            edit_router(one, lambda s: s[: s.index("metadata:")] + "</script>"),
            ONE.url,
            id="stream-cut-short",
        ),
        pytest.param(
            set_image_url(set_description(set_text(one, ""), ""), None),
            ONE.url,
            id="neither-text-nor-image",
        ),
        pytest.param(
            set_image_url(set_description(set_text(one, " \n\t "), ""), None),
            ONE.url,
            id="whitespace-text-and-no-image",
        ),
    ]


@pytest.mark.parametrize("page, url", _unreadable_cases())
async def test_spec_addon_225_i8_a_page_with_no_readable_post_fails_the_job(site, page, url):
    # SYNTHETIC unless the id says shell / article: a measured page with one
    # field broken. Furniture long enough for the generic pipeline to publish
    # is added, so a fallback to it would be visible as a published body.
    site.serve(url, with_furniture(page))
    site.serve(ONE.photo_url(2), ONE.photo_pages[0])
    site.serve(ARTICLE.photo_url(2), ONE.photo_pages[0])

    run = await site.clip(url)

    _assert_failed_without_a_post(site, run, [url])
    assert site.user_agents == [TWITTERBOT]


async def test_spec_addon_225_i8_the_measured_shell_would_otherwise_be_published(site):
    # Control for the cases above: the generic pipeline does publish the page.
    html = with_furniture(fixture("x_bot_shell.html"))
    url = "https://example.com/someone/status/1"
    site.serve(url, html)

    run = await site.clip(url)

    assert run.status == "ready"
    assert GENERIC_MARK in clipped(run)


async def test_spec_addon_225_i8_an_exception_of_the_extractor_ends_the_same_way(site, monkeypatch):
    # The body ceiling makes the extractor raise on a readable post.
    monkeypatch.setattr("app.config.CLIP_MAX_BODY_BYTES", 10)
    url = "https://x.com/i/status/" + REPLY.post_id
    site.serve(url, with_furniture(REPLY.status_page))

    run = await site.clip(url)

    assert run.status == "failed" and run.content is None
    assert site.fetched == [url]
    assert run.failures == [EMPTY_BODY]
    assert site.job_row(run.job_id) == ("failed", 0, EMPTY_BODY)


async def test_spec_addon_225_i8_a_post_over_the_ceiling_with_photos_publishes_nothing(site, monkeypatch):
    monkeypatch.setattr("app.config.CLIP_MAX_BODY_BYTES", 30)
    url = site.serve_post(ONE)

    run = await site.clip(url)

    assert run.status == "failed" and run.content is None
    assert run.failures == [EMPTY_BODY]


async def test_spec_addon_225_i8_no_photo_request_follows_an_unreadable_status_page(site):
    # SYNTHETIC: the one-photo post whose status is not "available", with a
    # photo page ready to answer. The status page decides before any request.
    url = ONE.url
    site.serve(url, with_furniture(set_field(ONE.status_page, "status", js("suspended"))))
    site.serve(ONE.photo_url(2), ONE.photo_pages[0])

    run = await site.clip(url)

    assert site.fetched == [url]
    assert run.status == "failed"


# ---------------------------------------------------------------------------
# The pasted-HTML route is not affected
# ---------------------------------------------------------------------------

_X_STATUS = "https://x.com/mtmtharb/status/2131280117779546352"


@pytest.mark.parametrize(
    "html",
    [
        pytest.param(with_furniture(fixture("x_bot_shell.html")), id="shell"),
        pytest.param(with_furniture(_LOGIN_WALL), id="login-wall"),
        pytest.param(
            # What pasting a logged-in page gives: sanitized HTML, no script.
            "<html><head><title>post</title></head><body><article><p>"
            + "Pasted post text, long enough for the generic pipeline to keep it. " * 4
            + "</p></article></body></html>",
            id="pasted-article",
        ),
    ],
)
async def test_spec_addon_225_i8_a_pasted_page_for_an_x_url_still_yields_the_generic_extraction(
    site, html
):
    # The pasted route calls extract_article(safe_html, url) without marking the
    # page as fetched; for an X URL that equals the generic result.
    pasted = REAL_EXTRACT_ARTICLE(html, _X_STATUS)
    generic = REAL_EXTRACT_ARTICLE(html, "https://example.com/someone/status/1")
    assert pasted.markdown.strip()
    assert (pasted.title, pasted.markdown) == (generic.title, generic.markdown)

    # The same HTML fetched by the worker at the same URL is not generic.
    site.serve(_X_STATUS, html)
    run = await site.clip(_X_STATUS)
    assert run.status == "failed" and run.content is None
    assert run.failures == [EMPTY_BODY]


def test_spec_addon_225_i8_a_pasted_shell_is_clipped_not_failed(
    monkeypatch, knowledge_db, client, viewer_cookie
):
    # Through the real route: a 201 with a ready clip, as before.
    import socket

    import app.main as main
    import app.routers.clips as clips_router
    from tests.conftest import FakeInternalClient

    class Worker:
        async def enqueue(self, task):
            raise AssertionError("the pasted route does not queue")

        def start(self):
            pass

        async def stop(self):
            pass

        def reclaim_stale_jobs(self):
            return []

    monkeypatch.setattr(main, "_worker", Worker())
    FakeInternalClient.accessible_drives_override = ["test-drive"]
    FakeInternalClient.captured_content_puts = []
    monkeypatch.setattr(clips_router, "InternalClient", FakeInternalClient)
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("93.184.216.34", 0))]
    )
    html = with_furniture(fixture("x_bot_shell.html"))

    r = client.post(
        "/clips/pasted",
        json={"url": _X_STATUS, "html": html},
        headers={**viewer_cookie, "X-Lit-Drive": quote("test-drive")},
    )

    assert r.status_code == 201, r.text
    assert r.json()["status"] == "ready"
    written = FakeInternalClient.captured_content_puts[-1]["content"]
    assert GENERIC_MARK in written
    assert _X_STATUS in written


async def test_spec_addon_223_i7_an_absent_reply_flag_counts_as_false(site):
    # SYNTHETIC: the measured reply with the isQuoteOrReply key removed.
    url = "https://x.com/i/status/" + REPLY.post_id
    site.serve(url, with_furniture(drop_field(REPLY.status_page, "isQuoteOrReply")))

    md = clipped(await site.clip(url))

    assert visible(md) == "@mtmtharb Delicious sashimi hack"


async def test_spec_addon_225_a_status_page_with_no_readable_post_is_logged_with_its_url(
    site, caplog
):
    caplog.set_level(logging.WARNING)
    url = ONE.url
    site.serve(url, with_furniture(set_field(ONE.status_page, "status", js("suspended"))))

    await site.clip(url)

    assert any(
        r.levelno >= logging.WARNING and url in r.getMessage() for r in caplog.records
    ), [r.getMessage() for r in caplog.records]


# ---------------------------------------------------------------------------
# Other URLs keep their request and extraction
# ---------------------------------------------------------------------------

_NOT_STATUS_URLS = [
    "https://x.com/mtmtharb",
    f"https://x.com/mtmtharb/status/{ONE.post_id}/likes",
    "https://x.com/i/article/2126557156761841664",
    f"https://example.com/mtmtharb/status/{ONE.post_id}",
    f"https://x.com.evil.example/mtmtharb/status/{ONE.post_id}",
    f"https://notx.com/mtmtharb/status/{ONE.post_id}",
]


@pytest.mark.parametrize("url", _NOT_STATUS_URLS)
async def test_spec_addon_223_i12_a_url_the_extractor_does_not_match_keeps_its_request(site, url):
    from app.config import CLIP_DEFAULT_USER_AGENT

    # Positive control: a status URL on the same site is fetched as Twitterbot.
    control_url = "https://x.com/i/status/" + REPLY.post_id
    site.serve(control_url, with_furniture(REPLY.status_page))
    await site.clip(control_url)
    assert site.user_agents == [TWITTERBOT]
    site._reset_records()

    # The same stream page at a URL no X status extractor matches.
    site.serve(url, with_furniture(ONE.status_page))
    run = await site.clip(url)

    assert site.fetched == [url]
    assert site.user_agents[0] in (None, CLIP_DEFAULT_USER_AGENT)
    assert run.status == "ready"
    md = clipped(run)
    assert GENERIC_MARK in md
    assert run.metadata["url"] == url
    assert set(run.metadata) == {"url", "origin", "created"}
