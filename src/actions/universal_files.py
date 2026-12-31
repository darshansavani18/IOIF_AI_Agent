"""Universal zero-extra-dep file format engine (PDF, DOCX, XLSX, PPTX, images, archives, DB)."""

from __future__ import annotations

import base64
import contextlib
import csv
import html
import io
import json
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from safety.sandbox import SandboxGuard

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".ico", ".tiff"})
ARCHIVE_EXTENSIONS = frozenset({".zip", ".tar", ".gz", ".tgz"})
DB_EXTENSIONS = frozenset({".sqlite", ".sqlite3", ".db"})
OFFICE_EXTENSIONS = frozenset({".docx", ".xlsx", ".pptx"})

_RELS_CT = (
    '<Default Extension="rels" '
    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
)
_CHROME_CANDIDATES = (
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
)


def _find_browser() -> Path | None:
    for candidate in _CHROME_CANDIDATES:
        if candidate.is_file():
            return candidate
    for name in ("chrome", "msedge", "chromium", "google-chrome"):
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def _pdf_escape(text: str) -> str:
    safe = text.encode("latin-1", "replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _write_minimal_pdf(target: Path, text: str, title: str = "Document") -> str:
    """Pure-Python valid PDF 1.4 writer (zero dependencies fallback)."""
    raw_lines = [title, "", *text.splitlines()]
    if not raw_lines:
        raw_lines = [" "]

    wrapped: list[str] = []
    for line in raw_lines:
        if len(line) <= 90:
            wrapped.append(line)
        else:
            for i in range(0, len(line), 90):
                wrapped.append(line[i : i + 90])

    pages_lines = [wrapped[i : i + 48] for i in range(0, len(wrapped), 48)] or [[" "]]
    objects: list[bytes] = []

    # 1: Catalog, 2: Pages (placeholder), 3: Font
    font_obj_id = 3
    page_ids: list[int] = []
    page_objs: list[tuple[int, bytes, int, bytes]] = []
    next_id = 4
    for chunk in pages_lines:
        page_id = next_id
        content_id = next_id + 1
        next_id += 2
        page_ids.append(page_id)

        ops = ["BT", "/F1 11 Tf", "50 780 Td", "15 TL"]
        for idx, line in enumerate(chunk):
            esc = _pdf_escape(line)
            ops.append(f"({esc}) Tj" if idx == 0 else f"T* ({esc}) Tj")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        content_obj = (
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream"
        )
        page_obj = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 {font_obj_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("ascii")
        page_objs.append((page_id, page_obj, content_id, content_obj))

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for _, p_obj, _, c_obj in page_objs:
        objects.append(p_obj)
        objects.append(c_obj)

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(buf.tell())
        buf.write(f"{idx} 0 obj\n".encode("ascii"))
        buf.write(obj)
        buf.write(b"\nendobj\n")
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    target.write_bytes(buf.getvalue())
    return "pure-python-pdf"


def write_pdf_file(
    target: Path, content: str, *, title: str | None = None, is_html: bool = False
) -> str:
    """Create a real PDF via headless Chrome/Edge (Unicode/Gujarati) with pure-Python fallback."""
    target.parent.mkdir(parents=True, exist_ok=True)
    doc_title = title or target.stem
    browser = _find_browser()
    if browser is not None:
        if is_html:
            html_doc = content
        else:
            escaped_title = html.escape(doc_title)
            escaped_body = html.escape(content).replace("\n", "<br>")
            html_doc = (
                "<!DOCTYPE html><html><head><meta charset='UTF-8'>"
                f"<title>{escaped_title}</title>"
                "<style>body{font-family:'Nirmala UI','Segoe UI',sans-serif;"
                "padding:32px;line-height:1.6;color:#0f172a;font-size:12pt;}"
                "h1{color:#1e3a8a;border-bottom:2px solid #0284c7;padding-bottom:6px;}</style>"
                f"</head><body><h1>{escaped_title}</h1><div>{escaped_body}</div></body></html>"
            )
        with tempfile.TemporaryDirectory(prefix="ioif_pdf_") as tmp:
            html_file = Path(tmp) / "doc.html"
            html_file.write_text(html_doc, encoding="utf-8")
            try:
                subprocess.run(
                    [
                        str(browser),
                        "--headless=new",
                        "--disable-gpu",
                        "--no-pdf-header-footer",
                        f"--print-to-pdf={target}",
                        html_file.as_uri(),
                    ],
                    check=True,
                    capture_output=True,
                    timeout=20,
                )
                if target.is_file() and target.stat().st_size > 100:
                    return f"browser:{browser.name}"
            except Exception:
                pass
    return _write_minimal_pdf(target, content, title=doc_title)


def write_docx_file(target: Path, content: str, *, title: str | None = None) -> None:
    """Create a valid Microsoft Word `.docx` (OOXML) using pure Python stdlib."""
    target.parent.mkdir(parents=True, exist_ok=True)
    paragraphs = ([title] if title else []) + (content.splitlines() or [""])
    p_xml = "".join(
        '<w:p><w:r><w:t xml:space="preserve">' + html.escape(line) + "</w:t></w:r></w:p>"
        for line in paragraphs
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{p_xml}<w:sectPr/></w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        f"{_RELS_CT}"
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    )
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document_xml)


def read_docx_file(target: Path) -> str:
    """Extract paragraph text from a `.docx` file using pure stdlib."""
    with zipfile.ZipFile(target, "r") as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    lines: list[str] = []
    for p in root.findall(".//w:p", ns):
        texts = [t.text or "" for t in p.findall(".//w:t", ns)]
        lines.append("".join(texts))
    return "\n".join(lines)


def _col_letter(index: int) -> str:
    out = ""
    n = index + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def _parse_rows_from_content(content: Any) -> list[list[Any]]:
    if isinstance(content, list):
        if content and isinstance(content[0], dict):
            headers = list(content[0].keys())
            return [headers] + [[row.get(h, "") for h in headers] for row in content]
        return [r if isinstance(r, list) else [r] for r in content]
    text = str(content)
    if not text.strip():
        return [[""]]
    reader = csv.reader(io.StringIO(text))
    return [row for row in reader] or [[""]]


def write_xlsx_file(target: Path, content: Any) -> None:
    """Create a valid Microsoft Excel `.xlsx` (OOXML) using pure Python stdlib."""
    target.parent.mkdir(parents=True, exist_ok=True)
    rows = _parse_rows_from_content(content)
    sheet_rows: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells: list[str] = []
        for c_idx, val in enumerate(row):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                cells.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                cells.append(
                    f'<c r="{ref}" t="inlineStr"><is><t>{html.escape(str(val))}</t></is></c>'
                )
        sheet_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(sheet_rows)}</sheetData></worksheet>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        f"{_RELS_CT}"
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def read_xlsx_file(target: Path) -> str:
    """Extract cell rows from an `.xlsx` file as CSV-style text using pure stdlib."""
    with zipfile.ZipFile(target, "r") as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            sns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            for si in sroot.findall(".//m:si", sns):
                shared.append("".join(t.text or "" for t in si.findall(".//m:t", sns)))
        sheet_names = sorted(
            n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        if not sheet_names:
            return ""
        root = ET.fromstring(zf.read(sheet_names[0]))
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    out_lines: list[str] = []
    for row in root.findall(".//m:row", ns):
        vals: list[str] = []
        for c in row.findall("m:c", ns):
            ctype = c.attrib.get("t", "")
            if ctype == "inlineStr":
                t = c.find(".//m:t", ns)
                vals.append(t.text or "" if t is not None else "")
            elif ctype == "s":
                v = c.find("m:v", ns)
                idx = int(v.text) if v is not None and v.text is not None else -1
                vals.append(shared[idx] if 0 <= idx < len(shared) else "")
            else:
                v = c.find("m:v", ns)
                vals.append(v.text or "" if v is not None else "")
        out_lines.append(",".join(vals))
    return "\n".join(out_lines)


def write_pptx_file(target: Path, content: str, *, title: str | None = None) -> None:
    """Create a valid Microsoft PowerPoint `.pptx` (OOXML) slide deck using pure stdlib."""
    target.parent.mkdir(parents=True, exist_ok=True)
    slide_title = title or target.stem
    body_text = content or ""
    slide_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/>'
        "<p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>"
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="457200" y="365760"/><a:ext cx="8229600" cy="914400"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr sz="3200" b="1"/>'
        f"<a:t>{html.escape(slide_title)}</a:t></a:r></a:p></p:txBody></p:sp>"
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Body"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="457200" y="1463040"/><a:ext cx="8229600" cy="4572000"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        "<p:txBody><a:bodyPr/><a:lstStyle/>"
        + "".join(
            f'<a:p><a:r><a:rPr sz="1800"/><a:t>{html.escape(line)}</a:t></a:r></a:p>'
            for line in (body_text.splitlines() or [""])
        )
        + "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
    )
    pres_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst>'
        '<p:sldSz cx="9144000" cy="6858000" type="screen4x3"/>'
        '<p:notesSz cx="6858000" cy="9144000"/></p:presentation>'
    )
    pres_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
        'Target="slides/slide1.xml"/></Relationships>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="ppt/presentation.xml"/></Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        f"{_RELS_CT}"
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        '<Override PartName="/ppt/slides/slide1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        "</Types>"
    )
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("ppt/presentation.xml", pres_xml)
        zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels)
        zf.writestr("ppt/slides/slide1.xml", slide_xml)


def read_pptx_file(target: Path) -> str:
    """Extract slide text from a `.pptx` file using pure stdlib."""
    with zipfile.ZipFile(target, "r") as zf:
        slides = sorted(
            n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")
        )
        texts: list[str] = []
        ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
        for slide in slides:
            root = ET.fromstring(zf.read(slide))
            texts.append(f"--- {Path(slide).stem} ---")
            texts.extend(t.text or "" for t in root.findall(".//a:t", ns))
    return "\n".join(texts)


def write_image_file(
    target: Path,
    content: str,
    *,
    width: int = 800,
    height: int = 400,
    bg_color: str = "#0f172a",
    fg_color: str = "#f8fafc",
) -> None:
    """Render a clean PNG/JPG/WEBP/BMP/GIF/ICO/TIFF image using Pillow."""
    from PIL import Image, ImageDraw  # type: ignore[import-not-found]

    target.parent.mkdir(parents=True, exist_ok=True)
    mode = "RGB" if target.suffix.lower() in {".jpg", ".jpeg", ".bmp"} else "RGBA"
    img = Image.new(mode, (max(16, width), max(16, height)), color=bg_color)
    draw = ImageDraw.Draw(img)
    y = 24
    for line in (content or target.stem).splitlines()[:18]:
        draw.text((24, y), line, fill=fg_color)
        y += 20
    img.save(target)


def write_archive_zip(target: Path, sandbox: SandboxGuard, sources: list[str]) -> list[str]:
    target.parent.mkdir(parents=True, exist_ok=True)
    packed: list[str] = []
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in sources:
            src = sandbox.ensure_within(rel)
            if src.is_file():
                arcname = src.relative_to(sandbox.root).as_posix()
                zf.write(src, arcname=arcname)
                packed.append(arcname)
            elif src.is_dir():
                for child in sorted(src.rglob("*")):
                    if child.is_file() and child != target:
                        arcname = child.relative_to(sandbox.root).as_posix()
                        zf.write(child, arcname=arcname)
                        packed.append(arcname)
    return packed


def extract_archive(archive_path: Path, dest_dir: Path, sandbox: SandboxGuard) -> list[str]:
    """Extract `.zip` or `.tar*` safely confined inside `dest_dir` (prevents zip-slip/tar-slip)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_guard = SandboxGuard(dest_dir)
    extracted: list[str] = []
    suffix = archive_path.suffix.lower()
    if suffix == ".zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                out_path = dest_guard.ensure_within(member.filename)
                sandbox.ensure_within(out_path)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src_fh, out_path.open("wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh)
                extracted.append(out_path.relative_to(sandbox.root).as_posix())
    else:
        with tarfile.open(archive_path, "r:*") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                out_path = dest_guard.ensure_within(member.name)
                sandbox.ensure_within(out_path)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                fobj = tf.extractfile(member)
                if fobj is not None:
                    with fobj, out_path.open("wb") as dst_fh:
                        shutil.copyfileobj(fobj, dst_fh)
                    extracted.append(out_path.relative_to(sandbox.root).as_posix())
    return extracted


def universal_write(
    target: Path,
    content: Any,
    *,
    sandbox: SandboxGuard,
    title: str | None = None,
    base64_encoded: bool = False,
) -> dict[str, Any]:
    """Write ANY file format natively based on its extension."""
    target.parent.mkdir(parents=True, exist_ok=True)
    ext = target.suffix.lower()

    if base64_encoded:
        target.write_bytes(base64.b64decode(str(content)))
        return {"format": ext or "binary", "engine": "base64-bytes", "bytes": target.stat().st_size}

    if ext == ".pdf":
        engine = write_pdf_file(target, str(content), title=title)
        return {"format": ".pdf", "engine": engine, "bytes": target.stat().st_size}
    if ext == ".docx":
        write_docx_file(target, str(content), title=title)
        return {"format": ".docx", "engine": "ooxml-stdlib", "bytes": target.stat().st_size}
    if ext == ".xlsx":
        write_xlsx_file(target, content)
        return {"format": ".xlsx", "engine": "ooxml-stdlib", "bytes": target.stat().st_size}
    if ext == ".pptx":
        write_pptx_file(target, str(content), title=title)
        return {"format": ".pptx", "engine": "ooxml-stdlib", "bytes": target.stat().st_size}
    if ext in IMAGE_EXTENSIONS:
        write_image_file(target, str(content))
        return {"format": ext, "engine": "pillow", "bytes": target.stat().st_size}
    if ext == ".zip":
        sources = content if isinstance(content, list) else [str(content)]
        packed = write_archive_zip(target, sandbox, [str(s) for s in sources if str(s).strip()])
        return {"format": ".zip", "packed": packed, "bytes": target.stat().st_size}
    if ext == ".json" and not isinstance(content, str):
        target.write_text(
            json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        return {"format": ".json", "engine": "json", "bytes": target.stat().st_size}

    text = (
        json.dumps(content, indent=2, ensure_ascii=False)
        if not isinstance(content, str)
        else content
    )
    target.write_text(text, encoding="utf-8")
    return {"format": ext or "text", "engine": "utf-8", "bytes": target.stat().st_size}


def universal_read(target: Path, *, max_chars: int = 16000) -> dict[str, Any]:
    """Read readable text or structured metadata from ANY file format."""
    ext = target.suffix.lower()
    size = target.stat().st_size

    if ext == ".docx":
        return {"format": ext, "content": read_docx_file(target)[:max_chars], "bytes": size}
    if ext == ".xlsx":
        return {"format": ext, "content": read_xlsx_file(target)[:max_chars], "bytes": size}
    if ext == ".pptx":
        return {"format": ext, "content": read_pptx_file(target)[:max_chars], "bytes": size}
    if ext in IMAGE_EXTENSIONS:
        from PIL import Image  # type: ignore[import-not-found]

        with Image.open(target) as img:
            return {
                "format": ext,
                "content": (
                    f"Image {img.format} {img.size[0]}x{img.size[1]} mode={img.mode} ({size} B)"
                ),
                "width": img.size[0],
                "height": img.size[1],
                "mode": img.mode,
                "bytes": size,
            }
    if ext == ".zip":
        with zipfile.ZipFile(target, "r") as zf:
            names = zf.namelist()[:200]
        return {"format": ext, "entries": names, "content": "\n".join(names), "bytes": size}
    if ext in {".tar", ".gz", ".tgz"}:
        with tarfile.open(target, "r:*") as tf:
            names = [m.name for m in tf.getmembers()[:200]]
        return {"format": ext, "entries": names, "content": "\n".join(names), "bytes": size}
    if ext in DB_EXTENSIONS:
        with contextlib.closing(sqlite3.connect(str(target))) as conn:
            tables = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]
        return {
            "format": ext,
            "tables": tables,
            "content": f"SQLite database with tables: {tables}",
            "bytes": size,
        }

    raw = target.read_bytes()
    if ext == ".pdf":
        header = raw[:8].decode("ascii", "ignore")
        return {
            "format": ".pdf",
            "content": f"PDF document ({header}, {size} bytes). Previewable directly in browser.",
            "bytes": size,
        }
    try:
        text = raw.decode("utf-8")
        return {"format": ext or "text", "content": text[:max_chars], "bytes": size}
    except UnicodeDecodeError:
        b64 = base64.b64encode(raw[:256]).decode("ascii")
        return {
            "format": ext or "binary",
            "content": f"Binary file ({size} bytes). Base64 head: {b64}",
            "bytes": size,
        }


def universal_convert(src: Path, dst: Path, *, sandbox: SandboxGuard) -> dict[str, Any]:
    """Convert between formats (images via Pillow, CSV<->JSON, text/MD/HTML->PDF/DOCX/XLSX/PPTX)."""
    s_ext = src.suffix.lower()
    d_ext = dst.suffix.lower()
    dst.parent.mkdir(parents=True, exist_ok=True)

    if s_ext in IMAGE_EXTENSIONS and d_ext in IMAGE_EXTENSIONS:
        from PIL import Image  # type: ignore[import-not-found]

        with Image.open(src) as img:
            out = img.convert("RGB") if d_ext in {".jpg", ".jpeg", ".bmp"} else img
            out.save(dst)
        return {"src_ext": s_ext, "dst_ext": d_ext, "bytes": dst.stat().st_size}

    if s_ext == ".csv" and d_ext == ".json":
        with src.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        dst.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return {"src_ext": s_ext, "dst_ext": d_ext, "bytes": dst.stat().st_size}

    if s_ext == ".json" and d_ext in {".csv", ".xlsx"}:
        data = json.loads(src.read_text(encoding="utf-8"))
        if d_ext == ".xlsx":
            write_xlsx_file(dst, data)
        else:
            if isinstance(data, list) and data and isinstance(data[0], dict):
                buf = io.StringIO()
                writer = csv.DictWriter(buf, fieldnames=list(data[0].keys()))
                writer.writeheader()
                writer.writerows(data)
                dst.write_text(buf.getvalue(), encoding="utf-8")
            else:
                dst.write_text(str(data), encoding="utf-8")
        return {"src_ext": s_ext, "dst_ext": d_ext, "bytes": dst.stat().st_size}

    if d_ext == ".pdf" and s_ext in {".html", ".htm"}:
        engine = write_pdf_file(dst, src.read_text(encoding="utf-8"), title=src.stem, is_html=True)
        return {"src_ext": s_ext, "dst_ext": d_ext, "engine": engine, "bytes": dst.stat().st_size}

    extracted = universal_read(src)
    info = universal_write(dst, extracted.get("content", ""), sandbox=sandbox, title=src.stem)
    return {"src_ext": s_ext, "dst_ext": d_ext, **info}


def execute_sqlite_query(target: Path, sql: str, params: list[Any] | None = None) -> dict[str, Any]:
    """Run a parameterized SQL query against a sandboxed SQLite database file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(str(target))) as conn:
        cur = conn.execute(sql, params or [])
        cols = [d[0] for d in (cur.description or [])]
        rows = [dict(zip(cols, r, strict=False)) for r in cur.fetchall()[:200]] if cols else []
        conn.commit()
        return {"columns": cols, "rows": rows, "rowcount": cur.rowcount}
