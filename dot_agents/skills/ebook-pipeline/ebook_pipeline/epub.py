"""EPUB 3.3 packaging with nav and nested NCX."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .constants import (
    DC_NS,
    EPUB_NS,
    MEDIA_TYPES,
    NCX_NS,
    OPF_NS,
    TEMPLATE_CSS,
    XHTML_NS,
)
from .extract import _is_cover_only_html
from .text import safe_chapter_path, xml_escape_attr, xml_escape_text
from .xhtml import _detect_foreign_properties, wrap_xhtml_document


def _body_inner(html_text: str) -> str:
    m = re.search(r"<body[^>]*>(.*)</body>", html_text, re.DOTALL | re.IGNORECASE)
    return m.group(1) if m else ""


def _normalize_toc_levels(chapters: list[dict[str, Any]]) -> list[tuple[dict[str, Any], int]]:
    """Clamp TOC levels so jumps never exceed +1 (prevents invalid nested <ol>)."""
    out: list[tuple[dict[str, Any], int]] = []
    prev_lvl = 0
    for ch in chapters:
        raw_lvl = max(1, min(6, int(ch.get("level", 1))))
        clamped = 1 if prev_lvl == 0 else min(raw_lvl, prev_lvl + 1)
        out.append((ch, clamped))
        prev_lvl = clamped
    return out


def _toc_href(entry: dict[str, Any]) -> str:
    return str(entry.get("href") or entry["file"])


def _resolve_toc_entries(
    meta: dict[str, Any],
    resolved_chapters: list[tuple[dict[str, Any], Path]],
) -> list[dict[str, Any]]:
    """Use meta['toc'] (validated against chapter files and IDs) when present, else chapters."""
    raw_toc = meta.get("toc")
    if not raw_toc:
        return list(meta["chapters"])
    ids_by_file: dict[str, set[str]] = {}
    for ch, cp in resolved_chapters:
        ids_by_file[ch["file"]] = set(
            re.findall(r'\bid="([^"]+)"', cp.read_text(encoding="utf-8"))
        )
    valid: list[dict[str, Any]] = []
    for item in raw_toc:
        href = str(item.get("href") or item.get("file") or "").strip()
        title = str(item.get("title") or "").strip()
        if not href or not title:
            continue
        base, _, frag = href.partition("#")
        if base not in ids_by_file:
            continue
        clean_href = f"{base}#{frag}" if (frag and frag in ids_by_file[base]) else base
        valid.append({"title": title, "href": clean_href, "level": int(item.get("level", 1))})
    return valid or list(meta["chapters"])


def _build_nav_list_html(chapters: list[dict[str, Any]]) -> str:
    """Build valid nested <ol> TOC HTML supporting clamped hierarchy."""
    normalized = _normalize_toc_levels(chapters)
    lines: list[str] = ["<ol>"]
    stack_level = 1
    first_item = True
    for ch, lvl in normalized:
        href = f"chapters/{xml_escape_attr(_toc_href(ch))}"
        lbl = xml_escape_text(ch["title"])
        if first_item:
            lines.append(f'  <li><a href="{href}">{lbl}</a>')
            stack_level = 1
            first_item = False
            continue
        if lvl > stack_level:
            lines.append("  <ol>")
            lines.append(f'    <li><a href="{href}">{lbl}</a>')
            stack_level = lvl
        elif lvl < stack_level:
            lines.append("  </li>")
            for _ in range(stack_level - lvl):
                lines.append("  </ol></li>")
            lines.append(f'  <li><a href="{href}">{lbl}</a>')
            stack_level = lvl
        else:
            lines.append("  </li>")
            lines.append(f'  <li><a href="{href}">{lbl}</a>')
    if not first_item:
        lines.append("  </li>")
        for _ in range(stack_level - 1):
            lines.append("  </ol></li>")
    lines.append("</ol>")
    return "\n".join(lines)


def _build_ncx_xml(meta: dict[str, Any], toc_entries: list[dict[str, Any]] | None = None) -> str:
    """Build hierarchical toc.ncx matching the clamped TOC hierarchy and real depth."""
    uid = xml_escape_attr(meta["identifier"])
    title = xml_escape_text(meta["title"])
    normalized = _normalize_toc_levels(
        toc_entries if toc_entries is not None else meta["chapters"]
    )
    max_depth = max((lvl for _, lvl in normalized), default=1)

    lines: list[str] = []
    open_stack: list[int] = []
    play_order_by_src: dict[str, int] = {}
    next_play_order = 1
    for idx, (ch, lvl) in enumerate(normalized, start=1):
        while open_stack and open_stack[-1] >= lvl:
            closed_lvl = open_stack.pop()
            lines.append("  " * (closed_lvl + 1) + "</navPoint>")
        indent = "  " * (lvl + 1)
        lbl = xml_escape_text(ch["title"])
        src = xml_escape_attr(f"chapters/{_toc_href(ch)}")
        play_order = play_order_by_src.get(src)
        if play_order is None:
            play_order = next_play_order
            play_order_by_src[src] = play_order
            next_play_order += 1
        lines.append(f'{indent}<navPoint id="np-{idx}" playOrder="{play_order}">')
        lines.append(f"{indent}  <navLabel><text>{lbl}</text></navLabel>")
        lines.append(f'{indent}  <content src="{src}" />')
        open_stack.append(lvl)
    while open_stack:
        closed_lvl = open_stack.pop()
        lines.append("  " * (closed_lvl + 1) + "</navPoint>")

    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<ncx xmlns="{NCX_NS}" version="2005-1">\n'
        "  <head>\n"
        f'    <meta name="dtb:uid" content="{uid}" />\n'
        f'    <meta name="dtb:depth" content="{max_depth}" />\n'
        '    <meta name="dtb:totalPageCount" content="0" />\n'
        '    <meta name="dtb:maxPageNumber" content="0" />\n'
        "  </head>\n"
        f"  <docTitle><text>{title}</text></docTitle>\n"
        "  <navMap>\n" + "\n".join(lines) + "\n  </navMap>\n"
        "</ncx>\n"
    )


def build_epub(work_dir: Path, out_epub: Path) -> Path:
    """Atomically package a workspace into a strict universal EPUB 3.3 + nested NCX archive."""
    meta = json.loads((work_dir / "book.json").read_text(encoding="utf-8"))
    title = meta["title"]
    author = meta.get("author", "Unknown")
    lang = meta.get("language", "ro")
    uid = meta.get("identifier") or f"urn:uuid:{uuid.uuid4()}"
    meta["identifier"] = uid
    chapters: list[dict[str, Any]] = meta["chapters"]
    if not chapters:
        raise ValueError("Cannot build EPUB with zero chapters.")

    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ch_dir = work_dir / "chapters"
    img_dir = work_dir / "images"
    css_path = work_dir / "styles" / "universal.css"
    if not css_path.is_file():
        css_path = TEMPLATE_CSS

    # Validate every chapter path before writing anything.
    resolved_chapters: list[tuple[dict[str, Any], Path]] = []
    for ch in chapters:
        cp = safe_chapter_path(ch_dir, ch["file"])
        if not cp.is_file():
            raise FileNotFoundError(f"Missing chapter file: {cp}")
        resolved_chapters.append((ch, cp))

    cover_name = meta.get("cover")
    has_cover = bool(cover_name and (img_dir / cover_name).is_file())
    cover_xhtml_name = "cover.xhtml"

    # Detect existing cover page by filename or body content (not <title>).
    already_has_cover_page = any(
        ch["file"] == cover_xhtml_name
        or ch.get("epub_type") == "cover"
        or (
            has_cover
            and _is_cover_only_html(_body_inner(cp.read_text(encoding="utf-8")), cover_name)
        )
        for ch, cp in resolved_chapters
    )
    include_cover_page = has_cover and not already_has_cover_page

    manifest_items: list[str] = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav" />',
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml" />',
        '    <item id="css" href="styles/universal.css" media-type="text/css" />',
    ]
    spine_items: list[str] = []

    if include_cover_page:
        manifest_items.append(
            f'    <item id="cover-page" href="chapters/{cover_xhtml_name}" '
            'media-type="application/xhtml+xml" />'
        )
        spine_items.append('    <itemref idref="cover-page" />')

    for idx, (ch, cp) in enumerate(resolved_chapters, start=1):
        cid = f"ch{idx:03d}"
        props_list = _detect_foreign_properties(cp.read_text(encoding="utf-8"))
        ch_props = f' properties="{" ".join(props_list)}"' if props_list else ""
        manifest_items.append(
            f'    <item id="{cid}" href="chapters/{xml_escape_attr(ch["file"])}" '
            f'media-type="application/xhtml+xml"{ch_props} />'
        )
        spine_items.append(f'    <itemref idref="{cid}" />')

    cover_item_id: str | None = None
    if img_dir.exists():
        for idx, img in enumerate(sorted(img_dir.iterdir()), start=1):
            if not img.is_file():
                continue
            mtype = MEDIA_TYPES.get(
                img.suffix.lower(),
                mimetypes.guess_type(img.name)[0] or "application/octet-stream",
            )
            iid = f"img{idx:03d}"
            props = ""
            if has_cover and img.name == cover_name:
                props = ' properties="cover-image"'
                cover_item_id = iid
            manifest_items.append(
                f'    <item id="{iid}" href="images/{xml_escape_attr(img.name)}" '
                f'media-type="{xml_escape_attr(mtype)}"{props} />'
            )

    cover_meta = f'    <meta name="cover" content="{cover_item_id}" />\n' if cover_item_id else ""
    creators = [c.strip() for c in str(author).split(";") if c.strip()] or ["Unknown"]
    creators_xml = "\n".join(
        f"    <dc:creator>{xml_escape_text(c)}</dc:creator>" for c in creators
    )
    opf_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<package xmlns="{OPF_NS}" version="3.0" unique-identifier="bookid" '
        f'xml:lang="{xml_escape_attr(lang)}">\n'
        f'  <metadata xmlns:dc="{DC_NS}">\n'
        f'    <dc:identifier id="bookid">{xml_escape_text(uid)}</dc:identifier>\n'
        f"    <dc:title>{xml_escape_text(title)}</dc:title>\n"
        f"{creators_xml}\n"
        f"    <dc:language>{xml_escape_text(lang)}</dc:language>\n"
        f'    <meta property="dcterms:modified">{modified}</meta>\n'
        f"{cover_meta}"
        "  </metadata>\n"
        "  <manifest>\n" + "\n".join(manifest_items) + "\n  </manifest>\n"
        '  <spine toc="ncx">\n' + "\n".join(spine_items) + "\n  </spine>\n"
        "</package>\n"
    )

    # Choose first actual narrative chapter/part for bodymatter landmark (skip cover/titlepage).
    body_ch = next(
        (
            ch
            for ch in chapters
            if ch.get("epub_type") in ("chapter", "part")
            and not re.match(r"^(cover|pagina de titlu|title page)$", ch["title"], re.IGNORECASE)
        ),
        chapters[0],
    )
    first_ch_href = f"chapters/{xml_escape_attr(body_ch['file'])}"
    toc_label = "Cuprins" if lang.lower().startswith("ro") else "Table of Contents"
    start_label = "Începutul lecturii" if lang.lower().startswith("ro") else "Start of Content"
    toc_entries = _resolve_toc_entries(meta, resolved_chapters)
    nav_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        f'<html xmlns="{XHTML_NS}" xmlns:epub="{EPUB_NS}" '
        f'xml:lang="{xml_escape_attr(lang)}" lang="{xml_escape_attr(lang)}">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        f"  <title>{xml_escape_text(toc_label)}</title>\n"
        '  <link rel="stylesheet" type="text/css" href="styles/universal.css" />\n'
        "</head>\n"
        "<body>\n"
        f'<nav epub:type="toc" id="toc">\n'
        f"  <h1>{xml_escape_text(toc_label)}</h1>\n"
        f"{_build_nav_list_html(toc_entries)}\n"
        "</nav>\n"
        '<nav epub:type="landmarks" id="landmarks" hidden="hidden">\n'
        "  <ol>\n"
        f'    <li><a epub:type="bodymatter" href="{first_ch_href}">'
        f"{xml_escape_text(start_label)}</a></li>\n"
        "  </ol>\n"
        "</nav>\n"
        "</body>\n"
        "</html>\n"
    )

    ncx_xml = _build_ncx_xml(meta, toc_entries=toc_entries)
    container_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml" />\n'
        "  </rootfiles>\n"
        "</container>\n"
    )

    # Atomic build: write to sibling temp file, verify ZIP integrity, then os.replace.
    out_epub.parent.mkdir(parents=True, exist_ok=True)
    # Plain open() honours the umask, unlike mkstemp's 0600. Nix-store files have 1970 mtimes,
    # which ZIP cannot store, so pre-1980 times are clamped rather than raising.
    tmp_epub = out_epub.with_name(f".{out_epub.stem}.{uuid.uuid4().hex}.epub.tmp")
    try:
        with zipfile.ZipFile(tmp_epub, "w", strict_timestamps=False) as zf:
            zi = zipfile.ZipInfo("mimetype")
            zi.compress_type = zipfile.ZIP_STORED
            zf.writestr(zi, b"application/epub+zip")

            zf.writestr(
                "META-INF/container.xml", container_xml.encode("utf-8"), zipfile.ZIP_DEFLATED
            )
            zf.writestr("OEBPS/content.opf", opf_xml.encode("utf-8"), zipfile.ZIP_DEFLATED)
            zf.writestr("OEBPS/nav.xhtml", nav_xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED)
            zf.writestr("OEBPS/toc.ncx", ncx_xml.encode("utf-8"), zipfile.ZIP_DEFLATED)
            zf.write(css_path, "OEBPS/styles/universal.css", compress_type=zipfile.ZIP_DEFLATED)

            if include_cover_page and cover_name:
                cover_body = (
                    '<div class="cover-page">'
                    f'<img src="../images/{xml_escape_attr(cover_name)}" '
                    f'alt="{xml_escape_attr(title)}" />'
                    "</div>"
                )
                cover_html = wrap_xhtml_document(title, cover_body, lang=lang, epub_type="cover")
                zf.writestr(
                    f"OEBPS/chapters/{cover_xhtml_name}",
                    cover_html.encode("utf-8"),
                    zipfile.ZIP_DEFLATED,
                )

            for ch, ch_file in resolved_chapters:
                zf.write(
                    ch_file, f"OEBPS/chapters/{ch['file']}", compress_type=zipfile.ZIP_DEFLATED
                )

            if img_dir.exists():
                for img in sorted(img_dir.iterdir()):
                    if img.is_file():
                        zf.write(
                            img, f"OEBPS/images/{img.name}", compress_type=zipfile.ZIP_DEFLATED
                        )

        with zipfile.ZipFile(tmp_epub) as zf:
            bad = zf.testzip()
            if bad is not None:
                raise RuntimeError(f"Corrupt ZIP entry detected: {bad}")
        os.replace(tmp_epub, out_epub)
    except Exception:
        tmp_epub.unlink(missing_ok=True)
        raise

    return out_epub
