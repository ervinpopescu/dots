"""Command-line interface."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .djvu import build_djvu
from .epub import build_epub
from .extract import extract_source
from .inspection import inspect_path
from .text import sha256_file
from .verify import verify_artifact
from .workspace import audit_workspace, normalize_workspace


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ebook-pipeline", description="Deterministic EPUB3 and DjVu pipeline CLI."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Inspect source files or a directory.")
    p_ins.add_argument("target", type=Path)

    p_ext = sub.add_parser("extract", help="Extract source into a diffable XHTML5 workspace.")
    p_ext.add_argument("source", type=Path)
    p_ext.add_argument("--out", type=Path, required=True)
    p_ext.add_argument("--lang", default="ro")
    p_ext.add_argument("--title", default=None)
    p_ext.add_argument("--author", default=None)
    p_ext.add_argument("--cover", type=Path, default=None)
    p_ext.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing workspace (must contain book.json).",
    )

    p_norm = sub.add_parser("normalize", help="Normalize XHTML chapters in a workspace.")
    p_norm.add_argument("work_dir", type=Path)
    p_norm.add_argument("--lang", default=None)
    p_norm.add_argument("--strip-page-numbers", action="store_true")

    p_aud = sub.add_parser("audit", help="Audit workspace and emit qa_report.json.")
    p_aud.add_argument("work_dir", type=Path)
    p_aud.add_argument("--allowlist", type=Path, default=None)
    p_aud.add_argument("--pdf", type=Path, default=None)

    p_epub = sub.add_parser("build-epub", help="Package workspace as universal EPUB 3.3 + NCX.")
    p_epub.add_argument("work_dir", type=Path)
    p_epub.add_argument("--out", type=Path, required=True)

    p_djvu = sub.add_parser("build-djvu", help="Build searchable DjVu from scanned PDF.")
    p_djvu.add_argument("input_pdf", type=Path)
    p_djvu.add_argument("--out", type=Path, required=True)
    p_djvu.add_argument("--lang", default="ron+eng")
    p_djvu.add_argument("--dpi", type=int, default=200)
    p_djvu.add_argument("--ocr", choices=("auto", "force", "none"), default="auto")
    p_djvu.add_argument("--bookmarks", type=Path, default=None)
    p_djvu.add_argument("--workers", type=int, default=4)

    p_ver = sub.add_parser("verify", help="Validate EPUB/DjVu and render sample PNGs.")
    p_ver.add_argument("artifact", type=Path)
    p_ver.add_argument("--lang", default="ro")
    p_ver.add_argument("--render-dir", type=Path, default=None)
    p_ver.add_argument("--sample-pages", type=int, default=4)
    p_ver.add_argument("--require-outline", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "inspect":
        out = inspect_path(args.target)
    elif args.command == "extract":
        out = extract_source(
            args.source,
            args.out,
            lang=args.lang,
            title=args.title,
            author=args.author,
            cover=args.cover,
            force=args.force,
        )
    elif args.command == "normalize":
        out = normalize_workspace(
            args.work_dir, lang=args.lang, strip_page_numbers=args.strip_page_numbers
        )
    elif args.command == "audit":
        out = audit_workspace(args.work_dir, allowlist_path=args.allowlist, pdf_path=args.pdf)
    elif args.command == "build-epub":
        built = build_epub(args.work_dir, args.out)
        out = {
            "output": str(built),
            "size_bytes": built.stat().st_size,
            "sha256": sha256_file(built),
        }
    elif args.command == "build-djvu":
        out = build_djvu(
            args.input_pdf,
            args.out,
            lang=args.lang,
            dpi=args.dpi,
            ocr_mode=args.ocr,
            bookmarks_path=args.bookmarks,
            workers=args.workers,
        )
    elif args.command == "verify":
        out = verify_artifact(
            args.artifact,
            lang=args.lang,
            render_dir=args.render_dir,
            sample_pages=args.sample_pages,
            require_outline=args.require_outline,
        )
    else:
        return 2

    print(json.dumps(out, indent=2, ensure_ascii=False))
    if args.command == "verify" and not out.get("passed", False):
        return 1
    return 0
