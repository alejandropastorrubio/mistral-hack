"""AEAT manuals (S17 IVA 2026, S18 Renta 2025) → sectioned ``external_doc`` rows (Lane B, §2.3, §4.2).

* Sections are delimited by the CMS anchors ``<a id="…VgnVCM…">`` (1,133 on the Renta page); the 262 plain ``id``
  attributes are layout ``div``s and are ignored. Each anchor is the section's deep link (``page#anchor``).
* Pages are fetched once per run through the allowlisted fetcher and cached to disk (robots.txt disallows only
  ``/NoIx/``, which the allowlist also refuses).
* Citations stay prose ("artículo 19.2 f) de la Ley del IRPF"); ``xrefs.py`` parses them later, as for BOE text.
* Reuse terms are ``[UNVERIFIED REUSE TERMS]`` (§2.5): rows carry an attribution; only short excerpts get quoted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import TYPE_CHECKING
from urllib.parse import urldefrag, urljoin, urlsplit

from .. import config

if TYPE_CHECKING:
    from ..boe_client import FetchResult, HttpFetcher
    from ..store import Store

__all__ = ["MANUALS", "ATTRIBUTION", "Manual", "Section", "chapter_links", "ingest_manual", "parse_sections"]

ATTRIBUTION = "Fuente: Agencia Estatal de Administración Tributaria (AEAT). [UNVERIFIED REUSE TERMS]"
LANE = "B"
CMS_ANCHOR_RE = re.compile(r"VgnVCM")

_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "nav", "header", "footer", "svg", "button", "form"})
_VOID_TAGS = frozenset({"br", "img", "hr", "meta", "link", "input", "wbr", "source", "area", "col", "base"})
_BLOCK_TAGS = frozenset({"p", "div", "li", "ul", "ol", "table", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section",
                         "article", "blockquote", "dl", "dt", "dd", "pre", "caption", "main", "aside"})
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_WS_RE = re.compile(r"[\s ]+")


@dataclass(frozen=True)
class Manual:
    key: str
    source: str
    url: str
    law_identificador: str      # the statute the manual is compared with (§4.2)
    tax_year: int
    has_chapters: bool


MANUALS: dict[str, Manual] = {
    "renta2025": Manual("renta2025", "aeat_renta_2025", config.AEAT_RENTA_2025_URL, "BOE-A-2006-20764", 2025, False),
    "iva2026": Manual("iva2026", "aeat_iva_2026", config.AEAT_IVA_2026_URL, "BOE-A-1992-28740", 2026, True),
}


@dataclass(frozen=True)
class Section:
    page_url: str
    anchor_id: str              # CMS anchor id (or "_preambulo" for text before the first anchor)
    heading: str
    text: str

    @property
    def deep_link(self) -> str:
        return f"{self.page_url}#{self.anchor_id}"


class _ManualParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sections: list[dict] = [{"anchor": "_preambulo", "heading": None, "paras": [], "cur": []}]
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._label: list[str] = []
        self._skip = 0
        self._heading_buf: list[str] | None = None

    @property
    def _sec(self) -> dict:
        return self.sections[-1]

    def _flush(self) -> None:
        line = _WS_RE.sub(" ", "".join(self._sec["cur"])).strip()
        if line:
            self._sec["paras"].append(line)
        self._sec["cur"] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip += 1
            return
        if self._skip:
            return
        a = dict(attrs)
        if tag == "a":
            anchor = a.get("id") or a.get("name") or ""
            if anchor and CMS_ANCHOR_RE.search(anchor):
                self._flush()
                self.sections.append({"anchor": anchor, "heading": None, "paras": [], "cur": []})
            self._href = a.get("href")
            self._label = []
        if tag == "br":
            self._flush()
        elif tag in _BLOCK_TAGS:
            self._flush()
        if tag in _HEADINGS:
            self._heading_buf = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag == "a" and self._href:
            self.links.append((self._href, _WS_RE.sub(" ", "".join(self._label)).strip()))
            self._href = None
        if tag in _HEADINGS and self._heading_buf is not None:
            heading = _WS_RE.sub(" ", "".join(self._heading_buf)).strip()
            if heading and not self._sec["heading"]:
                self._sec["heading"] = heading
            self._heading_buf = None
        if tag in _BLOCK_TAGS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        self._sec["cur"].append(data)
        if self._href:
            self._label.append(data)
        if self._heading_buf is not None:
            self._heading_buf.append(data)

    def finish(self) -> None:
        self.close()
        self._flush()


def _parse(html: str) -> _ManualParser:
    parser = _ManualParser()
    parser.feed(html)
    parser.finish()
    return parser


def parse_sections(html: str, page_url: str, *, keep_preamble: bool = False) -> list[Section]:
    """Split a manual page into sections at each CMS anchor. Empty sections are dropped."""
    out: list[Section] = []
    for sec in _parse(html).sections:
        if sec["anchor"] == "_preambulo" and not keep_preamble:
            continue
        text = "\n".join(sec["paras"]).strip()
        if not text:
            continue
        heading = sec["heading"] or text.split("\n", 1)[0][:160]
        out.append(Section(page_url=page_url, anchor_id=sec["anchor"], heading=heading, text=text))
    return out


def chapter_links(index_html: str, index_url: str, *, prefix: str | None = None) -> list[str]:
    """Select same-host chapter links by their manual subtree or an explicit numbered chapter label."""
    base = urlsplit(index_url)
    use_labels = prefix is None
    if prefix is None:
        path = base.path[:-5] if base.path.endswith(".html") else base.path.rstrip("/")
        prefix = path + "/"
    seen: list[str] = []
    for href, label in _parse(index_html).links:
        url, _frag = urldefrag(urljoin(index_url, href))
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname != base.hostname:
            continue
        labelled = use_labels and re.match(r"^cap[ií]tulo\s+(?:\d+|[IVXLCDM]+)\b", label, re.IGNORECASE)
        if (not labelled and not parts.path.startswith(prefix)) or not parts.path.endswith(".html") or url == index_url:
            continue
        try:
            config.check_url_allowed(url)
        except config.HostNotAllowedError:
            continue
        if url not in seen:
            seen.append(url)
    return seen


def _decode(result: FetchResult) -> str:
    if "charset=" in (result.content_type or "").lower():
        return result.text()
    m = re.search(rb"<meta[^>]+charset=[\"']?([\w\-]+)", result.body[:4096], re.IGNORECASE)
    encoding = m.group(1).decode("ascii") if m else "utf-8"
    try:
        return result.body.decode(encoding)
    except (LookupError, UnicodeDecodeError):
        return result.body.decode("utf-8", errors="replace")


def ingest_manual(fetcher: HttpFetcher, store: Store | None, manual: Manual | str, *, refresh: bool = False
                  ) -> list[Section]:
    """Fetch (cached once per run), section and store one manual. Returns the sections in page order."""
    m = MANUALS[manual] if isinstance(manual, str) else manual
    index = fetcher.get(m.url, "aeat_html", use_cache=True, refresh=refresh)
    index_html = _decode(index)
    pages = [(m.url, index_html)]
    if m.has_chapters:
        chapters = chapter_links(index_html, m.url)
        if not chapters:
            raise ValueError(f"{m.source}: no IVA chapter links found in the manual index")
        for url in chapters:
            pages.append((url, _decode(fetcher.get(url, "aeat_html", use_cache=True, refresh=refresh))))
    sections: list[Section] = []
    for url, html in pages:
        parsed = parse_sections(html, url)
        if not parsed and (url != m.url or not m.has_chapters):
            raise ValueError(f"{m.source}: no addressable manual sections found at {url}")
        sections.extend(parsed)
    if store is not None:
        fetched_at = index.fetched_at
        rows = []
        seen: set[str] = set()
        for s in sections:
            doc_id = f"{m.source}:{urlsplit(s.page_url).path}#{s.anchor_id}"
            if doc_id in seen:
                continue
            seen.add(doc_id)
            rows.append({"doc_id": doc_id, "lane": LANE, "source": m.source, "url": s.page_url, "lang": "es",
                         "fetched_at": fetched_at, "segment_id": s.anchor_id, "text": s.text,
                         "attribution": ATTRIBUTION, "escape_depth": None})
        store.replace_external_docs(m.source, rows)
    return sections
