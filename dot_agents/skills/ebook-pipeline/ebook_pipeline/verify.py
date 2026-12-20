"""Artifact verification (epubcheck, djvulibre, sample renders)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from .inspection import _inspect_djvu, _inspect_epub
from .text import sha256_file, slugify


def verify_artifact(
    artifact: Path,
    lang: str = "ro",
    render_dir: Path | None = None,
    sample_pages: int = 4,
    min_djvu_coverage: float = 0.5,
    require_outline: bool = False,
) -> dict[str, Any]:
    """Validate an EPUB or DjVu artifact, record its SHA-256, and optionally render sample PNGs."""
    ext = artifact.suffix.lower()
    result: dict[str, Any] = {
        "artifact": str(artifact),
        "ext": ext,
        "sha256": sha256_file(artifact),
    }
    rendered: list[str] = []

    if ext == ".epub":
        result.update(_inspect_epub(artifact))
        result["passed"] = (
            result.get("epubcheck_rc", 1) == 0
            and result.get("epubcheck_errors", 1) == 0
            and result.get("mimetype_first_uncompressed", False)
            and (not lang.startswith("ro") or result.get("cedilla_count", 1) == 0)
        )
        if render_dir:
            import pymupdf  # type: ignore[import-not-found]

            render_dir.mkdir(parents=True, exist_ok=True)
            doc = pymupdf.open(str(artifact))
            total = len(doc)
            indices = (
                sorted(
                    {
                        0,
                        min(1, total - 1),
                        min(total // 3, total - 1),
                        min((2 * total) // 3, total - 1),
                        total - 1,
                    }
                )[: max(1, sample_pages)]
                if total
                else []
            )
            for idx in indices:
                out_png = render_dir / f"{slugify(artifact.stem)}_p{idx + 1:04d}.png"
                doc[idx].get_pixmap(dpi=140).save(str(out_png))
                rendered.append(str(out_png))
            doc.close()
    elif ext == ".djvu":
        result.update(_inspect_djvu(artifact))
        cov_ok = result.get("text_coverage_ratio", 0.0) >= min_djvu_coverage
        outline_ok = (not require_outline) or result.get("outline_entries", 0) > 0
        result["passed"] = (
            bool(result.get("djvudump_ok"))
            and result.get("text_chars", 0) > 0
            and cov_ok
            and outline_ok
        )
        if render_dir and shutil.which("ddjvu"):
            from PIL import Image  # type: ignore[import-not-found]

            render_dir.mkdir(parents=True, exist_ok=True)
            total = int(result.get("pages") or 1)
            indices = sorted({1, min(5, total), max(1, total // 2), total})[
                : max(1, sample_pages)
            ]
            for pnum in indices:
                ppm = render_dir / f"{slugify(artifact.stem)}_p{pnum:04d}.ppm"
                png = ppm.with_suffix(".png")
                subprocess.run(
                    ["ddjvu", "-format=ppm", f"-page={pnum}", str(artifact), str(ppm)],
                    check=True,
                )
                with Image.open(ppm) as im:
                    im.save(png)
                ppm.unlink(missing_ok=True)
                rendered.append(str(png))
    else:
        raise ValueError(f"Unsupported artifact extension: {ext}")

    if rendered:
        result["rendered_samples"] = rendered
    return result
