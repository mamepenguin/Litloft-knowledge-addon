"""Pages and a harness for the X Web Clip tests.

Fixtures
--------
``fixtures/x_bot_*.html`` are real X pages measured on 2026-12-21, fetched as
``Twitterbot/1.0`` (the JavaScript-disabled shell: as a browser), pruned to the
``<title>`` and the one script that carries ``$_TSR.router=``. Every router
entry the page carries is kept.

Every page this module builds from them with ``set_field`` / ``drop_field`` /
``with_*`` is SYNTHETIC: one field of a measured page is rewritten, so the
page keeps the shape X served. The synthetic cases are the ones no measured
page covers (two entries on one page, a photo-only post, a photo page with a
wrong canonicalPath or selectedIndex, a non-http media URL, an undecodable
field, a ``status`` other than ``available``, a post with four photos, the
second photo of the long post).

The harness runs the real ``ClipWorker``, the real ``extract_article`` and
the real publisher, with a fake ``fetch_html`` that records every request.
The expected bodies are written by hand against what each page says.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from markdown_it import MarkdownIt
from mdit_py_plugins.tasklists import tasklists_plugin

import app.main as main_module
from app.models import ClipJob
from app.services.extractor import extract_article as REAL_EXTRACT_ARTICLE
from app.services.fetcher import FetchError, FetchResult
from app.services.worker import ClipTask, ClipWorker
from tests.clip_pages import DRIVE, Run, Site

FIXTURES = Path(__file__).parent / "fixtures"

TWITTERBOT = "Twitterbot/1.0"
EMPTY_BODY = "extract: empty article body"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def golden(name: str) -> str:
    return fixture(name).strip()


# ---------------------------------------------------------------------------
# What a logged-out X page shows around a post, which must never be clipped.
# The generic pipeline reads it (it is long enough to be published), so a
# clip that fell back to the generic pipeline would carry these words.
# ---------------------------------------------------------------------------

X_OWN_WORDS = (
    "JavaScript is disabled",
    "Log in",
    "Sign up",
    "Relevant people",
    "Terms of Service",
    "Privacy Policy",
    "Cookie Policy",
    "Show translation",
    "127,384 Views",
)

_FURNITURE = (
    "<main><article>"
    "<h1>Log in</h1><p>Sign up now. We've detected that JavaScript is disabled in "
    "this browser.</p>"
    "<span>Show translation</span><time>4:09 PM · Dec 11, 2026</time>"
    "<span>127,384 Views</span>"
    "<h2>Relevant people</h2>"
    "<p>This paragraph stands in for the rendered page around the post. It is "
    "long enough that the generic pipeline keeps it and publishes a body of its "
    "own, so a fallback can be told apart from a clip that failed. Terms of "
    "Service, Privacy Policy and Cookie Policy follow.</p>"
    '<a href="?page=2">next</a>'
    "</article></main>"
)
GENERIC_MARK = "stands in for the rendered page"


def with_furniture(html: str, follow_link: bool = False) -> str:
    """``follow_link`` adds a link the generic page walk would follow."""
    furniture = _FURNITURE if follow_link else _FURNITURE.replace(
        '<a href="?page=2">next</a>', ""
    )
    return html.replace("<body>", "<body>" + furniture, 1)


# ---------------------------------------------------------------------------
# Editing the router script of a page (SYNTHETIC pages)
# ---------------------------------------------------------------------------

_SCRIPT = re.compile(r"<script[^>]*>(?:(?!</script>).)*</script>", re.S)


def _router_span(html: str) -> tuple[int, int]:
    for m in _SCRIPT.finditer(html):
        if "$_TSR.router=" in m.group(0):
            return m.start(), m.end()
    raise AssertionError("page carries no router script")


def edit_router(html: str, fn) -> str:
    start, end = _router_span(html)
    return html[:start] + fn(html[start:end]) + html[end:]


def drop_router(html: str) -> str:
    """The page without the stream (its other scripts stay)."""
    start, end = _router_span(html)
    return html[:start] + html[end:]


def with_router_of(html: str, other: str) -> str:
    """``html`` with the stream script of ``other`` placed before its first script.

    ``html`` should carry no stream of its own (see ``drop_router``).
    """
    start, end = _router_span(other)
    at = html.index("<script")
    return html[:at] + other[start:end] + html[at:]


def js(text: str) -> str:
    """A JavaScript string literal, safe inside a ``<script>`` element."""
    return json.dumps(text, ensure_ascii=False).replace("<", "\\u003c")


def _string_end(s: str, i: int) -> int:
    assert s[i] == '"'
    j = i + 1
    while s[j] != '"':
        j += 2 if s[j] == "\\" else 1
    return j + 1


def _value_end(s: str, i: int) -> int:
    m = re.compile(r"\$R\[\d+\]").match(s, i)
    if m:
        j = m.end()
        if j < len(s) and s[j] == "=":
            return _value_end(s, j + 1)
        return j
    if s[i] == '"':
        return _string_end(s, i)
    if s[i] in "{[":
        depth, j = 0, i
        while True:
            c = s[j]
            if c == '"':
                j = _string_end(s, j)
                continue
            if c in "{[":
                depth += 1
            elif c in "}]":
                depth -= 1
                if depth == 0:
                    return j + 1
            j += 1
    j = i
    while s[j] not in ",}]":
        j += 1
    return j


def _fields(s: str, name: str, after: str | None = None) -> list[tuple[int, int, int]]:
    """(start of ``,name:``, start of value, end of value) of every match."""
    out = []
    for m in re.finditer(r"(?<=,)" + re.escape(name) + ":", s):
        value_start = m.end()
        value_end = _value_end(s, value_start)
        if after is not None and not re.match(after, s[value_end:]):
            continue
        out.append((m.start() - 1, value_start, value_end))
    return out


def get_field(s: str, name: str, after: str | None = None) -> str:
    found = _fields(s, name, after)
    assert found, f"no field {name}"
    _, a, b = found[0]
    return s[a:b]


def set_field(html: str, name: str, literal: str, after: str | None = None) -> str:
    """Replace the value of every ``,name:`` of the router script."""

    def fn(s: str) -> str:
        found = _fields(s, name, after)
        assert found, f"no field {name}"
        for _, a, b in reversed(found):
            s = s[:a] + literal + s[b:]
        return s

    return edit_router(html, fn)


def drop_field(html: str, name: str, after: str | None = None) -> str:
    def fn(s: str) -> str:
        found = _fields(s, name, after)
        assert found, f"no field {name}"
        for k, _, b in reversed(found):
            s = s[:k] + s[b:]
        return s

    return edit_router(html, fn)


def set_text(html: str, text: str) -> str:
    return set_field(html, "text", js(text))


def set_description(html: str, text: str | None) -> str:
    if text is None:
        return drop_field(html, "description")
    return set_field(html, "description", js(text))


def set_flag(html: str, name: str, value: bool) -> str:
    return set_field(html, name, "!0" if value else "!1")


def set_screen_name(html: str, name: str) -> str:
    """The post's own screenName (the one followed by ``status``)."""
    return set_field(html, "screenName", js(name), after=r',status:')


def set_image_url(html: str, url: str | None) -> str:
    """``headMetadata.image.url``; ``None`` removes the key."""

    def fn(s: str) -> str:
        found = _fields(s, "image", after=None)
        # headMetadata.image is the object that carries ``isContent``
        for k, a, b in found:
            if "isContent" in s[a:b]:
                inner = s[a:b]
                m = list(re.finditer(r',url:"(?:[^"\\]|\\.)*"', inner))[-1]
                repl = "" if url is None else f",url:{js(url)}"
                return s[:a] + inner[: m.start()] + repl + inner[m.end():] + s[b:]
        raise AssertionError("no headMetadata.image")

    return edit_router(html, fn)


def get_image_url(html: str) -> str:
    s = html[slice(*_router_span(html))]
    for _, a, b in _fields(s, "image"):
        if "isContent" in s[a:b]:
            return re.findall(r',url:"((?:[^"\\]|\\.)*)"', s[a:b])[-1]
    raise AssertionError("no headMetadata.image")


def _renumber(text: str, offset: int) -> str:
    return re.sub(r"\$R\[(\d+)\]", lambda m: f"$R[{int(m.group(1)) + offset}]", text)


def _entry_of(s: str) -> str:
    """The ``l:`` object of the route match that carries the focal post."""
    for _, a, b in _fields(s, "l"):
        if "focalTweetId" in s[a:b] and "metadata:" in s[a:b]:
            return s[a:b]
    raise AssertionError("no entry")


_MATCH_START = re.compile(r'\$R\[\d+\]=\{i:"#\$username#status#\$id##')


def with_entry_before(html: str, other_html: str, offset: int) -> str:
    """``html`` with the route entry of ``other_html`` inserted before its own."""
    entry = _entry_of(other_html[slice(*_router_span(other_html))])
    entry = _renumber(entry, offset)
    match = (
        f'$R[{offset}]={{i:"#$username#status#$id##other#status#0#{{}}",u:1,'
        f's:"success",l:{entry},ssr:"data-only"}},'
    )

    def fn(s: str) -> str:
        m = _MATCH_START.search(s)
        assert m, "no status route match"
        return s[: m.start()] + match + s[m.start():]

    return edit_router(html, fn)


def with_own_entry_twice(html: str, new_text: str, offset: int = 1000) -> str:
    """The page with a second entry of the same post, carrying another text.

    The copy is placed BEFORE the real entry, so the real one is second in
    document order.
    """
    first = set_text(html, new_text)
    return with_entry_before(html, first, offset)


# ---------------------------------------------------------------------------
# Photo pages (SYNTHETIC unless used as fixtures)
# ---------------------------------------------------------------------------


def photo_page(
    user: str,
    post_id: str,
    n: int,
    media_url: str | None,
    *,
    media_type: str = "photo",
    canonical: str | None = None,
    index: int | None = None,
) -> str:
    """A photo page of ``/photo/n``, built from the measured ``/photo/2`` page."""
    html = fixture("x_bot_two_photo2.html")
    html = set_field(html, "canonicalPath", js(canonical or f"/{user}/status/{post_id}"))
    html = set_field(html, "selectedIndex", str(n - 1 if index is None else index))
    if media_url is None:
        html = set_field(html, "selectedMedia", "null")
    else:
        html = set_field(
            html,
            "selectedMedia",
            "$R[912]={ext_alt_text:null,media_url_https:%s,"
            "original_info:$R[913]={height:2048,width:2048},type:%s}"
            % (js(media_url), js(media_type)),
        )
    return html


def media_url(image_id: str) -> str:
    return f"https://pbs.twimg.com/media/{image_id}.jpg"


# ---------------------------------------------------------------------------
# Posts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Post:
    user: str
    post_id: str
    status_page: str
    photo_pages: tuple[str, ...]  # pages of /photo/2, /photo/3, ... in order

    @property
    def url(self) -> str:
        return f"https://x.com/{self.user}/status/{self.post_id}"

    def photo_url(self, n: int) -> str:
        return f"{self.url}/photo/{n}"


def _photo_pages_one() -> tuple[str, ...]:
    return (fixture("x_bot_one_photo2_null.html"),)


ONE = Post("mtmtharb", "2131280117779546352", fixture("x_bot_one.html"), _photo_pages_one())
TWO = Post(
    "mtmtharb",
    "2104858727086227837",
    fixture("x_bot_two.html"),
    (fixture("x_bot_two_photo2.html"), fixture("x_bot_two_photo3_null.html")),
)
LONG_ID = "2111436901140004968"
LONG = Post(
    "mtmtharb",
    LONG_ID,
    fixture("x_bot_long.html"),
    # SYNTHETIC: the long post has two photos (the 205 fixture
    # x_long.html carries both); no photo page of it was measured, so /photo/2
    # and /photo/3 are built from the measured pages of the two-photo post.
    (
        photo_page("mtmtharb", LONG_ID, 2, media_url("HU1Uq12bQAAKm1t")),
        photo_page("mtmtharb", LONG_ID, 3, None),
    ),
)
REPLY = Post("auskyn", "2131308011285061721", fixture("x_bot_reply.html"), ())
ARTICLE = Post("yanagiokaryo", "2128606624105517400", fixture("x_bot_article.html"), ())
AMP_TEXT = Post("statusisdown", "2133393988560269414", fixture("x_bot_amp_text.html"), ())
AMP_REPLY = Post("ATT", "2110017738999513205", fixture("x_bot_amp_reply.html"), ())

ONE_IMAGE = media_url("HZPT-CfbQAEoSeY")
TWO_IMAGES = [media_url("HTX12Hma4AAiqFG"), media_url("HTX12HnaUAAAQ5D")]

TITLES = {
    "ONE": "まみ｜ラクうまレシピ (@mtmtharb) on X",
    "REPLY": "𝓐𝒖𝒔𝒌𝒚𝒏⚡️ (@auskyn) on X",
    "AMP_TEXT": "Status Is DOWN (@statusisdown) on X",
    "AMP_REPLY": "AT&T (@ATT) on X",
}


def replace(post: Post, **kw) -> Post:
    data = {
        "user": post.user,
        "post_id": post.post_id,
        "status_page": post.status_page,
        "photo_pages": post.photo_pages,
    }
    data.update(kw)
    return Post(**data)


# ---------------------------------------------------------------------------
# Rendering and comparing Markdown, as the preview does
# ---------------------------------------------------------------------------


def _md() -> MarkdownIt:
    return MarkdownIt("js-default", {"html": False, "linkify": True}).use(tasklists_plugin)


def render(markdown: str) -> str:
    return _md().render(markdown)


def visible(markdown: str) -> str:
    """The text the preview shows, each hard break as a newline.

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


def links(markdown: str) -> list[tuple[str, str]]:
    """(href, link text) of every link and image; an image's text is empty."""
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


def image_lines(markdown: str) -> list[str]:
    return re.findall(r"^!\[\]\(([^)]*)\)$", markdown, re.M)


def split_images(markdown: str) -> tuple[str, list[str]]:
    """The body without its trailing image lines, and those lines' URLs."""
    lines = markdown.rstrip("\n").split("\n")
    images: list[str] = []
    while lines and re.fullmatch(r"!\[\]\([^)]*\)", lines[-1]):
        images.insert(0, re.fullmatch(r"!\[\]\(([^)]*)\)", lines[-1]).group(1))
        lines.pop()
    return "\n".join(lines).rstrip("\n"), images


# ---------------------------------------------------------------------------
# The harness
# ---------------------------------------------------------------------------


class XSite(Site):
    """Real worker, real extractor, real publisher; a fake network.

    ``serve(url, page)`` registers what ``fetch_html`` answers for an exact
    URL: bytes or str (a 200 HTML page), or an exception to raise. A URL that
    was not served raises ``FetchError``, which is what a missing page is.
    """

    def __init__(self, monkeypatch, session_factory):
        self.served: dict[str, object] = {}
        self.fetch_kwargs: list[dict] = []
        self.in_flight = 0
        self.max_in_flight = 0
        super().__init__(monkeypatch, session_factory)

    def serve(self, url: str, page) -> None:
        self.served[url] = page

    def serve_post(self, post: Post, *, url: str | None = None, furniture: bool = True) -> str:
        """Serve the status page and every photo page of ``post``."""
        url = url or post.url
        page = (
            with_furniture(post.status_page, follow_link=True)
            if furniture
            else post.status_page
        )
        self.serve(url, page)
        for n, photo in enumerate(post.photo_pages, start=2):
            self.serve(post.photo_url(n), photo)
        return url

    async def fetch(self, url, *args, **kwargs):
        self.fetch_kwargs.append(dict(kwargs))
        self.fetched.append(url)
        self.fetch_times.append(time.monotonic())
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0.02)
            page = self.served.get(url)
            if isinstance(page, list):
                # One answer per request; the last one repeats.
                page = page.pop(0) if len(page) > 1 else page[0]
            if page is None:
                raise FetchError(f"no such page in the fixture: {url}")
            if isinstance(page, BaseException):
                raise page
            if isinstance(page, str):
                page = page.encode("utf-8")
            return FetchResult(url, "text/html; charset=utf-8", page)
        finally:
            self.in_flight -= 1

    def extract(self, html, url=None, *args, **kwargs):
        return REAL_EXTRACT_ARTICLE(html, url, *args, **kwargs)

    def _reset_records(self) -> None:
        super()._reset_records()
        self.fetch_kwargs.clear()

    @property
    def user_agents(self) -> list[str | None]:
        return [kw.get("user_agent") for kw in self.fetch_kwargs]

    def worker(self) -> ClipWorker:
        async def on_fail(task, reason):
            self.failures.append((task.job_id, reason))
            await main_module._publish_fail(task, reason)

        return ClipWorker(
            on_done=main_module._publish_clip,
            on_fail=on_fail,
            session_factory=self.session_factory,
        )

    async def clip(self, url: str, timeout: float = 30.0) -> Run:
        task = self.insert_job(url)
        w = self.worker()
        await w.enqueue(task)
        w.start()
        try:
            await self.wait_done([task], timeout)
        finally:
            await w.stop()
        return self.run_of(task)

    def job_row(self, job_id: int) -> tuple[str, int, str | None]:
        s = self.session_factory()
        try:
            job = s.get(ClipJob, job_id)
            return job.status, job.retry_count, job.error
        finally:
            s.close()

    async def first_attempt(
        self, url: str, calls: int, *, settle: float = 1.0, timeout: float = 8.0
    ) -> tuple[str, int]:
        """(job status, retry_count) shortly after the attempt's ``calls``-th request.

        Whatever the worker does with a failed fetch, a clip of an X post and a
        clip of any other site are compared at the same moment of their attempt.
        """
        task = self.insert_job(url)
        w = self.worker()
        await w.enqueue(task)
        w.start()
        try:
            deadline = time.monotonic() + timeout
            while len(self.fetched) < calls and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert len(self.fetched) >= calls, self.fetched
            await asyncio.sleep(settle)
            status, retry_count, _ = self.job_row(task.job_id)
        finally:
            await w.stop()
        return status, retry_count


def ready_events(run: Run) -> list[dict]:
    return [d for name, d, _ in run.events if name == "knowledge.clip.ready"]


def failed_events(run: Run) -> list[dict]:
    return [d for name, d, _ in run.events if name == "knowledge.clip.failed"]


def clipped(run: Run) -> str:
    """The clip's Markdown as published (without the frontmatter)."""
    assert run.status == "ready", (run.status, run.failures)
    return run.body.strip()
