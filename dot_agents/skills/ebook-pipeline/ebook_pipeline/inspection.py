"""Source file inspection (EPUB, PDF, DOCX, DjVu)."""

from __future__ import annotations

import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

from .xhtml import _count_internal_links


def inspect_path(target: Path) -> dict[str, Any]:
    """Inspect a file or directory of ebook sources and return a JSON-serializable report."""
    files = sorted(target.rglob("*")) if target.is_dir() else [target]
    items: list[dict[str, Any]] = []
    for f in files:
        if not f.is_file() or f.name.startswith("."):
            continue
        ext = f.suffix.lower()
        entry: dict[str, Any] = {
            "path": str(f),
            "ext": ext,
            "size_mb": round(f.stat().st_size / (1024 * 1024), 2),
        }
        if ext == ".epub":
            entry.update(_inspect_epub(f))
        elif ext == ".pdf":
            entry.update(_inspect_pdf(f))
        elif ext == ".docx":
            entry.update(_inspect_docx(f))
        elif ext == ".djvu":
            entry.update(_inspect_djvu(f))
        items.append(entry)
    return {"target": str(target), "count": len(items), "items": items}


def _inspect_epub(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {}
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        htmls = [
            n
            for n in names
            if n.lower().endswith((".html", ".xhtml", ".htm")) and Path(n).name != "nav.xhtml"
        ]
        imgs = [
            n
            for n in names
            if Path(n).suffix.lower() in (".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp")
        ]
        txt = "".join(z.read(h).decode("utf-8", errors="replace") for h in htmls)
        plain = re.sub(r"<[^>]+>", "", txt)
        toc_files = [
            n for n in names if Path(n).name == "nav.xhtml" or n.lower().endswith(".ncx")
        ]
        toc_plain = re.sub(
            r"<[^>]+>",
            "",
            "".join(z.read(t).decode("utf-8", errors="replace") for t in toc_files),
        )
        info["html_files"] = len(htmls)
        info["images"] = len(imgs)
        info["words"] = len(plain.split())
        info["internal_links"] = _count_internal_links(txt)
        info["cedilla_count"] = len(re.findall(r"[şţŞŢ]", plain + toc_plain))
        info["comma_below_count"] = len(re.findall(r"[șțȘȚ]", plain + toc_plain))
        info["mimetype_first_uncompressed"] = bool(
            names and names[0] == "mimetype" and z.getinfo("mimetype").compress_type == 0
        )
    if shutil.which("epubcheck"):
        ec = subprocess.run(["epubcheck", str(path)], capture_output=True, text=True, check=False)
        out = ec.stdout + "\n" + ec.stderr
        info["epubcheck_rc"] = ec.returncode
        info["epubcheck_errors"] = len(re.findall(r"^(?:ERROR|FATAL)", out, re.MULTILINE))
        info["epubcheck_warnings"] = len(re.findall(r"^WARNING", out, re.MULTILINE))
    return info


def _inspect_pdf(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {}
    try:
        import pymupdf  # type: ignore[import-not-found]

        doc = pymupdf.open(str(path))
        total = len(doc)
        if total <= 20:
            indices = list(range(total))
        else:
            step = (total - 1) / 19
            indices = sorted({round(i * step) for i in range(20)})
        chars = sum(len(doc[i].get_text().strip()) for i in indices)
        imgs = sum(len(doc[i].get_images()) for i in indices)
        info["pages"] = total
        info["toc_entries"] = len(doc.get_toc())
        info["sample_pages"] = len(indices)
        info["sample_chars_per_page"] = round(chars / max(len(indices), 1), 1)
        info["sample_images"] = imgs
        info["is_scan_only"] = chars < 30 * max(len(indices), 1)
        doc.close()
    except ImportError:
        if shutil.which("pdfinfo"):
            r = subprocess.run(
                ["pdfinfo", str(path)], capture_output=True, text=True, check=False
            )
            m = re.search(r"Pages:\s+(\d+)", r.stdout)
            if m:
                info["pages"] = int(m.group(1))
    return info


def _inspect_docx(path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(path) as z:
        imgs = [n for n in z.namelist() if n.startswith("word/media/")]
        docxml = z.read("word/document.xml").decode("utf-8", errors="replace")
        plain = re.sub(r"<[^>]+>", " ", docxml)
        return {
            "images": len(imgs),
            "words": len(plain.split()),
            "cedilla_count": len(re.findall(r"[şţŞŢ]", plain)),
            "comma_below_count": len(re.findall(r"[șțȘȚ]", plain)),
        }


def _inspect_djvu(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {}
    pages = 0
    if shutil.which("djvudump"):
        r = subprocess.run(["djvudump", str(path)], capture_output=True, text=True, check=False)
        m = re.search(r"(\d+)\s+pages", r.stdout)
        if m:
            pages = int(m.group(1))
            info["pages"] = pages
        info["djvudump_ok"] = r.returncode == 0
    if shutil.which("djvutxt"):
        r = subprocess.run(["djvutxt", str(path)], capture_output=True, text=True, check=False)
        raw_txt = r.stdout
        info["text_chars"] = len(raw_txt.strip())
        # djvutxt separates pages with form-feed (\x0c).
        page_texts = raw_txt.split("\x0c")
        if page_texts and not page_texts[-1].strip() and len(page_texts) > pages:
            page_texts = page_texts[:-1]
        non_empty_pages = sum(1 for pt in page_texts if len(pt.strip()) >= 10)
        denom = max(pages, len(page_texts), 1)
        info["pages_with_text"] = non_empty_pages
        info["text_coverage_ratio"] = round(non_empty_pages / denom, 3)
    if shutil.which("djvused"):
        r = subprocess.run(
            ["djvused", str(path), "-e", "print-outline"],
            capture_output=True,
            text=True,
            check=False,
        )
        outline_entries = len(re.findall(r'"#\d+"', r.stdout))
        info["outline_entries"] = outline_entries
    return info
