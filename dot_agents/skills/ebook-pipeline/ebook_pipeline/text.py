"""Text helpers: diacritics, dehyphenation, slugs, escaping, IDs, hashing."""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from pathlib import Path

from .constants import CEDILLA_TABLE, RO_HYPHEN_PREFIXES


def sha256_file(path: Path) -> str:
    """Return hex SHA-256 digest of a file."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_chapter_path(ch_dir: Path, filename: str) -> Path:
    """Resolve a chapter path and ensure it stays strictly inside ch_dir."""
    base = ch_dir.resolve()
    candidate = ch_dir / filename
    if candidate.is_symlink():
        raise ValueError(f"Symlink chapter path is not allowed: {filename}")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(base) or resolved == base:
        raise ValueError(f"Chapter path escapes chapters/ directory: {filename}")
    return resolved


def normalize_romanian_diacritics(text: str) -> str:
    """Convert legacy cedilla ş/ţ to Unicode comma-below ș/ț and NFC-normalize."""
    return unicodedata.normalize("NFC", text).translate(CEDILLA_TABLE)


def dehyphenate_linebreaks(text: str) -> str:
    """Rejoin words split by OCR/PDF line-end hyphens while keeping genuine hyphens."""

    def _repl(match: re.Match[str]) -> str:
        left, right = match.group(1), match.group(2)
        if left.lower() in RO_HYPHEN_PREFIXES or len(right) == 1:
            return f"{left}-{right}"
        if right and right[0].isupper():
            return f"{left}-{right}"
        return f"{left}{right}"

    return re.sub(
        r"([A-Za-zĂÂÎȘȚăâîșț]{1,})-[ \t]*\n[ \t]*([a-zăâîșț]{1,})",
        _repl,
        text,
    )


def normalize_text(text: str, lang: str = "ro", dehyphenate: bool = True) -> str:
    """Apply deterministic text cleanup without mutating XML/HTML syntax."""
    out = unicodedata.normalize("NFC", text)
    out = out.replace("\r\n", "\n").replace("\r", "\n")
    out = out.replace("\u00ad", "").replace("\u200b", "").replace("\ufeff", "")
    if lang.lower().startswith("ro"):
        out = out.translate(CEDILLA_TABLE)
    if dehyphenate:
        out = dehyphenate_linebreaks(out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out


def slugify(value: str) -> str:
    """Return an ASCII-safe identifier slug."""
    norm = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    norm = re.sub(r"[^a-zA-Z0-9]+", "-", norm).strip("-").lower()
    return norm or "book"


def xml_escape_text(value: str) -> str:
    return html.escape(value, quote=False)


def xml_escape_attr(value: str) -> str:
    return html.escape(value, quote=True)


def sanitize_id(raw_id: str) -> str:
    """Convert a source XML/HTML ID into a deterministic, collision-free EPUB 3.3 NCName."""
    raw = str(raw_id)
    clean = re.sub(r"[^A-Za-z0-9_.-]", "_", raw)
    needs_prefix = not clean or not re.match(r"^[A-Za-z_]", clean)
    if clean != raw or needs_prefix:
        suffix = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
        base = f"id_{clean}" if needs_prefix else clean
        return f"{base}_{suffix}"
    return clean


def _build_document_id_map(raw_ids: list[str]) -> dict[str, str]:
    """Reserve valid NCNames first, then allocate injective replacement IDs for all others."""
    ncname_re = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
    mapping: dict[str, str] = {}
    used: set[str] = set()
    unique_raw = list(dict.fromkeys(str(r) for r in raw_ids if r))
    for raw in unique_raw:
        if ncname_re.fullmatch(raw):
            mapping[raw] = raw
            used.add(raw)
    for raw in unique_raw:
        if raw in mapping:
            continue
        cand = sanitize_id(raw)
        if cand in used:
            idx = 2
            while f"{cand}_{idx}" in used:
                idx += 1
            cand = f"{cand}_{idx}"
        mapping[raw] = cand
        used.add(cand)
    return mapping
