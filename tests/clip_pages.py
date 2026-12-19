"""A fake article site and a publish recorder for the multi-page clip tests.

Every page is served by a stand-in for ``fetch_html`` and extracted by a
stand-in for ``extract_article`` that returns the page's fixed Markdown, so
the tests decide each page's links and text exactly. The clip runs through
the real ``ClipWorker`` and the real ``_publish_clip``.
"""
from __future__ import annotations

import asyncio
import html as html_lib
import re
import sys
import time
import uuid
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlsplit

import app.main as main_module
from app.models import ClipJob
from app.routers.clips import _initial_content
from app.services import extractor as extractor_module
from app.services import fetcher as fetcher_module
from app.services.extractor import ExtractedArticle
from app.services.fetcher import FetchError, FetchResult
from app.services.frontmatter import parse
from app.services.worker import ClipTask, ClipWorker

DRIVE = "test-drive"
TITLE = "Article title"

NOTE_TEMPLATES = {
    "ja": "（ここまで {n} ページ分を取得しました。続き: <{url}>）",
    "en": "(Only {n} page(s) of this article could be fetched. It continues at <{url}>.)",
}


def note(locale: str, n: int, url: str) -> str:
    return NOTE_TEMPLATES[locale].format(n=n, url=url)


def longest_note_bytes() -> int:
    url = "https://" + "a" * (2048 - len("https://"))
    assert len(url.encode("utf-8")) == 2048
    return max(len(note(loc, 10, url).encode("utf-8")) for loc in NOTE_TEMPLATES)


def text(label: str, size: int = 700) -> str:
    """One paragraph of exactly ``size`` ASCII bytes, starting with ``label``."""
    filler = "abcdefghij" * (size // 10 + 2)
    out = (label + " " + filler)[:size]
    assert len(out.encode("utf-8")) == size and out == out.strip()
    return out


def same_url(a: str, b: str) -> bool:
    def key(u: str):
        s = urlsplit(u)
        return (
            (s.hostname or "").lower(),
            s.path.rstrip("/"),
            sorted(parse_qsl(s.query, keep_blank_values=True)),
        )

    return key(a) == key(b)


@dataclass
class Page:
    markdown: str
    links: tuple[str, ...] = ()
    head: str = ""
    body_html: str = ""
    final: str | None = None
    title: str = TITLE
    fetch_error: BaseException | None = None
    extract_error: BaseException | None = None
    raw_html: str | None = None
    xml_declaration: bool = False


@dataclass
class Run:
    job_id: int
    status: str
    fetched: list[str]
    fetch_times: list[float]
    extracted_urls: list[str]
    content: str | None
    renames: list[str]
    events: list[tuple[str, dict, str | None]]
    failures: list[str]

    @property
    def metadata(self) -> dict:
        assert self.content is not None, "nothing was published"
        return parse(self.content).metadata

    @property
    def body(self) -> str:
        assert self.content is not None, "nothing was published"
        return parse(self.content).body


_MARKER = re.compile(r"<!--clip-page-(\d+)-->")


class Site:
    """Fake pages keyed by URL, plus everything the worker did with them."""

    def __init__(self, monkeypatch, session_factory):
        self.session_factory = session_factory
        self.pages: list[Page] = []
        self.by_url: dict[str, int] = {}
        self.fetched: list[str] = []
        self.fetch_times: list[float] = []
        self.extracted_urls: list[str] = []
        self.puts: dict[str, list[str]] = {}
        self.renames: dict[str, list[str]] = {}
        self.events: list[tuple[str, dict, str | None]] = []
        self.failures: list[tuple[int, str]] = []
        self.placeholder_url: dict[str, str] = {}
        self.put_status: int | None = None
        self._wrap: tuple[str, str] | None = None
        self._calibration_rename: str | None = None
        _install(monkeypatch, self)

    # ---- fixture pages --------------------------------------------------

    def add(self, url: str, page: Page) -> None:
        self.pages.append(page)
        self.by_url[url] = len(self.pages) - 1

    def html_of(self, index: int) -> str:
        page = self.pages[index]
        marker = f"<!--clip-page-{index}-->"
        if page.raw_html is not None:
            return page.raw_html.replace("{marker}", marker)
        anchors = "".join(
            f'<p><a href="{html_lib.escape(h, quote=True)}">link</a></p>'
            for h in page.links
        )
        doc = (
            f"<html><head><title>{html_lib.escape(page.title)}</title>{page.head}"
            f"</head><body>{marker}<article><p>{html_lib.escape(page.markdown[:60])}"
            f"</p></article>{page.body_html}{anchors}</body></html>"
        )
        if page.xml_declaration:
            doc = '<?xml version="1.0" encoding="utf-8"?>\n' + doc
        return doc

    def _lookup(self, url: str) -> int | None:
        if url in self.by_url:
            return self.by_url[url]
        for known, index in self.by_url.items():
            if same_url(known, url) and urlsplit(known).scheme == urlsplit(url).scheme:
                return index
        return None

    async def fetch(self, url, *args, **kwargs):
        self.fetched.append(url)
        self.fetch_times.append(time.monotonic())
        index = self._lookup(url)
        if index is None:
            raise FetchError(f"no such page in the fixture: {url}")
        page = self.pages[index]
        if page.fetch_error is not None:
            raise page.fetch_error
        return FetchResult(
            page.final or url,
            "text/html; charset=utf-8",
            self.html_of(index).encode("utf-8"),
        )

    def extract(self, html, url=None, *args, **kwargs):
        self.extracted_urls.append(url)
        match = _MARKER.search(html or "")
        # Pasted HTML is sanitized before extraction, which strips the comment.
        index = int(match.group(1)) if match else self._lookup(url or "")
        if index is None:
            raise ValueError("fixture page marker not found")
        page = self.pages[index]
        if page.extract_error is not None:
            raise page.extract_error
        return ExtractedArticle(title=page.title, markdown=page.markdown)

    # ---- the publish side -----------------------------------------------

    def internal_client_class(self):
        site = self

        class Recorder:
            def __init__(self, credential=None):
                pass

            async def get_file_content(self, file_id):
                url = site.placeholder_url.get(file_id, "https://placeholder.example/")
                return _initial_content(url)

            async def put_file_content(self, file_id, content, if_match):
                site.puts.setdefault(file_id, []).append(content)
                if site.put_status is not None:
                    from app.internal_client import InternalAPIError

                    raise InternalAPIError(site.put_status, "forced")
                return '"etag"'

            async def rename_file(self, file_id, new_filename):
                site.renames.setdefault(file_id, []).append(new_filename)
                return {}

            async def emit_addon_event(self, event, data, drive=None):
                site.events.append((event, data, drive))

        return Recorder

    # ---- running clips --------------------------------------------------

    def insert_job(self, url: str) -> ClipTask:
        s = self.session_factory()
        try:
            job = ClipJob(
                file_id="pending", viewer_id="v1", drive=DRIVE, url=url, status="fetching"
            )
            s.add(job)
            s.commit()
            s.refresh(job)
            job.file_id = f"f{job.id}"
            s.commit()
            job_id = job.id
        finally:
            s.close()
        self.placeholder_url[f"f{job_id}"] = url
        return ClipTask(job_id, f"f{job_id}", "v1", url, "", drive=DRIVE)

    def status(self, job_id: int) -> str:
        s = self.session_factory()
        try:
            return s.get(ClipJob, job_id).status
        finally:
            s.close()

    def worker(self) -> ClipWorker:
        async def on_fail(task, reason):
            self.failures.append((task.job_id, reason))

        return ClipWorker(
            on_done=main_module._publish_clip,
            on_fail=on_fail,
            session_factory=self.session_factory,
        )

    async def wait_done(self, tasks: list[ClipTask], timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if all(self.status(t.job_id) != "fetching" for t in tasks):
                break
            await asyncio.sleep(0.05)
        settle = time.monotonic() + 1.0
        while time.monotonic() < settle:
            if all(self._announced(t) for t in tasks):
                break
            await asyncio.sleep(0.05)

    def _announced(self, task: ClipTask) -> bool:
        return any(data.get("job_id") == task.job_id for _, data, _ in self.events) or any(
            job_id == task.job_id for job_id, _ in self.failures
        )

    def _reset_records(self) -> None:
        self.fetched.clear()
        self.fetch_times.clear()
        self.extracted_urls.clear()

    def run_of(self, task: ClipTask) -> Run:
        puts = self.puts.get(task.file_id, [])
        return Run(
            job_id=task.job_id,
            status=self.status(task.job_id),
            fetched=list(self.fetched),
            fetch_times=list(self.fetch_times),
            extracted_urls=list(self.extracted_urls),
            content=puts[-1] if puts else None,
            renames=list(self.renames.get(task.file_id, [])),
            events=[e for e in self.events if e[1].get("job_id") == task.job_id],
            failures=[r for j, r in self.failures if j == task.job_id],
        )

    async def run_task(self, task: ClipTask, timeout: float = 15.0) -> Run:
        await self.calibrate()
        self._reset_records()
        self.placeholder_url.setdefault(task.file_id, task.url)
        w = self.worker()
        await w.enqueue(task)
        w.start()
        try:
            await self.wait_done([task], timeout)
        finally:
            await w.stop()
        return self.run_of(task)

    async def clip(self, url: str, timeout: float = 15.0) -> Run:
        await self.calibrate()
        return await self.run_task(self.insert_job(url), timeout)

    # ---- what the publisher does with a given body ----------------------

    async def calibrate(self) -> None:
        if self._wrap is not None:
            return
        sentinel = "CALIBRATION-" + "c" * 200
        url = f"https://calibration-{uuid.uuid4().hex[:8]}.example/one"
        self.add(url, Page(markdown=sentinel))
        task = self.insert_job(url)
        self._wrap = ("", "")
        self._reset_records()
        w = self.worker()
        await w.enqueue(task)
        w.start()
        try:
            await self.wait_done([task], 10.0)
        finally:
            await w.stop()
        content = self.puts[task.file_id][-1]
        body = parse(content).body
        prefix, _, suffix = body.partition(sentinel)
        assert _ != "", "calibration body was not published"
        self._wrap = (prefix, suffix)
        self._calibration_rename = self.renames.get(task.file_id, [None])[-1]
        self._reset_records()

    def published(self, body: str) -> str:
        """The body as the publisher writes a clip whose Markdown is ``body``."""
        assert self._wrap is not None
        return self._wrap[0] + body + self._wrap[1]

    @property
    def title_rename(self) -> str | None:
        """What a clip titled ``TITLE`` is renamed to."""
        return self._calibration_rename


def _install(monkeypatch, site: Site) -> None:
    original_fetch = fetcher_module.fetch_html
    original_extract = extractor_module.extract_article
    for name, module in list(sys.modules.items()):
        if module is None or not (name == "app" or name.startswith("app.")):
            continue
        if getattr(module, "fetch_html", None) is original_fetch:
            monkeypatch.setattr(module, "fetch_html", site.fetch)
        if getattr(module, "extract_article", None) is original_extract:
            monkeypatch.setattr(module, "extract_article", site.extract)
    monkeypatch.setattr(main_module, "InternalClient", site.internal_client_class())


def stub_dns(monkeypatch) -> None:
    import socket

    def fake(host, *args, **kwargs):
        return [(0, 0, 0, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)


def assert_published(
    site: Site,
    run: Run,
    paragraphs: list[str],
    *,
    pages: int | None,
    missing: str | None = None,
    locale: str | None = None,
) -> None:
    """The clip ended ready with this body and record.

    ``pages`` None means a single-page clip (no ``pages`` key). ``locale``
    None accepts the note in either language, for clips whose request had
    no language.
    """
    assert run.status == "ready", (run.status, run.failures)
    assert run.failures == [], run.failures
    metadata = run.metadata
    keys = list(metadata)
    joined = "\n\n".join(paragraphs)
    if pages is None:
        assert "pages" not in metadata, metadata
    else:
        assert metadata.get("pages") == pages, metadata
        assert keys.index("created") < keys.index("pages"), keys
    if missing is None:
        assert "pages_missing_from" not in metadata, metadata
        assert run.body == site.published(joined), (run.body, site.published(joined))
        return
    assert metadata.get("pages_missing_from") == missing, metadata
    assert keys.index("pages") < keys.index("pages_missing_from"), keys
    locales = [locale] if locale else list(NOTE_TEMPLATES)
    expected = {
        site.published(joined + "\n\n" + note(loc, pages, missing)) for loc in locales
    }
    assert run.body in expected, run.body[-300:]
