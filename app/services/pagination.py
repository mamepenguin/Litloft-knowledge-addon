"""Next-page detection and joining for paged web clips."""
from __future__ import annotations

import re
from collections import Counter
from typing import Sequence
from urllib.parse import parse_qsl, quote, urldefrag, unquote, urljoin, urlsplit

from lxml import html as lxml_html

MAX_CANDIDATE_URL_BYTES = 2048

NOTE_TEMPLATES = {
    "ja": "（ここまで {n} ページ分を取得しました。続き: <{url}>）",
    "en": "(Only {n} page(s) of this article could be fetched. It continues at <{url}>.)",
}

_XML_DECL_RE = re.compile(r"^\ufeff?\s*<\?xml\b.*?\?>", re.IGNORECASE | re.DOTALL)
_SEGMENT_PATTERN = r"[A-Za-z_-]{{0,8}}{k}(?:\.html|\.htm)?/?"
_FILE_EXT_RE = re.compile(r"^(?P<stem>.*)\.(?P<ext>[A-Za-z0-9]{2,5})$")


def format_note(locale: str, n: int, url: str) -> str:
    template = NOTE_TEMPLATES.get(locale, NOTE_TEMPLATES["en"])
    return template.format(n=n, url=url)


def longest_note_bytes() -> int:
    url = "https://" + "a" * (2048 - len("https://"))
    return max(
        len(template.format(n=10, url=url).encode("utf-8"))
        for template in NOTE_TEMPLATES.values()
    )


def body_with_note_bytes(markdown: str) -> int:
    return len(markdown.encode("utf-8")) + 2 + longest_note_bytes()


def parse_page(html: str):
    cleaned = _XML_DECL_RE.sub("", html, count=1)
    return lxml_html.document_fromstring(cleaned)


def _url_host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _query_pairs(url: str) -> list[tuple[str, str]]:
    return parse_qsl(urlsplit(url).query, keep_blank_values=True)


def urls_same(a: str, b: str) -> bool:
    sa = urlsplit(a)
    sb = urlsplit(b)
    return (
        _url_host(a) == _url_host(b)
        and sa.path.rstrip("/") == sb.path.rstrip("/")
        and Counter(_query_pairs(a)) == Counter(_query_pairs(b))
    )


def _resolve_href(href: str, page_url: str) -> str:
    return urldefrag(urljoin(page_url, href.strip()))[0]


def _iter_candidates(doc, page_url: str):
    for el in doc.iter():
        if not isinstance(el.tag, str):
            continue
        tag = el.tag.lower()
        href = el.get("href")
        if href is None:
            continue
        if tag == "a":
            pass
        elif tag == "link":
            rel = el.get("rel") or ""
            if not any(token.lower() == "next" for token in rel.split()):
                continue
        else:
            continue
        url = _resolve_href(href, page_url)
        if len(url.encode("utf-8")) > MAX_CANDIDATE_URL_BYTES:
            continue
        yield url


def page_bases(html: str, final_url: str, page1_host: str) -> list[str]:
    doc = parse_page(html)
    bases = [final_url]
    for el in doc.iter():
        if not isinstance(el.tag, str) or el.tag.lower() != "link":
            continue
        rel = el.get("rel") or ""
        if not any(token.lower() == "canonical" for token in rel.split()):
            continue
        href = el.get("href")
        if href is not None:
            canonical = _resolve_href(href, final_url)
            if _url_host(canonical) == page1_host.lower():
                bases.append(canonical)
        break
    return bases


def _query_matches(base: str, candidate: str, k: int) -> str | None:
    if urlsplit(candidate).path.rstrip("/") != urlsplit(base).path.rstrip("/"):
        return None
    base_pairs = Counter(_query_pairs(base))
    cand_pairs = Counter(_query_pairs(candidate))
    removed = base_pairs - cand_pairs
    added = cand_pairs - base_pairs
    removed_total = sum(removed.values())
    added_total = sum(added.values())
    target = str(k)
    if removed_total == 0 and added_total == 1:
        ((name, value), count), = added.items()
        return name if count == 1 and value == target else None
    if removed_total == 1 and added_total == 1:
        ((old_name, _), old_count), = removed.items()
        ((new_name, new_value), new_count), = added.items()
        return (
            new_name
            if old_count == 1
            and new_count == 1
            and old_name == new_name
            and new_value == target
            else None
        )
    return None


def _same_query_or_empty(base: str, candidate: str) -> bool:
    cand_pairs = _query_pairs(candidate)
    if not cand_pairs:
        return True
    return Counter(cand_pairs) == Counter(_query_pairs(base))


def _segment_matches(base: str, candidate: str, k: int) -> bool:
    if not _same_query_or_empty(base, candidate):
        return False
    base_path = urlsplit(base).path.rstrip("/")
    cand_path = urlsplit(candidate).path
    prefix = base_path + "/"
    if not cand_path.startswith(prefix):
        return False
    remainder = cand_path[len(prefix):]
    pattern = _SEGMENT_PATTERN.format(k=re.escape(str(k)))
    return re.fullmatch(pattern, remainder) is not None


def _file_name_matches(base: str, candidate: str, k: int) -> bool:
    if not _same_query_or_empty(base, candidate):
        return False
    base_path = urlsplit(base).path
    match = _FILE_EXT_RE.fullmatch(base_path)
    if match is None:
        return False
    pattern = (
        re.escape(match.group("stem"))
        + r"[_-]p?"
        + re.escape(str(k))
        + r"\."
        + re.escape(match.group("ext"))
    )
    return re.fullmatch(pattern, urlsplit(candidate).path) is not None


def is_page_k(candidate: str, k: int, bases: Sequence[str], page1_host: str) -> bool:
    if _url_host(candidate) != page1_host.lower():
        return False
    return any(
        _query_matches(base, candidate, k) is not None
        or _segment_matches(base, candidate, k)
        or _file_name_matches(base, candidate, k)
        for base in bases
    )


def _decoded_path(url: str) -> str:
    path = unquote(urlsplit(url).path, encoding="utf-8", errors="replace")
    return path.rstrip("/")


def _value_is_later_page(value: str) -> bool:
    if re.fullmatch(r"[0-9]+", value) is None:
        return False
    stripped = value.lstrip("0")
    return bool(stripped) and (len(stripped) > 1 or stripped >= "2")


def is_later_page(
    page1_final_url: str, bases: Sequence[str], candidate: str
) -> bool:
    for base in bases:
        changed_name = _query_matches(base, candidate, 2)
        if changed_name is not None and any(
            name == changed_name and _value_is_later_page(value)
            for name, value in _query_pairs(page1_final_url)
        ):
            return True

    final_decoded = _decoded_path(page1_final_url)
    final_shape = quote(final_decoded, safe="/")
    for canonical in bases[1:]:
        canonical_shape = quote(_decoded_path(canonical), safe="/")
        for match in re.finditer(r"[0-9]+", final_decoded):
            try:
                j = int(match.group())
            except ValueError:
                continue
            if j < 2:
                continue
            if _segment_matches(
                canonical_shape, final_shape, j
            ) or _file_name_matches(canonical_shape, final_shape, j):
                return True
    return False


def next_page_url(
    html: str,
    *,
    page_url: str,
    bases: Sequence[str],
    page1_host: str,
    k: int,
) -> str | None:
    doc = parse_page(html)
    for candidate in _iter_candidates(doc, page_url):
        if is_page_k(candidate, k, bases, page1_host):
            return candidate
    return None


def split_paragraphs(markdown: str) -> list[str]:
    lines = markdown.split("\n")
    paragraphs: list[str] = []
    current: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            if current:
                paragraphs.append("\n".join(current))
                current = []
            i += 1
            continue
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            marker = stripped[:3]
            current.append(line)
            i += 1
            while i < len(lines):
                fence_line = lines[i]
                current.append(fence_line)
                i += 1
                if fence_line.lstrip().startswith(marker):
                    break
            continue
        current.append(line)
        i += 1
    if current:
        paragraphs.append("\n".join(current))
    return paragraphs


def _common_texts(paragraph_pages: Sequence[Sequence[str]]) -> set[str]:
    if not paragraph_pages:
        return set()
    sets = [{paragraph.strip() for paragraph in page} for page in paragraph_pages]
    return set.intersection(*sets)


_TITLE_HEADING_RE = re.compile(r" {0,3}#(?: |$)")
_DIGIT_RUN_RE = re.compile(r"\d+")


def _title_pattern(first_page: Sequence[str]) -> str | None:
    for paragraph in first_page:
        if "\n" not in paragraph and _TITLE_HEADING_RE.match(paragraph):
            return _DIGIT_RUN_RE.sub("0", paragraph.strip())
    return None


def _kept_on_later_page(
    page: Sequence[str], common: set[str], title_pattern: str | None
) -> list[str]:
    return [
        paragraph
        for paragraph in page
        if paragraph.strip() not in common
        and (
            title_pattern is None
            or _DIGIT_RUN_RE.sub("0", paragraph.strip()) != title_pattern
        )
    ]


def join_pages(pages: Sequence[str]) -> str:
    if len(pages) == 1:
        return pages[0]
    paragraph_pages = [split_paragraphs(page) for page in pages]
    common = _common_texts(paragraph_pages)
    title_pattern = _title_pattern(paragraph_pages[0])
    first = paragraph_pages[0]
    last_non_common = -1
    for index, paragraph in enumerate(first):
        if paragraph.strip() not in common:
            last_non_common = index
    if last_non_common == -1:
        kept = list(first)
    else:
        kept = list(first[: last_non_common + 1])
    for page in paragraph_pages[1:]:
        kept.extend(_kept_on_later_page(page, common, title_pattern))
    return "\n\n".join(kept)


def own_text_bytes(pages: Sequence[str]) -> int:
    if not pages:
        return 0
    paragraph_pages = [split_paragraphs(page) for page in pages]
    common = _common_texts(paragraph_pages)
    title_pattern = _title_pattern(paragraph_pages[0])
    return sum(
        len(paragraph.encode("utf-8"))
        for paragraph in _kept_on_later_page(
            paragraph_pages[-1], common, title_pattern
        )
    )
