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
from .text import normalize_text, safe_chapter_path
from .xhtml import (
    _detect_foreign_properties,
    sanitize_html_fragment,
    wrap_xhtml_document,
)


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
    updated = 0
    for ch in meta.get("chapters", []):
        ch["title"] = normalize_text(ch["title"], lang=eff_lang, dehyphenate=False)
        ch_path = safe_chapter_path(ch_dir, ch["file"])
        if not ch_path.is_file():
            continue
        raw = ch_path.read_text(encoding="utf-8")
        m = re.search(r"<body[^>]*>(.*)</body>", raw, re.DOTALL | re.IGNORECASE)
        inner = m.group(1) if m else raw
        inner = re.sub(
            r"^\s*<section[^>]*>|</section>\s*$", "", inner.strip(), flags=re.IGNORECASE
        )
        clean_inner = sanitize_html_fragment(
            inner,
            lang=eff_lang,
            strip_page_numbers=strip_page_numbers,
        )
        tmp_path = ch_path.with_name(ch_path.name + ".tmp")
        tmp_path.write_text(
            wrap_xhtml_document(
                ch["title"],
                clean_inner,
                lang=eff_lang,
                epub_type=ch.get("epub_type", "chapter"),
            ),
            encoding="utf-8",
        )
        os.replace(tmp_path, ch_path)
        updated += 1

    link_stats = _resolve_workspace_links(work_dir, [c["file"] for c in meta.get("chapters", [])])
    prior_removed = list(meta.get("removed_links", []))
    merged_removed = [*prior_removed, *link_stats["removed_links"]]
    meta["removed_links"] = merged_removed
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {
        "updated_chapters": updated,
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
