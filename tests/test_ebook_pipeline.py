"""Tests for the ebook_pipeline package in dot_agents/skills/ebook-pipeline/."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / "dot_agents" / "skills" / "ebook-pipeline"
sys.path.insert(0, str(SKILL_DIR))

ep = importlib.import_module("ebook_pipeline")
djvu_mod = importlib.import_module("ebook_pipeline.djvu")
extract_mod = importlib.import_module("ebook_pipeline.extract")
xhtml_mod = importlib.import_module("ebook_pipeline.xhtml")


@pytest.mark.parametrize(
    "cmd",
    [
        [sys.executable, str(SKILL_DIR / "scripts" / "ebook_pipeline.py"), "--help"],
        [sys.executable, "-m", "ebook_pipeline", "--help"],
    ],
)
def test_entry_points_expose_cli(cmd: list[str]) -> None:
    res = subprocess.run(cmd, capture_output=True, text=True, cwd=SKILL_DIR, check=False)
    assert res.returncode == 0, res.stderr
    for sub in ("inspect", "extract", "build-epub", "build-djvu", "verify"):
        assert sub in res.stdout


def test_normalize_romanian_diacritics_preserves_utf8() -> None:
    src = "Şi ţara Pământului de Mijloc - Húrin, Túrin, Númenor, Lórien."
    out = ep.normalize_romanian_diacritics(src)
    assert "ş" not in out and "ţ" not in out and "Ş" not in out and "Ţ" not in out
    assert out.startswith("Și țara Pământului")
    assert "Húrin, Túrin, Númenor, Lórien" in out


def test_dehyphenate_rejoins_breaks_and_keeps_genuine_hyphens() -> None:
    src = "într-\no poveste minuna-\ntă s-a întors din Pământul-de-Mijloc"
    out = ep.dehyphenate_linebreaks(src)
    assert "într-o" in out
    assert "minunată" in out
    assert "s-a" in out
    assert "Pământul-de-Mijloc" in out


def test_build_epub_valid_structure_nested_ncx_and_audit(tmp_path: Path) -> None:
    work = tmp_path / "work"
    ch_dir = work / "chapters"
    st_dir = work / "styles"
    ch_dir.mkdir(parents=True)
    st_dir.mkdir(parents=True)
    shutil.copy2(ep.TEMPLATE_CSS, st_dir / "universal.css")

    ch1 = ep.wrap_xhtml_document(
        "Partea I",
        "<h1>Partea I</h1>\n<p>Introducere.</p>",
        lang="ro",
        epub_type="part",
    )
    ch2 = ep.wrap_xhtml_document(
        "Capitolul I",
        "<h2>Capitolul I</h2>\n"
        "<p>Şi Húrin privi spre Númenor şi Lórien.</p>\n"
        '<blockquote class="verse"><p>Un inel să le stăpânească,</p>'
        "<p>Un inel să le găsească.</p></blockquote>",
        lang="ro",
        epub_type="chapter",
    )
    (ch_dir / "ch001.xhtml").write_text(ch1, encoding="utf-8")
    (ch_dir / "ch002.xhtml").write_text(ch2, encoding="utf-8")
    meta = {
        "title": "Test Book",
        "author": "Test Author",
        "language": "ro",
        "identifier": "urn:uuid:12345678-1234-5678-1234-567812345678",
        "cover": None,
        "source_words": 20,
        "source_internal_links": 0,
        # Level jump 1 -> 3 must clamp cleanly to 1 -> 2 without invalid <ol> nesting.
        "chapters": [
            {"file": "ch001.xhtml", "title": "Partea I", "level": 1, "epub_type": "part"},
            {"file": "ch002.xhtml", "title": "Capitolul I", "level": 3, "epub_type": "chapter"},
        ],
    }
    (work / "book.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    ep.normalize_workspace(work, lang="ro")
    report = ep.audit_workspace(work)
    assert report["cedilla_count"] == 0
    assert report["missing_images"] == []
    assert report["broken_links"] == []
    assert report["suspect_ocr_chapters"] == []

    out_epub = tmp_path / "out.epub"
    ep.build_epub(work, out_epub)
    assert out_epub.is_file()

    with zipfile.ZipFile(out_epub) as zf:
        names = zf.namelist()
        assert names[0] == "mimetype"
        assert zf.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"
        ncx = zf.read("OEBPS/toc.ncx").decode("utf-8")
        assert 'name="dtb:depth" content="2"' in ncx
        # Nested navPoint: np-2 appears inside np-1 before the closing </navPoint>.
        assert ncx.index('id="np-2"') < ncx.index("</navPoint>")
        ch_text = zf.read("OEBPS/chapters/ch002.xhtml").decode("utf-8")
        assert "Și Húrin privi spre Númenor și Lórien." in ch_text

    if shutil.which("epubcheck"):
        ec = subprocess.run(
            ["epubcheck", str(out_epub)], capture_output=True, text=True, check=False
        )
        assert ec.returncode == 0, ec.stdout + "\n" + ec.stderr


def test_split_large_xhtml_preserves_multiline_table() -> None:
    table = "<table>\n<tr><td>A</td><td>B</td></tr>\n<tr><td>C</td><td>D</td></tr>\n</table>"
    big = "\n".join([f"<p>Paragraf {i} {'x' * 80}</p>" for i in range(15)] + [table])
    chunks = ep.split_large_xhtml_blocks([("Capitol", big)], max_bytes=900)
    assert len(chunks) >= 2
    # Table must stay intact inside one chunk (never cut mid-table).
    table_chunks = [b for _, b in chunks if "<table" in b]
    assert len(table_chunks) == 1
    assert "</table>" in table_chunks[0]


def test_djvu_text_and_outline_sexp() -> None:
    txt = djvu_mod._page_words_to_djvu_txt(
        [(10.0, 20.0, 50.0, 35.0, "Şi"), (60.0, 20.0, 120.0, 35.0, "Númenor")],
        pdf_w=200.0,
        pdf_h=300.0,
        img_w=400,
        img_h=600,
        lang="ro",
    )
    assert '(word 20 530 100 560 "Și")' in txt
    assert '(word 120 530 240 560 "Númenor")' in txt

    outline = djvu_mod._build_djvu_outline_sexp([{"title": "Capitolul I", "page": 3}])
    assert '("Capitolul I" "#3")' in outline


def test_map_bounded_keeps_order_and_caps_producer_lead() -> None:
    done: list[int] = []
    max_lead = 0

    def produce():
        nonlocal max_lead
        for i in range(30):
            max_lead = max(max_lead, i - len(done))
            yield i

    def work(i: int) -> int:
        done.append(i)
        return i * 2

    with ThreadPoolExecutor(max_workers=2) as ex:
        out = djvu_mod._map_bounded(ex, produce(), work, 4)
    assert out == [i * 2 for i in range(30)]
    assert max_lead <= 4


def test_build_epub_handles_pre_1980_css_and_keeps_normal_file_mode(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "chapters").mkdir(parents=True)
    (work / "styles").mkdir()
    css = work / "styles" / "universal.css"
    shutil.copyfile(ep.TEMPLATE_CSS, css)
    os.utime(css, (0, 0))  # Nix-store style 1970 mtime
    (work / "chapters" / "ch001.xhtml").write_text(
        ep.wrap_xhtml_document("Ch", "<p>Text</p>", lang="en"), encoding="utf-8"
    )
    meta = {"title": "T", "chapters": [{"file": "ch001.xhtml", "title": "Ch", "level": 1}]}
    (work / "book.json").write_text(json.dumps(meta), encoding="utf-8")

    out_epub = tmp_path / "out.epub"
    ep.build_epub(work, out_epub)
    ref = tmp_path / "ref.txt"
    ref.write_text("", encoding="utf-8")
    assert stat.S_IMODE(out_epub.stat().st_mode) == stat.S_IMODE(ref.stat().st_mode)
    with zipfile.ZipFile(out_epub) as zf:
        assert zf.testzip() is None


def test_strip_page_numbers_keeps_following_text() -> None:
    out = xhtml_mod._sanitize_xml_stdlib(
        "<p>Intro</p><p>12</p>tail words<p>More</p>", lang="en", strip_page_numbers=True
    )
    assert "tail words" in out
    assert "<p>12</p>" not in out


def test_resolve_workspace_links_preserves_id_and_blocks_ambiguous_bare_ids(
    tmp_path: Path,
) -> None:
    work = tmp_path / "work"
    ch_dir = work / "chapters"
    ch_dir.mkdir(parents=True)
    (ch_dir / "ch001.xhtml").write_text(
        ep.wrap_xhtml_document(
            "Ch 1",
            '<p>See <a href="#fn1">note</a>, <a href="#dup">ambiguous</a>, '
            '<a href="ch002.xhtml#missing" id="keepme">badfrag</a>, '
            '<a href="file:///bad">file</a>.</p>',
        ),
        encoding="utf-8",
    )
    (ch_dir / "ch002.xhtml").write_text(
        ep.wrap_xhtml_document("Notes", '<p id="fn1">Footnote body.</p><p id="dup">A</p>'),
        encoding="utf-8",
    )
    (ch_dir / "ch003.xhtml").write_text(
        ep.wrap_xhtml_document("More", '<p id="dup">B</p>'),
        encoding="utf-8",
    )
    stats = extract_mod._resolve_workspace_links(
        work, ["ch001.xhtml", "ch002.xhtml", "ch003.xhtml"]
    )
    out = (ch_dir / "ch001.xhtml").read_text(encoding="utf-8")
    assert 'href="ch002.xhtml#fn1"' in out
    # Ambiguous bare #dup must not be blindly redirected to ch002.
    assert "#dup" not in out
    # Missing fragment must not redirect to top of ch002, and id="keepme" must survive.
    assert '<span id="keepme">badfrag</span>' in out
    assert "file:///bad" not in out
    assert stats["unwrapped_links"] == 3
    reasons = {r["href"]: r["reason"] for r in stats["removed_links"]}
    assert reasons == {
        "#dup": "ambiguous_fragment",
        "ch002.xhtml#missing": "missing_target_fragment",
        "file:///bad": "illegal_href",
    }


def test_safe_chapter_path_rejects_traversal_and_symlinks(tmp_path: Path) -> None:
    ch_dir = tmp_path / "chapters"
    ch_dir.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("nope", encoding="utf-8")
    link = ch_dir / "evil.xhtml"
    link.symlink_to(outside)

    with pytest.raises(ValueError):
        ep.safe_chapter_path(ch_dir, "../secret.txt")
    with pytest.raises(ValueError):
        ep.safe_chapter_path(ch_dir, "evil.xhtml")


def test_extract_refuses_overwrite_without_force_and_audit_catches_braces(tmp_path: Path) -> None:
    work = tmp_path / "existing"
    work.mkdir()
    (work / "marker.txt").write_text("manual edits", encoding="utf-8")
    dummy = tmp_path / "book.epub"
    dummy.write_bytes(b"not-a-zip")

    with pytest.raises(FileExistsError):
        ep.extract_source(dummy, work, force=False)
    assert (work / "marker.txt").read_text(encoding="utf-8") == "manual edits"
    # --force must not replace a directory that is not an ebook workspace.
    with pytest.raises(FileExistsError, match="no book.json"):
        ep.extract_source(dummy, work, force=True)
    assert (work / "marker.txt").read_text(encoding="utf-8") == "manual edits"

    # Audit catches `{` inside OCR words like JSo{ia and same-file broken #fragments.
    w2 = tmp_path / "audit_w"
    (w2 / "chapters").mkdir(parents=True)
    (w2 / "chapters/ch001.xhtml").write_text(
        ep.wrap_xhtml_document("Ch1", '<p>JSo{ia <a href="#nope">ref</a></p>'),
        encoding="utf-8",
    )
    (w2 / "book.json").write_text(
        json.dumps(
            {
                "title": "Test",
                "author": "Unknown",
                "language": "ro",
                "source_words": 2,
                "source_internal_links": 1,
                "chapters": [{"file": "ch001.xhtml", "title": "Ch1", "level": 1}],
            }
        ),
        encoding="utf-8",
    )
    rep = ep.audit_workspace(w2)
    assert rep["broken_links"] == [{"file": "ch001.xhtml", "href": "#nope"}]
    assert len(rep["suspect_ocr_chapters"]) == 1


def test_sanitize_id_disambiguates_non_ascii_and_extract_blocks_source_overlap(
    tmp_path: Path,
) -> None:
    assert ep.sanitize_id("ș") != ep.sanitize_id("ț")
    assert ep.sanitize_id("1") != ep.sanitize_id("id_1")
    assert ep.sanitize_id("plain_id-1") == "plain_id-1"

    out_dir = tmp_path / "work"
    out_dir.mkdir()
    src_inside = out_dir / "book.epub"
    src_inside.write_bytes(b"dummy")
    with pytest.raises(ValueError, match="must not contain"):
        ep.extract_source(src_inside, out_dir, force=True)


def test_stdlib_sanitizer_strips_scripts_and_unsafe_attrs() -> None:
    raw = (
        '<p onclick="evil()" style="color:red">Hello '
        '<a href="javascript:alert(1)">bad</a> '
        '<a href="data:text/html,&lt;script&gt;alert(1)&lt;/script&gt;">data</a></p>'
        "<script>alert(1)</script>"
    )
    out = xhtml_mod._sanitize_xml_stdlib(raw, lang="en")
    assert "<script" not in out
    assert "onclick" not in out
    assert "style=" not in out
    assert "javascript:" not in out
    assert "data:text/html" not in out
    assert "Hello" in out


def test_normalize_workspace_preserves_removed_links_across_reruns(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "chapters").mkdir(parents=True)
    (work / "chapters/ch001.xhtml").write_text(
        ep.wrap_xhtml_document(
            "Ch1",
            '<p><a href="missing.xhtml#x">dead1</a> and <a href="missing.xhtml#x">dead2</a></p>',
            lang="en",
        ),
        encoding="utf-8",
    )
    (work / "book.json").write_text(
        json.dumps(
            {
                "title": "Rerun Test",
                "author": "Test",
                "language": "en",
                "chapters": [{"file": "ch001.xhtml", "title": "Ch1", "level": 1}],
            }
        ),
        encoding="utf-8",
    )
    res1 = ep.normalize_workspace(work, lang="en")
    res2 = ep.normalize_workspace(work, lang="en")
    rep = ep.audit_workspace(work)
    expected = [
        {"file": "ch001.xhtml", "href": "missing.xhtml#x", "reason": "missing_target_file"},
        {"file": "ch001.xhtml", "href": "missing.xhtml#x", "reason": "missing_target_file"},
    ]
    assert res1["removed_links"] == expected
    assert res2["removed_links"] == expected
    assert rep["removed_links"] == expected


def test_adversarial_id_collision_routes_both_links_to_distinct_targets(tmp_path: Path) -> None:
    colliding = ep.sanitize_id("1")
    raw = (
        f'<p><a href="#1">to-num</a> and <a href="#{colliding}">to-literal</a></p>'
        f'<p id="1">Numeric target</p><p id="{colliding}">Literal target</p>'
    )
    sanitizers = [("stdlib", xhtml_mod._sanitize_xml_stdlib)]
    if importlib.util.find_spec("bs4") is not None:
        sanitizers.append(("bs4", ep.sanitize_html_fragment))

    for _, fn in sanitizers:
        clean = fn(raw, lang="en")
        assert f'id="{colliding}"' in clean
        assert f'href="#{colliding}"' in clean
        assert f'id="{colliding}_2"' in clean
        assert f'href="#{colliding}_2"' in clean

    if importlib.util.find_spec("bs4") is None:
        return

    src_epub = tmp_path / "collide.epub"
    with zipfile.ZipFile(src_epub, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OPS/pkg.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            "OPS/pkg.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>Collide</dc:title><dc:creator>Test</dc:creator>"
            "<dc:language>en</dc:language></metadata><manifest>"
            '<item id="c1" href="p1.html" media-type="application/xhtml+xml"/>'
            '<item id="c2" href="notes.html" media-type="application/xhtml+xml"/>'
            '</manifest><spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>',
        )
        zf.writestr(
            "OPS/p1.html",
            f'<html><body><p><a href="notes.html#1">n1</a> '
            f'<a href="notes.html#{colliding}">n2</a></p></body></html>',
        )
        zf.writestr(
            "OPS/notes.html",
            f'<html><body><p id="1">First</p><p id="{colliding}">Second</p></body></html>',
        )

    work = tmp_path / "work"
    ep.extract_source(src_epub, work, lang="en")
    ep.normalize_workspace(work, lang="en")
    rep = ep.audit_workspace(work)
    assert rep["broken_links"] == []
    assert rep["lost_internal_links"] == 0
    ch1 = (work / "chapters/ch001.xhtml").read_text(encoding="utf-8")
    ch2 = (work / "chapters/ch002.xhtml").read_text(encoding="utf-8")
    assert f'href="ch002.xhtml#{colliding}_2"' in ch1
    assert f'href="ch002.xhtml#{colliding}"' in ch1
    assert f'id="{colliding}_2">First' in ch2
    assert f'id="{colliding}">Second' in ch2


def test_epub_extract_preserves_cross_file_links_and_backlinks(tmp_path: Path) -> None:
    if importlib.util.find_spec("bs4") is None:
        pytest.skip("bs4 not installed in stdlib-only test venv")

    src_epub = tmp_path / "source.epub"
    with zipfile.ZipFile(src_epub, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OPS/pkg.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            "OPS/pkg.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>Cross Ref Book</dc:title><dc:creator>Author One</dc:creator>"
            "<dc:creator>Author Two</dc:creator><dc:language>en</dc:language></metadata>"
            "<manifest>"
            '<item id="c1" href="text/p1.html" media-type="application/xhtml+xml"/>'
            '<item id="c2" href="text/notes.html" media-type="application/xhtml+xml"/>'
            "</manifest>"
            '<spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>',
        )
        zf.writestr(
            "OPS/text/p1.html",
            '<html><body><h1>Part 1</h1><p>Text<a id="ref1" href="notes.html#n1">1</a>'
            ' and <a id="shared" href="#shared">self</a>.</p></body></html>',
        )
        zf.writestr(
            "OPS/text/notes.html",
            '<html><body><h1>Notes</h1><p id="n1">Note text '
            '<a href="p1.html#ref1">back</a></p><p id="shared">dup</p></body></html>',
        )

    work = tmp_path / "work"
    meta = ep.extract_source(src_epub, work, lang="en")
    assert meta["author"] == "Author One; Author Two"
    ep.normalize_workspace(work, lang="en")
    rep = ep.audit_workspace(work)
    assert rep["broken_links"] == []
    assert rep["lost_internal_links"] == 0
    assert rep["final_internal_links"] == 3
    ch1 = (work / "chapters/ch001.xhtml").read_text(encoding="utf-8")
    ch2 = (work / "chapters/ch002.xhtml").read_text(encoding="utf-8")
    assert 'href="ch002.xhtml#n1"' in ch1
    assert 'href="ch001.xhtml#ref1"' in ch2

    out_epub = tmp_path / "built.epub"
    ep.build_epub(work, out_epub)
    with zipfile.ZipFile(out_epub) as zf:
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
        assert "<dc:creator>Author One</dc:creator>" in opf
        assert "<dc:creator>Author Two</dc:creator>" in opf


def test_foreign_svg_and_mathml_sanitization_and_opf_properties(tmp_path: Path) -> None:
    raw = (
        '<p><a href="data:text/html;base64,PGI+eDwvYj4=">unsafe</a></p>'
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10" onload="evil()">'
        '<script>bad()</script><rect width="10" height="10" onclick="bad()" /></svg>'
        '<math xmlns="http://www.w3.org/1998/Math/MathML" onmouseover="bad()">'
        "<mi>x</mi></math>"
    )
    sanitizers = [("stdlib", xhtml_mod._sanitize_xml_stdlib)]
    if importlib.util.find_spec("bs4") is not None:
        sanitizers.append(("bs4", ep.sanitize_html_fragment))

    for mode, fn in sanitizers:
        clean = fn(raw, lang="en")
        assert "<script" not in clean
        assert "onload" not in clean
        assert "onclick" not in clean
        assert "onmouseover" not in clean
        assert "data:text/html" not in clean
        assert "svg" in clean and "rect" in clean and "math" in clean and ">x<" in clean
        assert 'viewBox="0 0 10 10"' in clean

        work = tmp_path / f"work_{mode}"
        (work / "chapters").mkdir(parents=True)
        (work / "chapters/ch001.xhtml").write_text(
            ep.wrap_xhtml_document("Diagrams", clean, lang="en"),
            encoding="utf-8",
        )
        (work / "book.json").write_text(
            json.dumps(
                {
                    "title": "Diagrams",
                    "author": "A; B",
                    "language": "en",
                    "chapters": [{"file": "ch001.xhtml", "title": "Diagrams", "level": 1}],
                }
            ),
            encoding="utf-8",
        )
        out_epub = tmp_path / f"diag_{mode}.epub"
        ep.build_epub(work, out_epub)
        with zipfile.ZipFile(out_epub) as zf:
            opf = zf.read("OEBPS/content.opf").decode("utf-8")
            assert 'properties="svg mathml"' in opf


def test_rotated_pdf_display_words_match_pixmap() -> None:
    if importlib.util.find_spec("pymupdf") is None:
        pytest.skip("pymupdf not installed in stdlib-only test venv")
    import pymupdf  # type: ignore[import-not-found]

    doc = pymupdf.open()
    page = doc.new_page(width=200, height=300)
    page.insert_text((20, 40), "TOPLEFT")
    page.set_rotation(90)
    buf = doc.tobytes()
    doc.close()

    doc2 = pymupdf.open("pdf", buf)
    p2 = doc2[0]
    words = djvu_mod._extract_pdf_display_words(p2)
    doc2.close()
    assert len(words) == 1
    x0, y0, x1, y1, text = words[0]
    assert text == "TOPLEFT"
    # After 90 deg CW rotation of (200x300) -> (300x200), top-left moves to top-right.
    assert x0 > 240 and x1 <= 285
    assert y0 >= 15 and y1 <= 80


def test_epub_percent_encoded_links_body_id_fragment_toc_and_numeric_links(
    tmp_path: Path,
) -> None:
    if importlib.util.find_spec("bs4") is None:
        pytest.skip("bs4 not installed in stdlib-only test venv")

    src_epub = tmp_path / "complex.epub"
    with zipfile.ZipFile(src_epub, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>Complex Links</dc:title><dc:creator>Author</dc:creator>"
            "<dc:language>ro</dc:language></metadata>"
            "<manifest>"
            '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
            '<item id="c1" href="Text/Part%201%2c%20Intro.html" media-type="application/xhtml+xml"/>'
            '<item id="c2" href="Text/Part%202%2c%20Notes.html" media-type="application/xhtml+xml"/>'
            "</manifest>"
            '<spine toc="ncx"><itemref idref="c1"/><itemref idref="c2"/></spine></package>',
        )
        zf.writestr(
            "OEBPS/toc.ncx",
            '<?xml version="1.0"?>'
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
            '<head><meta name="dtb:uid" content="u1"/></head>'
            "<docTitle><text>Complex Links</text></docTitle>"
            "<navMap>"
            '<navPoint id="n1" playOrder="1"><navLabel><text>Sec A</text></navLabel>'
            '<content src="Text/Part%201%2c%20Intro.html#sec_a"/></navPoint>'
            '<navPoint id="n2" playOrder="2"><navLabel><text>Sec B1</text></navLabel>'
            '<content src="Text/Part%201%2c%20Intro.html#sec_b"/></navPoint>'
            '<navPoint id="n3" playOrder="2"><navLabel><text>Sec B2</text></navLabel>'
            '<content src="Text/Part%201%2c%20Intro.html#sec_b"/></navPoint>'
            '<navPoint id="n4" playOrder="3"><navLabel><text>Notes</text></navLabel>'
            '<content src="Text/Part%202%2c%20Notes.html"/></navPoint>'
            "</navMap></ncx>",
        )
        zf.writestr(
            "OEBPS/Text/Part 1, Intro.html",
            '<html xmlns="http://www.w3.org/1999/xhtml"><body id="filepos103">'
            '<h1 id="sec_a">Sec A</h1>'
            "<p>42</p>"
            '<p><a href="Part%202%2c%20Notes.html#fn1">1</a></p>'
            '<h2 id="sec_b">Sec B</h2><p>Body text.</p>'
            "</body></html>",
        )
        zf.writestr(
            "OEBPS/Text/Part 2, Notes.html",
            '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
            '<p id="fn1">Note body <a href="Part%201%2c%20Intro.html#filepos103">back</a>.</p>'
            "</body></html>",
        )

    work = tmp_path / "work"
    ep.extract_source(src_epub, work, lang="ro")
    ep.normalize_workspace(work, lang="ro", strip_page_numbers=True)
    qa = ep.audit_workspace(work)
    assert qa["broken_links"] == []
    assert qa["final_internal_links"] == 2
    assert qa["removed_links"] == []

    ch1 = (work / "chapters/ch001.xhtml").read_text(encoding="utf-8")
    assert "<p>42</p>" not in ch1
    assert 'href="ch002.xhtml#fn1"' in ch1
    assert 'id="filepos103"' in ch1

    out_epub = tmp_path / "out.epub"
    ep.build_epub(work, out_epub)
    with zipfile.ZipFile(out_epub) as zf:
        nav = zf.read("OEBPS/nav.xhtml").decode("utf-8")
        ncx = zf.read("OEBPS/toc.ncx").decode("utf-8")
    assert 'href="chapters/ch001.xhtml#sec_a"' in nav
    assert 'href="chapters/ch001.xhtml#sec_b"' in nav
    assert nav.count('href="chapters/ch001.xhtml#sec_b"') == 2
    assert 'playOrder="2"' in ncx and ncx.count('playOrder="2"') == 2
    if shutil.which("epubcheck"):
        ec = subprocess.run(
            ["epubcheck", str(out_epub)], capture_output=True, text=True, check=False
        )
        assert ec.returncode == 0, ec.stdout + "\n" + ec.stderr


def test_sanitize_body_id_rewrites_self_links_without_caller_id_map() -> None:
    if importlib.util.find_spec("bs4") is None:
        pytest.skip("bs4 not installed in stdlib-only test venv")
    import re

    out = ep.sanitize_html_fragment(
        '<html><body id="1"><p id="id_1">A</p><p><a href="#1">top</a></p></body></html>',
        lang="en",
    )
    m = re.search(r'<span id="([^"]+)"></span>', out)
    assert m is not None
    assert f'href="#{m.group(1)}"' in out


def test_epub3_nav_toc_fragments_and_normalize_lang_switch_cedillas(tmp_path: Path) -> None:
    if importlib.util.find_spec("bs4") is None:
        pytest.skip("bs4 not installed in stdlib-only test venv")

    src_epub = tmp_path / "epub3_nav.epub"
    with zipfile.ZipFile(src_epub, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>Şarpele</dc:title><dc:creator>Autor</dc:creator>"
            "<dc:language>ro</dc:language></metadata>"
            "<manifest>"
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
            '<item id="c1" href="Text/Part%201.xhtml" media-type="application/xhtml+xml"/>'
            "</manifest>"
            '<spine><itemref idref="c1"/></spine></package>',
        )
        zf.writestr(
            "OEBPS/nav.xhtml",
            '<?xml version="1.0"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
            "<body>"
            '<nav epub:type="landmarks"><ol><li><a epub:type="bodymatter" '
            'href="Text/Part%201.xhtml">Start</a></li></ol></nav>'
            '<nav epub:type="toc"><ol>'
            '<li><a href="Text/Part%201.xhtml#s1">Partea I - Şarpele</a>'
            '<ol><li><a href="Text/Part%201.xhtml#s2">Secţiunea 2</a></li></ol></li>'
            "</ol></nav></body></html>",
        )
        zf.writestr(
            "OEBPS/Text/Part 1.xhtml",
            '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
            '<h1 id="s1">Partea I</h1><p>Şi ţara.</p>'
            '<h2 id="s2">Secţiunea 2</h2><p>Alt text.</p>'
            "</body></html>",
        )

    work = tmp_path / "work"
    # Extract with lang=en first so TOC keeps legacy cedillas, then switch to ro during normalize.
    ep.extract_source(src_epub, work, lang="en")
    ep.normalize_workspace(work, lang="ro")
    out_epub = tmp_path / "out.epub"
    ep.build_epub(work, out_epub)

    with zipfile.ZipFile(out_epub) as zf:
        nav = zf.read("OEBPS/nav.xhtml").decode("utf-8")
        ncx = zf.read("OEBPS/toc.ncx").decode("utf-8")
    assert 'href="chapters/ch001.xhtml#s1"' in nav
    assert 'href="chapters/ch001.xhtml#s2"' in nav
    assert "Partea I - Șarpele" in nav and "Secțiunea 2" in nav
    assert "Ş" not in nav and "ţ" not in nav
    assert "Ş" not in ncx and "ţ" not in ncx

    ver = ep.verify_artifact(out_epub, lang="ro")
    assert ver["cedilla_count"] == 0
    if shutil.which("epubcheck"):
        assert ver["passed"] is True


def test_quality_cleanup_dehyphenation_palmdoc_splits_bg_and_cover(tmp_path: Path) -> None:
    if importlib.util.find_spec("bs4") is None or importlib.util.find_spec("PIL") is None:
        pytest.skip("bs4 or pillow not installed in stdlib-only test venv")
    from PIL import Image

    # Build a synthetic EPUB combining: repeated 300x420 background image (16x),
    # dash page numbers (- 1 -), mid-sentence paragraph breaks, mid-sentence split across
    # a 0-word illustration chapter, inline PDF hyphens, and PalmDOC &#0; leaks.
    bg_path = tmp_path / "bg.jpg"
    img = Image.new("RGB", (300, 420), (240, 232, 210))
    # Add non-uniform pixels so compressed JPEG exceeds 10KB threshold.
    px = img.load()
    for y in range(420):
        for x in range(300):
            px[x, y] = ((x * 37 + y * 13) % 256, (x * 19 + y * 53) % 256, (x * 7 + y * 29) % 256)
    img.save(bg_path, format="JPEG", quality=95)
    assert bg_path.stat().st_size >= 10_000

    illus_path = tmp_path / "illus.jpg"
    Image.new("RGB", (300, 420), (40, 80, 120)).save(illus_path, format="JPEG", quality=90)
    ext_cover = tmp_path / "publisher_cover.jpg"
    Image.new("RGB", (400, 600), (120, 30, 30)).save(ext_cover, format="JPEG", quality=90)

    # Create >=500 words with repeated unhyphenated vocabulary + high PDF hyphen density.
    vocab_line = (
        "Posibilitate și subterană pentru cercetarea arhipelagului închisoare "
        "frecvență profesorul ofițerului temeri împreună. "
    )
    bg_tags = "".join(f'<p><img src="images/bg_{i}.jpg" alt=""/></p>' for i in range(16))
    ch1_html = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
        f"{bg_tags}"
        "<p>- 1 -</p>"
        f"<p>{vocab_line * 45}</p>"
        "<p>O posi-bilitate subte-rană a arhi-pelagului într-o zi de iarnă cu "
        "ofițer&amp;#0;itaului care avea</p>"
        '<p id="cont_p">curaj și voință într-adevăr.</p>'
        "<p>Această frază se termină brusc în</p>"
        "</body></html>"
    )
    ch2_html = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
        '<p><img src="images/illus.jpg" alt="Scene"/></p>'
        "</body></html>"
    )
    ch3_html = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
        '<p id="tail_id">mijlocul propoziției după ilustrație.</p>'
        '<p>Vezi <a href="ch1.xhtml#cont_p">nota</a> și <a href="#tail_id">înapoi</a>.</p>'
        "</body></html>"
    )

    src_epub = tmp_path / "messy.epub"
    with zipfile.ZipFile(src_epub, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        bg_items = "".join(
            f'<item id="bg{i}" href="images/bg_{i}.jpg" media-type="image/jpeg"/>'
            for i in range(16)
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0"?>'
            '<package xmlns="http://www.idpf.org/opf" version="2.0" unique-identifier="id">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>Test</dc:title><dc:creator>Autor</dc:creator>"
            "<dc:language>ro</dc:language></metadata>"
            "<manifest>"
            '<item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="c2" href="ch2.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="c3" href="ch3.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="il" href="images/illus.jpg" media-type="image/jpeg"/>'
            f"{bg_items}</manifest>"
            '<spine><itemref idref="c1"/><itemref idref="c2"/><itemref idref="c3"/></spine>'
            "</package>",
        )
        zf.writestr("OEBPS/ch1.xhtml", ch1_html)
        zf.writestr("OEBPS/ch2.xhtml", ch2_html)
        zf.writestr("OEBPS/ch3.xhtml", ch3_html)
        zf.writestr("OEBPS/images/illus.jpg", illus_path.read_bytes())
        bg_bytes = bg_path.read_bytes()
        for i in range(16):
            zf.writestr(f"OEBPS/images/bg_{i}.jpg", bg_bytes)

    work = tmp_path / "work"
    meta = ep.extract_source(src_epub, work, lang="ro", cover=ext_cover)
    # All 16 repeated page backgrounds dropped; unique illustration + external cover kept.
    imgs = sorted(p.name for p in (work / "images").iterdir())
    assert "illus.jpg" in imgs
    assert meta["cover"] in imgs
    assert not any(n.startswith("bg_") for n in imgs)

    ep.normalize_workspace(work, lang="ro", strip_page_numbers=True)
    qa = ep.audit_workspace(work)
    assert qa["broken_links"] == []

    ch1 = (work / "chapters/ch001.xhtml").read_text(encoding="utf-8")
    ch3 = (work / "chapters/ch003.xhtml").read_text(encoding="utf-8")
    assert "- 1 -" not in ch1
    assert "posibilitate" in ch1 and "posi-bilitate" not in ch1
    assert "subterană" in ch1 and "subte-rană" not in ch1
    assert "într-o" in ch1 and "într-adevăr" in ch1  # genuine hyphens preserved
    assert "ofițerului" in ch1 and "&#0;" not in ch1
    assert 'id="cont_p"' in ch1
    assert "termină brusc în" in ch1 and "mijlocul propoziției după ilustrație." in ch1
    assert 'href="ch001.xhtml#tail_id"' in ch3

    out_epub = tmp_path / "clean.epub"
    ep.build_epub(work, out_epub)
    with zipfile.ZipFile(out_epub) as zf:
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
        assert 'properties="cover-image"' in opf


def test_single_giant_chapter_splits_on_explicit_headings(tmp_path: Path) -> None:
    if importlib.util.find_spec("bs4") is None:
        pytest.skip("bs4 not installed in stdlib-only test venv")

    work = tmp_path / "giant"
    (work / "chapters").mkdir(parents=True)
    (work / "images").mkdir(parents=True)
    (work / "styles").mkdir(parents=True)
    shutil.copyfile(ep.TEMPLATE_CSS, work / "styles/universal.css")

    filler = ("Cuvânt simplu de test pentru volum mare. " * 450).strip()
    parts = ["<p>Titlu de carte</p>"]
    for i in range(1, 6):
        parts.append(f"<p>Capitolul {i}</p>")
        parts.append(f"<p>{filler}</p>")
    (work / "chapters/ch001.xhtml").write_text(
        ep.wrap_xhtml_document("Carte", "\n".join(parts), lang="ro"),
        encoding="utf-8",
    )
    (work / "book.json").write_text(
        json.dumps(
            {
                "title": "Carte",
                "author": "Autor",
                "language": "ro",
                "cover": None,
                "chapters": [
                    {"file": "ch001.xhtml", "title": "Carte", "level": 1, "epub_type": "chapter"}
                ],
            }
        ),
        encoding="utf-8",
    )

    ep.normalize_workspace(work, lang="ro")
    meta = json.loads((work / "book.json").read_text(encoding="utf-8"))
    assert len(meta["chapters"]) == 6  # frontmatter + 5 chapters
    assert len(meta["toc"]) == 6
    assert "<h2>Capitolul 1</h2>" in (work / "chapters/ch002.xhtml").read_text(encoding="utf-8")


def test_ocr_single_page_tsv_drops_blank_low_conf_pages_and_margin_specks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if importlib.util.find_spec("PIL") is None:
        pytest.skip("pillow not installed in stdlib-only test venv")
    from ebook_pipeline import extract as ep_extract
    from PIL import Image

    page_img = tmp_path / "blank.png"
    Image.new("RGB", (400, 600), (245, 245, 245)).save(page_img)

    # Low-confidence blank-page static must return empty.
    fake_low = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        "5\t1\t1\t1\t1\t1\t10\t10\t20\t20\t18.5\tAE\n"
        "5\t1\t1\t1\t1\t2\t40\t10\t20\t20\t12.0\tES\n"
    )
    monkeypatch.setattr(
        ep_extract.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            args=[], returncode=0, stdout=fake_low.encode("utf-8"), stderr=b""
        ),
    )
    lines, _ = ep_extract._ocr_single_page_tsv(page_img, "ron")
    assert lines == []

    # High-confidence body text keeps words and drops low-confidence margin punctuation specks.
    fake_good = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        "5\t1\t1\t1\t1\t1\t40\t20\t80\t24\t92.0\tBuna\n"
        "5\t1\t1\t1\t1\t2\t130\t20\t80\t24\t94.0\tdimineata.\n"
        "5\t1\t1\t1\t1\t3\t220\t20\t10\t24\t45.0\t:\n"
    )
    monkeypatch.setattr(
        ep_extract.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            args=[], returncode=0, stdout=fake_good.encode("utf-8"), stderr=b""
        ),
    )
    lines2, _ = ep_extract._ocr_single_page_tsv(page_img, "ron")
    assert len(lines2) == 1
    assert lines2[0][1] == "Buna dimineata."


def test_inline_tag_merge_ocr_year_brace_footnotes_and_spaced_hyphens(tmp_path: Path) -> None:
    # 1. Adjacent identical bare inline tags merge cleanly + {N} becomes <sup>N</sup> (not in code).
    frag = (
        "<p><em>Aceast</em><em>ă</em> <strong>Cire</strong><strong>ș</strong><strong>arii</strong>"
        " (1802-l885) nota{1} <sup>{2}</sup> <code>arr{3}</code></p>"
    )
    cleaned = ep.sanitize_html_fragment(frag, lang="ro")
    assert "(1802-1885)" in cleaned
    assert "<code>arr{3}</code>" in cleaned
    if importlib.util.find_spec("bs4") is not None:
        assert "<em>Această</em>" in cleaned
        assert "<strong>Cireșarii</strong>" in cleaned
        assert "<sup>1</sup>" in cleaned
        assert "<sup>2</sup>" in cleaned

    # 2. Spaced OCR inline hyphen rejoins ONLY when corpus-attested.
    from ebook_pipeline.text import build_word_freq, dehyphenate_spaced_inline

    freq = build_word_freq(["povestea continua povestea"])
    assert dehyphenate_spaced_inline("poves- tea necunoscut- cuvant", freq) == (
        "povestea necunoscut- cuvant"
    )


def test_xhtml5_prefixed_epub_type_col_wrapping_nested_blocks_and_svg_dedup() -> None:
    if importlib.util.find_spec("bs4") is None:
        pytest.skip("bs4 not installed in stdlib-only test venv")
    from ebook_pipeline.extract import _sanitize_svg_bytes

    frag = (
        '<h4 epub:type="ordinal z3998:roman">VII</h4>'
        '<blockquote epub:type="z3998:letter"><p>Hi</p></blockquote>'
        "<table><col /><col /><tr><td>A</td><td>B</td></tr></table>"
        '<em><div id="pb_1"></div></em>'
        "<h2><blockquote>Title</blockquote></h2>"
        '<p>Note <section><a id="f1"></a></section></p>'
    )
    cleaned = ep.sanitize_html_fragment(frag, lang="en")
    assert "z3998:" not in cleaned
    assert 'epub:type="ordinal"' in cleaned
    assert "<table><colgroup><col /><col /></colgroup>" in cleaned
    assert '<em><span id="pb_1"></span></em>' in cleaned
    assert "<h2>Title</h2>" in cleaned
    assert '<p>Note <a id="f1"></a></p>' in cleaned

    dup_svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg"><defs>'
        b'<path id="gl0" d="M 0 0"/><path id="gl0" d="M 0 0"/>'
        b"</defs></svg>"
    )
    fixed_svg = _sanitize_svg_bytes(dup_svg).decode("utf-8")
    assert fixed_svg.count('id="gl0"') == 1
