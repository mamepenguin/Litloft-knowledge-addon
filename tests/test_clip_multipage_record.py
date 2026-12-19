"""Acceptance tests for SPEC-ADDON-217: a clip that could not get every page says so.

Also the SPEC-ADDON-216 stops that end a walk incomplete, which are what
produce that record.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

import pytest

import app.config as config
from app.models import ClipJob
from app.services.fetcher import BlockedURL, FetchError
from app.services.frontmatter import parse
from app.services.worker import ClipWorker
from tests.clip_pages import (
    DRIVE,
    Page,
    Site,
    assert_published,
    longest_note_bytes,
    stub_dns,
    text,
)
from tests.conftest import FakeInternalClient

pytestmark = pytest.mark.asyncio


@pytest.fixture()
def site(monkeypatch, knowledge_db):
    stub_dns(monkeypatch)
    return Site(monkeypatch, knowledge_db)


P1 = text("Page one body.")
P2 = text("Page two body.")
P3 = text("Page three body.")


# ---------------------------------------------------------------------------
# Step 6: every stop other than the two complete ones names page k
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(FetchError("upstream answered 503"), id="fetch-error"),
        pytest.param(BlockedURL("blocked address"), id="blocked-url"),
        pytest.param(RuntimeError("connection reset"), id="other-exception"),
    ],
)
async def test_spec_addon_217_i6_a_page_two_that_cannot_be_fetched_is_recorded(
    site, caplog, error
):
    caplog.set_level(logging.INFO)
    base = "https://fetch-fails.example/articles/100"
    site.add(base, Page(P1, links=("?page=2#top",)))
    site.add(base + "?page=2", Page(P2, fetch_error=error))

    run = await site.clip(base)

    assert run.fetched == [base, base + "?page=2"]
    assert_published(site, run, [P1], pages=1, missing=base + "?page=2")
    assert any(
        r.levelno >= logging.WARNING and base + "?page=2" in r.getMessage()
        for r in caplog.records
    )
    assert str(error) in caplog.text


async def test_spec_addon_217_i5_a_page_three_that_fails_keeps_pages_one_and_two(site):
    base = "https://page-three-fails.example/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2, links=("?page=3",)))
    site.add(base + "?page=3", Page(P3, fetch_error=FetchError("timed out")))

    run = await site.clip(base, timeout=20)

    assert run.fetched == [base, base + "?page=2", base + "?page=3"]
    assert_published(site, run, [P1, P2], pages=2, missing=base + "?page=3")


async def test_spec_addon_217_i10_a_page_sending_the_reader_back_to_page_one_is_missing(
    site,
):
    base = "https://sent-back.example/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2, final=base))

    run = await site.clip(base)

    assert run.fetched == [base, base + "?page=2"]
    assert_published(site, run, [P1], pages=1, missing=base + "?page=2")


async def test_spec_addon_217_i10_a_redirect_to_a_final_url_already_returned_is_missing(
    site,
):
    h = "https://sent-back-final.example"
    site.add(
        h + "/s/1",
        Page(P1, final=h + "/articles/100", links=("/articles/100?page=2",)),
    )
    site.add(h + "/articles/100?page=2", Page(P2, final=h + "/articles/100/"))

    run = await site.clip(h + "/s/1")

    assert run.fetched == [h + "/s/1", h + "/articles/100?page=2"]
    assert_published(site, run, [P1], pages=1, missing=h + "/articles/100?page=2")


async def test_spec_addon_217_i10_a_redirect_to_page_two_from_page_three_is_missing(site):
    base = "https://three-to-two.example/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2, links=("?page=3",)))
    site.add(base + "?page=3", Page(P3, final=base + "?page=2"))

    run = await site.clip(base, timeout=20)

    assert run.fetched == [base, base + "?page=2", base + "?page=3"]
    assert_published(site, run, [P1, P2], pages=2, missing=base + "?page=3")


@pytest.mark.parametrize(
    "final",
    [
        pytest.param("http://SAME-URL.example/articles/100/?page=2", id="same-as-itself"),
        pytest.param("https://same-url.example/articles/100?page=2&from=r", id="new-url"),
    ],
)
async def test_spec_addon_217_i10_a_redirect_not_back_to_an_earlier_page_is_joined(
    site, final
):
    base = "https://same-url.example/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2, final=final))

    run = await site.clip(base)

    assert run.fetched == [base, base + "?page=2"]
    assert run.extracted_urls == [base, final]
    assert_published(site, run, [P1, P2], pages=2)


async def test_spec_addon_217_i10_a_page_ending_on_another_host_is_missing(site):
    base = "https://leaves-host.example/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(
        base + "?page=2",
        Page(P2, final="https://login.other.example/wall?next=/articles/100"),
    )

    run = await site.clip(base)

    assert run.fetched == [base, base + "?page=2"]
    assert_published(site, run, [P1], pages=1, missing=base + "?page=2")


async def test_spec_addon_217_i10_a_page_whose_extraction_raises_is_missing(site):
    base = "https://extract-fails.example/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2, extract_error=ValueError("too large")))

    run = await site.clip(base)

    assert run.fetched == [base, base + "?page=2"]
    assert_published(site, run, [P1], pages=1, missing=base + "?page=2")


# ---------------------------------------------------------------------------
# Step 6: a page's own text against CLIP_MIN_PAGE_NEW_BYTES (500)
# ---------------------------------------------------------------------------

_FOOT = "Copyright 2026 Example News Corporation. All rights reserved worldwide."

_OWN_TEXT = [
    ("one-paragraph-500", [text("Own.", 500)], True),
    ("one-paragraph-499", [text("Own.", 499)], False),
    ("two-paragraphs-250-250", [text("Own a.", 250), text("Own b.", 250)], True),
    ("two-paragraphs-250-249", [text("Own a.", 250), text("Own b.", 249)], False),
    ("multibyte-501", ["あ" * 167], True),
    ("multibyte-498", ["あ" * 166], False),
]


@pytest.mark.parametrize(
    ("own", "obtained"),
    [pytest.param(o, ok, id=i) for i, o, ok in _OWN_TEXT],
)
async def test_spec_addon_216_page_two_needs_500_bytes_of_its_own_text(
    site, request, own, obtained
):
    base = f"https://own-{request.node.callspec.id}.example/articles/100"
    md1 = "\n\n".join([P1, _FOOT])
    md2 = "\n\n".join([_FOOT, *own, _FOOT])
    site.add(base, Page(md1, links=("?page=2",)))
    site.add(base + "?page=2", Page(md2))

    run = await site.clip(base)

    assert run.fetched == [base, base + "?page=2"]
    if obtained:
        assert_published(site, run, [P1, *own], pages=2)
    else:
        assert_published(site, run, [md1], pages=1, missing=base + "?page=2")


async def test_spec_addon_216_a_page_two_repeating_page_one_is_missing(site):
    base = "https://repeats-page-one.example/articles/100"
    md1 = "\n\n".join([P1, _FOOT])
    md2 = "\n\n".join([P1, text("A caption for photo two.", 100), _FOOT])
    site.add(base, Page(md1, links=("?photo=2",)))
    site.add(base + "?photo=2", Page(md2))

    run = await site.clip(base)

    assert run.fetched == [base, base + "?photo=2"]
    assert_published(site, run, [md1], pages=1, missing=base + "?photo=2")


_LONG_TITLE = "# " + " ".join(["Long article title"] * 30)
_TITLE_1 = _LONG_TITLE + "（1/2 ページ）"
_TITLE_2 = _LONG_TITLE + "（2/2 ページ）"
_SECTION = "## Section 2 of the article"
_AFTER_TITLE = text("Page one, after the title.")

_OWN_TEXT_AFTER_TITLE = [
    ("title-only", [], False),
    ("own-500", [text("Own.", 500)], True),
    ("own-499", [text("Own.", 499)], False),
    ("section-and-own-500", [_SECTION, text("Own.", 500 - len(_SECTION))], True),
    ("section-and-own-499", [_SECTION, text("Own.", 499 - len(_SECTION))], False),
]


@pytest.mark.parametrize(
    ("own", "obtained"),
    [pytest.param(o, ok, id=i) for i, o, ok in _OWN_TEXT_AFTER_TITLE],
)
async def test_spec_addon_216_i7b_a_repeat_of_page_ones_title_is_not_own_text(
    site, request, own, obtained
):
    assert len(_TITLE_2.encode("utf-8")) > 500
    base = f"https://own-title-{request.node.callspec.id}.example/articles/100"
    md1 = "\n\n".join([P1, _TITLE_1, _AFTER_TITLE, _FOOT])
    md2 = "\n\n".join([_TITLE_2, *own, _FOOT])
    site.add(base, Page(md1, links=("?page=2",)))
    site.add(base + "?page=2", Page(md2))

    run = await site.clip(base)

    assert run.fetched == [base, base + "?page=2"]
    if obtained:
        assert_published(site, run, [P1, _TITLE_1, _AFTER_TITLE, *own], pages=2)
    else:
        assert_published(site, run, [md1], pages=1, missing=base + "?page=2")


# ---------------------------------------------------------------------------
# Step 6 and I8: the body with the longest note never exceeds the limit
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("over", [pytest.param(0, id="at-limit"), pytest.param(1, id="one-over")])
async def test_spec_addon_216_i8_page_two_is_joined_only_while_the_body_fits(site, over):
    limit = config.CLIP_MAX_BODY_BYTES
    p2_size = limit - len(P1) - 2 - 2 - longest_note_bytes() + over
    p2 = text("Long page two.", p2_size)
    base = f"https://size-{over}.example/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(p2))

    run = await site.clip(base)

    assert run.fetched == [base, base + "?page=2"]
    if over:
        assert_published(site, run, [P1], pages=1, missing=base + "?page=2")
    else:
        assert_published(site, run, [P1, p2], pages=2)
    assert len(run.body.encode("utf-8")) <= limit + len(site.published("").encode("utf-8"))


# ---------------------------------------------------------------------------
# I6: following never fails the job; the publish step still can
# ---------------------------------------------------------------------------


async def test_spec_addon_217_i6_a_failed_write_after_following_fails_the_job(site):
    base = "https://write-fails.example/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2))
    await site.calibrate()
    site.put_status = 500

    run = await site.clip(base)

    assert run.status == "failed"
    assert run.fetched == [base, base + "?page=2"]
    written = parse(run.content)
    assert written.metadata.get("pages") == 2
    assert P2 in written.body


# ---------------------------------------------------------------------------
# Step 1 and I5b: the language of the note
# ---------------------------------------------------------------------------


class _FakeWorker:
    def __init__(self):
        self.enqueued = []

    async def enqueue(self, task):
        self.enqueued.append(task)

    def start(self):
        pass

    async def stop(self):
        pass

    def reclaim_stale_jobs(self):
        return []


@pytest.fixture()
def clips_endpoint(monkeypatch, client):
    import app.main as main
    import app.routers.clips as clips_router

    fake = _FakeWorker()
    monkeypatch.setattr(main, "_worker", fake)
    FakeInternalClient.accessible_drives_override = [DRIVE]
    FakeInternalClient.captured_text_writes = []
    FakeInternalClient.captured_trust_declarations = []
    FakeInternalClient.raise_on_declare_trust_tier = None
    FakeInternalClient.create_text_file_collisions = set()
    monkeypatch.setattr(clips_router, "InternalClient", FakeInternalClient)
    return client, fake


_LOCALES = [
    ("NEXT_LOCALE=ja", None, "ja"),
    ("NEXT_LOCALE=ja", "en-US,en;q=0.9", "ja"),
    ("NEXT_LOCALE=en", "ja-JP,ja;q=0.9", "en"),
    ("NEXT_LOCALE=fr", "ja", "en"),
    (None, "ja-JP,en-US;q=0.9", "ja"),
    (None, "ja", "ja"),
    (None, "ja;q=0.8", "ja"),
    (None, "en-US,ja;q=0.9", "en"),
    (None, "jv-ID", "en"),
    (None, None, "en"),
]


@pytest.mark.parametrize(
    ("case", "cookie", "accept_language", "locale"),
    [
        pytest.param(i, c, a, loc, id=f"{c or 'no-cookie'}|{a or 'no-accept-language'}")
        for i, (c, a, loc) in enumerate(_LOCALES)
    ],
)
async def test_spec_addon_217_i5b_the_note_is_in_the_request_language(
    site, clips_endpoint, viewer_cookie, case, cookie, accept_language, locale
):
    client, fake_worker = clips_endpoint
    base = f"https://locale-{case}.example/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2, fetch_error=FetchError("503")))
    headers = {**viewer_cookie, "X-Lit-Drive": DRIVE}
    if cookie:
        headers["Cookie"] = cookie
    if accept_language:
        headers["Accept-Language"] = accept_language

    r = client.post("/clips", json={"url": base}, headers=headers)
    assert r.status_code == 202, r.text
    [task] = fake_worker.enqueued

    run = await site.run_task(task)

    assert_published(site, run, [P1], pages=1, missing=base + "?page=2", locale=locale)


async def test_spec_addon_217_i5b_a_reclaimed_job_writes_the_note_in_english(
    site, knowledge_db
):
    base = "https://reclaimed.example/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2, fetch_error=FetchError("503")))
    await site.calibrate()
    s = knowledge_db()
    try:
        s.add(
            ClipJob(
                file_id="reclaimed1",
                viewer_id="v1",
                drive=DRIVE,
                url=base,
                status="fetching",
                lease_until=datetime.utcnow() - timedelta(minutes=30),
            )
        )
        s.commit()
    finally:
        s.close()
    [task] = ClipWorker(session_factory=knowledge_db).reclaim_stale_jobs()

    run = await site.run_task(task)

    assert_published(site, run, [P1], pages=1, missing=base + "?page=2", locale="en")


# ---------------------------------------------------------------------------
# I9: the pasted-HTML clip follows nothing
# ---------------------------------------------------------------------------


async def test_spec_addon_216_i9_pasted_html_follows_nothing(
    site, clips_endpoint, viewer_cookie
):
    client, _ = clips_endpoint
    base = "https://pasted.example/articles/100"
    site.add(base, Page(P1, links=("?page=2",)))
    site.add(base + "?page=2", Page(P2))

    control = await site.clip(base)
    assert control.fetched == [base, base + "?page=2"]

    site.fetched.clear()
    FakeInternalClient.captured_text_writes = []
    r = client.post(
        "/clips/pasted",
        json={"url": base, "html": site.html_of(site.by_url[base])},
        headers={**viewer_cookie, "X-Lit-Drive": DRIVE},
    )

    assert r.status_code == 201, r.text
    assert site.fetched == []
    [written] = FakeInternalClient.captured_text_writes
    pasted = parse(written["content"])
    assert "pages" not in pasted.metadata
    assert "pages_missing_from" not in pasted.metadata
    assert P2 not in pasted.body
