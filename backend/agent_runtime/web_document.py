"""Offline parsing of public documents. HTML resources and scripts are never loaded."""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import zipfile
import zlib
from importlib import import_module
from typing import Any

from .web_pages import SHEET, Page, PageError, public_url

_BLOCK = re.compile(r"^(?:address|article|aside|blockquote|br|dd|details|div|dl|dt|figcaption|figure|footer"
                    r"|h[1-6]|header|hr|li|main|ol|p|pre|section|summary|table|tr|ul)$")
_IGNORE = {"aside", "button", "canvas", "footer", "form", "head", "iframe", "input", "nav", "noscript",
           "object", "option", "script", "select", "style", "svg", "template", "textarea", "video"}
_NON_DOCUMENT = re.compile(r"\.(?:zip|rar|mp[34]|gif|png|jpe?g|webp|svg|exe|css|js|docx?|xls)(?:$|\?)", re.IGNORECASE)


def _clean(text: str) -> str:
    return " ".join("".join(c for c in text if c.isprintable() or c.isspace()).split())


def _blocks(lines: list[str]) -> tuple[str, ...]:
    # Bound local indexing work independently of model generation.
    result: list[str] = []
    for line in lines:
        line = _clean(line)
        if not line or "\ufffd" in line or not any(c.isalnum() for c in line):
            continue
        offset = 0
        while len(line) - offset > 720:
            end = max(line.rfind(sep, offset + 360, offset + 720) for sep in ("。", "；", ". ", "! ", "？", " "))
            cut = end + 1 if end >= 0 else offset + 720
            result.append(line[offset:cut].strip())
            offset = cut
        if tail := line[offset:].strip():
            result.append(tail)
    return tuple(result)


def _decode(data: bytes, charset: str) -> str:
    if not charset:
        meta = re.search(rb"""charset\s*=\s*["']?([a-z0-9_-]+)""", data[:4096], re.IGNORECASE)
        charset = meta[1].decode("ascii") if meta else ""
    encodings = {"gbk": "gb18030", "gb2312": "gb18030", "gb18030": "gb18030",
                 "big5": "big5", "windows-1252": "cp1252", "iso-8859-1": "latin-1"}
    for encoding in (encodings.get(charset.lower(), "utf-8-sig"), "utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeError:
            pass
    raise PageError("encoding")


def _hidden(node: Any) -> bool:
    style = "".join(node.get("style", "").lower().split())
    return (node.get("hidden") is not None or node.get("aria-hidden") == "true"
            or "display:none" in style or "visibility:hidden" in style)


def _table(node: Any) -> list[str]:
    """Keep an unambiguous column label on each value, including on distant rows."""
    rows: list[str] = []
    header: list[str] = []
    for tr in node.iter("tr"):
        if _hidden(tr) or _hidden(tr.getparent()):
            continue
        cells = [c for c in tr if c.tag in {"th", "td"}]
        if not cells:
            continue
        values = [_clean(_text(cell)) for cell in cells]
        complex_row = any(c.get(k, "1") != "1" for c in cells for k in ("colspan", "rowspan"))
        if complex_row or len(values) != len(header):
            header = []
        labels = (all(c.tag == "th" for c in cells) or not rows and
                  all(v and any(c.isalpha() for c in v) and not any(c.isdigit() for c in v) for v in values))
        if labels and not complex_row and len(set(values)) == len(values) and all(
                v and len(v) <= 32 and "|" not in v for v in values):
            header = values
        elif header:
            values = [f"{name}={value}" for name, value in zip(header, values, strict=True)]
        rows.append(" | ".join(values))
    return rows


def _text(root: Any, *, keep_nav: bool = False, headings: set[str] | None = None) -> str:
    parts: list[str] = []

    def visit(node: Any) -> None:
        tag = node.tag
        if (not isinstance(tag, str) or _hidden(node)
                or tag in _IGNORE and not (keep_nav and tag in ("nav", "aside"))):
            return
        if tag == "table" and node.find(".//table") is None:
            parts.extend(("\n", "\n".join(_table(node)), "\n"))
            return
        boundary = bool(_BLOCK.fullmatch(tag))
        if boundary:
            parts.append("\n")
        start = len(parts)
        if node.text:
            parts.append(node.text)
        for child in node:
            visit(child)
            if child.tail:
                parts.append(child.tail)
        if headings is not None and tag in {"h1", "h2", "h3", "h4", "h5", "h6", "dt"}:
            label = _clean("".join(parts[start:]))
            if label:
                headings.add(label)
        if boundary:
            parts.append("\n")
        elif node is not root and tag in {"td", "th"}:
            parts.append(" | ")

    visit(root)
    return "".join(parts)


def _anchor(link: Any, parent: str) -> str:
    href = link.get("href", "")
    if href.casefold() in {"", "#", "javascript:;", "javascript:void(0)", "javascript:void(0);"}:
        href = link.get("data-href") or link.get("data-url") or ""
        # An archive may wrap its only static document path in a button. Never
        # execute a handler or evaluate an expression, a query or an absolute URL.
        if not href and (literal := re.fullmatch(
                r"""\s*[A-Za-z_$][A-Za-z0-9_$]*\(\s*(['"])((?:\./|/(?!/))[^\\'"\s?#()<>:]{1,500}\.html?)\1\s*\);?\s*""",
                link.get("onclick", ""), re.IGNORECASE)):
            href = literal[2]
    return public_url(href, parent=parent)


def _visible(node: Any, *, navigation: bool = False) -> bool:
    # Selecting a subtree directly must not bypass a hidden parent.
    return not _hidden(node) and not any(
        _hidden(anc) or anc.tag in _IGNORE and not (navigation and anc.tag in {"nav", "aside", "footer", "form"})
        for anc in node.iterancestors()
    )


def _article_tail(root: Any, text: str, title: str) -> Any:
    """Recover a matching article after a header template closed the page early."""
    # Depending on the doctype, libxml places the extra HTML root inside
    # the first, or beside it. Never consume an unverified nested document.
    nested = root.findall("html")
    for part in nested:
        root.remove(part)
    if (not title or _hidden(root) or not nested and root.getnext() is None
            or any(root.find(f".//{tag}") is not None for tag in ("main", "article", "h1", "p"))
            or len(re.findall(r"<html(?=[\s/>])", text, re.IGNORECASE)) > 1
            or len(re.findall(r"<!doctype\s", text, re.IGNORECASE)) > 1):
        return None
    for part in (*nested, *root.itersiblings("html")):
        if any(part.find(f".//{tag}") is not None for tag in ("head", "body", "title")):
            break
        headings = part.findall(".//h1")
        if not headings:
            continue
        if len(headings) != 1 or not _visible(headings[0]):
            break
        label = _clean(_text(headings[0]))
        before, match, after = title.partition(label) if label else ("", "", "")
        if match and not before[-1:].isalnum() and not after[:1].isalnum():
            return part
        break
    return None


def _html(url: str, data: bytes, charset: str) -> Page:
    try:
        html = import_module("lxml.html")
        etree = import_module("lxml.etree")
    except ImportError:
        raise PageError("html_dependency") from None
    try:
        text = _decode(data, charset)
    except PageError:
        # Mixed-encoding comments in a script must not erase the rest of a
        # UTF-8 page. Keep only intact labels, addresses and evidence blocks.
        text = data.decode("utf-8-sig", "replace")
        if text.count("\ufffd") > min(32, len(data) // 100):
            raise
    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text, count=1, flags=re.IGNORECASE)
    try:
        root = html.document_fromstring(text, parser=html.HTMLParser(
            no_network=True, remove_comments=True, remove_pis=True, huge_tree=False))
    except (etree.LxmlError, ValueError):
        raise PageError("html") from None
    title = _clean(root.findtext(".//title") or "")[:200]
    if "\ufffd" in title:
        title = ""
    article = _article_tail(root, text, title)
    sections = (root,) if article is None else (root, article)
    links: dict[str, str] = {}
    # Even if navigation is omitted from evidence, the model can choose one of its labels.
    for link in (a for section in sections for a in section.iter("a")):
        if len(links) >= 3000:
            break
        if not _visible(link, navigation=True):
            continue
        ref = _anchor(link, url)
        if not ref or ref == url or ref in links or _NON_DOCUMENT.search(ref):
            continue
        label = (_clean(_text(link, keep_nav=True)) or _clean(link.get("title") or link.get("aria-label")
                 or next((img.get("alt") for img in link.iter("img") if img.get("alt")), "")))[:180]
        if label and "\ufffd" not in label:
            links[ref] = label
    source = root if article is None else article
    content = next((main for main in source.iter("main") if _visible(main)), source)
    labels: set[str] = set()
    blocks = _blocks(_text(content, headings=labels).splitlines())
    return Page(url, title, blocks, tuple(links.items()), tuple(i for i, line in enumerate(blocks) if line in labels))


def _markdown(url: str, data: bytes, charset: str) -> Page:
    lines = _decode(data, charset).splitlines()
    title = next((_clean(line[2:])[:200] for line in lines if line.startswith("# ")), "")
    links: dict[str, str] = {}
    # Only inline links, never images, embedded HTML, or links in code blocks.
    code = False
    for line in lines:
        if line.lstrip().startswith(("```", "~~~")):
            code = not code
        if code or len(links) >= 3000:
            continue
        for label, target in re.findall(r"(?<!!)\[([^\[\]]{1,180})\]\(([^()\s]{1,2000})\)", line):
            ref = public_url(target, parent=url)
            if ref and ref != url and not _NON_DOCUMENT.search(ref) and len(links) < 3000:
                links.setdefault(ref, _clean(label))
    return Page(url, title, _blocks(lines), tuple(links.items()))


# Parse untrusted PDF streams outside the application interpreter. No application
# configuration, credentials, network clients, cookies, executable actions or disk inputs.
_PDF = r"""
import io, json, os, sys
if os.name == "posix":
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (384 << 20, 384 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (7, 7))
from pypdf import PdfReader
pdf = PdfReader(io.BytesIO(sys.stdin.buffer.read()), strict=False)
if pdf.is_encrypted:
    sys.exit(1)
pages = []
size = 0
for i, page in enumerate(pdf.pages):
    text = page.extract_text(extraction_mode="layout")
    size += len(text)
    if size > 500000 or i >= 200:
        sys.exit(1)
    pages.append(text)
sys.stdout.buffer.write(json.dumps(pages, ensure_ascii=False).encode("utf-8"))
"""


def _pdf(url: str, data: bytes) -> Page:
    if not data.startswith(b"%PDF-"):
        raise PageError("pdf")
    try:
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", _PDF],
                              env={k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR"}},
                              input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=10, check=True)
        pages = json.loads(proc.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        raise PageError("pdf") from None
    lines = [f"第{i}页 {line}" for i, page in enumerate(pages, 1)
             for line in page.splitlines() if line.strip()]
    return Page(url, "", _blocks(lines))


def _spreadsheet(url: str, data: bytes) -> Page:
    """Read published literal cells. No file extraction, formula evaluation, or external references."""
    try:
        etree = import_module("lxml.etree")
    except ImportError:
        raise PageError("xml_dependency") from None
    lines: list[str] = []
    size = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as book:
            members = book.infolist()
            if (len(members) > 512 or len(set(book.namelist())) != len(members)
                    or sum(m.file_size for m in members) > 12 * 1024 * 1024
                    or any(m.flag_bits & 1 or m.compress_type not in (0, 8) for m in members)):
                raise PageError("sheet_size")

            def read_xml(path: str) -> Any:
                parser = etree.XMLParser(no_network=True, load_dtd=False, resolve_entities=False, huge_tree=False)
                root = etree.fromstring(book.read(path), parser=parser)
                if root.getroottree().docinfo.doctype:
                    raise PageError("sheet_xml")
                return root

            shared: list[str] = []
            if "xl/sharedStrings.xml" in book.namelist():
                shared = ["".join(x.text or "" for x in cell.iter("{*}t"))
                          for cell in read_xml("xl/sharedStrings.xml").iter("{*}si")]
            # Keep row and column addresses on sparse sheets. Read only visible sheets
            # named in the workbook. Do not infer missing data from hidden or cached values.
            workbook = read_xml("xl/workbook.xml")
            refs = {r.get("Id"): r.get("Target") for r in read_xml("xl/_rels/workbook.xml.rels")
                    if r.get("TargetMode", "Internal") == "Internal"}
            seen: set[str] = set()
            for sheet in workbook.iter("{*}sheet"):
                if sheet.get("state", "visible") != "visible":
                    continue
                ref = next((v for k, v in sheet.items() if k.endswith("}id")), None)
                path = refs.get(ref) if ref else None
                if not path or not re.fullmatch(r"(?:/xl/)?worksheets/sheet\d+\.xml", path):
                    continue
                name = path[1:] if path.startswith("/") else "xl/" + path
                if name in seen:
                    continue
                seen.add(name)
                ws = read_xml(name)
                if any(col.get("hidden") in {"true", "1"} for col in ws.iter("{*}col")):
                    continue
                lines.append("工作表 " + (sheet.get("name") or "")[:80])
                for row in ws.iter("{*}row"):
                    if row.get("hidden") in {"true", "1"}:
                        continue
                    cells = []
                    for cell in row.findall("{*}c"):
                        key = cell.get("r", "")
                        if not re.fullmatch(r"[A-Z]{1,3}\d{1,7}", key) or cell.find("{*}f") is not None:
                            continue
                        value = cell.findtext("{*}v") or ""
                        kind = cell.get("t", "n")
                        if kind == "s":
                            value = shared[int(value)] if value.isdecimal() else ""
                        elif kind == "inlineStr":
                            value = "".join(t.text or "" for t in cell.iter("{*}t"))
                        elif kind not in {"n", "str", "d", "b"}:
                            continue
                        if value:
                            size += len(value) + len(key) + 4
                            if size > 500_000:
                                raise PageError("sheet_size")
                            cells.append(f"{key}={_clean(value)}")
                    if cells:
                        lines.append(" | ".join(cells))
    except (KeyError, IndexError, ValueError, TypeError, OverflowError, zipfile.BadZipFile,
            etree.LxmlError, zlib.error, OSError, EOFError):
        raise PageError("invalid_sheet") from None
    if not size:
        raise PageError("empty_sheet")
    return Page(url, "", _blocks(lines))


def extract_page(url: str, mime: str, charset: str, data: bytes) -> Page:
    if mime == "application/pdf":
        page = _pdf(url, data)
    elif mime == "text/plain":
        page = Page(url, "", _blocks(_decode(data, charset).splitlines()))
    elif mime == "text/markdown":
        page = _markdown(url, data, charset)
    elif mime == SHEET:
        page = _spreadsheet(url, data)
    else:
        page = _html(url, data, charset)
    if not page.blocks and not page.links:
        raise PageError("empty")
    return page
