"""Searchable DjVu building with text layer and outline."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypeVar

from .inspection import _inspect_djvu, _inspect_pdf
from .text import normalize_text, sha256_file

T = TypeVar("T")
R = TypeVar("R")
PageJob = tuple[int, Path, Path, float, float, int, int, list[Any]]


def _djvu_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")


def _map_bounded(
    ex: ThreadPoolExecutor, items: Iterable[T], fn: Callable[[T], R], window: int
) -> list[R]:
    """Submit fn over lazily produced items with at most `window` unfinished jobs.

    Bounding the backlog keeps the producer's temp files (rendered PPMs) from piling up.
    """
    pending: deque[Future[R]] = deque()
    out: list[R] = []
    for item in items:
        pending.append(ex.submit(fn, item))
        if len(pending) >= window:
            out.append(pending.popleft().result())
    out.extend(f.result() for f in pending)
    return out


def _build_djvu_outline_sexp(bookmarks: list[dict[str, Any]]) -> str:
    """Format chapter bookmarks as a djvused set-outline S-expression."""
    if not bookmarks:
        return ""
    lines = ["(bookmarks"]
    for bm in bookmarks:
        title = _djvu_escape(str(bm["title"]))
        page = int(bm["page"])
        lines.append(f'  ("{title}" "#{page}")')
    lines.append(")")
    return "\n".join(lines)


def _extract_pdf_display_words(page: Any) -> list[tuple[float, float, float, float, str]]:
    """Extract PDF word boxes in post-rotation display coordinates matching page.get_pixmap()."""
    import pymupdf  # type: ignore[import-not-found]

    rot = page.rotation_matrix if getattr(page, "rotation", 0) else None
    out: list[tuple[float, float, float, float, str]] = []
    for w in page.get_text("words"):
        if len(w) < 5 or not str(w[4]).strip():
            continue
        r = pymupdf.Rect(w[0], w[1], w[2], w[3])
        if rot is not None:
            r = r * rot
        out.append((float(r.x0), float(r.y0), float(r.x1), float(r.y1), str(w[4])))
    return out


def _page_words_to_djvu_txt(
    words: list[tuple[float, float, float, float, str]],
    pdf_w: float,
    pdf_h: float,
    img_w: int,
    img_h: int,
    lang: str = "ro",
) -> str:
    """Convert PDF word bounding boxes (already in rotated display rect space) to DjVu S-exp."""
    if not words:
        return ""
    sx = img_w / max(pdf_w, 1.0)
    sy = img_h / max(pdf_h, 1.0)
    word_nodes: list[str] = []
    for x0, y0, x1, y1, raw_w in words:
        w_txt = normalize_text(raw_w, lang=lang, dehyphenate=False).strip()
        if not w_txt:
            continue
        xmin = max(0, min(img_w - 1, round(x0 * sx)))
        xmax = max(xmin + 1, min(img_w, round(x1 * sx)))
        ymin = max(0, min(img_h - 1, round(img_h - y1 * sy)))
        ymax = max(ymin + 1, min(img_h, round(img_h - y0 * sy)))
        word_nodes.append(f'  (word {xmin} {ymin} {xmax} {ymax} "{_djvu_escape(w_txt)}")')
    if not word_nodes:
        return ""
    return f"(page 0 0 {img_w} {img_h}\n" + "\n".join(word_nodes) + "\n)"


def apply_djvu_outline(djvu_path: Path, bookmarks: list[dict[str, Any]]) -> int:
    """Embed chapter bookmarks into an existing DjVu file via djvused."""
    if not bookmarks:
        return 0
    if not shutil.which("djvused"):
        raise RuntimeError("djvused is required to apply DjVu bookmarks.")
    with tempfile.TemporaryDirectory() as tmp:
        outline_file = Path(tmp) / "outline.txt"
        outline_file.write_text(_build_djvu_outline_sexp(bookmarks), encoding="utf-8")
        cmd_file = Path(tmp) / "outline.cmds"
        cmd_file.write_text(f'select\nset-outline "{outline_file}"\nsave\n', encoding="utf-8")
        subprocess.run(["djvused", "-f", str(cmd_file), str(djvu_path)], check=True)
    return len(bookmarks)


def build_djvu(
    input_pdf: Path,
    out_djvu: Path,
    lang: str = "ron+eng",
    dpi: int = 200,
    ocr_mode: str = "auto",
    bookmarks_path: Path | None = None,
    workers: int = 4,
) -> dict[str, Any]:
    """Atomically build a searchable DjVu archive (with outlines) from a scanned/illustrated PDF."""
    out_djvu.parent.mkdir(parents=True, exist_ok=True)
    text_lang = "ro" if "ron" in lang else "en"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        work_pdf = input_pdf
        pdf_info = _inspect_pdf(input_pdf)
        needs_ocr = ocr_mode == "force" or (
            ocr_mode == "auto" and pdf_info.get("is_scan_only", False)
        )
        if needs_ocr:
            if not shutil.which("ocrmypdf"):
                raise RuntimeError(
                    "ocrmypdf is required for OCR on image-only PDFs or --ocr force."
                )
            ocr_pdf = tmp_dir / "ocr.pdf"
            ocr_flag = "--force-ocr" if ocr_mode == "force" else "--skip-text"
            subprocess.run(
                [
                    "ocrmypdf",
                    "-l",
                    lang,
                    "--deskew",
                    "--rotate-pages",
                    ocr_flag,
                    "--optimize",
                    "0",
                    "--output-type",
                    "pdf",
                    str(input_pdf),
                    str(ocr_pdf),
                ],
                check=True,
            )
            work_pdf = ocr_pdf

        tmp_djvu = tmp_dir / "out.djvu"
        pdf_toc: list[Any] = []
        try:
            import pymupdf  # type: ignore[import-not-found]

            with pymupdf.open(str(work_pdf)) as toc_doc:
                pdf_toc = toc_doc.get_toc()
        except ImportError:
            pass

        if shutil.which("pdf2djvu"):
            subprocess.run(
                ["pdf2djvu", f"--dpi={dpi}", "-o", str(tmp_djvu), str(work_pdf)],
                check=True,
            )
            backend = "pdf2djvu"
        else:
            for tool in ("cjb2", "c44", "djvm", "djvused"):
                if not shutil.which(tool):
                    raise RuntimeError(f"Required djvulibre tool not found: {tool}")

            import pymupdf  # type: ignore[import-not-found]
            from PIL import Image  # type: ignore[import-not-found]

            doc = pymupdf.open(str(work_pdf))
            num_pages = len(doc)
            page_meta: list[PageJob] = []

            def _render_pages() -> Iterator[PageJob]:
                # Render one page at a time; _map_bounded encodes and deletes each PPM promptly.
                for idx in range(num_pages):
                    page = doc[idx]
                    pix = page.get_pixmap(dpi=dpi, alpha=False)
                    ppm_path = tmp_dir / f"p{idx + 1:05d}.ppm"
                    djvu_path = tmp_dir / f"p{idx + 1:05d}.djvu"
                    pix.save(str(ppm_path))
                    # PyMuPDF get_text("words") returns unrotated coordinates; apply rotation_matrix.
                    words = _extract_pdf_display_words(page)
                    item = (
                        idx + 1,
                        ppm_path,
                        djvu_path,
                        float(page.rect.width),
                        float(page.rect.height),
                        int(pix.width),
                        int(pix.height),
                        words,
                    )
                    page_meta.append(item)
                    yield item

            def _otsu_threshold(gray_img: Any) -> int:
                hist = gray_img.histogram()
                total = sum(hist)
                if total <= 0:
                    return 165
                sum_all = sum(i * h for i, h in enumerate(hist))
                sum_b = 0.0
                w_b = 0
                best_var = -1.0
                best_t = 165
                for t in range(256):
                    w_b += hist[t]
                    if w_b == 0:
                        continue
                    w_f = total - w_b
                    if w_f == 0:
                        break
                    sum_b += t * hist[t]
                    m_b = sum_b / w_b
                    m_f = (sum_all - sum_b) / w_f
                    var_between = w_b * w_f * (m_b - m_f) ** 2
                    if var_between > best_var:
                        best_var = var_between
                        best_t = t
                return max(95, min(205, best_t))

            def _encode_one(
                item: tuple[int, Path, Path, float, float, int, int, list[Any]],
            ) -> Path:
                pnum, ppm_p, djvu_p, _, _, _, _, words = item
                text_chars = sum(len(w[4]) for w in words)
                with Image.open(ppm_p) as im:
                    thumb = im.resize((128, 128)).convert("RGB")
                    pixels = list(thumb.getdata())
                    rs = sorted(p[0] for p in pixels)
                    gs = sorted(p[1] for p in pixels)
                    bs = sorted(p[2] for p in pixels)
                    med_r, med_g, med_b = (
                        rs[len(rs) // 2],
                        gs[len(gs) // 2],
                        bs[len(bs) // 2],
                    )
                    vivid = sum(
                        1
                        for r, g, b in pixels
                        if (max(r, g, b) - min(r, g, b) > 38)
                        and (abs((r - g) - (med_r - med_g)) + abs((g - b) - (med_g - med_b)) > 26)
                    )
                    gray_t = thumb.convert("L")
                    g_vals = list(gray_t.getdata())
                    g_med = sorted(g_vals)[len(g_vals) // 2]
                    non_bg_mid = sum(1 for v in g_vals if 45 < v < max(55, g_med - 45))
                    very_dark = sum(1 for v in g_vals if v <= 45)
                    is_illustrated = (
                        pnum == 1
                        or (vivid / len(pixels) > 0.04)
                        or (
                            text_chars < 180
                            and non_bg_mid / len(pixels) > 0.30
                            and very_dark / len(pixels) > 0.08
                        )
                    )

                if is_illustrated:
                    subprocess.run(
                        ["c44", "-dpi", str(dpi), "-slice", "74,84,92", str(ppm_p), str(djvu_p)],
                        check=True,
                    )
                else:
                    pbm_p = ppm_p.with_suffix(".pbm")
                    with Image.open(ppm_p) as im:
                        gray = im.convert("L")
                        thresh = _otsu_threshold(gray)
                        bw = gray.point(lambda v, t=thresh: 0 if v < t else 255, mode="1")
                        bw.save(pbm_p)
                    subprocess.run(
                        ["cjb2", "-dpi", str(dpi), "-losslevel", "1", str(pbm_p), str(djvu_p)],
                        check=True,
                    )
                    pbm_p.unlink(missing_ok=True)
                ppm_p.unlink(missing_ok=True)
                return djvu_p

            with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
                page_djvus = _map_bounded(ex, _render_pages(), _encode_one, 2 * max(1, workers))
            doc.close()

            subprocess.run(
                ["djvm", "-c", str(tmp_djvu), *(str(p) for p in page_djvus)],
                check=True,
            )

            sed_lines: list[str] = []
            for pnum, _, _, pdf_w, pdf_h, img_w, img_h, words in page_meta:
                txt_sexp = _page_words_to_djvu_txt(
                    words, pdf_w, pdf_h, img_w, img_h, lang=text_lang
                )
                if txt_sexp:
                    txt_file = tmp_dir / f"t{pnum:05d}.txt"
                    txt_file.write_text(txt_sexp, encoding="utf-8")
                    sed_lines.append(f"select {pnum}")
                    sed_lines.append(f'set-txt "{txt_file}"')

            if sed_lines:
                sed_lines.append("save")
                cmd_file = tmp_dir / "djvused.cmds"
                cmd_file.write_text("\n".join(sed_lines) + "\n", encoding="utf-8")
                subprocess.run(["djvused", "-f", str(cmd_file), str(tmp_djvu)], check=True)
            backend = "djvulibre"

        # Apply explicit --bookmarks (or PDF outline) cleanly after EITHER backend.
        bookmarks: list[dict[str, Any]] = []
        if bookmarks_path and bookmarks_path.is_file():
            bookmarks = json.loads(bookmarks_path.read_text(encoding="utf-8"))
        elif pdf_toc:
            bookmarks = [
                {
                    "title": normalize_text(str(t), lang=text_lang, dehyphenate=False),
                    "page": int(pg),
                }
                for _, t, pg in pdf_toc
                if int(pg) >= 1
            ]
        if bookmarks:
            apply_djvu_outline(tmp_djvu, bookmarks)

        # Atomic move into final destination.
        fd, dst_tmp = tempfile.mkstemp(
            prefix=f".{out_djvu.stem}.", suffix=".djvu.tmp", dir=str(out_djvu.parent)
        )
        os.close(fd)
        try:
            shutil.copy2(tmp_djvu, dst_tmp)
            os.replace(dst_tmp, out_djvu)
        except Exception:
            Path(dst_tmp).unlink(missing_ok=True)
            raise

    return {
        "output": str(out_djvu),
        "sha256": sha256_file(out_djvu),
        "backend": backend,
        "source_mb": round(input_pdf.stat().st_size / (1024 * 1024), 2),
        "output_mb": round(out_djvu.stat().st_size / (1024 * 1024), 2),
        **_inspect_djvu(out_djvu),
    }
