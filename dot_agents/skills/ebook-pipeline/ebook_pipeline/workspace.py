"""Workspace normalization and QA audit."""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path
from typing import Any

from .constants import DEFAULT_PROPER_NOUN_ALLOWLIST
from .extract import _resolve_workspace_links
from .inspection import _inspect_pdf
from .text import (
    build_word_freq,
    clean_palmdoc_null_leaks,
    dehyphenate_inline_text,
    dehyphenate_spaced_inline,
    inline_hyphen_density,
    normalize_text,
    safe_chapter_path,
)
from .xhtml import (
    _detect_foreign_properties,
    _require_bs4,
    _serialize_xhtml_tag,
    sanitize_html_fragment,
    wrap_xhtml_document,
)

_MID_SENT_END_RE = re.compile(r"[a-zăâîșț,;]$")
_MID_SENT_START_RE = re.compile(r"^[a-zăâîșț]")
_CONT_START_RE = re.compile(r"^[a-zăâîșț(]")
_SPECIAL_P_CLASSES = frozenset({"center", "right", "verse-line", "scene-break"})
_CHAPTER_HEAD_RE = re.compile(
    r"^(?:(?:PARTEA|Partea|CAPITOLUL|Capitolul)\s+(?:al\s+)?(?:[IVXLCDM]+|\d+|ÎNTÂI|A\s+\w+)(?:-[a-z]+)?\.?|\d+\.\s+[A-ZĂÂÎȘȚ])"
)


def _extract_section_inner(raw: str) -> str:
    m = re.search(r"<body[^>]*>(.*)</body>", raw, re.DOTALL | re.IGNORECASE)
    inner = m.group(1) if m else raw
    return re.sub(r"^\s*<section[^>]*>|</section>\s*$", "", inner.strip(), flags=re.IGNORECASE)


def _write_chapter_atomic(
    ch_path: Path, title: str, inner: str, lang: str, epub_type: str
) -> None:
    tmp_path = ch_path.with_name(ch_path.name + ".tmp")
    tmp_path.write_text(
        wrap_xhtml_document(title, inner, lang=lang, epub_type=epub_type),
        encoding="utf-8",
    )
    os.replace(tmp_path, ch_path)


def _plain_body_text(inner: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", inner))


def _is_plain_prose_p(tag: Any) -> bool:
    if getattr(tag, "name", None) != "p":
        return False
    classes = set(tag.get("class") or [])
    if classes & _SPECIAL_P_CLASSES:
        return False
    if tag.find(["img", "svg", "math"]):
        return False
    return bool(tag.get_text(" ", strip=True))


def _transform_chapter_text_nodes(
    inner: str, word_freq: Any, do_palmdoc: bool, do_dehyph: bool, do_spaced_hyph: bool = False
) -> str:
    from bs4 import NavigableString, Tag

    BeautifulSoup = _require_bs4()
    soup = BeautifulSoup(f"<div>{inner}</div>", "lxml")
    container = soup.div
    foreign: set[int] = set()
    for f_el in container.find_all(["svg", "math"]):
        for desc in [f_el, *f_el.descendants]:
            if isinstance(desc, Tag):
                foreign.add(id(desc))
    changed = False
    for node in list(container.descendants):
        if isinstance(node, NavigableString):
            parent = node.parent
            if parent and id(parent) in foreign:
                continue
            val = str(node)
            updated = val
            if do_palmdoc:
                updated = clean_palmdoc_null_leaks(updated, word_freq)
            if do_dehyph:
                updated = dehyphenate_inline_text(updated, word_freq)
            if do_spaced_hyph:
                updated = dehyphenate_spaced_inline(updated, word_freq)
            if updated != val:
                node.replace_with(updated)
                changed = True
    if not changed:
        return inner
    return "\n".join(_serialize_xhtml_tag(c) for c in container.contents if isinstance(c, Tag))


def _broken_para_ratio(inners: list[str]) -> float:
    BeautifulSoup = _require_bs4()
    total = 0
    broken = 0
    for inner in inners:
        soup = BeautifulSoup(f"<div>{inner}</div>", "lxml")
        for p in soup.div.find_all("p", recursive=False):
            if not _is_plain_prose_p(p):
                continue
            txt = p.get_text(" ", strip=True)
            if len(txt.split()) < 2:
                continue
            total += 1
            if _MID_SENT_END_RE.search(txt):
                broken += 1
    return (broken / total) if total >= 20 else 0.0


def _join_broken_paragraphs(inner: str) -> str:
    from bs4 import Tag

    BeautifulSoup = _require_bs4()
    soup = BeautifulSoup(f"<div>{inner}</div>", "lxml")
    container = soup.div
    children = [c for c in container.contents if isinstance(c, Tag)]
    changed = False
    i = 0
    while i < len(children) - 1:
        cur = children[i]
        nxt = children[i + 1]
        if _is_plain_prose_p(cur) and _is_plain_prose_p(nxt):
            t1 = cur.get_text(" ", strip=True)
            t2 = nxt.get_text(" ", strip=True)
            if _MID_SENT_END_RE.search(t1) and _MID_SENT_START_RE.match(t2):
                cur.append(" ")
                if nxt.get("id"):
                    anchor = soup.new_tag("span", id=str(nxt["id"]))
                    cur.append(anchor)
                for child in list(nxt.contents):
                    cur.append(child.extract())
                nxt.decompose()
                children.pop(i + 1)
                changed = True
                continue
        i += 1
    if not changed:
        return inner
    return "\n".join(_serialize_xhtml_tag(c) for c in children)


def _is_image_only_inner(inner: str) -> bool:
    plain = _plain_body_text(inner).strip()
    return not plain and "<img" in inner


def _heal_mid_sentence_splits(
    chapters: list[dict[str, Any]], inners: list[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Pull orphaned lowercase sentence tails back onto the preceding chapter's final <p>."""
    from bs4 import Tag

    BeautifulSoup = _require_bs4()
    i = 0
    while i < len(inners) - 1:
        j = i + 1
        if _is_image_only_inner(inners[j]) and i + 2 < len(inners):
            j = i + 2
        if _is_image_only_inner(inners[i]) or _is_image_only_inner(inners[j]):
            i += 1
            continue
        s1 = BeautifulSoup(f"<div>{inners[i]}</div>", "lxml")
        s2 = BeautifulSoup(f"<div>{inners[j]}</div>", "lxml")
        c1 = [c for c in s1.div.contents if isinstance(c, Tag)]
        c2 = [c for c in s2.div.contents if isinstance(c, Tag)]
        if not c1 or not c2 or not _is_plain_prose_p(c1[-1]) or not _is_plain_prose_p(c2[0]):
            i += 1
            continue
        t1 = c1[-1].get_text(" ", strip=True)
        t2 = c2[0].get_text(" ", strip=True)
        if _MID_SENT_END_RE.search(t1) and _CONT_START_RE.match(t2):
            c1[-1].append(" ")
            if c2[0].get("id"):
                c1[-1].append(s1.new_tag("span", id=str(c2[0]["id"])))
            # Move serialized children across BeautifulSoup trees cleanly.
            frag_soup = BeautifulSoup(
                f"<div>{''.join(str(x) for x in c2[0].contents)}</div>", "lxml"
            )
            for child in list(frag_soup.div.contents):
                c1[-1].append(child.extract())
            c2[0].decompose()
            c2.pop(0)
            inners[i] = "\n".join(_serialize_xhtml_tag(c) for c in c1)
            if c2:
                inners[j] = "\n".join(_serialize_xhtml_tag(c) for c in c2)
                i += 1
            else:
                inners.pop(j)
                chapters.pop(j)
            continue
        i += 1
    return chapters, inners


def _split_single_chapter_on_headings(
    chapters: list[dict[str, Any]], inners: list[str]
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]] | None]:
    """Split a single giant (>=15k words) chapter on explicit numbered/Capitolul headings."""
    from bs4 import Tag

    if len(chapters) != 1:
        return chapters, inners, None
    if len(_plain_body_text(inners[0]).split()) < 15_000:
        return chapters, inners, None

    BeautifulSoup = _require_bs4()
    soup = BeautifulSoup(f"<div>{inners[0]}</div>", "lxml")
    children = [c for c in soup.div.contents if isinstance(c, Tag)]
    split_indices: list[tuple[int, str]] = []
    for idx, el in enumerate(children):
        if el.name not in ("p", "h1", "h2", "h3"):
            continue
        txt = el.get_text(" ", strip=True)
        if 3 <= len(txt) <= 95 and _CHAPTER_HEAD_RE.match(txt):
            split_indices.append((idx, txt))
    if len(split_indices) < 4:
        return chapters, inners, None

    new_chapters: list[dict[str, Any]] = []
    new_inners: list[str] = []
    new_toc: list[dict[str, Any]] = []
    first_idx = split_indices[0][0]
    if first_idx > 0:
        front_nodes = children[:first_idx]
        if any(n.get_text(" ", strip=True) or n.find("img") for n in front_nodes):
            fname = "ch001.xhtml"
            new_chapters.append(
                {
                    "file": fname,
                    "title": chapters[0]["title"],
                    "level": 1,
                    "epub_type": "frontmatter",
                }
            )
            new_inners.append("\n".join(_serialize_xhtml_tag(n) for n in front_nodes))
            new_toc.append({"title": chapters[0]["title"], "href": fname, "level": 1})

    for si, (start, heading) in enumerate(split_indices):
        end = split_indices[si + 1][0] if si + 1 < len(split_indices) else len(children)
        sec_nodes = children[start:end]
        if sec_nodes and sec_nodes[0].name == "p":
            sec_nodes[0].name = "h2"
            sec_nodes[0].attrs.pop("class", None)
        fname = f"ch{len(new_chapters) + 1:03d}.xhtml"
        new_chapters.append({"file": fname, "title": heading, "level": 1, "epub_type": "chapter"})
        new_inners.append("\n".join(_serialize_xhtml_tag(n) for n in sec_nodes))
        new_toc.append({"title": heading, "href": fname, "level": 1})

    return new_chapters, new_inners, new_toc


def _populate_stub_toc(
    chapters: list[dict[str, Any]], inners: list[str]
) -> tuple[list[str], list[dict[str, Any]]]:
    """Build a heading-based TOC when an EPUB has a stub TOC (<=2 entries) on a full book."""
    from bs4 import Tag

    BeautifulSoup = _require_bs4()
    toc: list[dict[str, Any]] = []
    updated_inners = list(inners)
    hid = 0
    for idx, (ch, inner) in enumerate(zip(chapters, inners)):
        soup = BeautifulSoup(f"<div>{inner}</div>", "lxml")
        children = [c for c in soup.div.contents if isinstance(c, Tag)]
        changed = False
        for el in children:
            if el.name not in ("p", "h1", "h2", "h3"):
                continue
            txt = el.get_text(" ", strip=True)
            if 3 <= len(txt) <= 90 and _CHAPTER_HEAD_RE.match(txt):
                hid += 1
                anchor = str(el.get("id") or f"sec_{hid}")
                if not el.get("id"):
                    el["id"] = anchor
                    changed = True
                lvl = 1 if txt.upper().startswith("PARTEA") else 2
                toc.append({"title": txt, "href": f"{ch['file']}#{anchor}", "level": lvl})
        if changed:
            updated_inners[idx] = "\n".join(_serialize_xhtml_tag(c) for c in children)
    return updated_inners, toc


def _sync_toc_hrefs(
    toc: list[dict[str, Any]], ch_dir: Path, chapter_files: list[str]
) -> list[dict[str, Any]]:
    """Keep meta['toc'] hrefs aligned after splits or merges move anchors across chapters."""
    valid_set = set(chapter_files)
    file_ids: dict[str, set[str]] = {}
    id_owners: dict[str, list[str]] = {}
    for fname in chapter_files:
        p = safe_chapter_path(ch_dir, fname)
        if not p.is_file():
            continue
        ids = set(re.findall(r'\bid="([^"]+)"', p.read_text(encoding="utf-8")))
        file_ids[fname] = ids
        for cid in ids:
            id_owners.setdefault(cid, []).append(fname)

    synced: list[dict[str, Any]] = []
    for entry in toc:
        href = str(entry.get("href") or "").strip()
        if not href:
            continue
        target, _, frag = href.partition("#")
        tname = Path(target).name
        if frag:
            if tname in valid_set and frag in file_ids.get(tname, set()):
                synced.append(entry)
                continue
            owners = id_owners.get(frag, [])
            if len(owners) == 1:
                synced.append({**entry, "href": f"{owners[0]}#{frag}"})
                continue
            if tname in valid_set:
                synced.append({**entry, "href": tname})
        elif tname in valid_set:
            synced.append(entry)
    return synced


def normalize_workspace(
    work_dir: Path,
    lang: str | None = None,
    strip_page_numbers: bool = False,
) -> dict[str, Any]:
    """Normalize all chapter XHTML files in a workspace in place."""
    meta_path = work_dir / "book.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    eff_lang = lang or meta.get("language", "ro")
    meta["language"] = eff_lang
    meta["title"] = normalize_text(meta["title"], lang=eff_lang, dehyphenate=False)
    for entry in meta.get("toc", []):
        if entry.get("title"):
            entry["title"] = normalize_text(entry["title"], lang=eff_lang, dehyphenate=False)

    ch_dir = work_dir / "chapters"
    chapters: list[dict[str, Any]] = []
    inners: list[str] = []
    for ch in meta.get("chapters", []):
        ch["title"] = normalize_text(ch["title"], lang=eff_lang, dehyphenate=False)
        ch_path = safe_chapter_path(ch_dir, ch["file"])
        if not ch_path.is_file():
            continue
        inner = _extract_section_inner(ch_path.read_text(encoding="utf-8"))
        clean_inner = sanitize_html_fragment(
            inner,
            lang=eff_lang,
            strip_page_numbers=strip_page_numbers,
        )
        chapters.append(ch)
        inners.append(clean_inner)

    try:
        _require_bs4()
        has_bs4 = True
    except RuntimeError:
        has_bs4 = False

    if has_bs4:
        # Corpus-level prose cleanup: PalmDOC &#0; leaks, PDF inline hyphens, and spaced OCR hyphens.
        plain_texts = [_plain_body_text(x) for x in inners]
        word_freq = build_word_freq(plain_texts)
        do_palmdoc = any("&#0;" in t or 'height="0pt"' in t for t in plain_texts)
        do_dehyph = inline_hyphen_density(plain_texts, word_freq) >= 5.0
        do_spaced_hyph = any("- " in t for t in plain_texts)
        if do_palmdoc or do_dehyph or do_spaced_hyph:
            inners = [
                _transform_chapter_text_nodes(x, word_freq, do_palmdoc, do_dehyph, do_spaced_hyph)
                for x in inners
            ]

        # Join broken mid-sentence paragraphs when a PDF conversion shattered >=10% of lines.
        if _broken_para_ratio(inners) >= 0.10:
            inners = [_join_broken_paragraphs(x) for x in inners]

        # Heal mid-sentence chapter splits (including illustration-spliced splits).
        chapters, inners = _heal_mid_sentence_splits(chapters, inners)

    # Drop trailing Calibre "Document Outline" stub chapter if present.
    if (
        chapters
        and len(_plain_body_text(inners[-1]).split()) <= 15
        and "document outline" in _plain_body_text(inners[-1]).lower()
    ):
        chapters.pop()
        inners.pop()

    if has_bs4:
        # Split a single giant chapter (>=15k words) on explicit chapter headings.
        chapters, inners, split_toc = _split_single_chapter_on_headings(chapters, inners)
        if split_toc:
            meta["toc"] = split_toc

        # Populate heading-based TOC if the book has a stub TOC (<=2 entries) and >=15k words.
        total_words = sum(len(_plain_body_text(x).split()) for x in inners)
        if len(meta.get("toc", [])) <= 2 and total_words >= 15_000:
            inners, built_toc = _populate_stub_toc(chapters, inners)
            if len(built_toc) >= 4:
                meta["toc"] = built_toc

    # Write updated chapters and remove any dropped chapter files.
    keep_files = {ch["file"] for ch in chapters}
    for old_f in list(ch_dir.glob("*.xhtml")):
        if old_f.name not in keep_files:
            old_f.unlink(missing_ok=True)
    for ch, inner in zip(chapters, inners):
        _write_chapter_atomic(
            safe_chapter_path(ch_dir, ch["file"]),
            ch["title"],
            inner,
            eff_lang,
            ch.get("epub_type", "chapter"),
        )
    meta["chapters"] = chapters

    chapter_files = [c["file"] for c in chapters]
    link_stats = _resolve_workspace_links(work_dir, chapter_files)
    if meta.get("toc"):
        meta["toc"] = _sync_toc_hrefs(meta["toc"], ch_dir, chapter_files)
    prior_removed = list(meta.get("removed_links", []))
    merged_removed = [*prior_removed, *link_stats["removed_links"]]
    meta["removed_links"] = merged_removed
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {
        "updated_chapters": len(chapters),
        "language": eff_lang,
        "unwrapped_links": link_stats["unwrapped_links"],
        "removed_links": merged_removed,
    }


def audit_workspace(
    work_dir: Path,
    allowlist_path: Path | None = None,
    pdf_path: Path | None = None,
) -> dict[str, Any]:
    """Run automated QA checks and emit qa_report.json for targeted vision review."""
    meta = json.loads((work_dir / "book.json").read_text(encoding="utf-8"))
    lang = meta.get("language", "ro")
    ch_dir = work_dir / "chapters"
    img_dir = work_dir / "images"

    allowlist = set(DEFAULT_PROPER_NOUN_ALLOWLIST)
    if allowlist_path and allowlist_path.is_file():
        for line in allowlist_path.read_text(encoding="utf-8").splitlines():
            w = line.strip().lower()
            if w and not w.startswith("#"):
                allowlist.add(w)

    chapter_files = [c["file"] for c in meta.get("chapters", [])]
    valid_files = set(chapter_files)
    valid_images = (
        {p.name for p in img_dir.iterdir() if p.is_file()} if img_dir.exists() else set()
    )

    # Pre-collect valid IDs per chapter to validate both cross-file and same-file #fragments.
    file_ids: dict[str, set[str]] = {}
    for fname in chapter_files:
        p = safe_chapter_path(ch_dir, fname)
        if p.is_file():
            file_ids[fname] = set(re.findall(r'\bid="([^"]+)"', p.read_text(encoding="utf-8")))

    cedilla_count = 0
    total_words = 0
    final_internal_links = 0
    oversized: list[dict[str, Any]] = []
    empty_chapters: list[str] = []
    missing_images: list[dict[str, str]] = []
    broken_links: list[dict[str, str]] = []
    suspect_tokens: list[dict[str, Any]] = []

    suspect_re = re.compile(
        r"(?:(?<=\s)[\\:;][a-zăâîșț]{3,}\b|"
        r"\b(?=[A-Za-zĂÂÎȘȚăâîșț0-9\u00c0-\u024f{}|]*[A-Za-zĂÂÎȘȚăâîșț])"
        r"(?:[A-Za-zĂÂÎȘȚăâîșț]*[0-9|{}][A-Za-zĂÂÎȘȚăâîșț]+|"
        r"[A-Za-zĂÂÎȘȚăâîșț]*[ìòùñøçÿ~^][A-Za-zĂÂÎȘȚăâîșț]*)\b)",
        re.IGNORECASE,
    )

    for ch in meta.get("chapters", []):
        p = safe_chapter_path(ch_dir, ch["file"])
        if not p.is_file():
            empty_chapters.append(ch["file"])
            continue
        raw = p.read_text(encoding="utf-8")
        size_bytes = len(raw.encode("utf-8"))
        if size_bytes > 250_000:
            oversized.append({"file": ch["file"], "bytes": size_bytes})

        for src in re.findall(r'<img[^>]+src="([^"]+)"', raw):
            if Path(src).name not in valid_images:
                missing_images.append({"file": ch["file"], "src": src})

        for href_raw in re.findall(r'<a\b[^>]*\bhref="([^"]+)"', raw, re.IGNORECASE):
            href = html.unescape(href_raw).strip()
            if href.startswith(("http://", "https://", "mailto:")):
                continue
            final_internal_links += 1
            if href.startswith("#"):
                frag = href[1:]
                if frag not in file_ids.get(ch["file"], set()):
                    broken_links.append({"file": ch["file"], "href": href})
            else:
                target_file, _, frag = href.partition("#")
                target_name = Path(target_file).name
                if (
                    target_name not in valid_files
                    or frag
                    and frag not in file_ids.get(target_name, set())
                ):
                    broken_links.append({"file": ch["file"], "href": href})

        body_m = re.search(r"<body[^>]*>(.*)</body>", raw, re.DOTALL | re.IGNORECASE)
        plain = html.unescape(re.sub(r"<[^>]+>", " ", body_m.group(1) if body_m else raw))
        words = plain.split()
        total_words += len(words)
        if not words and "<img" not in raw and not _detect_foreign_properties(raw):
            empty_chapters.append(ch["file"])
        if lang.startswith("ro"):
            cedilla_count += len(re.findall(r"[şţŞŢ]", plain))

        hits: list[str] = []
        for m in suspect_re.finditer(plain):
            tok = m.group(0)
            if tok.lower() in allowlist:
                continue
            if re.fullmatch(r"\d+(?:st|nd|rd|th|a|ea|lea)", tok, re.IGNORECASE):
                continue
            hits.append(tok)
        if hits:
            suspect_tokens.append(
                {
                    "file": ch["file"],
                    "title": ch["title"],
                    "count": len(hits),
                    "samples": sorted(set(hits))[:15],
                }
            )

    source_words = int(meta.get("source_words") or 0)
    parity = round(total_words / source_words, 4) if source_words > 0 else 0.0
    src_links = int(meta.get("source_internal_links") or 0)
    lost_links = max(0, src_links - final_internal_links)

    report: dict[str, Any] = {
        "title": meta.get("title"),
        "author": meta.get("author"),
        "language": lang,
        "chapters": len(meta.get("chapters", [])),
        "total_words": total_words,
        "source_words": source_words,
        "word_parity_ratio": parity,
        "source_internal_links": src_links,
        "final_internal_links": final_internal_links,
        "lost_internal_links": lost_links,
        "cedilla_count": cedilla_count,
        "oversized_chapters": oversized,
        "empty_chapters": empty_chapters,
        "missing_images": missing_images,
        "unresolved_source_images": meta.get("unresolved_images", []),
        "broken_links": broken_links,
        "removed_links": meta.get("removed_links", []),
        "suspect_ocr_chapters": suspect_tokens,
    }
    if pdf_path and pdf_path.is_file():
        report["pdf_info"] = _inspect_pdf(pdf_path)

    (work_dir / "qa_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return report
