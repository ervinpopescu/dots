"""Extraction of sources into a diffable XHTML5 workspace."""

from __future__ import annotations

import hashlib
import html
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from typing import Any
from urllib.parse import unquote

from .constants import MEDIA_TYPES, SVG_NS, TEMPLATE_CSS
from .text import (
    _build_document_id_map,
    dehyphenate_linebreaks,
    normalize_text,
    safe_chapter_path,
    sanitize_id,
    sha256_file,
    xml_escape_attr,
    xml_escape_text,
)
from .xhtml import (
    _count_internal_links,
    _count_raw_words,
    _detect_foreign_properties,
    _parse_css_class_styles,
    _require_bs4,
    _serialize_xhtml_tag,
    sanitize_html_fragment,
    split_large_xhtml_blocks,
    wrap_xhtml_document,
)


def extract_source(
    source: Path,
    out_dir: Path,
    lang: str = "ro",
    title: str | None = None,
    author: str | None = None,
    cover: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Extract an EPUB, DOCX, RTF, DOC, or PDF source into a diffable workspace atomically."""
    if not source.is_file():
        raise FileNotFoundError(f"Source file not found: {source}")
    if source.resolve().is_relative_to(out_dir.resolve()):
        raise ValueError(f"Output directory {out_dir} must not contain source file {source}.")
    if out_dir.exists() and any(out_dir.iterdir()):
        if not force:
            raise FileExistsError(
                f"Workspace {out_dir} is non-empty; pass --force to replace it."
            )
        # --force removes the whole directory, so only a previous workspace may be replaced.
        if not (out_dir / "book.json").is_file():
            raise FileExistsError(f"Refusing to replace {out_dir}: it has no book.json.")

    out_dir.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{out_dir.name}.stage.", dir=str(out_dir.parent)))
    try:
        for sub in ("chapters", "images", "styles"):
            (stage / sub).mkdir(parents=True, exist_ok=True)
        # copyfile, not copy2: Nix-store templates carry 1970 mtimes and read-only modes.
        shutil.copyfile(TEMPLATE_CSS, stage / "styles/universal.css")

        ext = source.suffix.lower()
        if ext == ".epub":
            meta = _extract_from_epub(source, stage, lang=lang)
        elif ext == ".docx":
            meta = _extract_from_docx(source, stage, lang=lang)
        elif ext in (".rtf", ".doc"):
            meta = _extract_from_rtf_or_doc(source, stage, lang=lang)
        elif ext == ".pdf":
            meta = _extract_from_pdf(source, stage, lang=lang)
        else:
            raise ValueError(f"Unsupported source extension: {ext}")

        if title:
            meta["title"] = title
        if author:
            meta["author"] = author
        if cover is not None and cover.is_file():
            cover_ext = cover.suffix.lower()
            if cover_ext in MEDIA_TYPES:
                safe_cov = _unique_img_name(f"cover{cover_ext}", stage / "images")
                shutil.copyfile(cover, stage / "images" / safe_cov)
                meta["cover"] = safe_cov
        meta["language"] = lang
        meta["source_file"] = str(source)
        meta["source_sha256"] = sha256_file(source)
        meta.setdefault("identifier", f"urn:uuid:{uuid.uuid4()}")

        (stage / "book.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        # Swap staged workspace into out_dir only after full extraction succeeds.
        if out_dir.exists():
            backup = Path(
                tempfile.mkdtemp(prefix=f".{out_dir.name}.old.", dir=str(out_dir.parent))
            )
            backup.rmdir()
            out_dir.rename(backup)
            try:
                stage.rename(out_dir)
            except Exception:
                backup.rename(out_dir)
                raise
            shutil.rmtree(backup, ignore_errors=True)
        else:
            stage.rename(out_dir)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return meta


def _resolve_zip_path(base_dir: str, raw_href: str, names: set[str] | None = None) -> str:
    """Resolve an EPUB relative href against base_dir, unquoting percent-encoded paths."""
    raw_clean = raw_href.strip()
    decoded = unquote(raw_clean)
    cand_decoded = os.path.normpath(os.path.join(base_dir, decoded))
    if names is not None and cand_decoded not in names and decoded != raw_clean:
        cand_raw = os.path.normpath(os.path.join(base_dir, raw_clean))
        if cand_raw in names:
            return cand_raw
    return cand_decoded


def _find_opf_path(z: zipfile.ZipFile) -> str:
    """Resolve the OPF rootfile path from META-INF/container.xml."""
    names = set(z.namelist())
    if "META-INF/container.xml" in names:
        root = ET.fromstring(z.read("META-INF/container.xml"))
        for rf in root.iter():
            if rf.tag.endswith("rootfile") and rf.attrib.get("full-path"):
                fp = _resolve_zip_path("", rf.attrib["full-path"], names)
                if fp in names:
                    return fp
    return next(n for n in z.namelist() if n.lower().endswith(".opf"))


def _read_epub_toc_entries(
    z: zipfile.ZipFile,
    opf_soup: Any,
    opf_dir: str,
) -> list[dict[str, Any]]:
    """Read EPUB 3 nav.xhtml (preferred) or NCX TOC entries with paths, fragments, and levels."""
    BeautifulSoup = _require_bs4()
    names = set(z.namelist())
    entries: list[dict[str, Any]] = []

    # 1. Try EPUB 3 nav document first.
    for item in opf_soup.find_all("item"):
        props = (item.get("properties") or "").split()
        if "nav" in props and item.get("href"):
            nav_full = _resolve_zip_path(opf_dir, str(item["href"]), names)
            if nav_full in names:
                nav_dir = os.path.dirname(nav_full)
                nav_soup = BeautifulSoup(z.read(nav_full), "xml")
                toc_nav = nav_soup.find("nav", attrs={"epub:type": "toc"}) or nav_soup.find("nav")
                if toc_nav:

                    def _walk_ol(
                        ol_el: Any,
                        depth: int,
                        nav_dir: str = nav_dir,
                        nav_full: str = nav_full,
                    ) -> None:
                        for li in ol_el.find_all("li", recursive=False):
                            a = li.find("a", recursive=False)
                            if a and a.get("href"):
                                src_f, _, raw_frag = str(a["href"]).partition("#")
                                full = (
                                    _resolve_zip_path(nav_dir, src_f, names)
                                    if src_f
                                    else nav_full
                                )
                                title_txt = a.get_text(" ", strip=True)
                                if title_txt:
                                    entries.append(
                                        {
                                            "title": title_txt,
                                            "source_path": full,
                                            "fragment": unquote(raw_frag),
                                            "level": min(depth, 6),
                                        }
                                    )
                            for child_ol in li.find_all("ol", recursive=False):
                                _walk_ol(child_ol, depth + 1)

                    top_ol = toc_nav.find("ol", recursive=False)
                    if top_ol:
                        _walk_ol(top_ol, 1)
                if entries:
                    return entries

    # 2. Fallback to NCX navMap preserving nested navPoint depth and #fragments.
    ncx_paths = [n for n in z.namelist() if n.lower().endswith(".ncx")]
    if ncx_paths:
        ncx_dir = os.path.dirname(ncx_paths[0])
        ncx_soup = BeautifulSoup(z.read(ncx_paths[0]), "xml")
        nav_map = ncx_soup.find("navMap")
        if nav_map:

            def _walk_np(parent: Any, depth: int) -> None:
                for np in parent.find_all("navPoint", recursive=False):
                    lbl = np.find("navLabel", recursive=False)
                    cnt = np.find("content", recursive=False)
                    if lbl and cnt and cnt.get("src"):
                        src_f, _, raw_frag = str(cnt["src"]).partition("#")
                        full = _resolve_zip_path(ncx_dir, src_f, names)
                        title_txt = lbl.get_text(" ", strip=True)
                        if title_txt:
                            entries.append(
                                {
                                    "title": title_txt,
                                    "source_path": full,
                                    "fragment": unquote(raw_frag),
                                    "level": min(depth, 6),
                                }
                            )
                    _walk_np(np, depth + 1)

            _walk_np(nav_map, 1)
    return entries


def _sanitize_svg_bytes(raw: bytes) -> bytes:
    """Deduplicate duplicate XML IDs inside standalone SVG image files."""
    try:
        ET.register_namespace("", SVG_NS)
        ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
        root = ET.fromstring(raw)
    except ET.ParseError:
        return raw
    seen: set[str] = set()
    changed = False
    parent_map = {child: parent for parent in root.iter() for child in parent}
    for el in list(root.iter()):
        eid = el.attrib.get("id")
        if not eid:
            continue
        if eid not in seen:
            seen.add(eid)
            continue
        parent = parent_map.get(el)
        if parent is not None and parent.tag.rsplit("}", 1)[-1].lower() == "defs":
            parent.remove(el)
        else:
            del el.attrib["id"]
        changed = True
    if not changed:
        return raw
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _is_cover_only_html(body_html: str, cover_name: str | None) -> bool:
    """Detect whether an XHTML body contains only the cover image and no real text."""
    plain = re.sub(r"<[^>]+>", "", body_html).strip()
    if plain:
        return False
    return bool(cover_name and cover_name in body_html)


def _extract_from_epub(source: Path, out_dir: Path, lang: str) -> dict[str, Any]:
    BeautifulSoup = _require_bs4()
    ch_dir = out_dir / "chapters"
    img_dir = out_dir / "images"

    with zipfile.ZipFile(source) as z:
        names = z.namelist()
        opf_path = _find_opf_path(z)
        opf_dir = os.path.dirname(opf_path)
        opf_soup = BeautifulSoup(z.read(opf_path), "xml")

        title_el = opf_soup.find(["dc:title", "title"])
        creator_els = opf_soup.find_all(["dc:creator", "creator"])
        creators = [
            c.get_text(" ", strip=True) for c in creator_els if c.get_text(" ", strip=True)
        ]
        title = title_el.get_text(" ", strip=True) if title_el else source.stem
        author = "; ".join(dict.fromkeys(creators)) if creators else "Unknown"

        css_rules: dict[str, dict[str, str]] = {}
        for n in names:
            if n.lower().endswith(".css"):
                css_rules.update(
                    _parse_css_class_styles(z.read(n).decode("utf-8", errors="replace"))
                )

        id_to_href: dict[str, str] = {}
        img_remap: dict[str, str] = {}
        cover_img: str | None = None
        cover_id: str | None = None
        for meta_tag in opf_soup.find_all("meta"):
            if meta_tag.get("name") == "cover" and meta_tag.get("content"):
                cover_id = str(meta_tag["content"])

        names_set = set(names)
        for item in opf_soup.find_all("item"):
            iid = item.get("id")
            href = item.get("href")
            mtype = (item.get("media-type") or "").lower()
            props = (item.get("properties") or "").split()
            if not iid or not href:
                continue
            full = _resolve_zip_path(opf_dir, str(href), names_set)
            id_to_href[iid] = full
            if mtype.startswith("image/") and full in names_set:
                safe_name = _unique_img_name(Path(full).name, img_dir)
                img_bytes = z.read(full)
                if mtype == "image/svg+xml" or safe_name.lower().endswith(".svg"):
                    img_bytes = _sanitize_svg_bytes(img_bytes)
                (img_dir / safe_name).write_bytes(img_bytes)
                img_remap[full] = f"../images/{safe_name}"
                img_remap[Path(full).name] = f"../images/{safe_name}"
                if "cover-image" in props or iid == cover_id:
                    cover_img = safe_name

        raw_toc_entries = _read_epub_toc_entries(z, opf_soup, opf_dir)
        toc_by_path: dict[str, tuple[str, int]] = {}
        for entry in raw_toc_entries:
            toc_by_path.setdefault(entry["source_path"], (entry["title"], entry["level"]))
        spine_files = [
            id_to_href[ir["idref"]]
            for ir in opf_soup.find_all("itemref")
            if ir.get("idref") in id_to_href and id_to_href[ir["idref"]] in names_set
        ]

        # Pre-parse spine files and reserve per-document injective ID maps so
        # no replacement ID can ever collide with an existing ID in the same document.
        parsed_spine: list[tuple[str, str, Any]] = []
        doc_id_maps: dict[str, dict[str, str]] = {}
        img_ref_counts: Counter[str] = Counter()
        for full in spine_files:
            raw_xhtml = z.read(full).decode("utf-8", errors="replace")
            s_tmp = BeautifulSoup(raw_xhtml, "lxml")
            sp_dir = os.path.dirname(full)
            raw_ids: list[str] = []
            for node in s_tmp.find_all(True):
                if node.get("id"):
                    raw_ids.append(str(node["id"]))
                elif node.name and node.name.lower() == "a" and node.get("name"):
                    raw_ids.append(str(node["name"]))
            for img_el in s_tmp.find_all(["img", "image"]):
                attr_name = (
                    "src"
                    if img_el.name == "img"
                    else ("xlink:href" if img_el.get("xlink:href") else "href")
                )
                src = img_el.get(attr_name)
                if not src:
                    continue
                resolved = _resolve_zip_path(sp_dir, str(src), names_set)
                mapped = img_remap.get(resolved) or img_remap.get(Path(unquote(str(src))).name)
                if mapped:
                    img_ref_counts[Path(mapped).name] += 1
            doc_id_maps[full] = _build_document_id_map(raw_ids)
            parsed_spine.append((full, raw_xhtml, s_tmp))

        # Detect repeated page-background images (>=15 identical page-sized copies, e.g.
        # PDF parchment tiles) and drop them while preserving covers and unique figures.
        repeated_bg_files = _detect_repeated_bg_images(img_dir, img_ref_counts, cover_img)
        for bg_name in repeated_bg_files:
            (img_dir / bg_name).unlink(missing_ok=True)

        # Extract chapters while recording exact source-path -> output-file + fragment maps.
        extracted_items: list[dict[str, Any]] = []
        source_words = 0
        source_internal_links = 0
        unresolved_images: list[dict[str, str]] = []
        spine_page_images: list[str] = []

        for idx, (full, raw_xhtml, s_tmp) in enumerate(parsed_spine, start=1):
            source_words += _count_raw_words(raw_xhtml)
            source_internal_links += _count_internal_links(raw_xhtml)
            sp_dir = os.path.dirname(full)
            cur_id_map = doc_id_maps[full]

            for img_el in s_tmp.find_all(["img", "image"]):
                attr_name = (
                    "src"
                    if img_el.name == "img"
                    else ("xlink:href" if img_el.get("xlink:href") else "href")
                )
                src = img_el.get(attr_name)
                if not src:
                    continue
                resolved = _resolve_zip_path(sp_dir, str(src), names_set)
                mapped = img_remap.get(resolved) or img_remap.get(Path(unquote(str(src))).name)
                if mapped:
                    img_name = Path(mapped).name
                    if img_name in repeated_bg_files:
                        img_el.decompose()
                        continue
                    img_el[attr_name] = mapped
                    if img_name != cover_img:
                        spine_page_images.append(img_name)
                else:
                    unresolved_images.append({"source": full, "src": src})
                    img_el.decompose()

            # Canonicalize internal <a href> relative to the archive root using reserved
            # per-document ID maps so links survive renaming and splitting without collisions.
            for a_el in s_tmp.find_all("a", href=True):
                href = str(a_el["href"]).strip()
                if href.startswith(("http://", "https://", "mailto:", "file:")):
                    continue
                if href.startswith("#"):
                    raw_frag = unquote(href[1:])
                    frag = cur_id_map.get(raw_frag, sanitize_id(raw_frag)) if raw_frag else ""
                    a_el["href"] = f"__SRC__:{full}#{frag}" if frag else f"__SRC__:{full}"
                else:
                    base_h, _, raw_frag = href.partition("#")
                    raw_frag = unquote(raw_frag)
                    resolved_h = _resolve_zip_path(sp_dir, base_h, names_set) if base_h else full
                    target_map = doc_id_maps.get(resolved_h, {})
                    frag = target_map.get(raw_frag, sanitize_id(raw_frag)) if raw_frag else ""
                    a_el["href"] = (
                        f"__SRC__:{resolved_h}#{frag}" if frag else f"__SRC__:{resolved_h}"
                    )

            clean_body = sanitize_html_fragment(
                str(s_tmp), lang=lang, css_rules=css_rules, id_map=cur_id_map
            )
            plain = re.sub(r"<[^>]+>", " ", clean_body)
            if (
                not plain.strip()
                and "<img" not in clean_body
                and not _detect_foreign_properties(clean_body)
            ):
                continue
            if _is_cover_only_html(clean_body, cover_img):
                continue

            toc_title, toc_level = toc_by_path.get(full, ("", 1))
            ch_title = toc_title or _infer_heading_from_html(clean_body) or f"Section {idx}"
            extracted_items.append(
                {
                    "source_path": full,
                    "title": normalize_text(ch_title, lang=lang, dehyphenate=False),
                    "level": toc_level,
                    "body": clean_body,
                }
            )

    # If an EPUB is image-only (<50 text words, >=5 page scans), OCR the page scans into
    # reflowable text chapters and remove the raw page-scan images so the EPUB is text-based.
    if source_words < 50 and len(spine_page_images) >= 5 and shutil.which("tesseract"):
        ocr_meta = _ocr_scanned_epub_pages(
            img_dir=img_dir,
            ch_dir=ch_dir,
            page_images=spine_page_images,
            lang=lang,
            title=normalize_text(title, lang=lang, dehyphenate=False),
            author=author,
            cover_img=cover_img,
        )
        if ocr_meta is not None:
            return ocr_meta

    # Split large chapters on DOM boundaries while tracking exact (source_path, id) -> out_file.
    chapters: list[dict[str, Any]] = []
    source_to_first_out: dict[str, str] = {}
    source_frag_to_out: dict[tuple[str, str], str] = {}
    out_bodies: list[tuple[str, str, str, int]] = []

    out_idx = 0
    for item in extracted_items:
        src_p = item["source_path"]
        chunks = split_large_xhtml_blocks([(item["title"], item["body"])])
        for ci, (ctitle, cbody) in enumerate(chunks):
            out_idx += 1
            fname = f"ch{out_idx:03d}.xhtml"
            source_to_first_out.setdefault(src_p, fname)
            for cid in re.findall(r'\bid="([^"]+)"', cbody):
                source_frag_to_out.setdefault((src_p, cid), fname)
            lvl = item["level"] if ci == 0 else min(3, item["level"] + 1)
            out_bodies.append((fname, ctitle, cbody, lvl))

    # Rewrite all __SRC__: links using exact source-document + fragment map.
    src_href_re = re.compile(r'href="__SRC__:([^"]*)"')
    for fname, ctitle, cbody, lvl in out_bodies:

        def _rewrite_src_href(m: re.Match[str], fname: str = fname) -> str:
            raw_target = html.unescape(m.group(1))
            src_doc, _, frag = raw_target.partition("#")
            if frag and (src_doc, frag) in source_frag_to_out:
                out_f = source_frag_to_out[(src_doc, frag)]
                if out_f == fname:
                    return f'href="#{xml_escape_attr(frag)}"'
                return f'href="{xml_escape_attr(out_f)}#{xml_escape_attr(frag)}"'
            if src_doc in source_to_first_out:
                out_f = source_to_first_out[src_doc]
                if frag:
                    return f'href="{xml_escape_attr(out_f)}#{xml_escape_attr(frag)}"'
                return f'href="{xml_escape_attr(out_f)}"'
            # Preserve unknown path so normalize/audit can handle or flag it cleanly.
            return f'href="{xml_escape_attr(raw_target)}"'

        rewritten = src_href_re.sub(_rewrite_src_href, cbody)
        (ch_dir / fname).write_text(
            wrap_xhtml_document(ctitle, rewritten, lang=lang),
            encoding="utf-8",
        )
        chapters.append({"file": fname, "title": ctitle, "level": lvl, "epub_type": "chapter"})

    toc_out: list[dict[str, Any]] = []
    for entry in raw_toc_entries:
        src_p = entry["source_path"]
        raw_frag = entry["fragment"]
        target_map = doc_id_maps.get(src_p, {})
        frag = target_map.get(raw_frag, sanitize_id(raw_frag)) if raw_frag else ""
        if frag and (src_p, frag) in source_frag_to_out:
            href = f"{source_frag_to_out[(src_p, frag)]}#{frag}"
        elif src_p in source_to_first_out:
            href = source_to_first_out[src_p]
        else:
            continue
        toc_out.append(
            {
                "title": normalize_text(entry["title"], lang=lang, dehyphenate=False),
                "href": href,
                "level": entry["level"],
            }
        )

    result: dict[str, Any] = {
        "title": normalize_text(title, lang=lang, dehyphenate=False),
        "author": author,
        "cover": cover_img,
        "source_words": source_words,
        "source_internal_links": source_internal_links,
        "unresolved_images": unresolved_images,
        "chapters": chapters,
    }
    if toc_out:
        result["toc"] = toc_out
    return result


def _extract_from_docx(source: Path, out_dir: Path, lang: str) -> dict[str, Any]:
    """Extract DOCX via pandoc into clean semantic XHTML chapters + extracted images."""
    img_dir = out_dir / "images"
    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        html_out = tmp_p / "doc.html"
        media_dir = tmp_p / "media"
        subprocess.run(
            [
                "pandoc",
                str(source),
                "-t",
                "html5",
                "--wrap=none",
                f"--extract-media={media_dir}",
                "-o",
                str(html_out),
            ],
            check=True,
        )
        raw_html = html_out.read_text(encoding="utf-8", errors="replace")
        if media_dir.exists():
            for mf in sorted(media_dir.rglob("*")):
                if mf.is_file() and mf.suffix.lower() in MEDIA_TYPES:
                    safe_name = _unique_img_name(mf.name, img_dir)
                    shutil.copy2(mf, img_dir / safe_name)
                    raw_html = raw_html.replace(str(mf), f"../images/{safe_name}")
                    raw_html = raw_html.replace(
                        str(mf.relative_to(tmp_p)), f"../images/{safe_name}"
                    )

    return _split_single_html_to_workspace(raw_html, source, out_dir, lang=lang)


def _extract_from_rtf_or_doc(source: Path, out_dir: Path, lang: str) -> dict[str, Any]:
    """Extract RTF or legacy binary DOC using appropriate converters (never RTF-decoding .doc)."""
    ext = source.suffix.lower()
    with tempfile.TemporaryDirectory() as tmp:
        html_out = Path(tmp) / "doc.html"
        if shutil.which("textutil"):
            subprocess.run(
                ["textutil", "-convert", "html", "-output", str(html_out), str(source)],
                check=True,
            )
            raw_html = html_out.read_text(encoding="utf-8", errors="replace")
        elif ext == ".doc":
            if shutil.which("soffice"):
                subprocess.run(
                    [
                        "soffice",
                        "--headless",
                        "--convert-to",
                        "html",
                        "--outdir",
                        tmp,
                        str(source),
                    ],
                    check=True,
                )
                converted = next(Path(tmp).glob("*.htm*"))
                raw_html = converted.read_text(encoding="utf-8", errors="replace")
            elif shutil.which("antiword"):
                txt = subprocess.run(
                    ["antiword", str(source)], capture_output=True, text=True, check=True
                ).stdout
                raw_html = "\n".join(
                    f"<p>{xml_escape_text(p.strip())}</p>"
                    for p in re.split(r"\n\s*\n+", txt)
                    if p.strip()
                )
            else:
                raise RuntimeError(
                    "Binary .doc extraction requires textutil, soffice (LibreOffice), or antiword."
                )
        elif shutil.which("pandoc"):
            subprocess.run(
                ["pandoc", str(source), "-t", "html5", "--wrap=none", "-o", str(html_out)],
                check=True,
            )
            raw_html = html_out.read_text(encoding="utf-8", errors="replace")
        else:
            from striprtf.striprtf import rtf_to_text  # type: ignore[import-not-found]

            txt = rtf_to_text(source.read_bytes().decode("cp1250", errors="replace"))
            raw_html = "\n".join(
                f"<p>{xml_escape_text(p.strip())}</p>"
                for p in re.split(r"\n\s*\n+", txt)
                if p.strip()
            )
    return _split_single_html_to_workspace(raw_html, source, out_dir, lang=lang)


def _extract_from_pdf(source: Path, out_dir: Path, lang: str) -> dict[str, Any]:
    """Extract PDF embedded text blocks into clean HTML chapters; reject image-only scans."""
    import pymupdf  # type: ignore[import-not-found]

    doc = pymupdf.open(str(source))
    parts: list[str] = []
    total_chars = 0
    for page in doc:
        txt = page.get_text("text")
        total_chars += len(txt.strip())
        for para in re.split(r"\n\s*\n+", txt):
            p = para.strip()
            if p:
                parts.append(f"<p>{xml_escape_text(p)}</p>")
    doc.close()
    if total_chars < 20:
        raise ValueError(
            f"PDF '{source.name}' contains no selectable text ({total_chars} chars). "
            "Run ocrmypdf first before extracting to EPUB."
        )
    return _split_single_html_to_workspace("\n".join(parts), source, out_dir, lang=lang)


def _split_single_html_to_workspace(
    raw_html: str,
    source: Path,
    out_dir: Path,
    lang: str,
) -> dict[str, Any]:
    BeautifulSoup = _require_bs4()
    ch_dir = out_dir / "chapters"
    source_words = _count_raw_words(raw_html)
    source_internal_links = _count_internal_links(raw_html)

    css_rules: dict[str, dict[str, str]] = {}
    s_css = BeautifulSoup(raw_html, "lxml")
    for st in s_css.find_all("style"):
        css_rules.update(_parse_css_class_styles(st.get_text()))

    clean_all = sanitize_html_fragment(raw_html, lang=lang, css_rules=css_rules)
    soup = BeautifulSoup(f"<div>{clean_all}</div>", "lxml")
    container = soup.div

    blocks: list[tuple[str, list[str]]] = []
    cur_title = source.stem
    cur_nodes: list[str] = []
    for child in list(container.children):
        if getattr(child, "name", None) in ("h1", "h2"):
            if cur_nodes:
                blocks.append((cur_title, cur_nodes))
            cur_title = child.get_text(" ", strip=True) or cur_title
            cur_nodes = [_serialize_xhtml_tag(child)]
        elif getattr(child, "name", None):
            cur_nodes.append(_serialize_xhtml_tag(child))
    if cur_nodes:
        blocks.append((cur_title, cur_nodes))

    joined = [(t, "\n".join(nodes)) for t, nodes in blocks if nodes]
    if not joined:
        joined = [(source.stem, clean_all)]
    split_blocks = split_large_xhtml_blocks(joined)

    chapters: list[dict[str, Any]] = []
    for idx, (ch_title, body_html) in enumerate(split_blocks, start=1):
        fname = f"ch{idx:03d}.xhtml"
        (ch_dir / fname).write_text(
            wrap_xhtml_document(ch_title, body_html, lang=lang),
            encoding="utf-8",
        )
        chapters.append({"file": fname, "title": ch_title, "level": 1, "epub_type": "chapter"})

    return {
        "title": normalize_text(source.stem, lang=lang, dehyphenate=False),
        "author": "Unknown",
        "cover": None,
        "source_words": source_words,
        "source_internal_links": source_internal_links,
        "unresolved_images": [],
        "chapters": chapters,
    }


def _detect_repeated_bg_images(
    img_dir: Path, ref_counts: Counter[str], cover_img: str | None
) -> set[str]:
    """Return image filenames whose identical page-sized bytes repeat >=15 times."""
    hash_files: dict[str, list[str]] = {}
    hash_refs: Counter[str] = Counter()
    for fname, cnt in ref_counts.items():
        if fname == cover_img:
            continue
        p = img_dir / fname
        if not p.is_file() or p.stat().st_size < 10_000:
            continue
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        hash_files.setdefault(digest, []).append(fname)
        hash_refs[digest] += cnt

    bg_files: set[str] = set()
    for digest, total_refs in hash_refs.items():
        if total_refs < 15:
            continue
        sample_p = img_dir / hash_files[digest][0]
        try:
            from PIL import (  # type: ignore[import-not-found]
                Image,
                UnidentifiedImageError,
            )

            with Image.open(sample_p) as im:
                w, h = im.size
        except (ImportError, OSError, UnidentifiedImageError):
            w, h = 0, 0
        if w >= 250 and h >= 350:
            bg_files.update(hash_files[digest])
    return bg_files


def _ocr_single_page_tsv(img_path: Path, tess_lang: str) -> tuple[list[tuple[bool, str]], int]:
    """OCR one page image via Tesseract TSV, returning [(is_indented, line_text), ...] + page_w."""
    from PIL import Image  # type: ignore[import-not-found]

    with Image.open(img_path) as im:
        rgb = im.convert("RGB")
        # Measure color saturation on a thumbnail to detect graphical cover/illustration pages.
        thumb = rgb.resize((64, 96))
        px_data = list(
            thumb.get_flattened_data()
            if hasattr(thumb, "get_flattened_data")
            else thumb.getdata()
        )
        sat_frac = sum(1 for r, g, b in px_data if max(r, g, b) - min(r, g, b) > 35) / max(
            len(px_data), 1
        )
        if rgb.width < 1000:
            rgb = rgb.resize((rgb.width * 2, rgb.height * 2), Image.Resampling.LANCZOS)
        page_w, page_h = rgb.size
        buf = io.BytesIO()
        rgb.save(buf, format="PNG")
        png_bytes = buf.getvalue()

    # Use --psm 3 (auto page segmentation) so blank/speckled pages do not hallucinate text.
    proc = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", tess_lang, "--psm", "3", "tsv"],
        input=png_bytes,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return [], page_w

    word_re = re.compile(r"[„\"'(«—–\-]*[A-Za-zĂÂÎȘȚăâîșț]{3,}[.,;:?!…\"”'»)\-]*")
    punct_noise_re = re.compile(r"^[:;|_\\/~^*=<>+`'\".,\-]+$")
    lines_map: dict[tuple[int, int, int], list[tuple[int, int, int, str]]] = {}
    all_confs: list[float] = []
    kept_tokens = 0
    for row in proc.stdout.decode("utf-8", errors="replace").splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12 or cols[0] != "5":
            continue
        txt = cols[11].strip()
        try:
            conf = float(cols[10])
        except ValueError:
            continue
        if not txt or conf < 0:
            continue
        all_confs.append(conf)
        # Drop low-confidence margin specks and blank-page static noise.
        if punct_noise_re.fullmatch(txt) and txt not in ("—", "–", "-") and conf < 70:
            continue
        if conf < 42 and not (conf >= 30 and word_re.fullmatch(txt)):
            continue
        kept_tokens += 1
        key = (int(cols[2]), int(cols[3]), int(cols[4]))
        lines_map.setdefault(key, []).append((int(cols[6]), int(cols[7]), int(cols[9]), txt))

    mean_conf = (sum(all_confs) / len(all_confs)) if all_confs else 0.0
    # Skip blank/speckled scans, low-confidence noise pages, and graphical color covers.
    if kept_tokens == 0 or mean_conf < 60.0 or (sat_frac > 0.25 and kept_tokens < 30):
        return [], page_w

    raw_lines: list[tuple[int, int, int, str]] = []
    for key in sorted(lines_map.keys()):
        words = lines_map[key]
        left = min(w[0] for w in words)
        top = min(w[1] for w in words)
        height = max(w[2] for w in words)
        line_txt = " ".join(w[3] for w in words)
        raw_lines.append((left, top, height, line_txt))
    if not raw_lines:
        return [], page_w

    # Drop isolated top/bottom page numbers (e.g. "10" or "- 10 -").
    page_num_re = re.compile(r"^(?:[-–—]\s*)?\d{1,4}(?:\s*[-–—])?$")
    filtered: list[tuple[int, int, int, str]] = []
    for idx, (left, top, height, txt) in enumerate(raw_lines):
        at_edge = (
            idx == 0 or idx == len(raw_lines) - 1 or top > page_h * 0.88 or top < page_h * 0.08
        )
        if at_edge and page_num_re.fullmatch(txt):
            continue
        filtered.append((left, top, height, txt))
    if not filtered:
        return [], page_w

    body_lefts = [ln[0] for ln in filtered if len(ln[3]) >= 18]
    base_left = int(median(body_lefts)) if body_lefts else min(ln[0] for ln in filtered)
    heights = [ln[2] for ln in filtered if ln[2] > 0]
    med_h = int(median(heights)) if heights else 24

    out: list[tuple[bool, str]] = []
    prev_bot: int | None = None
    for left, top, height, txt in filtered:
        gap = (top - prev_bot) if prev_bot is not None else 0
        is_indent = (left - base_left) > max(18, int(page_w * 0.025)) or (
            prev_bot is not None and gap > int(med_h * 1.45)
        )
        out.append((is_indent, txt))
        prev_bot = top + height
    return out, page_w


def _ocr_scanned_epub_pages(
    img_dir: Path,
    ch_dir: Path,
    page_images: list[str],
    lang: str,
    title: str,
    author: str,
    cover_img: str | None,
) -> dict[str, Any] | None:
    """Convert an image-only scanned EPUB into clean reflowable text chapters via Tesseract."""
    tess_lang = "ron" if lang.lower().startswith("ro") else "eng"
    unique_pages = list(dict.fromkeys(page_images))
    page_paths = [img_dir / name for name in unique_pages if (img_dir / name).is_file()]
    if not page_paths:
        return None

    with ThreadPoolExecutor(max_workers=min(4, len(page_paths))) as pool:
        page_results = list(pool.map(lambda p: _ocr_single_page_tsv(p, tess_lang), page_paths))

    paragraphs: list[str] = []
    cur_lines: list[str] = []
    for lines, _ in page_results:
        for idx, (is_indent, line_txt) in enumerate(lines):
            starts_dialogue = bool(re.match(r"^[—–\-]\s", line_txt))
            ends_hyphen = bool(cur_lines and cur_lines[-1].rstrip().endswith("-"))
            if (
                cur_lines
                and not ends_hyphen
                and (
                    is_indent
                    or starts_dialogue
                    or (
                        idx == 0
                        and re.search(r'[.?!…»"”]\s*$', cur_lines[-1])
                        and line_txt[:1].isupper()
                    )
                )
            ):
                para = dehyphenate_linebreaks("\n".join(cur_lines))
                para = normalize_text(
                    para.replace("\n", " "), lang=lang, dehyphenate=False
                ).strip()
                if para:
                    paragraphs.append(para)
                cur_lines = [line_txt]
            else:
                cur_lines.append(line_txt)
    if cur_lines:
        para = dehyphenate_linebreaks("\n".join(cur_lines))
        para = normalize_text(para.replace("\n", " "), lang=lang, dehyphenate=False).strip()
        if para:
            paragraphs.append(para)

    total_words = sum(len(p.split()) for p in paragraphs)
    if total_words < 100:
        return None

    # Remove raw page-scan images once OCR succeeded (keep cover image only).
    for p in page_paths:
        if p.name != cover_img:
            p.unlink(missing_ok=True)

    body_html = "\n".join(f"<p>{xml_escape_text(p)}</p>" for p in paragraphs)
    chunks = split_large_xhtml_blocks([(title, body_html)])
    chapters: list[dict[str, Any]] = []
    for idx, (ctitle, cbody) in enumerate(chunks, start=1):
        fname = f"ch{idx:03d}.xhtml"
        (ch_dir / fname).write_text(
            wrap_xhtml_document(ctitle, cbody, lang=lang),
            encoding="utf-8",
        )
        chapters.append({"file": fname, "title": ctitle, "level": 1, "epub_type": "chapter"})

    return {
        "title": title,
        "author": author,
        "cover": cover_img,
        "source_words": total_words,
        "source_internal_links": 0,
        "unresolved_images": [],
        "ocr_extracted": True,
        "chapters": chapters,
    }


def _unique_img_name(name: str, img_dir: Path) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    if not (img_dir / clean).exists():
        return clean
    stem, ext = os.path.splitext(clean)
    idx = 2
    while (img_dir / f"{stem}_{idx}{ext}").exists():
        idx += 1
    return f"{stem}_{idx}{ext}"


def _infer_heading_from_html(body_html: str) -> str | None:
    m = re.search(r"<h[1-3][^>]*>(.*?)</h[1-3]>", body_html, re.DOTALL | re.IGNORECASE)
    if m:
        txt = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        if txt:
            return txt
    return None


def _resolve_workspace_links(work_dir: Path, chapter_files: list[str]) -> dict[str, Any]:
    """Resolve unambiguous cross-chapter #anchors and unwrap broken/illegal links with audit log."""
    ch_dir = work_dir / "chapters"
    valid_set = set(chapter_files)
    link_re = re.compile(
        r'<a\b([^>]*?)\bhref="([^"]*)"([^>]*)>(.*?)</a>', re.DOTALL | re.IGNORECASE
    )
    unwrapped_count = 0
    removed_links: list[dict[str, str]] = []

    for _ in range(2):
        file_ids: dict[str, set[str]] = {}
        global_id_owners: dict[str, list[str]] = {}
        for fname in chapter_files:
            p = safe_chapter_path(ch_dir, fname)
            if not p.is_file():
                continue
            raw = p.read_text(encoding="utf-8")
            ids = set(re.findall(r'\bid="([^"]+)"', raw))
            file_ids[fname] = ids
            for cid in ids:
                global_id_owners.setdefault(cid, []).append(fname)

        changed_any = False
        for fname in chapter_files:
            p = safe_chapter_path(ch_dir, fname)
            if not p.is_file():
                continue
            raw = p.read_text(encoding="utf-8")

            def _unwrap_keep_id(
                pre: str, post: str, inner: str, href: str, reason: str, fname: str = fname
            ) -> str:
                nonlocal unwrapped_count
                unwrapped_count += 1
                removed_links.append({"file": fname, "href": href, "reason": reason})
                id_m = re.search(r'\bid="([^"]+)"', pre + " " + post)
                if id_m:
                    return f'<span id="{id_m.group(1)}">{inner}</span>'
                return inner

            def _fix_link(
                m: re.Match[str],
                fname: str = fname,
                file_ids: dict[str, set[str]] = file_ids,
                global_id_owners: dict[str, list[str]] = global_id_owners,
                _unwrap_keep_id: Any = _unwrap_keep_id,
            ) -> str:
                pre, href_raw, post, inner = m.group(1), m.group(2), m.group(3), m.group(4)
                href = html.unescape(href_raw).strip()
                if href.startswith(("http://", "https://", "mailto:")):
                    return m.group(0)
                if not href or href.startswith("file:") or "\\" in href or " " in href:
                    return _unwrap_keep_id(pre, post, inner, href, "illegal_href")
                if href.startswith("#"):
                    frag = href[1:]
                    if frag in file_ids.get(fname, set()):
                        return m.group(0)
                    owners = global_id_owners.get(frag, [])
                    # Resolve only when the bare ID has a unique owner across chapters.
                    if len(owners) == 1:
                        target = owners[0]
                        return (
                            f'<a{pre}href="{xml_escape_attr(target)}#'
                            f'{xml_escape_attr(frag)}"{post}>{inner}</a>'
                        )
                    reason = "ambiguous_fragment" if len(owners) > 1 else "missing_fragment"
                    return _unwrap_keep_id(pre, post, inner, href, reason)
                base, _, frag = href.partition("#")
                target_name = Path(base).name
                if target_name in valid_set:
                    if not frag:
                        return f'<a{pre}href="{xml_escape_attr(target_name)}"{post}>{inner}</a>'
                    if frag in file_ids.get(target_name, set()):
                        new_href = f"{target_name}#{frag}"
                        return f'<a{pre}href="{xml_escape_attr(new_href)}"{post}>{inner}</a>'
                if frag:
                    owners = global_id_owners.get(frag, [])
                    if len(owners) == 1:
                        owner = owners[0]
                        new_href = f"#{frag}" if owner == fname else f"{owner}#{frag}"
                        return f'<a{pre}href="{xml_escape_attr(new_href)}"{post}>{inner}</a>'
                reason = (
                    "missing_target_fragment"
                    if target_name in valid_set
                    else "missing_target_file"
                )
                return _unwrap_keep_id(pre, post, inner, href, reason)

            updated = link_re.sub(_fix_link, raw)
            if updated != raw:
                p.write_text(updated, encoding="utf-8")
                changed_any = True
        if not changed_any:
            break
    return {"unwrapped_links": unwrapped_count, "removed_links": removed_links}
