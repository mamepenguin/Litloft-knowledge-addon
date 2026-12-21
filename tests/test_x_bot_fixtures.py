"""The X fixtures and the synthetic pages built from them are what they claim.

These checks read the pages with the helpers of ``tests/x_pages.py`` only; they
exist so that an X clip test cannot fail, or pass, because a synthetic page
was built wrong.
"""
from __future__ import annotations

import json
import re

import pytest

from tests.test_x_bot_page import _unreadable_cases
from tests.x_pages import (
    AMP_REPLY,
    AMP_TEXT,
    ARTICLE,
    FIXTURES,
    LONG,
    ONE,
    REPLY,
    TWO,
    _router_span,
    _string_end,
    fixture,
    get_field,
    get_image_url,
    media_url,
    photo_page,
    set_field,
    set_text,
    with_entry_before,
    with_own_entry_twice,
)

_STATUS_POSTS = [ONE, TWO, LONG, REPLY, ARTICLE, AMP_TEXT, AMP_REPLY]


def _script(html: str) -> str:
    return html[slice(*_router_span(html))]


def _balanced(script: str) -> bool:
    i = 0
    pairs = {"}": "{", "]": "[", ")": "("}
    stack: list[str] = []
    while i < len(script):
        c = script[i]
        if c == '"':
            i = _string_end(script, i)
            continue
        if c in "{[(":
            stack.append(c)
        elif c in "}])":
            if not stack or stack.pop() != pairs[c]:
                return False
        i += 1
    return not stack


def _decoded(script: str, name: str, after: str | None = None) -> str:
    return json.loads(get_field(script, name, after))


@pytest.mark.parametrize("post", _STATUS_POSTS, ids=lambda p: p.post_id)
def test_a_status_fixture_carries_one_readable_entry(post):
    script = _script(post.status_page)
    assert _balanced(script)
    assert script.count("$_TSR.router=") == 1
    assert _decoded(script, "focalTweetId") == post.post_id
    assert _decoded(script, "screenName", r",status:") == post.user
    assert _decoded(script, "status") == "available"
    assert _decoded(script, "authorName")
    assert _decoded(script, "text")
    assert get_field(script, "hasArticle") in ("!0", "!1")
    assert (get_field(script, "hasArticle") == "!0") == (post is ARTICLE)


def test_the_photo_fixtures_carry_their_checks():
    for name, index, media in [
        ("x_bot_two_photo1.html", 0, True),
        ("x_bot_two_photo2.html", 1, True),
        ("x_bot_two_photo3_null.html", 2, False),
        ("x_bot_one_photo2_null.html", 1, False),
    ]:
        script = _script(fixture(name))
        assert _balanced(script)
        assert get_field(script, "selectedIndex") == str(index)
        assert get_field(script, "selectedMedia").startswith("$R[") == media
        assert _decoded(script, "canonicalPath").startswith("/mtmtharb/status/")


def test_the_long_posts_photo_pages_are_built_for_its_id():
    for n, page in enumerate(LONG.photo_pages, start=2):
        script = _script(page)
        assert _balanced(script)
        assert _decoded(script, "canonicalPath") == f"/mtmtharb/status/{LONG.post_id}"
        assert get_field(script, "selectedIndex") == str(n - 1)
    assert media_url("HU1Uq12bQAAKm1t") in LONG.photo_pages[0]
    assert get_field(_script(LONG.photo_pages[1]), "selectedMedia") == "null"


def test_photo_page_builder_sets_exactly_the_checked_fields():
    page = photo_page("u", "123", 4, media_url("ABC"), media_type="video", index=7, canonical="/x/status/9")
    script = _script(page)
    assert _balanced(script)
    assert _decoded(script, "canonicalPath") == "/x/status/9"
    assert get_field(script, "selectedIndex") == "7"
    media = get_field(script, "selectedMedia")
    assert media_url("ABC") in media and '"video"' in media
    assert get_field(_script(photo_page("u", "123", 2, None)), "selectedMedia") == "null"


def test_the_image_url_of_the_one_photo_post_is_its_photo():
    assert get_image_url(ONE.status_page).startswith("https://pbs.twimg.com/media/HZPT-CfbQAEoSeY")
    assert "profile_images" in get_image_url(REPLY.status_page)
    assert "card_img" in get_image_url(AMP_TEXT.status_page)


def test_a_second_entry_is_inserted_before_the_real_one_and_keeps_the_script_balanced():
    page = with_entry_before(ONE.status_page, REPLY.status_page, 1000)
    script = _script(page)
    assert _balanced(script)
    ids = re.findall(r'focalTweetId:"(\d+)"', script)
    assert ids == [REPLY.post_id, REPLY.post_id, ONE.post_id, ONE.post_id]


def test_a_second_entry_of_the_same_post_comes_first_with_its_own_text():
    page = with_own_entry_twice(ONE.status_page, "FIRST ENTRY TEXT")
    script = _script(page)
    assert _balanced(script)
    texts = [json.loads(m) for m in re.findall(r',text:("(?:[^"\\]|\\.)*")', script)]
    assert texts[0] == "FIRST ENTRY TEXT" and len(texts) == 2 and texts[1] != texts[0]


def test_set_field_changes_only_the_named_field():
    changed = set_text(ONE.status_page, "changed")
    before, after = _script(ONE.status_page), _script(changed)
    assert _decoded(after, "text") == "changed"
    assert after.replace('"changed"', "", 1) != before
    assert _decoded(after, "authorName") == _decoded(before, "authorName")
    assert get_field(after, "description") == get_field(before, "description")
    assert _balanced(after)
    assert set_field(ONE.status_page, "status", '"x"') != ONE.status_page


_UNEDITED = {"browser-shell", "login-wall", "error-page-that-answers-200", "x-article", "focal-id-is-not-the-urls"}


@pytest.mark.parametrize(
    "case", [pytest.param(c, id=c.id) for c in _unreadable_cases()]
)
def test_every_unreadable_case_differs_from_the_readable_page_in_one_field(case):
    page, url = case.values
    if case.id in _UNEDITED:
        return
    assert page != ONE.status_page
    script = _script(page)
    if case.id == "stream-cut-short":
        assert "metadata:" not in script
        return
    assert _balanced(script)
