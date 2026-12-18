"""Acceptance tests for UNSPEC fix-clip-charset.

A fetched page's bytes are decoded in the encoding it declares before
extraction.
"""
from __future__ import annotations

import asyncio

import pytest

from app.models import ClipJob
from app.services import worker as worker_module
from app.services.extractor import ExtractedArticle
from app.services.fetcher import FetchResult
from app.services.worker import ClipTask, ClipWorker


def _insert_job(session_factory, url="https://example.com/article"):
    s = session_factory()
    try:
        job = ClipJob(
            file_id="abc123",
            viewer_id="v1",
            drive="test-drive",
            url=url,
            status="fetching",
        )
        s.add(job)
        s.commit()
        s.refresh(job)
        return job.id
    finally:
        s.close()


def _get_job(session_factory, job_id):
    s = session_factory()
    try:
        return s.get(ClipJob, job_id)
    finally:
        s.close()


async def _run_clip(
    monkeypatch, session_factory, url, content_type, body, *, extract=None
):
    job_id = _insert_job(session_factory, url=url)

    async def fake_fetch(u, **kwargs):
        return FetchResult(u, content_type, body)

    monkeypatch.setattr(worker_module, "fetch_html", fake_fetch)
    if extract is not None:
        monkeypatch.setattr(worker_module, "extract_article", extract)

    done: list[ExtractedArticle] = []
    failures: list[str] = []

    async def on_done(task, article, mark_ready):
        mark_ready()
        done.append(article)

    async def on_fail(task, reason):
        failures.append(reason)

    w = ClipWorker(on_done=on_done, on_fail=on_fail, session_factory=session_factory)
    await w.enqueue(ClipTask(job_id, "abc123", "v1", url, ""))
    w.start()
    for _ in range(40):
        await asyncio.sleep(0.05)
        if done or failures:
            break
    await w.stop()
    return job_id, done, failures


_JAPANESE = "日本語の記事の本文です。"
_CP932_ONLY = "①㈱髙"
_CP932_INVALID = b"\x82 "

_CASES = [
    pytest.param(
        "text/html",
        (
            '<html><head><meta http-equiv="Content-Type" '
            'content="text/html;charset=shift_jis"></head>'
            f"<body><p>{_JAPANESE}</p></body></html>"
        ).encode("shift_jis"),
        (_JAPANESE,),
        (),
        id="1-meta-http-equiv-shift-jis",
    ),
    pytest.param(
        "text/html",
        (
            '<html><head><meta charset="Shift_JIS"></head>'
            f"<body><p>{_CP932_ONLY}</p></body></html>"
        ).encode("cp932"),
        (_CP932_ONLY,),
        (),
        id="2-meta-shift-jis-windows-31j-chars",
    ),
    pytest.param(
        "text/html; charset=EUC-JP",
        f"<html><body><p>{_JAPANESE}</p></body></html>".encode("euc_jp"),
        (_JAPANESE,),
        (),
        id="3-header-euc-jp",
    ),
    pytest.param(
        "text/html; charset=utf-8",
        (
            '<html><head><meta charset="shift_jis"></head>'
            f"<body><p>{_JAPANESE}</p></body></html>"
        ).encode("utf-8"),
        (_JAPANESE,),
        (),
        id="4-header-utf-8-overrides-meta",
    ),
    pytest.param(
        "text/html; charset=shift_jis",
        (
            "\ufeff"
            '<html><head><meta charset="shift_jis"></head>'
            f"<body><p>{_JAPANESE}</p></body></html>"
        ).encode("utf-8"),
        (_JAPANESE,),
        ("\ufeff",),
        id="5-utf-8-bom-overrides-header",
    ),
    pytest.param(
        "text/html",
        (
            "\ufeff"
            f"<html><body><p>{_JAPANESE}</p></body></html>"
        ).encode("utf-16-le"),
        (_JAPANESE,),
        ("\ufeff",),
        id="6-utf-16le-bom",
    ),
    pytest.param(
        "text/html",
        f"<html><body><p>{_JAPANESE}</p></body></html>".encode("utf-8"),
        (_JAPANESE,),
        (),
        id="7-no-declaration-utf-8",
    ),
    pytest.param(
        "text/html",
        (
            '<html><head><!--'
            + "a" * 1100
            + '--><meta charset="shift_jis"></head>'
            f"<body><p>{_JAPANESE}</p></body></html>"
        ).encode("utf-8"),
        (_JAPANESE,),
        (),
        id="8-meta-past-1024-bytes-ignored",
    ),
    pytest.param(
        "text/html",
        (
            f"<html><head><META CHARSET=sHiFt_JiS></head>"
            f"<body><p>{_JAPANESE}</p></body></html>"
        ).encode("shift_jis"),
        (_JAPANESE,),
        (),
        id="9a-meta-uppercase-unquoted",
    ),
    pytest.param(
        "text/html",
        (
            "<html><head><meta http-equiv=\"Content-Type\" "
            "content='text/html; charset=Shift_JIS'></head>"
            f"<body><p>{_JAPANESE}</p></body></html>"
        ).encode("shift_jis"),
        (_JAPANESE,),
        (),
        id="9b-meta-content-single-quoted",
    ),
    pytest.param(
        "text/html; charset=iso-8859-1",
        "<html><body><p>\x93hello\x94</p></body></html>".encode("latin-1"),
        ("“",),
        (),
        id="10-iso-8859-1-is-windows-1252",
    ),
    pytest.param(
        "text/html",
        (
            '<html><head><meta charset="utf-16"></head>'
            f"<body><p>{_JAPANESE}</p></body></html>"
        ).encode("utf-8"),
        (_JAPANESE,),
        (),
        id="11-meta-utf-16-without-bom-is-utf-8",
    ),
    pytest.param(
        "text/html; charset=bogus-xyz",
        (
            '<html><head><meta charset="shift_jis"></head>'
            f"<body><p>{_JAPANESE}</p></body></html>"
        ).encode("shift_jis"),
        (_JAPANESE,),
        (),
        id="12-unknown-header-label-ignored",
    ),
    pytest.param(
        "text/html; charset=shift_jis",
        (
            f"<html><body><p>{_JAPANESE}</p><p>"
        ).encode("shift_jis")
        + _CP932_INVALID
        + "<p>続きの本文です。</p></body></html>".encode("shift_jis"),
        (_JAPANESE, "続きの本文です。", "\ufffd"),
        (),
        id="13-invalid-byte-becomes-replacement",
    ),
    pytest.param(
        "text/html",
        (
            "<html><head><meta http-equiv=Content-Type "
            "content=text/html;charset=Shift_JIS></head>"
            f"<body><p>{_JAPANESE}</p></body></html>"
        ).encode("shift_jis"),
        (_JAPANESE,),
        (),
        id="14-meta-http-equiv-unquoted-content",
    ),
    pytest.param(
        "text/html; charset=EUC-JP",
        f"<html><body><p>①㈱Ⅰ{_JAPANESE}</p></body></html>".encode(
            "euc_jis_2004"
        ),
        ("①㈱Ⅰ", _JAPANESE),
        ("\ufffd",),
        id="15-header-euc-jp-nec-row-13",
    ),
    pytest.param(
        "text/html; charset=hex",
        (
            '<html><head><meta charset="shift_jis"></head>'
            f"<body><p>{_JAPANESE}</p></body></html>"
        ).encode("shift_jis"),
        (_JAPANESE,),
        (),
        id="16-non-text-codec-label-ignored",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content_type", "body", "present", "absent"), _CASES
)
async def test_unspec_fix_clip_charset_decodes_declared_encoding(
    monkeypatch, knowledge_db, content_type, body, present, absent
):
    seen: list[str] = []

    def fake_extract(html, url=None):
        seen.append(html)
        return ExtractedArticle(
            title="t",
            markdown="This is the article body. " * 10,
        )

    job_id, done, failures = await _run_clip(
        monkeypatch,
        knowledge_db,
        "https://example.com/article",
        content_type,
        body,
        extract=fake_extract,
    )

    assert failures == []
    assert len(seen) == 1
    for text in present:
        assert text in seen[0]
    for text in absent:
        assert text not in seen[0]
    assert len(done) == 1
    assert _get_job(knowledge_db, job_id).status == "ready"


@pytest.mark.asyncio
async def test_unspec_fix_clip_charset_shift_jis_article_end_to_end(
    monkeypatch, knowledge_db
):
    title = "日本語の記事タイトル"
    body = (
        '<html><head><meta http-equiv="Content-Type" '
        'content="text/html; charset=shift_jis">'
        f"<title>{title}</title></head><body><article>"
        f"<h1>{title}</h1>"
        f"<p>{_JAPANESE}</p>"
        "<p>これは二つ目の段落です。日本語の文章が続いています。</p>"
        "<p>これは三つ目の段落です。記事の内容を詳しく説明します。</p>"
        "</article></body></html>"
    ).encode("shift_jis")

    job_id, done, failures = await _run_clip(
        monkeypatch,
        knowledge_db,
        "https://example.com/article",
        "text/html",
        body,
    )

    assert failures == []
    assert len(done) == 1
    assert title in (done[0].title or "")
    assert _JAPANESE in done[0].markdown
    assert "二つ目の段落" in done[0].markdown
    assert _get_job(knowledge_db, job_id).status == "ready"
