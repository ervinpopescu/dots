"""Text helpers: diacritics, dehyphenation, slugs, escaping, IDs, hashing."""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from collections import Counter
from pathlib import Path

from .constants import (
    CEDILLA_TABLE,
    RO_HYPHEN_PREFIXES,
    RO_INLINE_PREFIX_KEEP,
    RO_INLINE_SUFFIX_KEEP,
)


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
    # Fix unambiguous OCR 'l' for '1' in 4-digit historical years (e.g. l815, 1802-l885).
    out = re.sub(r"(?<!\w)l([4-9]\d{2})(?!\w)", r"1\1", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out


_WORD_RE = re.compile(r"\b[A-Za-zĂÂÎȘȚăâîșț]{2,}\b")
_HYPHEN_WORD_RE = re.compile(r"\b([A-Za-zĂÂÎȘȚăâîșț]+)-([a-zăâîșț]+)\b")
_SPACED_HYPHEN_RE = re.compile(r"\b([A-Za-zĂÂÎȘȚăâîșț]{3,})-\s+([a-zăâîșț]{3,})\b")
_HTML_LEAK_RE = re.compile(r'(?:p\s+)?height="0pt"\s+width="1em"\s+align="[^"]*"\s*>?')


def build_word_freq(texts: list[str]) -> Counter[str]:
    """Count unhyphenated alphabetic words across a book for corpus validation."""
    freq: Counter[str] = Counter()
    for t in texts:
        stripped = _HYPHEN_WORD_RE.sub(" ", t)
        for w in _WORD_RE.findall(stripped):
            if "&#0;" not in w:
                freq[w.lower()] += 1
    return freq


def inline_hyphen_density(texts: list[str], word_freq: Counter[str]) -> float:
    """Estimate baked-in PDF line-break hyphen density per 1,000 words."""
    total_words = 0
    suspect = 0
    for t in texts:
        total_words += len(t.split())
        for m in _HYPHEN_WORD_RE.finditer(t):
            ll, rl = m.group(1).lower(), m.group(2).lower()
            if ll in RO_INLINE_PREFIX_KEEP or rl in RO_INLINE_SUFFIX_KEEP or len(rl) <= 1:
                continue
            if word_freq[ll + rl] >= 1 or (
                len(ll) >= 2 and len(rl) >= 2 and (word_freq[ll] == 0 or word_freq[rl] == 0)
            ):
                suspect += 1
    return (suspect * 1000.0 / total_words) if total_words >= 500 else 0.0


def dehyphenate_inline_text(text: str, word_freq: Counter[str]) -> str:
    """Rejoin baked-in PDF line-break hyphens while guarding clitics and compounds."""

    def _repl(m: re.Match[str]) -> str:
        left, right = m.group(1), m.group(2)
        ll, rl = left.lower(), right.lower()
        if ll in RO_INLINE_PREFIX_KEEP or rl in RO_INLINE_SUFFIX_KEEP or len(rl) <= 1:
            return m.group(0)
        if word_freq[ll + rl] >= 1:
            return left + right
        if word_freq[ll] >= 3 and word_freq[rl] >= 3:
            return m.group(0)
        if (word_freq[ll] == 0 or word_freq[rl] == 0) and len(ll) >= 2 and len(rl) >= 2:
            return left + right
        return m.group(0)

    return _HYPHEN_WORD_RE.sub(_repl, text)


def dehyphenate_spaced_inline(text: str, word_freq: Counter[str]) -> str:
    """Rejoin isolated OCR 'word- part' splits only when the joined word is corpus-attested."""

    def _repl(m: re.Match[str]) -> str:
        left, right = m.group(1), m.group(2)
        ll, rl = left.lower(), right.lower()
        if ll in RO_INLINE_PREFIX_KEEP or rl in RO_INLINE_SUFFIX_KEEP:
            return m.group(0)
        if word_freq[ll + rl] >= 1:
            return left + right
        return m.group(0)

    return _SPACED_HYPHEN_RE.sub(_repl, text)


def clean_palmdoc_null_leaks(text: str, word_freq: Counter[str]) -> str:
    """Strip Mobipocket PalmDOC &#0; LZ77 back-reference leaks verified against book vocab."""
    if "&#0;" not in text and 'height="0pt"' not in text:
        return text
    cleaned = _HTML_LEAK_RE.sub("", text)
    if "&#0;" not in cleaned:
        return cleaned
    out: list[str] = []
    pos = 0
    for m in re.finditer(r"&#0;", cleaned):
        out.append(cleaned[pos : m.start()])
        before = "".join(out)
        rem = cleaned[m.end() :]
        ml = re.search(r"([A-Za-zĂÂÎȘȚăâîșț]*)$", before)
        left = ml.group(1) if ml else ""
        best_skip: int | None = None
        for target_b in (3, 4, 5, 6, 2):
            bcount = 0
            skip = 0
            while skip < len(rem) and bcount < target_b:
                ch_b = len(rem[skip].encode("utf-8"))
                if bcount + ch_b > target_b:
                    break
                bcount += ch_b
                skip += 1
            if bcount != target_b:
                continue
            after = rem[skip:]
            mr = re.match(r"([A-Za-zĂÂÎȘȚăâîșț]*)", after)
            right = mr.group(1) if mr else ""
            if left and right:
                if word_freq[(left + right).lower()] >= 1:
                    best_skip = skip
                    break
            elif not left and right:
                if word_freq[right.lower()] >= 2 and (
                    not before or before[-1].isspace() or before[-1] in "—–-(„\"'"
                ):
                    best_skip = skip
                    break
            elif (
                left
                and not right
                and word_freq[left.lower()] >= 2
                and (not after or after[0].isspace() or after[0] in '.,;:?!…"”)')
            ):
                best_skip = skip
                break
        pos = m.end() + (best_skip if best_skip is not None else 0)
    out.append(cleaned[pos:])
    return "".join(out)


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
