"""Tests for universal zero-extra-dep file format support (all major formats)."""

from __future__ import annotations

import base64
import json
import zipfile

from actions.api_fs import ApiFsBackend
from safety.sandbox import SandboxGuard


async def test_universal_documents_pdf_docx_xlsx_pptx(sandbox_guard: SandboxGuard) -> None:
    backend = ApiFsBackend(sandbox_guard)

    # PDF (works via Chrome/Edge OR pure-Python PDF 1.4 fallback).
    pdf = await backend.execute(
        "write_file",
        {"path": "notes.pdf", "title": "My Notes", "content": "Line 1\nLine 2"},
    )
    assert pdf.ok is True and pdf.data["bytes"] > 100
    assert (sandbox_guard.root / "notes.pdf").read_bytes().startswith(b"%PDF-")

    # DOCX (OOXML Word) write + read round-trip.
    dx = await backend.execute(
        "write_file",
        {"path": "doc.docx", "title": "Title", "content": "Hello Word\nSecond line"},
    )
    assert dx.ok is True
    rdx = await backend.execute("read_file", {"path": "doc.docx"})
    assert rdx.ok is True and "Hello Word" in rdx.data["content"]

    # XLSX (OOXML Excel) write + read round-trip.
    xl = await backend.execute(
        "write_file",
        {"path": "sheet.xlsx", "content": "region,sales\nWest,100\nEast,200\n"},
    )
    assert xl.ok is True
    rxl = await backend.execute("read_file", {"path": "sheet.xlsx"})
    assert rxl.ok is True and "West,100" in rxl.data["content"]

    # PPTX (OOXML PowerPoint) write + read round-trip.
    pt = await backend.execute(
        "write_file",
        {"path": "deck.pptx", "title": "IOIF Deck", "content": "Slide body text"},
    )
    assert pt.ok is True
    rpt = await backend.execute("read_file", {"path": "deck.pptx"})
    assert rpt.ok is True and "IOIF Deck" in rpt.data["content"]
    assert "Slide body text" in rpt.data["content"]


async def test_universal_images_archives_sqlite_binary_and_convert(
    sandbox_guard: SandboxGuard,
) -> None:
    backend = ApiFsBackend(sandbox_guard)

    # Images (PNG -> JPG -> WEBP).
    png = await backend.execute("write_file", {"path": "card.png", "content": "Hello Image"})
    assert png.ok is True
    conv_jpg = await backend.execute("convert_file", {"src": "card.png", "dst": "card.jpg"})
    assert conv_jpg.ok is True and (sandbox_guard.root / "card.jpg").exists()
    rimg = await backend.execute("read_file", {"path": "card.jpg"})
    assert rimg.ok is True and "800x400" in rimg.data["content"]

    # CSV -> JSON -> XLSX conversion.
    await backend.execute("write_file", {"path": "data.csv", "content": "a,b\n1,2\n3,4\n"})
    cj = await backend.execute("convert_file", {"src": "data.csv", "dst": "data.json"})
    assert cj.ok is True
    rows = json.loads((sandbox_guard.root / "data.json").read_text(encoding="utf-8"))
    assert rows == [{"a": "1", "b": "2"}, {"a": "3", "b": "4"}]
    cx = await backend.execute("convert_file", {"src": "data.json", "dst": "data.xlsx"})
    assert cx.ok is True

    # ZIP create + extract + zip-slip block.
    zp = await backend.execute("write_file", {"path": "bundle.zip", "content": ["data.csv"]})
    assert zp.ok is True
    ex = await backend.execute("extract_archive", {"src": "bundle.zip", "dst": "unzipped"})
    assert ex.ok is True and (sandbox_guard.root / "unzipped" / "data.csv").exists()

    evil_zip = sandbox_guard.root / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "boom")
    bad = await backend.execute("extract_archive", {"src": "evil.zip", "dst": "safe"})
    assert bad.ok is False and "SandboxViolationError" in (bad.error or "")

    # SQLite create + query + read metadata.
    q1 = await backend.execute(
        "sqlite_query",
        {"path": "app.db", "sql": "CREATE TABLE items (id INTEGER, name TEXT)"},
    )
    assert q1.ok is True
    await backend.execute(
        "sqlite_query",
        {"path": "app.db", "sql": "INSERT INTO items VALUES (?, ?)", "params": [1, "IOIF"]},
    )
    q2 = await backend.execute("sqlite_query", {"path": "app.db", "sql": "SELECT * FROM items"})
    assert q2.ok is True and q2.data["rows"] == [{"id": 1, "name": "IOIF"}]
    rdb = await backend.execute("read_file", {"path": "app.db"})
    assert rdb.ok is True and "items" in rdb.data["tables"]

    # Arbitrary binary via base64.
    raw = b"\x00\x01\x02\xff\xfe"
    bn = await backend.execute(
        "write_file",
        {
            "path": "blob.bin",
            "content": base64.b64encode(raw).decode("ascii"),
            "base64_encoded": True,
        },
    )
    assert bn.ok is True
    rbn = await backend.execute("read_file", {"path": "blob.bin"})
    assert rbn.ok is True and "Binary file" in rbn.data["content"]
