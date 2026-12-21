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
import logging
import re
from typing import Iterator, Optional
from urllib.parse import urlparse, urlsplit, urlunsplit

from lxml import html as lhtml

from app.services.extractors.base import (
    ExtractedArticle,
    NoReadablePost,
    PageRejected,
    enforce_size_ceiling,
    host_matches,
)

logger = logging.getLogger(__name__)

_HOSTNAMES = frozenset({"x.com", "twitter.com"})
_STATUS_PATH_RE = re.compile(
    r"^/(?:[^/]+/status|i/web/status)/(\d+)"
    r"(?:/(?:photo|video)/\d+)?/?$"
)
_MEDIA_SUFFIX_RE = re.compile(r"/(?:photo|video)/\d+/?$")
_RESULT_LITERAL_RE = re.compile(r'value:"((?:[^"\\]|\\.)*)"')
_TCO_RE = re.compile(r"https?://t\.co/[A-Za-z0-9]+")
_BARE_URL_RE = re.compile(r"https?://[^\s<>]+")
_ENTITY_START_RE = re.compile(r"#?[A-Za-z0-9]+;")
_LEADING_REPLY_RE = re.compile(r"(?:@[A-Za-z0-9_]+|\s)*")
_TRAILING_MEDIA_RE = re.compile(r"(?:\s|https?://t\.co/[A-Za-z0-9]+)*")
_LEADING_MENTIONS_RE = re.compile(r"(?:@[A-Za-z0-9_]+\s+)+")
_PHOTO_ONLY_TEXT_RE = re.compile(r"\s*(?:https?://t\.co/[A-Za-z0-9]+\s*)?")
_TRAILING_TCO_RE = re.compile(r"https?://t\.co/[A-Za-z0-9]+\Z")
_PBS_MEDIA_PREFIX = "https://pbs.twimg.com/media/"

_ESCAPE_CHARS = frozenset("\\`*_[]<~|")
_PLACEHOLDER_RE = re.compile(r"\x00(\d+)\x00")

_MISSING = object()


class _Unreadable(Exception):
    pass


class _Flag:
    __slots__ = ("value",)

    def __init__(self, value: bool) -> None:
        self.value = value


class _Reference:
    __slots__ = ("index",)

    def __init__(self, index: int) -> None:
        self.index = index


class _BadLiteral:
    __slots__ = ()


class _Unknown:
    __slots__ = ("raw",)

    def __init__(self, raw: str) -> None:
        self.raw = raw


class _JsParseError(Exception):
    pass


class _JsLiteralParser:
    _NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
    _IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
    _REF_RE = re.compile(r"\$R\[(\d+)\]")

    def __init__(self, text: str, pos: int) -> None:
        self.s = text
        self.i = pos

    def parse(self) -> object:
        return self._value()

    def _ws(self) -> None:
        s = self.s
        n = len(s)
        i = self.i
        while i < n and s[i].isspace():
            i += 1
        self.i = i

    def _value(self) -> object:
        self._ws()
        s = self.s
        i = self.i
        if i >= len(s):
            raise _JsParseError("unexpected end")
        c = s[i]
        if c == "{":
            return self._object()
        if c == "[":
            return self._array()
        if c == '"':
            return self._string()
        if c == "$":
            m = self._REF_RE.match(s, i)
            if m:
                self.i = m.end()
                self._ws()
                if self.i < len(s) and s[self.i] == "=":
                    self.i += 1
                    return self._value()
                return _Reference(int(m.group(1)))
        if s.startswith("!0", i):
            self.i = i + 2
            return _Flag(True)
        if s.startswith("!1", i):
            self.i = i + 2
            return _Flag(False)
        if s.startswith("void", i) and self._boundary(i + 4):
            self.i = i + 4
            self._value()
            return None
        if s.startswith("null", i) and self._boundary(i + 4):
            self.i = i + 4
            return None
        if s.startswith("true", i) and self._boundary(i + 4):
            self.i = i + 4
            return True
        if s.startswith("false", i) and self._boundary(i + 5):
            self.i = i + 5
            return False
        if c == "-" or c.isdigit():
            m = self._NUMBER_RE.match(s, i)
            if m:
                raw = m.group(0)
                self.i = m.end()
                if any(ch in raw for ch in ".eE"):
                    return float(raw)
                return int(raw)
        return self._unknown()

    def _boundary(self, pos: int) -> bool:
        if pos >= len(self.s):
            return True
        ch = self.s[pos]
        return not (ch.isalnum() or ch in "_$")

    def _string(self) -> object:
        s = self.s
        start = self.i
        i = start + 1
        n = len(s)
        while i < n:
            c = s[i]
            if c == "\\":
                i += 2
                continue
            if c == '"':
                raw = s[start : i + 1]
                self.i = i + 1
                try:
                    value = json.loads(raw)
                except Exception:
                    return _BadLiteral()
                if isinstance(value, str):
                    return value
                return _BadLiteral()
            i += 1
        raise _JsParseError("unterminated string")

    def _object(self) -> dict:
        s = self.s
        n = len(s)
        self.i += 1
        self._ws()
        result: dict[str, object] = {}
        if self.i < n and s[self.i] == "}":
            self.i += 1
            return result
        while True:
            self._ws()
            if self.i >= n:
                raise _JsParseError("unterminated object")
            if s[self.i] == '"':
                key = self._string()
                if not isinstance(key, str):
                    raise _JsParseError("bad key")
            else:
                m = self._IDENT_RE.match(s, self.i)
                if not m:
                    raise _JsParseError("bad key")
                key = m.group(0)
                self.i = m.end()
            self._ws()
            if self.i >= n or s[self.i] != ":":
                raise _JsParseError("missing colon")
            self.i += 1
            result[key] = self._value()
            self._ws()
            if self.i >= n:
                raise _JsParseError("unterminated object")
            ch = s[self.i]
            if ch == ",":
                self.i += 1
                self._ws()
                if self.i < n and s[self.i] == "}":
                    self.i += 1
                    return result
                continue
            if ch == "}":
                self.i += 1
                return result
            raise _JsParseError("expected separator")

    def _array(self) -> list:
        s = self.s
        n = len(s)
        self.i += 1
        self._ws()
        result: list[object] = []
        if self.i < n and s[self.i] == "]":
            self.i += 1
            return result
        while True:
            result.append(self._value())
            self._ws()
            if self.i >= n:
                raise _JsParseError("unterminated array")
            ch = s[self.i]
            if ch == ",":
                self.i += 1
                self._ws()
                if self.i < n and s[self.i] == "]":
                    self.i += 1
                    return result
                continue
            if ch == "]":
                self.i += 1
                return result
            raise _JsParseError("expected separator")

    def _unknown(self) -> object:
        s = self.s
        n = len(s)
        i = self.i
        depth = 0
        while i < n:
            c = s[i]
            if c == '"':
                i += 1
                while i < n:
                    if s[i] == "\\":
                        i += 2
                        continue
                    if s[i] == '"':
                        i += 1
                        break
                    i += 1
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                if depth == 0:
                    break
                depth -= 1
            elif c == "," and depth == 0:
                break
            i += 1
        raw = s[self.i : i]
        self.i = i
        return _Unknown(raw)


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


def _render_text(text: str, entities: list, *, decode_entities: bool = True) -> str:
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
    if decode_entities:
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


def _find_router_script(doc) -> Optional[str]:
    for script in doc.xpath("//script"):
        text = script.text or ""
        if "$_TSR.router=" in text:
            return text
    return None


def _parse_router_script(script: str) -> dict:
    marker = script.find("$_TSR.router=")
    if marker < 0:
        raise _Unreadable("no router stream")
    start = script.find("{", marker)
    if start < 0:
        raise _Unreadable("no router object")
    try:
        root = _JsLiteralParser(script, start).parse()
    except _JsParseError as e:
        raise _Unreadable(f"unparseable stream: {e}") from e
    if not isinstance(root, dict):
        raise _Unreadable("stream root is not an object")
    return root


def _walk_literals(node: object, depth: int = 0) -> Iterator[tuple[int, dict]]:
    if isinstance(node, dict):
        yield depth, node
        for value in node.values():
            yield from _walk_literals(value, depth + 1)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_literals(value, depth)


def _find_status_entry(root: dict, post_id: str) -> Optional[dict]:
    candidates: list[tuple[int, dict]] = []
    for depth, node in _walk_literals(root):
        if (
            isinstance(node.get("focalTweetId"), str)
            and node.get("focalTweetId") == post_id
            and isinstance(node.get("metadata"), dict)
        ):
            candidates.append((depth, node))
    if not candidates:
        return None
    deepest = max(depth for depth, _ in candidates)
    return next(node for depth, node in candidates if depth == deepest)


def _find_direct(root: dict, key: str) -> object:
    for _, node in _walk_literals(root):
        if key in node:
            return node[key]
    return _MISSING


def _status_photo_url(metadata: dict) -> Optional[str]:
    head = metadata.get("headMetadata", _MISSING)
    if head is _MISSING or head is None:
        return None
    if not isinstance(head, dict):
        raise _Unreadable("bad headMetadata")
    image = head.get("image", _MISSING)
    if image is _MISSING or image is None:
        return None
    if not isinstance(image, dict):
        raise _Unreadable("bad image")
    url = image.get("url", _MISSING)
    if url is _MISSING or url is None:
        return None
    if not isinstance(url, str):
        raise _Unreadable("bad image url")
    try:
        parsed = urlsplit(url)
    except Exception:
        return None
    if (
        parsed.scheme != "https"
        or parsed.netloc != "pbs.twimg.com"
        or not parsed.path.startswith("/media/")
    ):
        return None
    rest = parsed.path[len("/media/") :]
    cut = rest.find(".")
    ident = rest if cut < 0 else rest[:cut]
    if not ident:
        return None
    return f"{_PBS_MEDIA_PREFIX}{ident}.jpg"


def _read_status(root: dict, post_id: str) -> dict:
    entry = _find_status_entry(root, post_id)
    if entry is None:
        raise _Unreadable("no entry for the post id")
    if not isinstance(entry.get("focalTweetId"), str):
        raise _Unreadable("focal tweet id is not a literal")
    metadata = entry.get("metadata")
    if not isinstance(metadata, dict):
        raise _Unreadable("metadata is not an object")

    def required_str(key: str, *, allow_empty: bool) -> str:
        if key not in metadata:
            raise _Unreadable(f"missing {key}")
        value = metadata[key]
        if not isinstance(value, str):
            raise _Unreadable(f"{key} is not a decoded string")
        if not allow_empty and not value:
            raise _Unreadable(f"{key} is empty")
        return value

    author_name = required_str("authorName", allow_empty=False)
    screen_name = required_str("screenName", allow_empty=False)
    text = required_str("text", allow_empty=True)
    status = required_str("status", allow_empty=True)
    if status != "available":
        raise _Unreadable(f"status is {status!r}")
    if "hasArticle" not in metadata:
        raise _Unreadable("missing hasArticle")
    has_article = metadata["hasArticle"]
    if not isinstance(has_article, _Flag):
        raise _Unreadable("hasArticle is not a flag")
    if has_article.value:
        raise _Unreadable("X article has no body")

    head = metadata.get("headMetadata", _MISSING)
    if head is _MISSING or head is None:
        head = {}
    if not isinstance(head, dict):
        raise _Unreadable("bad headMetadata")

    description: Optional[str] = None
    if "description" in head and head["description"] is not None:
        if not isinstance(head["description"], str):
            raise _Unreadable("description is not a decoded string")
        description = head["description"]

    quote = False
    if "isQuoteOrReply" in head and head["isQuoteOrReply"] is not None:
        flag = head["isQuoteOrReply"]
        if not isinstance(flag, _Flag):
            raise _Unreadable("isQuoteOrReply is not a flag")
        quote = flag.value

    return {
        "author_name": author_name,
        "screen_name": screen_name,
        "text": text,
        "description": description,
        "is_quote_or_reply": quote,
        "photo_url": _status_photo_url(metadata),
    }


def _under_pbs_media(url: object) -> bool:
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
    except Exception:
        return False
    return (
        parsed.scheme == "https"
        and parsed.netloc == "pbs.twimg.com"
        and parsed.path.startswith("/media/")
        and len(parsed.path) > len("/media/")
    )


def _photo_page_state(
    photo_html: str,
    screen_name: str,
    post_id: str,
    number: int,
    images_so_far: list[str],
) -> tuple[bool, Optional[str]]:
    try:
        doc = lhtml.fromstring(photo_html)
    except Exception as e:
        raise PageRejected(f"unreadable photo page: {e}") from e
    script = _find_router_script(doc)
    if script is None:
        raise PageRejected("photo page has no stream")
    try:
        root = _parse_router_script(script)
    except _Unreadable as e:
        raise PageRejected(str(e)) from e

    canonical = _find_direct(root, "canonicalPath")
    if not isinstance(canonical, str) or canonical != f"/{screen_name}/status/{post_id}":
        raise PageRejected("photo page canonicalPath does not match")
    index = _find_direct(root, "selectedIndex")
    if type(index) is not int or index != number - 1:
        raise PageRejected("photo page selectedIndex does not match")
    media = _find_direct(root, "selectedMedia")
    if media is _MISSING or isinstance(media, (_Reference, _BadLiteral, _Unknown)):
        raise PageRejected("photo page selectedMedia is not a literal")
    if media is None:
        return False, None
    if not isinstance(media, dict):
        raise PageRejected("photo page selectedMedia is not an object or null")
    media_type = media.get("type", _MISSING)
    if not isinstance(media_type, str):
        raise PageRejected("photo page selectedMedia has no type")
    if media_type != "photo":
        return False, None
    url = media.get("media_url_https")
    if not _under_pbs_media(url):
        raise PageRejected("selectedMedia URL is outside pbs.twimg.com/media/")
    assert isinstance(url, str)
    if url in images_so_far:
        return False, None
    return True, url


def _drop_leading_mentions(text: str) -> str:
    pos = 0
    matched = False
    token_re = re.compile(r"@[A-Za-z0-9_]+")
    ws_re = re.compile(r"\s+")
    while True:
        m = token_re.match(text, pos)
        if not m:
            break
        ws = ws_re.match(text, m.end())
        if not ws:
            break
        matched = True
        pos = ws.end()
        if pos >= len(text) or text[pos] != "@":
            break
    if not matched:
        return text
    rest = text[pos:]
    if not rest or not rest.strip():
        return text
    if re.fullmatch(r"(?:@[A-Za-z0-9_]+(?:\s+@[A-Za-z0-9_]+)*\s*)", rest):
        return text
    return rest


def _crawler_text(metadata: dict) -> str:
    text = metadata["text"]
    stripped = text.rstrip()
    link = _TRAILING_TCO_RE.search(stripped)
    description = metadata["description"]
    if link is not None and description is not None:
        without = stripped[: link.start()].rstrip()
        if description.rstrip() == without:
            text = description
    if metadata["is_quote_or_reply"]:
        text = _drop_leading_mentions(text)
    if metadata["photo_url"] is not None:
        if _PHOTO_ONLY_TEXT_RE.fullmatch(text):
            text = ""
    return text


def _build_crawler_article(
    root: dict, url: str, post_id: str, pages: list[str]
) -> ExtractedArticle:
    metadata = _read_status(root, post_id)
    screen_name = metadata["screen_name"]
    photo_url = metadata["photo_url"]
    images: list[str] = []
    if photo_url is not None:
        images.append(photo_url)
    if photo_url is not None:
        for number, photo_html in enumerate(pages, start=2):
            keep, url_added = _photo_page_state(
                photo_html, screen_name, post_id, number, images
            )
            if not keep or url_added is None:
                break
            images.append(url_added)
            if len(images) >= 4:
                break

    text = _crawler_text(metadata)
    body = _render_text(text, [], decode_entities=False) if text else ""
    if images:
        image_lines = "\n".join(f"![]({image})" for image in images)
        body = f"{body}\n\n{image_lines}" if body.strip() else image_lines
    body = body.strip("\n")
    if not body.strip():
        raise _Unreadable("neither text nor image")
    enforce_size_ceiling(body)
    return ExtractedArticle(
        title=f"{metadata['author_name']} (@{screen_name}) on X",
        markdown=body,
        vouched=True,
    )


def _legacy_article(doc, post_id: str) -> Optional[ExtractedArticle]:
    copies = [
        post
        for result in _load_results(doc)
        for post in _iter_posts(result)
        if post.get("rest_id") == post_id
    ]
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


class XExtractor:
    """Reads the post's GraphQL result out of the page's script elements."""

    user_agent = "Twitterbot/1.0"
    supports_pages = True
    unreadable_on_error = True

    def matches(self, url: str | None) -> bool:
        return host_matches(url, _HOSTNAMES) and _post_id(url) is not None

    def fetch_url(self, url: str) -> str:
        parts = urlsplit(url)
        path = _MEDIA_SUFFIX_RE.sub("", parts.path)
        return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))

    def next_url(self, url: str, pages) -> Optional[str]:
        post_id = _post_id(url)
        if post_id is None or not pages:
            return None
        status_html = pages[0]
        try:
            doc = lhtml.fromstring(status_html)
            copies = [
                post
                for result in _load_results(doc)
                for post in _iter_posts(result)
                if post.get("rest_id") == post_id
            ]
            if copies:
                return None
            script = _find_router_script(doc)
            if script is None:
                return None
            root = _parse_router_script(script)
            metadata = _read_status(root, post_id)
        except Exception:
            return None
        screen_name = metadata["screen_name"]
        photo_url = metadata["photo_url"]
        if photo_url is None:
            return None
        images = [photo_url]
        for number, photo_html in enumerate(pages[1:], start=2):
            keep, url_added = _photo_page_state(
                photo_html, screen_name, post_id, number, images
            )
            if not keep or url_added is None:
                return None
            images.append(url_added)
            if len(images) >= 4:
                return None
        next_number = len(pages) + 1
        if next_number > 4:
            return None
        return f"https://x.com/{screen_name}/status/{post_id}/photo/{next_number}"

    def extract(
        self, html: str, url: str, pages: Optional[list[str]] = None
    ) -> Optional[ExtractedArticle] | NoReadablePost:
        post_id = _post_id(url)
        if post_id is None:
            return None
        if pages is None:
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
            return _legacy_article(doc, post_id)

        try:
            doc = lhtml.fromstring(html)
            results = _load_results(doc)
            copies = [
                post
                for result in results
                for post in _iter_posts(result)
                if post.get("rest_id") == post_id
            ]
            if copies:
                return _legacy_article(doc, post_id)
            script = _find_router_script(doc)
            if script is None:
                if results:
                    return None
                raise _Unreadable("neither stream nor results")
            root = _parse_router_script(script)
            return _build_crawler_article(root, url, post_id, list(pages))
        except _Unreadable as e:
            logger.warning(
                "x status page has no readable post url=%s reason=%s", url, e
            )
            return NoReadablePost()
        except Exception as e:
            logger.warning(
                "x status page has no readable post url=%s reason=%s", url, e
            )
            return NoReadablePost()
