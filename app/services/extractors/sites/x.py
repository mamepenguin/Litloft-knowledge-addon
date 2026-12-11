"""X (x.com / twitter.com) posts — the post's own text and images.

X does not render a post into the document: the server-rendered page carries
the post as GraphQL results in ``<script>`` elements, so the DOM and the
generic pipeline see page furniture instead. This module reads those embedded
results and writes the selected post back as Markdown.

A post can be embedded several times on one page (the focal post, its parent,
the author's thread). Each copy may be truncated differently, so the copy
rules in ``extract`` combine them instead of trusting one.
"""
from __future__ import annotations

import json
import re
from typing import Iterator, Optional
from urllib.parse import urlparse

from lxml import html as lhtml

from app.services.extractors.base import (
    ExtractedArticle,
    enforce_size_ceiling,
    host_matches,
)

_HOSTNAMES = frozenset({"x.com", "twitter.com"})
_STATUS_PATH_RE = re.compile(
    r"^/(?:[^/]+/status|i/web/status)/(\d+)"
    r"(?:/(?:photo|video)/\d+)?/?$"
)
_RESULT_LITERAL_RE = re.compile(r'value:"((?:[^"\\]|\\.)*)"')
_TCO_RE = re.compile(r"https?://t\.co/[A-Za-z0-9]+")
_BARE_URL_RE = re.compile(r"https?://[^\s<>]+")
_ENTITY_START_RE = re.compile(r"#?[A-Za-z0-9]+;")
_LEADING_REPLY_RE = re.compile(r"(?:@[A-Za-z0-9_]+|\s)*")
_TRAILING_MEDIA_RE = re.compile(r"(?:\s|https?://t\.co/[A-Za-z0-9]+)*")

_ESCAPE_CHARS = frozenset("\\`*_[]<~|")
_PLACEHOLDER_RE = re.compile(r"\x00(\d+)\x00")


def _post_id(url: str | None) -> Optional[str]:
    if not url:
        return None
    try:
        match = _STATUS_PATH_RE.match(urlparse(url).path)
    except Exception:
        return None
    return match.group(1) if match else None


def _is_http(url: object) -> bool:
    return isinstance(url, str) and url.startswith(("http://", "https://"))


def _iter_posts(node: object) -> Iterator[dict]:
    if isinstance(node, dict):
        if (
            node.get("__typename") == "Tweet"
            and isinstance(node.get("rest_id"), str)
            and isinstance(node.get("details"), dict)
        ):
            yield node
        for value in node.values():
            yield from _iter_posts(value)
    elif isinstance(node, list):
        for value in node:
            yield from _iter_posts(value)


def _load_results(doc) -> list[dict]:
    docs: list[dict] = []
    for script in doc.xpath("//script"):
        text = script.text or ""
        for match in _RESULT_LITERAL_RE.finditer(text):
            raw = match.group(1)
            try:
                # The JSON document is carried as a JavaScript string literal.
                decoded = json.loads('"' + raw + '"')
                value = json.loads(decoded)
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
            if isinstance(value, dict) and isinstance(value.get("data"), dict):
                docs.append(value)
    return docs


def _note_text(post: dict) -> tuple[Optional[str], list]:
    note = post.get("note_tweet")
    if not isinstance(note, dict):
        return None, []
    result = (note.get("note_tweet_results") or {}).get("result")
    if not isinstance(result, dict):
        return None, []
    text = result.get("text")
    if not isinstance(text, str) or not text:
        return None, []
    entity_set = result.get("entity_set")
    urls = entity_set.get("urls") if isinstance(entity_set, dict) else None
    return text, urls if isinstance(urls, list) else []


def _author(post: dict) -> Optional[tuple[str, str]]:
    core = post.get("core")
    if not isinstance(core, dict):
        return None
    user = (core.get("user_results") or {}).get("result")
    if not isinstance(user, dict):
        return None
    user_core = user.get("core")
    if not isinstance(user_core, dict):
        return None
    name = user_core.get("name")
    screen_name = user_core.get("screen_name")
    if isinstance(name, str) and name and isinstance(screen_name, str) and screen_name:
        return name, screen_name
    return None


def _cut_to_display_range(text: str, details: dict, entities: list) -> str:
    bounds = details.get("display_text_range")
    if (
        not isinstance(bounds, list)
        or len(bounds) != 2
        or not all(isinstance(n, int) for n in bounds)
    ):
        return text
    start, end = bounds
    if start < 0 or end < start or end > len(text):
        return text
    before, after = text[:start], text[end:]
    if not _LEADING_REPLY_RE.fullmatch(before):
        return text
    if not _TRAILING_MEDIA_RE.fullmatch(after):
        return text
    entity_urls = {
        e.get("url") for e in entities if isinstance(e, dict) and isinstance(e.get("url"), str)
    }
    # The range counts Unicode code points, measured on posts with emoji
    # outside the BMP; a UTF-16 slice would land mid-character.
    for match in _TCO_RE.finditer(after):
        if match.group(0) in entity_urls:
            return text
    return text[start:end]


def _render_text(text: str, entities: list) -> str:
    expansions: dict[str, Optional[str]] = {}
    for entity in entities:
        if not isinstance(entity, dict):
            continue
        url = entity.get("url")
        if not isinstance(url, str):
            continue
        expanded = entity.get("expanded_url")
        expansions[url] = expanded if _is_http(expanded) else None

    tokens: list[str] = []

    def token(value: str) -> str:
        tokens.append(value)
        return f"\x00{len(tokens) - 1}\x00"

    def replace_tco(match: re.Match) -> str:
        url = match.group(0)
        target = expansions.get(url) or url
        return token(f"<{target}>")

    text = _TCO_RE.sub(replace_tco, text)
    text = re.sub(
        r"&(amp|lt|gt);",
        lambda m: {"amp": "&", "lt": "<", "gt": ">"}[m.group(1)],
        text,
    )

    def protect_url(match: re.Match) -> str:
        return token(match.group(0))

    text = _BARE_URL_RE.sub(protect_url, text)

    lines: list[str] = []
    for line in text.split("\n"):
        stripped = line.lstrip()
        if not stripped:
            lines.append("")
            continue
        # Spaces and tabs are Markdown indentation; other Unicode whitespace
        # (U+3000 and the like) is not, and is kept as typed.
        indent = "".join(
            "\u00a0" * 4 if char == "\t" else "\u00a0" if char == " " else char
            for char in line[: len(line) - len(stripped)]
        )
        if indent and (not lines or lines[-1] == ""):
            # markdown-it trims every Unicode whitespace character from the
            # start of a paragraph, but not an entity, which it decodes only
            # after the trim.
            indent = f"&#x{ord(indent[0]):X};" + indent[1:]
        lines.append(indent + _escape_line(stripped))

    parts: list[str] = []
    for index, line in enumerate(lines):
        parts.append(line)
        if index + 1 < len(lines):
            following = lines[index + 1]
            if line == "" or following == "":
                parts.append("\n")
            else:
                parts.append("  \n")

    return _PLACEHOLDER_RE.sub(lambda m: tokens[int(m.group(1))], "".join(parts))


def _escape_line(line: str) -> str:
    escaped: list[str] = []
    for index, char in enumerate(line):
        if char in _ESCAPE_CHARS:
            escaped.append("\\" + char)
        elif char == "&" and _ENTITY_START_RE.match(line, index + 1):
            escaped.append("\\&")
        else:
            escaped.append(char)
    line = "".join(escaped)

    ordered = re.match(r"(\d+)([.)])(?=\s|$)", line)
    if ordered:
        line = line[: ordered.start(2)] + "\\" + line[ordered.start(2):]
    if line[:1] in ("#", "-", "+", ">"):
        line = "\\" + line
    if re.fullmatch(r"=+\s*", line):
        line = "\\" + line
    return line


def _images(post: dict) -> list[str]:
    media = post.get("media_entities2")
    if not isinstance(media, list):
        return []
    lines = []
    for entry in media:
        if not isinstance(entry, dict):
            continue
        url = entry.get("media_url_https")
        if _is_http(url):
            lines.append(f"![]({url})")
    return lines


class XExtractor:
    """Reads the post's GraphQL result out of the page's script elements."""

    def matches(self, url: str | None) -> bool:
        return host_matches(url, _HOSTNAMES) and _post_id(url) is not None

    def extract(self, html: str, url: str) -> Optional[ExtractedArticle]:
        post_id = _post_id(url)
        if post_id is None:
            return None
        try:
            doc = lhtml.fromstring(html)
            copies = [
                post
                for result in _load_results(doc)
                for post in _iter_posts(result)
                if post.get("rest_id") == post_id
            ]
        except Exception:
            return None
        if not copies:
            return None
        if any("article" in post for post in copies):
            return None

        author = next((a for a in (_author(post) for post in copies) if a), None)
        if author is None:
            return None

        text_post = copies[0]
        text = None
        entities: list = []
        for post in copies:
            note_text, note_entities = _note_text(post)
            if note_text is not None:
                text, entities = note_text, note_entities
                break
        if text is None:
            details = text_post.get("details")
            text = details.get("full_text") if isinstance(details, dict) else None
            raw_entities = text_post.get("url_entities")
            entities = raw_entities if isinstance(raw_entities, list) else []
            if not isinstance(text, str):
                return None
            if isinstance(details, dict):
                text = _cut_to_display_range(text, details, entities)

        media_post = max(
            copies,
            key=lambda post: len(post.get("media_entities2") or []),
        )
        images = _images(media_post)

        body = _render_text(text, entities) if text else ""
        if images:
            image_lines = "\n".join(images)
            body = f"{body}\n\n{image_lines}" if body.strip() else image_lines
        body = body.strip("\n")
        if not body.strip():
            return None

        enforce_size_ceiling(body)
        name, screen_name = author
        return ExtractedArticle(
            title=f"{name} (@{screen_name}) on X",
            markdown=body,
            vouched=True,
        )
