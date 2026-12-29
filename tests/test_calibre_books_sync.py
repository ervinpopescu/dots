import errno
import importlib.machinery
import importlib.util
import io
import os
import sys
import types
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "bin/executable_calibre-books-sync"
LOADER = importlib.machinery.SourceFileLoader("calibre_books_sync", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC and SPEC.loader
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)
FORCE_NO_RENAMEX = os.environ.get("BKSYNC_FORCE_NO_RENAMEX") == "1"
NATIVE_RENAME_AVAILABLE = sys.platform == "darwin" and not FORCE_NO_RENAMEX


@pytest.fixture(autouse=True)
def force_missing_renamex(monkeypatch):
    if FORCE_NO_RENAMEX:
        monkeypatch.setattr(
            sync.ctypes,
            "CDLL",
            lambda *_args, **_kwargs: MissingRenameLibrary(),
        )


class MissingRenameLibrary:
    def __getattr__(self, _name):
        raise AttributeError("renamex_np unavailable in simulated Linux")


def test_scheduled_ssh_uses_a_dedicated_connection():
    assert sync.REMOTE[:3] == ["ssh", "-S", "none"]


def test_parse_rows_handles_sqlite_quoted_tab_fields():
    assert sync.parse_rows('42\t"Folder/Book.epub"\t123\t"A Book: Name"') == [
        (42, "Folder/Book.epub", 123, "A Book: Name")
    ]


def test_final_name_uses_id_and_safe_separators():
    assert sync.final_name("A/B: C", 42) == "A-B- C [42].epub"


def test_existing_id_entry_is_skipped_and_recorded(tmp_path):
    dest = tmp_path / "books"
    dest.mkdir()
    (dest / "Unrelated title [42].epub").touch()
    state = tmp_path / "state" / "pushed.txt"

    assert sync.skip_existing(str(dest), str(state), 42, "Book [42].epub")
    assert "42" in sync.read_state(str(state))


def test_missing_destination_exits_two_without_creating_it(tmp_path):
    dest = tmp_path / "missing"
    args = type(
        "Args", (), {"dry_run": False, "dest": str(dest), "state": str(tmp_path / "state")}
    )

    assert sync.sync(args) == 2
    assert not dest.exists()


def _epub(path, first="mimetype", corrupt=False, duplicate=False):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(first, b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr("body", b"valid content")
        if duplicate:
            archive.writestr("body", b"duplicate entry")
    if corrupt:
        data = bytearray(path.read_bytes())
        data[data.index(b"valid content")] ^= 0xFF
        path.write_bytes(data)


def test_download_validation_rejects_size_mismatch(tmp_path):
    path = tmp_path / "book.epub"
    _epub(path)

    with pytest.raises(ValueError, match="size mismatch"):
        sync.validate_download(str(path), path.stat().st_size + 1)


def test_download_validation_rejects_bad_zip_crc(tmp_path):
    path = tmp_path / "book.epub"
    _epub(path, corrupt=True)

    with pytest.raises(ValueError, match="zip integrity"):
        sync.validate_download(str(path), path.stat().st_size)


def test_download_validation_requires_mimetype_first(tmp_path):
    path = tmp_path / "book.epub"
    _epub(path, first="content")

    with pytest.raises(ValueError, match="first zip member"):
        sync.validate_download(str(path), path.stat().st_size)


def test_download_validation_rejects_mimetype_with_later_physical_header(tmp_path):
    path = tmp_path / "book.epub"
    _epub(path)
    path.write_bytes(b"prefix" + path.read_bytes())

    with pytest.raises(ValueError, match="physically first"):
        sync.validate_download(str(path), path.stat().st_size)


def test_download_validation_rejects_duplicate_zip_members(tmp_path):
    path = tmp_path / "book.epub"
    with pytest.warns(UserWarning, match="Duplicate name"):
        _epub(path, duplicate=True)

    with pytest.raises(ValueError, match="duplicate zip member"):
        sync.validate_download(str(path), path.stat().st_size)


@pytest.mark.skipif(not NATIVE_RENAME_AVAILABLE, reason="renamex_np is macOS-only")
def test_publish_refuses_target_arriving_after_existence_check(tmp_path, monkeypatch):
    dest = tmp_path / "books"
    dest.mkdir()
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
    book = payload.getvalue()
    monkeypatch.setattr(sync, "fetch_rows", lambda: [(42, "book.epub", len(book), "Book")])

    def download(_argv, stdout, **_kwargs):
        stdout.write(book)
        return types.SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(sync.subprocess, "run", download)
    original_publish = sync.publish_exclusive

    publish_error = {}

    def publish_after_arrival(source, destination):
        Path(destination).write_bytes(b"original iCloud bytes")
        try:
            original_publish(source, destination)
        except OSError as error:
            publish_error["errno"] = error.errno
            raise

    monkeypatch.setattr(sync, "publish_exclusive", publish_after_arrival)
    args = types.SimpleNamespace(
        dry_run=False,
        dest=str(dest),
        state=str(tmp_path / "state"),
        tmp=str(tmp_path / "cache"),
        only=None,
        limit=None,
    )

    assert sync.sync(args) == 1
    assert publish_error["errno"] == errno.EEXIST
    assert (dest / "Book [42].epub").read_bytes() == b"original iCloud bytes"


def test_existing_state_write_failure_does_not_block_next_book(tmp_path, monkeypatch):
    dest = tmp_path / "books"
    dest.mkdir()
    (dest / "Already [42].epub").write_bytes(b"existing")
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
    book = payload.getvalue()
    monkeypatch.setattr(
        sync,
        "fetch_rows",
        lambda: [(42, "first.epub", 1, "Already"), (43, "next.epub", len(book), "Next")],
    )
    original_record_state = sync.record_state

    def record_state(path, book_id, filename):
        if book_id == 42:
            raise OSError("injected state failure")
        original_record_state(path, book_id, filename)

    monkeypatch.setattr(sync, "record_state", record_state)

    def download(_argv, stdout, **_kwargs):
        stdout.write(book)
        return types.SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(sync.subprocess, "run", download)
    monkeypatch.setattr(
        sync, "publish_exclusive", lambda source, target: Path(source).rename(target)
    )
    args = types.SimpleNamespace(
        dry_run=False,
        dest=str(dest),
        state=str(tmp_path / "state"),
        tmp=str(tmp_path / "cache"),
        only=None,
        limit=None,
    )

    assert sync.sync(args) == 1
    assert (dest / "Next [43].epub").read_bytes() == book


def test_dry_run_skips_existing_books(tmp_path, monkeypatch, capsys):
    dest = tmp_path / "books"
    dest.mkdir()
    (dest / "Already [42].epub").touch()
    monkeypatch.setattr(
        sync,
        "fetch_rows",
        lambda: [(42, "first.epub", 1, "Already"), (43, "next.epub", 1, "Next")],
    )
    args = types.SimpleNamespace(
        dry_run=True,
        dest=str(dest),
        state=str(tmp_path / "state"),
        only=None,
        limit=None,
    )

    assert sync.sync(args) == 0
    output = capsys.readouterr().out
    assert "would push 42" not in output
    assert "would push 43" in output


def test_diff_report_rejects_books_directory_and_symlink_paths(tmp_path):
    books = tmp_path / "books"
    books.mkdir()
    alias = tmp_path / "books-alias"
    alias.symlink_to(books, target_is_directory=True)

    with pytest.raises(ValueError, match="outside the Books folder"):
        sync.ensure_report_outside_books(str(books / "report.tsv"), str(books))
    with pytest.raises(ValueError, match="outside the Books folder"):
        sync.ensure_report_outside_books(str(alias / "report.tsv"), str(books))


def test_diff_rejects_symlink_parent_dotdot_escape(tmp_path, monkeypatch):
    books = tmp_path / "Books"
    inside = books / "inside"
    inside.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = outside / "link"
    link.symlink_to(inside, target_is_directory=True)
    output = os.path.join(str(link), "..", "report.tsv")
    monkeypatch.setattr(sync, "fetch_calibre", lambda: [])
    monkeypatch.setattr(
        sync, "publish_exclusive", lambda source, target: Path(source).rename(target)
    )
    args = types.SimpleNamespace(out=output, books_dir=str(books), default_out=False)

    with pytest.raises(ValueError, match="outside the Books folder"):
        sync.run_diff(args)
    assert not (books / "report.tsv").exists()


def test_diff_rejects_symlink_case_alias_and_dotdot(tmp_path, monkeypatch):
    books = tmp_path / "Books"
    inside = books / "inside"
    inside.mkdir(parents=True)
    case_alias = tmp_path / "books"
    try:
        if not os.path.samefile(books, case_alias):
            pytest.skip("temporary filesystem is case-sensitive")
    except OSError:
        pytest.skip("temporary filesystem is case-sensitive")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = outside / "link"
    link.symlink_to(case_alias / "inside", target_is_directory=True)
    output = os.path.join(str(link), "..", "report.tsv")
    monkeypatch.setattr(sync, "fetch_calibre", lambda: [])
    monkeypatch.setattr(
        sync, "publish_exclusive", lambda source, target: Path(source).rename(target)
    )
    args = types.SimpleNamespace(out=output, books_dir=str(books), default_out=False)

    with pytest.raises(ValueError, match="outside the Books folder"):
        sync.run_diff(args)
    assert not (books / "report.tsv").exists()


@pytest.mark.skipif(not NATIVE_RENAME_AVAILABLE, reason="renamex_np is macOS-only")
def test_diff_report_does_not_replace_an_existing_file(tmp_path):
    report = tmp_path / "book.epub"
    report.write_bytes(b"original EPUB")

    with pytest.raises(FileExistsError) as error:
        sync.write_report_exclusive(str(report), [])
    assert error.value.errno == errno.EEXIST
    assert error.value.filename == str(report)
    assert report.read_bytes() == b"original EPUB"


def test_diff_normalizes_romanian_diacritics_and_volume_numbers():
    assert sync.normalize("Cireşarii") == sync.normalize("Cireșarii") == "ciresarii"
    assert sync.normalize("Insula misterioasa vol 01") == "insula misterioasa vol 1"


def test_sync_exits_two_before_download_for_cross_volume_destination(tmp_path, monkeypatch):
    dest = tmp_path / "books"
    dest.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    original_stat = sync.os.stat

    def fake_stat(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        device = result.st_dev + (1 if os.fspath(path) == str(dest) else 0)
        return types.SimpleNamespace(st_dev=device, st_mode=result.st_mode)

    monkeypatch.setattr(sync.os, "stat", fake_stat)
    monkeypatch.setattr(sync, "fetch_rows", lambda: pytest.fail("must reject before querying"))
    args = types.SimpleNamespace(
        dry_run=False,
        dest=str(dest),
        state=str(tmp_path / "state"),
        tmp=str(cache),
    )

    assert sync.sync(args) == 2


def test_default_diff_output_creates_fresh_home_directory_and_is_unique(tmp_path, monkeypatch):
    books = tmp_path / "books"
    books.mkdir()
    reports = tmp_path / "Library/Application Support/calibre-books-sync/reports"
    assert not reports.exists()
    monkeypatch.setattr(sync.Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(sync, "fetch_calibre", lambda: [])
    monkeypatch.setattr(
        sync, "publish_exclusive", lambda source, target: Path(source).rename(target)
    )
    monkeypatch.setattr(
        sync.sys, "argv", ["calibre-books-sync", "--diff", "--books-dir", str(books)]
    )

    assert sync.main() == 0
    assert reports.is_dir()
    assert sync.main() == 0
    assert len(list(reports.glob("books-calibre-diff-*.tsv"))) == 2


def test_explicit_existing_diff_output_names_retry_path(tmp_path, monkeypatch, capsys):
    books = tmp_path / "books"
    books.mkdir()
    report = tmp_path / "existing.tsv"
    report.write_text("existing report")
    monkeypatch.setattr(sync, "fetch_calibre", lambda: [])

    def fail_existing(_source, destination):
        raise FileExistsError(errno.EEXIST, "File exists", destination)

    monkeypatch.setattr(sync, "publish_exclusive", fail_existing)
    monkeypatch.setattr(
        sync.sys,
        "argv",
        ["calibre-books-sync", "--diff", "--books-dir", str(books), "--out", str(report)],
    )

    assert sync.main() == 1
    message = capsys.readouterr().err
    assert str(report) in message
    assert "pass a new --out path" in message
    assert report.read_text() == "existing report"


def test_diff_ranks_volume_match_before_display_cap():
    entry = {
        "entry": "Insula misterioasă vol. 1.epub",
        "title": "Insula misterioasă vol. 1",
        "author": "Radu Tudoran",
    }
    calibre = [
        {"id": "1", "title": "Insula misterioasă vol. 1", "author": "Radu Tudoran"},
        {"id": "2", "title": "Insula misterioasă vol. 2", "author": "Radu Tudoran"},
    ]

    calibre.reverse()

    assert sync.compare_entry(entry, calibre)["calibre"]["id"] == "1"


def test_pushed_name_pattern():
    assert sync.PUSHED_RE.search("Title [195].epub").group(1) == "195"
    assert sync.PUSHED_RE.search("Title.epub") is None
