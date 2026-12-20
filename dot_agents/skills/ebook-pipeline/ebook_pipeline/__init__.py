"""Reusable deterministic EPUB3 and DjVu production pipeline.

Supports inspecting source files, extracting into a diffable XHTML5 workspace
while preserving cross-chapter links and fragments, normalizing Romanian and
English typography and markup, auditing OCR/structure/link defects for targeted
vision proofing, atomically packaging universal EPUB 3.3 + nested NCX archives,
building searchable DjVu files with outlines from scanned PDFs, and verifying
outputs with epubcheck / djvulibre / rendered sample PNGs.
"""

from __future__ import annotations

from .cli import build_parser, main
from .constants import TEMPLATE_CSS
from .djvu import apply_djvu_outline, build_djvu
from .epub import build_epub
from .extract import extract_source
from .inspection import inspect_path
from .text import (
    dehyphenate_linebreaks,
    normalize_romanian_diacritics,
    normalize_text,
    safe_chapter_path,
    sanitize_id,
)
from .verify import verify_artifact
from .workspace import audit_workspace, normalize_workspace
from .xhtml import sanitize_html_fragment, split_large_xhtml_blocks, wrap_xhtml_document

__all__ = [
    "TEMPLATE_CSS",
    "apply_djvu_outline",
    "audit_workspace",
    "build_djvu",
    "build_epub",
    "build_parser",
    "dehyphenate_linebreaks",
    "extract_source",
    "inspect_path",
    "main",
    "normalize_romanian_diacritics",
    "normalize_text",
    "normalize_workspace",
    "safe_chapter_path",
    "sanitize_html_fragment",
    "sanitize_id",
    "split_large_xhtml_blocks",
    "verify_artifact",
    "wrap_xhtml_document",
]
