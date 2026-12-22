---
name: ebook-pipeline
description: >-
  Deterministic agent workflow for converting, cleaning, proofing, and
  packaging EPUB 3.3 (universal e-reader compatible) and searchable DjVu books
  from DOCX, DOC, RTF, scanned PDF, or rough EPUB sources. Handles Romanian
  diacritic normalization (cedilla to comma-below), chapter splitting, verse
  and footnote semantics, hybrid OCR plus targeted vision proofing, epubcheck
  validation, and rendered PNG spot-checks.
user-invocable: true
---

# Ebook Pipeline (`ebook-pipeline`)

Produces publication-clean, universal EPUB 3.3 (+ `toc.ncx` fallback) and
searchable DjVu archives using a diffable XHTML5 intermediate workspace instead
of blind one-shot converters.

## Core Principles

- Never mutate original downloads in place; archive raw sources into `_sources/`
  with a `SHA256SUMS.txt` manifest before replacing reader-facing outputs.
- Work in a project-local `tmp/ebook-work/<book>/` workspace containing
  `book.json`, `chapters/chNNN.xhtml`, `images/`, and `styles/universal.css`.
- Keep CSS dark-mode safe: no hardcoded text or background colors and no fixed
  `px` body font sizes.
- For Romanian texts, eliminate all legacy cedilla diacritics (`ş`/`ţ`/`Ş`/`Ţ`)
  in favor of Unicode comma-below (`ș`/`ț`/`Ș`/`Ț`, NFC).
- Validate every EPUB with `epubcheck` (0 errors) and visually inspect rendered
  sample PNG pages via `read`.

## Prerequisites

- CLI tools: `pandoc`, `epubcheck`, `djvulibre` (`cjb2`, `c44`, `djvm`,
  `djvused`, `djvudump`, `djvutxt`, `ddjvu`), `ocrmypdf`, `tesseract` (with
  target language traineddata such as `ron` and `eng`), and `poppler`
  (`pdfinfo`, `pdftotext`, `pdftoppm`).
- Python 3.12+ environment with `beautifulsoup4`, `lxml`, `pymupdf`, `Pillow`, and
  `striprtf` (core normalization, auditing, and EPUB3
  packaging also run on Python stdlib alone).

## Layout and Entry Points

The implementation is the `ebook_pipeline/` Python package in this skill:
`constants`, `text`, `xhtml`, `inspection`, `extract`, `workspace` (normalize
and audit), `epub`, `djvu`, `verify`, and `cli`. Run it with any of:

- `ebook-pipeline <command>` (Nix package from `dots`, bundles the toolchain)
- `python3 -m ebook_pipeline <command>` from the skill directory
- `python3 ~/.agents/skills/ebook-pipeline/scripts/ebook_pipeline.py <command>`
  (thin compatibility shim used in the examples below)

## When to Prefer Existing Open-Source Tools

- **Existing valid EPUBs needing minor fixes:** prefer targeted edits with
  Calibre (`ebook-polish` / `ebook-edit`) or `bindery-cli` instead of full
  re-packaging when you do not need a clean-room XHTML5 rewrite.
- **Clean DOCX -> EPUB3:** `pandoc` handles structured import directly; use
  this pipeline when you also need Romanian diacritic normalization, custom
  chapter splitting, link-preservation audits, and `epubcheck` gating.
- **Public-domain English typography:** pair with `standardebooks/tools` (`se`)
  editorial linters.
- **Scanned PDF -> DjVu:** `build-djvu` prefers `pdf2djvu` + `ocrmypdf` when
  available on `PATH` and falls back to native `djvulibre` (`cjb2`/`c44`/
  `djvm`/`djvused`) on platforms like Apple Silicon where `pdf2djvu` has no
  Homebrew bottle.

## Workflow

1. **Inspect sources** (`inspect`):

   ```bash
   python3 ~/.agents/skills/ebook-pipeline/scripts/ebook_pipeline.py \
     inspect <book-dir-or-file>
   ```

   Compare word counts, image counts, scan-only vs text-layer PDFs, cedilla
   counts, and existing `epubcheck` errors. Pick the richest text source (for
   example, an illustrated `.docx` over a stripped `.epub`) and note scan-heavy
   PDFs that merit a companion `.djvu`.

2. **Extract to a diffable XHTML5 workspace** (`extract`):

   ```bash
   python3 ~/.agents/skills/ebook-pipeline/scripts/ebook_pipeline.py \
     extract <best-source> --out tmp/ebook-work/<slug> --lang ro \
     --cover <optional-cover.jpg>
   ```

   `extract` automatically:
   - unquotes percent-encoded EPUB paths and `#fragment` anchors,
   - drops repeated page-sized background images (`>= 15` identical copies, such
     as PDF parchment tiles) while keeping covers and unique illustrations,
   - OCRs image-only scanned EPUBs (`< 50` words and `>= 5` page scans) via
     parallel Tesseract with 2x upscaling and TSV paragraph reconstruction,
   - embeds `--cover` as the EPUB cover image when supplied.

   Review `book.json` and `chapters/`. If chapter boundaries were unstyled in
   the source (common in Word-exported EPUBs), split chapters cleanly at
   semantic headings (`CARTEA`, `CAPITOLUL`, Roman numerals, `ANEXA`) and
   update `book.json` hierarchy levels (`level`: 1, 2, 3).

3. **Normalize markup and typography** (`normalize`):

   ```bash
   python3 ~/.agents/skills/ebook-pipeline/scripts/ebook_pipeline.py \
     normalize tmp/ebook-work/<slug> --lang ro --strip-page-numbers
   ```

   Unwraps redundant inline font spans, converts legacy `<b>`/`<i>`/`<center>`
   and CSS-styled italics/bold/superscript/verse classes into semantic XHTML5,
   converts cedilla diacritics to comma-below (including `nav.xhtml` and NCX
   titles), strips bare and dash-wrapped page numbers (`- 1 -`) while keeping
   numeric links, heals baked-in PDF inline hyphens and PalmDOC `&#0;` leaks
   using book-corpus validation, rejoins broken mid-sentence paragraphs and
   mid-sentence chapter splits, splits giant single-chapter files on explicit
   headings, populates stub TOCs, and ensures every chapter is under 250 KB.

4. **Audit and run targeted vision proofing** (`audit`):

   ```bash
   python3 ~/.agents/skills/ebook-pipeline/scripts/ebook_pipeline.py \
     audit tmp/ebook-work/<slug> --pdf <optional-scan.pdf>
   ```

   Inspect `tmp/ebook-work/<slug>/qa_report.json`:
   - Confirm `cedilla_count == 0` (for `ro`), `missing_images == []`,
     `broken_links == []`, and `word_parity_ratio` near `1.0`.
   - For scan-derived or rough-OCR books, render flagged source PDF pages to
     PNG (`pdftoppm -png -r 200 -f <p> -l <p>`), inspect them with `read`, and
     patch exact fixes into `chapters/chNNN.xhtml`.

5. **Package universal EPUB 3.3 + NCX** (`build-epub`):

   ```bash
   python3 ~/.agents/skills/ebook-pipeline/scripts/ebook_pipeline.py \
     build-epub tmp/ebook-work/<slug> --out "<Author> - <Title>.epub"
   ```

6. **Build searchable DjVu for scanned/illustrated PDFs** (`build-djvu`):

   ```bash
   python3 ~/.agents/skills/ebook-pipeline/scripts/ebook_pipeline.py \
     build-djvu <scan.pdf> --out "<Author> - <Title>.djvu" \
     --lang ron+eng --dpi 200 --ocr auto
   ```

   Automatically runs `ocrmypdf` on image-only PDFs, uses `pdf2djvu` when
   installed or falls back to native `djvulibre` (`cjb2` for bitonal text pages
   and `c44` for illustrated color pages), and embeds both a UTF-8 hidden text
   layer and chapter bookmarks via `djvused`.

7. **Verify and visually spot-check** (`verify`):

   ```bash
   python3 ~/.agents/skills/ebook-pipeline/scripts/ebook_pipeline.py \
     verify "<Author> - <Title>.epub" --lang ro --render-dir tmp/renders/<slug>
   ```

   Confirm `passed: true`, zero `epubcheck` errors, and visually inspect the
   rendered PNG samples (cover, TOC, chapter opening, verse, map/illustration)
   with `read` before moving final files into the reader library.

## Library-Wide QA Checklist (Before Replacing Originals)

When processing a full library, run an independent read-only check against the
immutable originals covering:

- **Fidelity:** text recall, trigram order recall, zero lost valid internal
  links or TOC/nav entries, zero broken links/nav/images, `epubcheck` 0 errors,
  and zero cedillas (body + `nav.xhtml` + `toc.ncx`).
- **Readability:** zero image-only EPUBs, zero repeated page-background image
  bloat, low mid-sentence broken-paragraph rate, zero mid-sentence chapter
  splits, zero baked-in PDF line-break hyphens or PalmDOC `&#0;` leaks, and no
  stub (`<= 2` entry) TOCs or single-chapter dumps on full novels.
- **Covers & catalog:** visual contact-sheet check of every cover (no missing,
  auto-generated, text-page screenshot, or watermarked covers), internal EPUB
  `cover-image` metadata set, unified author names, and accurate series/volume
  grouping.
