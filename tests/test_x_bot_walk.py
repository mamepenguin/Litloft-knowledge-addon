"""SPEC-ADDON-224: which URLs a clip of an X post requests, with which user agent, in which
order, and what a failed request does.

The real worker runs with a fake ``fetch_html`` that records every request
(URL and user agent) in real time, so the worker's own per-host wait applies.
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from app.config import CLIP_DEFAULT_USER_AGENT
from app.services.fetcher import BlockedURL, FetchError
from tests.x_pages import (
    LONG,
    ONE,
    ONE_IMAGE,
    TWITTERBOT,
    TWO,
    TWO_IMAGES,
    XSite,
    clipped,
    drop_field,
    fixture,
    golden,
    image_lines,
    media_url,
    photo_page,
    render,
    set_field,
    split_images,
    with_furniture,
)


@pytest.fixture()
def site(monkeypatch, knowledge_db):
    return XSite(monkeypatch, knowledge_db)


def _gaps(times):
    return [b - a for a, b in zip(times, times[1:])]


# ---------------------------------------------------------------------------
# The requests of a walk
# ---------------------------------------------------------------------------

_X = "https://x.com/mtmtharb/status/"

_WALKS = [
    pytest.param(
        ONE,
        "x_one.md",
        [ONE.url, f"{ONE.url}/photo/2"],
        id="one-photo-ends-at-photo-2-null",
    ),
    pytest.param(
        TWO,
        "x_two.md",
        [TWO.url, f"{TWO.url}/photo/2", f"{TWO.url}/photo/3"],
        id="two-photos-end-at-photo-3-null",
    ),
]


@pytest.mark.parametrize("post, golden_name, expected", _WALKS)
async def test_spec_addon_224_i1_i4_i11_the_walk_requests_these_urls_as_twitterbot_in_order(
    site, post, golden_name, expected
):
    url = site.serve_post(post)

    run = await site.clip(url)

    assert site.fetched == expected
    assert site.user_agents == [TWITTERBOT] * len(expected)
    assert all(g >= 1.99 for g in _gaps(site.fetch_times)), _gaps(site.fetch_times)
    assert site.max_in_flight == 1
    assert render(clipped(run)) == render(golden(golden_name))
    # The photo pages are not "page k": no pages record.
    assert set(run.metadata) == {"url", "origin", "created"}


async def test_spec_addon_224_i4_i11_the_long_post_walks_to_photo_3(site):
    url = site.serve_post(LONG)

    run = await site.clip(url)

    assert site.fetched == [LONG.url, f"{LONG.url}/photo/2", f"{LONG.url}/photo/3"]
    assert site.user_agents == [TWITTERBOT] * 3
    assert render(clipped(run)) == render(golden("x_bot_long.md"))


def _four_photo_post():
    # SYNTHETIC: the measured two-photo post with photo pages 3 to 5 built
    # from its measured /photo/2 page.
    pages = {
        2: fixture("x_bot_two_photo2.html"),
        3: photo_page("mtmtharb", TWO.post_id, 3, media_url("THIRDPHOTO")),
        4: photo_page("mtmtharb", TWO.post_id, 4, media_url("FOURTHPHOTO")),
        5: photo_page("mtmtharb", TWO.post_id, 5, media_url("FIFTHPHOTO")),  # never requested
    }
    return pages


async def test_spec_addon_224_i4_i11_a_post_costs_at_most_four_requests_and_four_images(site):
    pages = _four_photo_post()
    url = site.serve_post(TWO)
    for n, html in pages.items():
        site.serve(TWO.photo_url(n), html)

    run = await site.clip(url, timeout=20)

    assert site.fetched == [TWO.url] + [TWO.photo_url(n) for n in (2, 3, 4)]
    assert site.user_agents == [TWITTERBOT] * 4
    assert all(g >= 1.99 for g in _gaps(site.fetch_times))
    assert site.max_in_flight == 1
    md = clipped(run)
    text, images = split_images(md)
    assert images == [
        TWO_IMAGES[0],
        TWO_IMAGES[1],
        media_url("THIRDPHOTO"),
        media_url("FOURTHPHOTO"),
    ]
    assert len(set(images)) == 4
    assert md.endswith("\n\n" + "\n".join(f"![]({u})" for u in images))
    assert "FIFTHPHOTO" not in md


# ---------------------------------------------------------------------------
# Which URL is fetched, and what the frontmatter says
# ---------------------------------------------------------------------------

_ID = ONE.post_id
_P2 = f"https://x.com/mtmtharb/status/{_ID}/photo/2"

_JOB_URLS = [
    pytest.param(f"{_X}{_ID}/photo/1", f"{_X}{_ID}", id="photo-suffix-removed"),
    pytest.param(f"{_X}{_ID}/video/1", f"{_X}{_ID}", id="video-suffix-removed"),
    pytest.param(f"{_X}{_ID}/photo/1?s=20&t=abc", f"{_X}{_ID}?s=20&t=abc", id="suffix-removed-query-kept"),
    pytest.param(f"{_X}{_ID}?s=20&t=abc", f"{_X}{_ID}?s=20&t=abc", id="query-kept"),
    pytest.param(f"https://twitter.com/mtmtharb/status/{_ID}", f"https://twitter.com/mtmtharb/status/{_ID}", id="twitter-com-host-kept"),
    pytest.param(f"https://mobile.twitter.com/mtmtharb/status/{_ID}", f"https://mobile.twitter.com/mtmtharb/status/{_ID}", id="mobile-twitter-com-host-kept"),
    pytest.param(f"https://mobile.x.com/mtmtharb/status/{_ID}", f"https://mobile.x.com/mtmtharb/status/{_ID}", id="mobile-x-com-host-kept"),
    pytest.param(f"https://x.com/i/status/{_ID}", f"https://x.com/i/status/{_ID}", id="i-status"),
    pytest.param(f"https://x.com/i/web/status/{_ID}", f"https://x.com/i/web/status/{_ID}", id="i-web-status"),
]


@pytest.mark.parametrize("job_url, status_fetch", _JOB_URLS)
async def test_spec_addon_223_i13_the_status_page_is_the_job_url_without_the_media_suffix(
    site, job_url, status_fetch
):
    # Only the expected URLs are served: a request to any other URL fails the job.
    site.serve(status_fetch, with_furniture(ONE.status_page, follow_link=True))
    site.serve(_P2, ONE.photo_pages[0])

    run = await site.clip(job_url)

    assert site.fetched == [status_fetch, _P2]
    assert site.user_agents == [TWITTERBOT, TWITTERBOT]
    assert render(clipped(run)) == render(golden("x_one.md"))
    assert run.metadata["url"] == job_url


# ---------------------------------------------------------------------------
# One at a time, under the host lock
# ---------------------------------------------------------------------------


async def test_spec_addon_224_i11_another_clip_of_the_host_waits_for_the_whole_walk(site):
    other = "https://x.com/mtmtharb"
    other_html = (
        "<html><head><title>profile</title></head><body><article><p>"
        + "A profile page that the generic pipeline keeps as an article. " * 5
        + "</p></article></body></html>"
    )
    site.serve_post(ONE)
    site.serve(other, other_html)

    first = site.insert_job(ONE.url)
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
        await site.wait_done([first, second], timeout=20)
    finally:
        await w.stop()

    assert site.fetched == [ONE.url, f"{ONE.url}/photo/2", other]
    assert all(g >= 1.99 for g in _gaps(site.fetch_times)), _gaps(site.fetch_times)
    assert site.max_in_flight == 1


async def test_spec_addon_224_the_walk_has_no_follow_deadline_of_its_own(site, monkeypatch):
    monkeypatch.setattr("app.config.CLIP_FOLLOW_DEADLINE_SEC", 1, raising=False)
    url = site.serve_post(TWO)

    run = await site.clip(url, timeout=20)

    assert site.fetched == [TWO.url, TWO.photo_url(2), TWO.photo_url(3)]
    assert image_lines(clipped(run)) == TWO_IMAGES


# ---------------------------------------------------------------------------
# What ends the walk, with the photos so far
# ---------------------------------------------------------------------------


def _walk_end_cases():
    p2_of = lambda **kw: photo_page("mtmtharb", ONE.post_id, 2, **kw)  # noqa: E731
    return [
        pytest.param(
            {2: p2_of(media_url="https://pbs.twimg.com/media/VIDEOTHUMB.jpg", media_type="video")},
            [ONE_IMAGE],
            2,
            id="another-type-video",
        ),
        pytest.param(
            {2: p2_of(media_url="https://pbs.twimg.com/media/GIFTHUMB.jpg", media_type="animated_gif")},
            [ONE_IMAGE],
            2,
            id="another-type-gif",
        ),
        pytest.param({2: p2_of(media_url=ONE_IMAGE)}, [ONE_IMAGE], 2, id="url-already-written"),
        pytest.param(
            {
                2: p2_of(media_url=media_url("SECOND")),
                3: photo_page("mtmtharb", ONE.post_id, 3, media_url("SECOND")),
            },
            [ONE_IMAGE, media_url("SECOND")],
            3,
            id="duplicate-of-the-previous-photo",
        ),
        pytest.param(
            {
                2: p2_of(media_url=media_url("SECOND")),
                3: photo_page("mtmtharb", ONE.post_id, 3, ONE_IMAGE),
            },
            [ONE_IMAGE, media_url("SECOND")],
            3,
            id="duplicate-of-photo-1",
        ),
        pytest.param(
            {2: p2_of(media_url="https://example.com/media/THUMB.jpg", media_type="video")},
            [ONE_IMAGE],
            2,
            id="another-type-with-a-foreign-url-ends-the-walk-not-the-fetch",
        ),
    ]


@pytest.mark.parametrize("pages, images, calls", _walk_end_cases())
async def test_spec_addon_224_i4_the_walk_ends_without_failing(site, pages, images, calls):
    # SYNTHETIC photo pages built from the measured /photo/2 page of the
    # two-photo post, under the one-photo post's ids.
    url = ONE.url
    site.serve(url, with_furniture(ONE.status_page))
    for n, html in pages.items():
        site.serve(ONE.photo_url(n), html)

    run = await site.clip(url, timeout=20)

    assert site.fetched == [ONE.url] + [ONE.photo_url(n) for n in range(2, calls + 1)]
    assert image_lines(clipped(run)) == images


# ---------------------------------------------------------------------------
# A photo page that cannot be used is a failed fetch, retried like
# any fetch failure, and never the end of the photos
# ---------------------------------------------------------------------------

_NOT_A_PHOTO_PAGE = "<html><head><title>X</title></head><body>No stream here.</body></html>"


def _bad_photo_pages():
    two = TWO.status_page
    ph1 = fixture("x_bot_two_photo1.html")  # measured: selectedIndex:0, a photo
    ph2 = fixture("x_bot_two_photo2.html")  # measured: selectedIndex:1, a photo
    ph3_null = fixture("x_bot_two_photo3_null.html")
    return [
        # (id, photo number that fails, served page or exception)
        ("p2-fetch-fails", 2, FetchError("timeout")),
        ("p2-answers-404", 2, FetchError("HTTP 404")),
        ("p2-answers-200-without-the-stream", 2, _NOT_A_PHOTO_PAGE),
        ("p2-is-the-status-page", 2, with_furniture(two)),
        ("p2-index-is-photo-1s", 2, ph1),
        ("p2-index-reference", 2, set_field(ph2, "selectedIndex", "$R[60]")),
        ("p2-canonical-path-reference", 2, set_field(ph2, "canonicalPath", "$R[61]")),
        ("p2-selected-media-reference", 2, set_field(ph2, "selectedMedia", "$R[62]")),
        ("p2-selected-media-missing", 2, drop_field(ph2, "selectedMedia")),
        ("p2-canonical-path-missing", 2, drop_field(ph2, "canonicalPath")),
        ("p2-selected-index-missing", 2, drop_field(ph2, "selectedIndex")),
        (
            "p2-canonical-path-of-another-post",
            2,
            photo_page("mtmtharb", TWO.post_id, 2, media_url("X1"), canonical="/mtmtharb/status/1"),
        ),
        (
            "p2-canonical-path-of-another-user",
            2,
            photo_page("mtmtharb", TWO.post_id, 2, media_url("X2"), canonical=f"/someone/status/{TWO.post_id}"),
        ),
        ("p2-index-too-high", 2, photo_page("mtmtharb", TWO.post_id, 2, media_url("X3"), index=2)),
        ("p3-fetch-fails", 3, FetchError("timeout")),
        ("p3-answers-404", 3, FetchError("HTTP 404")),
        ("p3-answers-200-without-the-stream", 3, _NOT_A_PHOTO_PAGE),
        ("p3-index-is-photo-2s", 3, ph2),
        ("p3-null-page-of-another-index", 3, photo_page("mtmtharb", TWO.post_id, 3, None, index=1)),
        ("p3-canonical-path-of-another-post", 3, photo_page("mtmtharb", TWO.post_id, 3, None, canonical="/mtmtharb/status/1")),
        ("p2-null-page-with-the-wrong-index", 2, ph3_null),
    ]


# A photo of type "photo" whose media_url_https is not under
# https://pbs.twimg.com/media/ fails the checks (SPEC-ADDON-224 step 7, I6).
_NOT_UNDER_PBS_MEDIA = [
    "javascript:alert(1)",
    "data:image/png;base64,AAAA",
    "ftp://pbs.twimg.com/media/x.jpg",
    "//pbs.twimg.com/media/x.jpg",
    "http://pbs.twimg.com/media/PLAIN.jpg",
    "https://example.com/media/x.jpg",
    "https://pbs.twimg.com.evil.example/media/x.jpg",
    "https://evilpbs.twimg.com/media/x.jpg",
    "https://pbs.twimg.com/profile_images/1/x_400x400.jpg",
    "https://pbs.twimg.com/ext_tw_video_thumb/1/pu/img/POSTER.jpg",
    "https://pbs.twimg.com/media",
    "",
]


def _bad_cases():
    cases = [pytest.param(n, page, id=i) for i, n, page in _bad_photo_pages()]
    for k, bad in enumerate(_NOT_UNDER_PBS_MEDIA):
        cases.append(
            pytest.param(
                2,
                photo_page("mtmtharb", TWO.post_id, 2, bad),
                id=f"p2-media-url-outside-pbs-media-{k}",
            )
        )
    cases.append(
        pytest.param(
            3,
            photo_page("mtmtharb", TWO.post_id, 3, "https://example.com/media/x.jpg"),
            id="p3-media-url-outside-pbs-media",
        )
    )
    return cases


async def _control_attempt(site) -> tuple[str, int]:
    url = "https://ok.example/article"
    site.serve(url, FetchError("connection reset"))
    state = await site.first_attempt(url, 1, settle=0.5)
    site._reset_records()
    return state


@pytest.mark.parametrize("number, bad", _bad_cases())
async def test_spec_addon_224_i6_i14_a_photo_page_that_cannot_be_used_fails_the_fetch_and_is_retried(
    site, number, bad
):
    control = await _control_attempt(site)
    # What every other site's failed fetch does: a retry, not a final failure.
    assert control[0] != "failed" and control[1] >= 1, control

    site.serve_post(TWO)
    site.serve(TWO.photo_url(number), bad)
    state = await site.first_attempt(TWO.url, number, settle=0.5)

    assert state == control
    assert site.fetched[:number] == [TWO.url] + [TWO.photo_url(n) for n in range(2, number + 1)]
    assert site.user_agents[:number] == [TWITTERBOT] * number
    # Never published with fewer photos than the post has.
    assert site.puts == {}
    assert not any(name == "knowledge.clip.ready" for name, _, _ in site.events)


@pytest.mark.parametrize(
    "outside", ["https://example.com/media/x.jpg", "http://pbs.twimg.com/media/PLAIN.jpg"]
)
async def test_spec_addon_224_i6_a_photo_outside_pbs_media_is_never_written_and_the_job_fails(
    site, outside
):
    url = site.serve_post(TWO)
    site.serve(TWO.photo_url(2), photo_page("mtmtharb", TWO.post_id, 2, outside))

    run = await site.clip(url, timeout=40)

    assert site.fetched == [TWO.url, TWO.photo_url(2)] * 3
    assert run.status == "failed" and run.content is None
    assert site.job_row(run.job_id)[:2] == ("failed", 3)
    assert site.puts == {}
    assert not any(
        outside in str(data) for name, data, _ in site.events if name == "knowledge.clip.ready"
    )


async def test_spec_addon_224_i14_a_status_page_that_answers_non_200_is_retried(site):
    control = await _control_attempt(site)
    assert control[0] != "failed" and control[1] >= 1, control
    url = TWO.url
    site.serve(url, FetchError("HTTP 404"))
    site.serve(TWO.photo_url(2), fixture("x_bot_two_photo2.html"))

    state = await site.first_attempt(url, 1, settle=0.5)

    assert state == control
    assert site.fetched[:1] == [url]
    assert site.user_agents[:1] == [TWITTERBOT]
    assert site.puts == {}
    assert site.failures == []  # no "empty article body": the page was not read


async def test_spec_addon_224_i14_a_failing_photo_page_repeats_the_whole_walk_for_three_attempts(site):
    control_url = "https://ok.example/article"
    site.serve(control_url, FetchError("connection reset"))
    control = await site.clip(control_url, timeout=20)
    control_row = site.job_row(control.job_id)
    assert control_row[:2] == ("failed", 3), control_row
    site._reset_records()

    site.serve_post(TWO)
    site.serve(TWO.photo_url(2), FetchError("timeout"))
    run = await site.clip(TWO.url, timeout=40)

    assert site.fetched == [TWO.url, TWO.photo_url(2)] * 3
    assert site.user_agents == [TWITTERBOT] * 6
    assert all(g >= 1.99 for g in _gaps(site.fetch_times))
    assert site.job_row(run.job_id)[:2] == control_row[:2]
    assert run.status == "failed" and run.content is None
    assert not any(name == "knowledge.clip.ready" for name, _, _ in site.events)


async def test_spec_addon_224_i14_a_photo_page_that_fails_once_is_retried_with_the_whole_walk(site):
    site.serve_post(TWO)
    site.serve(TWO.photo_url(2), [FetchError("timeout"), fixture("x_bot_two_photo2.html")])

    run = await site.clip(TWO.url, timeout=40)

    assert site.fetched == [
        TWO.url,
        TWO.photo_url(2),
        TWO.url,
        TWO.photo_url(2),
        TWO.photo_url(3),
    ]
    assert site.user_agents == [TWITTERBOT] * 5
    assert render(clipped(run)) == render(golden("x_two.md"))
    assert site.job_row(run.job_id)[:2] == ("ready", 1)


async def test_spec_addon_224_i14_a_status_page_that_keeps_failing_is_tried_three_times(site):
    site.serve(TWO.url, FetchError("HTTP 404"))

    run = await site.clip(TWO.url, timeout=30)

    assert site.fetched == [TWO.url] * 3
    assert site.user_agents == [TWITTERBOT] * 3
    assert site.job_row(run.job_id)[:2] == ("failed", 3)
    assert run.content is None


async def test_spec_addon_224_a_failed_photo_page_is_logged_with_its_url(site, caplog):
    caplog.set_level(logging.WARNING)
    site.serve_post(TWO)
    site.serve(TWO.photo_url(2), FetchError("timeout"))

    await site.first_attempt(TWO.url, 2, settle=0.5)

    assert any(
        r.levelno >= logging.WARNING and TWO.photo_url(2) in r.getMessage()
        for r in caplog.records
    ), [r.getMessage() for r in caplog.records]


# ---------------------------------------------------------------------------
# BlockedURL: permanent, as today
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "blocked_at",
    [pytest.param(1, id="status-page"), pytest.param(2, id="photo-page")],
)
async def test_spec_addon_223_a_blocked_request_fails_the_job_permanently(site, blocked_at):
    site.serve_post(TWO)
    urls = [TWO.url, TWO.photo_url(2)]
    site.serve(urls[blocked_at - 1], BlockedURL("Blocked IP"))

    run = await site.clip(TWO.url, timeout=20)

    assert run.status == "failed"
    assert len(run.failures) == 1 and "blocked" in run.failures[0].lower()
    assert site.job_row(run.job_id)[:2] == ("failed", 0)
    assert site.fetched == urls[:blocked_at]
    assert site.user_agents == [TWITTERBOT] * blocked_at
    assert run.content is None


# ---------------------------------------------------------------------------
# The walk is X's own; another site's clip has none
# ---------------------------------------------------------------------------


async def test_spec_addon_224_i12_a_page_that_looks_like_an_x_page_elsewhere_is_not_walked(site):
    # Positive control: the post at an X status URL walks as Twitterbot.
    url = site.serve_post(ONE)
    await site.clip(url)
    assert site.fetched == [ONE.url, f"{ONE.url}/photo/2"]
    assert site.user_agents == [TWITTERBOT, TWITTERBOT]
    site._reset_records()

    elsewhere = f"https://example.com/mtmtharb/status/{ONE.post_id}"
    site.serve(elsewhere, with_furniture(ONE.status_page))
    site.serve(f"{elsewhere}/photo/2", ONE.photo_pages[0])

    run = await site.clip(elsewhere)

    assert site.fetched == [elsewhere]
    assert site.user_agents[0] in (None, CLIP_DEFAULT_USER_AGENT)
    assert run.status == "ready"
