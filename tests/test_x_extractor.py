"""SPEC-ADDON-205: Web Clip of an X post writes the post's text and images.

The fixtures are real logged-out X pages, pruned to the ``<script>`` elements
that carry the embedded GraphQL results and the ``<title>`` / ``og:title``.
Every post object and every copy the page embeds is kept. The goldens were
written by hand from what each post says.

Synthetic cases rewrite the decoded JSON of a real fixture and re-encode it
into the page's own JS string literal, so the page keeps the shape X serves.
Text stored in the JSON follows X's convention of carrying ``&``, ``<`` and
``>`` as HTML entities.

Bodies are compared after rendering with markdown-it-py in the preview's
configuration: the escape set leaves a choice for characters that would not
change the rendering (a ``#`` that starts a line but no heading), and either
choice renders the same.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from markdown_it import MarkdownIt
from mdit_py_plugins.tasklists import tasklists_plugin

from app.services.extractor import extract_article

_FIXTURES = Path(__file__).parent / "fixtures"

ONE_ID = "2131280117779546352"
TWO_ID = "2104858727086227837"
LONG_ID = "2111436901140004968"
LONG_THREAD_ID = "2111437355303551260"
REPLY_ID = "2131308011285061721"
ARTICLE_ID = "2128606624105517400"

ONE_URL = f"https://x.com/mtmtharb/status/{ONE_ID}"
TWO_URL = f"https://x.com/mtmtharb/status/{TWO_ID}"
LONG_URL = f"https://x.com/mtmtharb/status/{LONG_ID}"
REPLY_URL = f"https://x.com/i/status/{REPLY_ID}"
ARTICLE_URL = f"https://x.com/yanagiokaryo/status/{ARTICLE_ID}"

ONE_TITLE = "まみ｜ラクうまレシピ (@mtmtharb) on X"
ONE_IMAGE = "https://pbs.twimg.com/media/HZPT-CfbQAEoSeY.jpg"

# What a logged-out X page shows around a post. The X extractor must ignore it;
# the generic pipeline reads it, which gives the fallback a body to compare.
_FURNITURE = (
    "<main><article>"
    "<div>まみ｜ラクうまレシピ @mtmtharb</div>"
    "<div>Rendered copy of the post text, shown by the page itself.</div>"
    "<span>Show translation</span>"
    "<time>4:09 PM · Dec 11, 2026</time>"
    "<span>127,384 Views</span>"
    "<p>This paragraph stands in for the rendered page around the post. It is "
    "long enough that the generic pipeline keeps it and produces a body of its "
    "own, so a fallback can be told apart from an empty result.</p>"
    "</article></main>"
)
_FURNITURE_WORDS = ("Show translation", "Views", "127,384", "4:09 PM", "Rendered copy")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fixture(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


def _with_furniture(html: str) -> str:
    return html.replace("<body>", "<body>" + _FURNITURE, 1)


def _page(name: str) -> str:
    return _with_furniture(_fixture(name))


def _golden(name: str) -> str:
    return _fixture(name).strip()


_LITERAL = re.compile(r'value:"((?:[^"\\]|\\.)*)"')


def _encode(doc) -> str:
    text = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(text, ensure_ascii=False)[1:-1]


def _rewrite(html: str, mutate) -> str:
    """Decode every embedded GraphQL result, let ``mutate`` edit the list, re-encode."""
    matches = [
        m for m in _LITERAL.finditer(html) if m.group(1).startswith('{\\"data\\"')
    ]
    assert matches, "fixture carries no embedded results"
    docs = [json.loads(json.loads('"' + m.group(1) + '"')) for m in matches]
    mutate(docs)
    out, pos = [], 0
    for m, doc in zip(matches, docs):
        out.append(html[pos:m.start(1)])
        out.append(_encode(doc))
        pos = m.end(1)
    out.append(html[pos:])
    return "".join(out)


def _copies(docs, post_id: str) -> list[tuple[object, object, dict]]:
    """Every copy of the post, in document order, as (container, key, object)."""
    found: list[tuple[object, object, dict]] = []

    def walk(node, parent, key):
        if isinstance(node, dict):
            if (
                node.get("__typename") == "Tweet"
                and node.get("rest_id") == post_id
                and isinstance(node.get("details"), dict)
            ):
                found.append((parent, key, node))
            for k, v in list(node.items()):
                walk(v, node, k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, node, i)

    for doc in docs:
        walk(doc, None, None)
    return found


def _x_store(visible: str) -> str:
    """Encode text the way X stores it in ``full_text``."""
    return visible.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _media(url: str, kind: str = "photo") -> dict:
    return {
        "__typename": "ApiMediaEntity",
        "expanded_url": f"https://x.com/mtmtharb/status/{ONE_ID}/photo/1",
        "id_str": "1",
        "indices": [0, 0],
        "media_url_https": url,
        "type": kind,
    }


def _one_post(
    full_text: str,
    *,
    text_range: list[int] | None = None,
    url_entities: list[dict] | None = None,
    media: list[dict] | None = None,
) -> str:
    """``x_one.html`` with every copy of its post replaced by these fields."""

    def mutate(docs):
        for _, _, post in _copies(docs, ONE_ID):
            post.pop("note_tweet", None)
            post["details"]["full_text"] = full_text
            post["details"]["display_text_range"] = (
                text_range if text_range is not None else [0, len(full_text)]
            )
            post["url_entities"] = [_with_indices(e, full_text) for e in url_entities or []]
            post["media_entities2"] = media or []

    return _with_furniture(_rewrite(_fixture("x_one.html"), mutate))


def _with_indices(entity: dict, full_text: str) -> dict:
    start = full_text.find(entity["url"])
    return {**entity, "indices": [start, start + len(entity["url"])]}


def _md() -> MarkdownIt:
    return MarkdownIt("js-default", {"html": False, "linkify": True}).use(
        tasklists_plugin
    )


def _render(markdown: str) -> str:
    return _md().render(markdown)


def _visible(markdown: str) -> str:
    """The text the preview shows, with each hard break as a newline.

    Anything the preview would turn into structure other than paragraphs,
    hard breaks and autolinks shows up as a ``<type>`` marker.
    """
    paragraphs = []
    for tok in _md().parse(markdown):
        if tok.type in ("paragraph_open", "paragraph_close"):
            continue
        if tok.type != "inline":
            paragraphs.append(f"<{tok.type}>")
            continue
        parts = []
        for child in tok.children or []:
            if child.type == "text":
                parts.append(child.content)
            elif child.type == "hardbreak":
                parts.append("\n")
            elif child.type in ("link_open", "link_close") and child.markup in (
                "autolink",
                "linkify",
            ):
                continue
            else:
                parts.append(f"<{child.type}>")
        paragraphs.append("".join(parts).replace("\u00a0", " "))
    return "\n\n".join(paragraphs)


def _links(markdown: str) -> list[tuple[str, str]]:
    """(href, link text) for every link and image the rendering contains."""
    out = []
    for tok in _md().parse(markdown):
        children = tok.children or []
        for i, child in enumerate(children):
            if child.type == "link_open":
                text = children[i + 1].content if i + 1 < len(children) else ""
                out.append((child.attrs.get("href", ""), text))
            elif child.type == "image":
                out.append((child.attrs.get("src", ""), ""))
    return out


def _outcome(html: str, url: str):
    try:
        art = extract_article(html, url)
    except Exception as exc:  # noqa: BLE001 - the outcome itself is compared
        return ("raised", type(exc).__name__, str(exc))
    return ("ok", art.title, art.markdown)


def _generic(html: str, post_id: str):
    """What the generic pipeline makes of the page: the same HTML at a host
    no site extractor claims."""
    return _outcome(html, f"https://example.com/someone/status/{post_id}")


def _assert_clips_one(html: str, url: str = ONE_URL) -> None:
    art = extract_article(html, url)
    assert _render(art.markdown) == _render(_golden("x_one.md"))


# ---------------------------------------------------------------------------
# Real pages
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fixture, url, golden",
    [
        ("x_one.html", ONE_URL, "x_one.md"),
        ("x_two.html", TWO_URL, "x_two.md"),
        ("x_long.html", LONG_URL, "x_long.md"),
        ("x_reply.html", REPLY_URL, "x_reply.md"),
    ],
)
def test_spec_addon_205_post_body_renders_as_its_golden(fixture, url, golden):
    art = extract_article(_page(fixture), url)
    assert _render(art.markdown) == _render(_golden(golden))


@pytest.mark.parametrize(
    "fixture, url, golden",
    [
        ("x_one.html", ONE_URL, "x_one.md"),
        ("x_two.html", TWO_URL, "x_two.md"),
        ("x_reply.html", REPLY_URL, "x_reply.md"),
    ],
)
def test_spec_addon_205_body_without_markdown_constructs_is_the_golden_verbatim(
    fixture, url, golden
):
    # These posts contain no character the escaping touches, so the raw body
    # is fully determined by the spec.
    art = extract_article(_page(fixture), url)
    assert art.markdown.strip() == _golden(golden)


@pytest.mark.parametrize(
    "fixture, url",
    [
        ("x_one.html", ONE_URL),
        ("x_two.html", TWO_URL),
        ("x_long.html", LONG_URL),
        ("x_reply.html", REPLY_URL),
    ],
)
def test_spec_addon_205_i1_no_page_furniture_script_or_json(fixture, url):
    art = extract_article(_page(fixture), url)
    for word in _FURNITURE_WORDS:
        assert word not in art.markdown
    for fragment in ("__typename", '{"', "$R", "function", "Result.Ok", "127384"):
        assert fragment not in art.markdown
    assert art.markdown.strip()


def test_spec_addon_205_i10_title_comes_from_the_clipped_posts_author():
    def mutate(docs):
        for _, _, post in _copies(docs, ONE_ID):
            post["core"]["user_results"]["result"]["core"] = {
                "name": "別名の作者",
                "screen_name": "another_name",
            }

    page = _with_furniture(_rewrite(_fixture("x_one.html"), mutate))
    assert extract_article(page, ONE_URL).title == "別名の作者 (@another_name) on X"


def test_spec_addon_205_i2_two_images_follow_text_on_adjacent_lines():
    art = extract_article(_page("x_two.html"), TWO_URL)
    assert art.markdown.rstrip().endswith(
        "(←こちらが氷川郡)\n\n"
        "![](https://pbs.twimg.com/media/HTX12Hma4AAiqFG.jpg)\n"
        "![](https://pbs.twimg.com/media/HTX12HnaUAAAQ5D.jpg)"
    )


def test_spec_addon_205_i4_long_post_uses_note_text_and_its_own_url_entities():
    art = extract_article(_page("x_long.html"), LONG_URL)
    md = art.markdown
    assert "\n<https://amzshop.pages.dev/6nftr2>\n" in md
    assert "t.co" not in md
    # Present only in the long post's note text, not in its truncated full_text.
    assert "胡椒を混ぜるだけ』" in md
    assert "熊本県水上村の厚切り牛タン  \nこの肉厚さと" in md
    assert md.rstrip().endswith(
        "\n\n![](https://pbs.twimg.com/media/HU1Uq13aUAA8qAp.jpg)\n"
        "![](https://pbs.twimg.com/media/HU1Uq12bQAAKm1t.jpg)"
    )


def test_spec_addon_205_i4_hashtags_mid_line_are_left_as_written():
    art = extract_article(_page("x_long.html"), LONG_URL)
    assert " #ふるさとまつり #PR" in art.markdown


def test_spec_addon_205_i4_reply_starts_at_its_own_words():
    art = extract_article(_page("x_reply.html"), REPLY_URL)
    assert art.markdown.strip() == "Delicious sashimi hack"
    assert "@mtmtharb" not in art.markdown


# ---------------------------------------------------------------------------
# The URL's id decides which embedded post is clipped
# ---------------------------------------------------------------------------


def test_spec_addon_205_i3_reply_page_under_the_parents_url_clips_the_parent():
    art = extract_article(_page("x_reply.html"), ONE_URL)
    assert _render(art.markdown) == _render(_golden("x_one.md"))
    assert art.title == ONE_TITLE


def test_spec_addon_205_i3_thread_page_clips_the_post_named_by_the_url():
    url = f"https://x.com/mtmtharb/status/{LONG_THREAD_ID}"
    art = extract_article(_page("x_long.html"), url)
    assert _render(art.markdown) == _render(_golden("x_long_thread.md"))
    assert "HU1Uq13aUAA8qAp" not in art.markdown


# ---------------------------------------------------------------------------
# Which URLs the X extractor takes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        f"https://x.com/mtmtharb/status/{TWO_ID}",
        f"https://twitter.com/mtmtharb/status/{TWO_ID}",
        f"https://mobile.twitter.com/mtmtharb/status/{TWO_ID}",
        f"https://mobile.x.com/mtmtharb/status/{TWO_ID}",
        f"https://x.com/i/status/{TWO_ID}",
        f"https://x.com/i/web/status/{TWO_ID}",
        f"https://twitter.com/i/web/status/{TWO_ID}",
        f"https://x.com/mtmtharb/status/{TWO_ID}/photo/1",
        f"https://x.com/mtmtharb/status/{TWO_ID}/photo/2",
        f"https://x.com/mtmtharb/status/{TWO_ID}/video/1",
        f"https://x.com/mtmtharb/status/{TWO_ID}?s=20&t=abc",
        f"https://twitter.com/mtmtharb/status/{TWO_ID}?lang=ja",
    ],
)
def test_spec_addon_205_status_urls_on_x_hosts_are_clipped_as_posts(url):
    art = extract_article(_page("x_two.html"), url)
    assert _render(art.markdown) == _render(_golden("x_two.md"))


@pytest.mark.parametrize(
    "url",
    [
        "https://x.com/mtmtharb",
        f"https://x.com/mtmtharb/status/{TWO_ID}/likes",
        f"https://x.com.evil.example/mtmtharb/status/{TWO_ID}",
        f"https://notx.com/mtmtharb/status/{TWO_ID}",
        f"https://nottwitter.com/mtmtharb/status/{TWO_ID}",
    ],
)
def test_spec_addon_205_other_urls_keep_the_generic_body(url):
    page = _page("x_two.html")
    assert _render(extract_article(page, TWO_URL).markdown) == _render(_golden("x_two.md"))
    assert _outcome(page, url) == _generic(page, TWO_ID)


# ---------------------------------------------------------------------------
# Copy rules and the visibility wrapper
# ---------------------------------------------------------------------------


def test_spec_addon_205_visibility_wrapper_is_unwrapped():
    def mutate(docs):
        for parent, key, post in _copies(docs, ONE_ID):
            parent[key] = {"__typename": "TweetWithVisibilityResults", "tweet": post}

    page = _with_furniture(_rewrite(_fixture("x_one.html"), mutate))
    assert '\\"TweetWithVisibilityResults\\"' in page
    art = extract_article(page, ONE_URL)
    assert _render(art.markdown) == _render(_golden("x_one.md"))
    assert art.title == ONE_TITLE


def _later_author(post: dict) -> None:
    post["core"]["user_results"]["result"]["core"] = {
        "name": "後の作者",
        "screen_name": "later",
    }


def test_spec_addon_205_copy_rules_note_text_most_media_first_author():
    a, b, c, d = (f"https://pbs.twimg.com/media/COPY{n}.jpg" for n in "ABCD")

    def mutate(docs):
        copies = [post for _, _, post in _copies(docs, ONE_ID)]
        assert len(copies) == 3
        first, *later = copies
        first.pop("note_tweet", None)
        first["details"]["full_text"] = "最初のコピー"
        first["details"]["display_text_range"] = [0, 6]
        first["url_entities"] = []
        first["media_entities2"] = [_media(a)]
        first.pop("core")
        for post, media in zip(later, ([_media(b), _media(c), _media(d)], [_media(a), _media(b)])):
            post["details"]["full_text"] = "後のコピー"
            post["details"]["display_text_range"] = [0, 5]
            post["url_entities"] = []
            post["note_tweet"] = {
                "note_tweet_results": {
                    "result": {
                        "__typename": "NoteTweet",
                        "entity_set": {"urls": []},
                        "text": "ノートの本文",
                    }
                }
            }
            post["media_entities2"] = media
            _later_author(post)

    art = extract_article(_with_furniture(_rewrite(_fixture("x_one.html"), mutate)), ONE_URL)
    assert art.markdown.strip() == f"ノートの本文\n\n![]({b})\n![]({c})\n![]({d})"
    assert art.title == "後の作者 (@later) on X"


def test_spec_addon_205_copy_rules_full_text_comes_from_the_first_copy():
    def mutate(docs):
        copies = [post for _, _, post in _copies(docs, ONE_ID)]
        first, *later = copies
        first["details"]["full_text"] = "最初のコピー"
        first["details"]["display_text_range"] = [0, 6]
        first["media_entities2"] = []
        for post in later:
            post["details"]["full_text"] = "後のコピー"
            post["details"]["display_text_range"] = [0, 5]
            post["media_entities2"] = []

    art = extract_article(_with_furniture(_rewrite(_fixture("x_one.html"), mutate)), ONE_URL)
    assert art.markdown.strip() == "最初のコピー"


# ---------------------------------------------------------------------------
# display_text_range and t.co links
# ---------------------------------------------------------------------------


def _media_link_post(full_text: str, text_range: list[int], **kw) -> str:
    return _one_post(full_text, text_range=text_range, media=[_media(ONE_IMAGE)], **kw)


@pytest.mark.parametrize(
    "full_text, text_range, url_entities, expected_visible",
    [
        # Leading reply mentions and the trailing media link are cut.
        ("@alice @bob 本文です https://t.co/Med1a", [12, 16], [], "本文です"),
        # The range counts code points: an emoji outside the BMP is one.
        ("😀😀 テスト https://t.co/Med1a", [0, 6], [], "😀😀 テスト"),
        # What precedes the range is not only mentions: nothing is cut.
        ("前置き 本文 https://t.co/Med1a", [4, 6], [], "前置き 本文 https://t.co/Med1a"),
        # The range disagrees with the text: nothing is cut.
        ("本文 https://t.co/Med1a", [0, 1], [], "本文 https://t.co/Med1a"),
        # The range counts the decoded text while the stored text carries an
        # entity: the guard fails and nothing is cut.
        ("A &amp; B https://t.co/Med1a", [0, 5], [], "A & B https://t.co/Med1a"),
        # A trailing link X lists as a URL entity (a quoted post) is kept.
        (
            "引用します https://t.co/Quo7e",
            [0, 5],
            [{"url": "https://t.co/Quo7e", "expanded_url": "https://x.com/other/status/9"}],
            "引用します https://x.com/other/status/9",
        ),
    ],
)
def test_spec_addon_205_i4_only_the_parts_outside_the_range_are_dropped(
    full_text, text_range, url_entities, expected_visible
):
    page = _media_link_post(full_text, text_range, url_entities=url_entities)
    art = extract_article(page, ONE_URL)
    body, _, images = art.markdown.strip().rpartition("\n\n")
    assert images == f"![]({ONE_IMAGE})"
    assert _visible(body) == expected_visible


def test_spec_addon_205_i4_expanded_link_ends_where_the_url_ends():
    expanded = "https://example.com/path_with*chars"
    page = _one_post(
        "詳しくは https://t.co/AbC123続きを読む",
        url_entities=[{"url": "https://t.co/AbC123", "expanded_url": expanded}],
    )
    md = extract_article(page, ONE_URL).markdown
    assert f"<{expanded}>続きを読む" in md
    assert "t.co" not in md
    assert _links(md) == [(expanded, expanded)]
    assert _visible(md.strip()) == f"詳しくは {expanded}続きを読む"


def test_spec_addon_205_i4_unlisted_tco_link_is_written_as_an_autolink():
    md = extract_article(_one_post("見て https://t.co/Zz9xy ね"), ONE_URL).markdown
    assert "<https://t.co/Zz9xy>" in md
    assert _links(md) == [("https://t.co/Zz9xy", "https://t.co/Zz9xy")]


def test_spec_addon_205_i4_link_order_cut_then_expand_then_decode():
    # "&amp;lt;" decodes once, to "&lt;", and is then shown literally.
    page = _one_post(
        "a &amp;lt; b &lt;i&gt; c &amp; d https://t.co/Ord3r",
        url_entities=[{"url": "https://t.co/Ord3r", "expanded_url": "https://example.com/q"}],
    )
    md = extract_article(page, ONE_URL).markdown
    assert _visible(md.strip()) == "a &lt; b <i> c & d https://example.com/q"


# ---------------------------------------------------------------------------
# Rendered with the preview's configuration, the text is literal
# ---------------------------------------------------------------------------


_LITERAL_TEXTS = [
    "# 見出しではない",
    "## これも\n###### これも",
    "- 箇条書きではない\n+ これも\n* これも",
    "1. 番号ではない\n2) これも\n1986. 年",
    "> 引用ではない\n>> これも",
    "見出しではない\n===",
    "見出しではない\n---",
    "テキスト\n=",
    "***\n___\n---\n* * *\n- - -",
    "*\n+\n-\n1.",
    "**太字** __太字__ *斜体* _斜体_ ~~取消~~",
    "日本語の後に*強調*と_強調_",
    "`コード` ``二重``",
    "```\nフェンス\n```",
    "~~~\nフェンス\n~~~",
    "[リンク](https://example.com) ![画像](https://example.com/a.png)",
    "[[ウィキリンク]] [^1]",
    "<b>タグ</b> <https://example.com/> <a@b.co> <!-- c -->",
    "<div>\nブロック\n</div>",
    "a | b\n--- | ---\nc | d",
    "C:\\Users\\name \\* \\_ \\\\ \\#",
    "末尾の円記号\\\n次の行",
    "&copy; &#169; &#xA9; &amp; &nbsp;",
    "a &lt; b",
    "1 < 2 > 0 & 3",
    "- [ ] タスク\n- [x] 完了",
    "snake_case_word と 2*3*4",
    "https://example.com/a_b_c 末尾",
    "途中の #タグ と @user",
    "@user から始まる\n#タグ から始まる",
    "本文\n    四字下げ\n  二字下げ",
    "行1\n行2\n\n行3",
    "行1\n\n\n\n行2",
    "行1\n \n行2",
    "  先頭の字下げ\n次の行",
    "本文\n\n  段落頭の字下げ\n次の行",
    "\u3000先頭の全角字下げ\n次の行",
    "本文\n\n\u3000段落\n\u3000続き",
    "行1\n\u3000\n行2",
]


def _normalised(visible: str) -> str:
    lines = [line.rstrip() for line in visible.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")


@pytest.mark.parametrize("text", _LITERAL_TEXTS)
def test_spec_addon_205_i8_post_text_renders_as_its_literal_characters(text):
    page = _one_post(_x_store(text))
    md = extract_article(page, ONE_URL).markdown
    assert _visible(md.strip("\n ")) == _normalised(text)


def test_spec_addon_205_i8_line_break_is_two_trailing_spaces():
    md = extract_article(_one_post("行1\n行2"), ONE_URL).markdown
    assert "行1  \n行2" in md


def test_spec_addon_205_i8_leading_spaces_are_no_break_spaces():
    md = extract_article(_one_post("本文\n    四字下げ"), ONE_URL).markdown
    assert "\n\u00a0\u00a0\u00a0\u00a0四字下げ" in md


def test_spec_addon_205_i8_tab_indent_is_text_not_a_code_block():
    md = extract_article(_one_post("本文\n\n\tタブ下げ"), ONE_URL).markdown
    assert _visible(md.strip("\n ")) == "本文\n\n    タブ下げ"


def test_spec_addon_205_i8_mentions_and_hashtags_mid_line_are_not_escaped():
    md = extract_article(_one_post("途中の #タグ と @user"), ONE_URL).markdown
    assert "途中の #タグ と @user" in md


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------


def test_spec_addon_205_i2_every_image_in_order_on_adjacent_lines():
    urls = [f"https://pbs.twimg.com/media/ORDER{n}.jpg" for n in range(4)]
    page = _one_post(
        "四枚 https://t.co/Med1a", text_range=[0, 2], media=[_media(u) for u in urls]
    )
    md = extract_article(page, ONE_URL).markdown
    assert md.strip() == "四枚\n\n" + "\n".join(f"![]({u})" for u in urls)


def test_spec_addon_205_i2_video_and_gif_give_their_poster_frame():
    video = "https://pbs.twimg.com/ext_tw_video_thumb/1/pu/img/POSTER.jpg"
    gif = "https://pbs.twimg.com/tweet_video_thumb/GIFPOSTER.jpg"
    page = _one_post(
        "動画 https://t.co/Med1a",
        text_range=[0, 2],
        media=[_media(video, "video"), _media(gif, "animated_gif")],
    )
    md = extract_article(page, ONE_URL).markdown
    assert md.strip() == f"動画\n\n![]({video})\n![]({gif})"


def test_spec_addon_205_image_only_post_is_its_images():
    page = _one_post("https://t.co/Med1a", text_range=[0, 0], media=[_media(ONE_IMAGE)])
    art = extract_article(page, ONE_URL)
    assert art.markdown.strip() == f"![]({ONE_IMAGE})"
    assert art.title == ONE_TITLE


def test_spec_addon_205_text_only_post_has_no_image_lines():
    art = extract_article(_one_post("文字だけの投稿"), ONE_URL)
    assert art.markdown.strip() == "文字だけの投稿"


def test_spec_addon_205_i9_non_http_image_is_skipped():
    page = _one_post(
        "画像 https://t.co/Med1a",
        text_range=[0, 2],
        media=[
            _media("javascript:alert(1)"),
            _media(ONE_IMAGE),
            _media("data:image/png;base64,AAAA"),
            _media("http://pbs.twimg.com/media/PLAIN.jpg"),
        ],
    )
    md = extract_article(page, ONE_URL).markdown
    assert md.strip() == f"画像\n\n![]({ONE_IMAGE})\n![](http://pbs.twimg.com/media/PLAIN.jpg)"


@pytest.mark.parametrize(
    "expanded",
    ["javascript:alert(1)", "data:text/html,hi", "ftp://example.com/f", "//example.com/x"],
)
def test_spec_addon_205_i9_non_http_expanded_url_stays_as_its_tco_link(expanded):
    page = _one_post(
        "見て https://t.co/AbC123",
        url_entities=[{"url": "https://t.co/AbC123", "expanded_url": expanded}],
    )
    md = extract_article(page, ONE_URL).markdown
    assert "<https://t.co/AbC123>" in md
    assert expanded not in md


@pytest.mark.parametrize(
    "fixture, url",
    [
        ("x_one.html", ONE_URL),
        ("x_two.html", TWO_URL),
        ("x_long.html", LONG_URL),
    ],
)
def test_spec_addon_205_i9_every_written_url_is_http(fixture, url):
    md = extract_article(_page(fixture), url).markdown
    links = _links(md)
    assert links
    for href, _ in links:
        assert href.startswith(("https://", "http://"))


# ---------------------------------------------------------------------------
# When the X extractor declines, the generic body stands
# ---------------------------------------------------------------------------


def test_spec_addon_205_i5_article_keeps_the_generic_body():
    page = _page("x_article.html")
    # With the article key gone, the same page is clipped as a post: the X
    # extractor reads this page and declines only because it is an article.
    as_post = extract_article(page.replace('\\"article\\":', '\\"not_article\\":'), ARTICLE_URL)
    assert as_post.markdown.strip() == "<https://x.com/i/article/2126557156761841664>"
    assert _outcome(page, ARTICLE_URL) == _generic(page, ARTICLE_ID)


def test_spec_addon_205_i5_one_copy_with_article_key_is_enough():
    page = _page("x_article.html")
    marker = '\\"article\\":'
    assert page.count(marker) >= 2
    head, _, tail = page.rpartition(marker)
    one_left = head.replace(marker, '\\"not_article\\":') + marker + tail
    assert one_left.count(marker) == 1
    as_post = extract_article(one_left.replace(marker, '\\"not_article\\":'), ARTICLE_URL)
    assert as_post.title == "柳岡亮｜LLMOマーケター (@yanagiokaryo) on X"
    assert _outcome(one_left, ARTICLE_URL) == _generic(one_left, ARTICLE_ID)


def _no_author(docs):
    for _, _, post in _copies(docs, ONE_ID):
        post.pop("core", None)


def _name_only(docs):
    for _, _, post in _copies(docs, ONE_ID):
        post["core"]["user_results"]["result"]["core"].pop("screen_name")


def _empty_post(docs):
    for _, _, post in _copies(docs, ONE_ID):
        post["details"]["full_text"] = ""
        post["details"]["display_text_range"] = [0, 0]
        post["media_entities2"] = []
        post["url_entities"] = []


def _bad_json(html: str) -> str:
    broken = html.replace('value:"{\\"data\\":', 'value:"{\\"data\\":,')
    assert broken != html
    return broken


def _outside_script(html: str) -> str:
    moved = html.replace("<script", "<div hidden").replace("</script>", "</div>")
    assert "<script" not in moved
    return moved


_LOGIN_WALL = (
    "<!DOCTYPE html><html><head><title>X</title></head><body>"
    "<main><h1>Log in to X</h1><p>Don't miss what's happening. People on X are "
    "the first to know. Sign in or create an account to see this post and the "
    "conversation around it.</p></main></body></html>"
)


@pytest.mark.parametrize(
    "name, make_page, url",
    [
        ("id not on the page", lambda: _page("x_one.html"), "https://x.com/mtmtharb/status/1234567890"),
        ("unparsable JSON", lambda: _bad_json(_page("x_one.html")), ONE_URL),
        ("results outside a script element", lambda: _outside_script(_page("x_one.html")), ONE_URL),
        ("login wall", lambda: _LOGIN_WALL, ONE_URL),
        ("no text and no media", lambda: _with_furniture(_rewrite(_fixture("x_one.html"), _empty_post)), ONE_URL),
        ("author missing", lambda: _with_furniture(_rewrite(_fixture("x_one.html"), _no_author)), ONE_URL),
        ("screen name missing", lambda: _with_furniture(_rewrite(_fixture("x_one.html"), _name_only)), ONE_URL),
    ],
)
def test_spec_addon_205_i6_i10_post_not_found_keeps_the_generic_body(name, make_page, url):
    _assert_clips_one(_page("x_one.html"))
    page = make_page()
    post_id = url.rsplit("/", 1)[-1]
    assert _outcome(page, url) == _generic(page, post_id), name


# ---------------------------------------------------------------------------
# The 100-byte floor and the body ceiling
# ---------------------------------------------------------------------------


def test_spec_addon_205_i7_post_under_100_bytes_is_returned():
    art = extract_article(_page("x_reply.html"), REPLY_URL)
    assert len(art.markdown.encode("utf-8")) < 100
    assert art.markdown.strip() == "Delicious sashimi hack"


def test_spec_addon_205_body_ceiling_still_applies(monkeypatch):
    monkeypatch.setattr("app.config.CLIP_MAX_BODY_BYTES", 120)
    with pytest.raises(ValueError, match="too large"):
        extract_article(_page("x_long.html"), LONG_URL)


def test_spec_addon_205_i7_short_body_from_another_extractor_is_passed_over():
    payload = json.dumps(
        {"props": {"pageProps": {"article": {"title": "Zenn", "bodyHtml": "<p>短い</p>"}}}}
    )
    page = (
        "<!doctype html><html><head><title>Zenn page</title></head><body>"
        f'<script id="__NEXT_DATA__" type="application/json">{payload}</script>'
        + _FURNITURE
        + "</body></html>"
    )
    outcome = _outcome(page, "https://zenn.dev/user/articles/abc123")
    assert outcome == _generic(page, "abc123")
    assert outcome[0] == "ok" and "stands in for the rendered page" in outcome[2]
