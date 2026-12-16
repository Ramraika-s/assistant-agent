"""Shared local document parser supporting PDF, DOCX, XLSX, CSV/TSV, text/code, and images."""

from __future__ import annotations

import csv
import io
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_TABLE_ROWS = 2000
MAX_TABLE_COLS = 50

TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".md",
        ".txt",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".html",
        ".css",
        ".sh",
        ".sql",
        ".xml",
        ".ini",
        ".cfg",
        ".log",
        ".rs",
        ".go",
        ".c",
        ".cpp",
        ".h",
        ".java",
        ".rb",
    }
)
IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    """Normalized extraction result for a local document or image."""

    file_type: str
    text: str
    is_image: bool = False
    char_count: int = 0
    page_count: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    parse_error: str | None = None


def _escape_md_cell(val: Any) -> str:
    if val is None:
        return ""
    return str(val).replace("\r\n", " ").replace("\n", " ").replace("|", "\\|").strip()


def _format_markdown_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    if width == 0:
        return ""
    padded = [r + [""] * (width - len(r)) for r in rows]
    header = padded[0]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    for row in padded[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _truncate_text(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars] + "\n\n... [truncated]", True


def _extract_image_dimensions(path: Path) -> tuple[int | None, int | None]:
    # Lightweight PNG header check (exact pixel dimensions, zero DPI scaling)
    try:
        head = path.read_bytes()[:32]
        if head.startswith(b"\x89PNG\r\n\x1a\n") and len(head) >= 24:
            w, h = struct.unpack(">II", head[16:24])
            return int(w), int(h)
    except OSError:
        pass
    try:
        import pymupdf  # type: ignore[import-untyped]

        pix = pymupdf.Pixmap(str(path))
        if pix.width > 0 and pix.height > 0:
            return int(pix.width), int(pix.height)
    except Exception:
        pass
    return None, None


def _parse_pdf(path: Path, max_chars: int) -> ParsedDocument:
    try:
        import pymupdf  # type: ignore[import-untyped]
        import pymupdf4llm  # type: ignore[import-untyped]
    except ImportError as exc:
        return ParsedDocument(
            file_type="pdf",
            text="",
            parse_error=f"PDF parser dependency missing: {exc}",
        )

    try:
        with pymupdf.open(str(path)) as doc:
            if doc.is_encrypted:
                return ParsedDocument(
                    file_type="pdf",
                    text="",
                    parse_error="PDF is password-protected / encrypted.",
                )
            page_count = len(doc)
        extracted = pymupdf4llm.to_markdown(str(path))
        if isinstance(extracted, list):
            raw_text = "\n\n".join(str(item) for item in extracted)
        else:
            raw_text = str(extracted or "")
        text, truncated = _truncate_text(raw_text.strip(), max_chars)
        return ParsedDocument(
            file_type="pdf",
            text=text,
            is_image=False,
            char_count=len(text),
            page_count=page_count,
            metadata={"page_count": page_count, "truncated": truncated},
        )
    except Exception as exc:
        return ParsedDocument(
            file_type="pdf",
            text="",
            parse_error=f"Failed to parse PDF: {exc}",
        )


def _parse_docx(path: Path, max_chars: int) -> ParsedDocument:
    try:
        import docx  # type: ignore[import-untyped]
    except ImportError as exc:
        return ParsedDocument(
            file_type="docx",
            text="",
            parse_error=f"DOCX parser dependency missing: {exc}",
        )

    try:
        document = docx.Document(str(path))
        blocks: list[str] = []
        para_count = 0
        for para in document.paragraphs:
            cleaned = para.text.strip()
            if not cleaned:
                continue
            para_count += 1
            style_name = (para.style.name if para.style is not None else "") or ""
            if style_name.startswith("Heading"):
                parts = style_name.split()
                level = int(parts[-1]) if parts and parts[-1].isdigit() else 2
                level = max(1, min(6, level))
                blocks.append(f"{'#' * level} {cleaned}")
            else:
                blocks.append(cleaned)

        table_count = 0
        for table in document.tables:
            rows: list[list[str]] = []
            for r_idx, row in enumerate(table.rows):
                if r_idx >= MAX_TABLE_ROWS:
                    break
                cells = [_escape_md_cell(c.text) for c in row.cells[:MAX_TABLE_COLS]]
                rows.append(cells)
            md_table = _format_markdown_table(rows)
            if md_table:
                table_count += 1
                blocks.append(md_table)

        joined = "\n\n".join(blocks).strip()
        text, truncated = _truncate_text(joined, max_chars)
        return ParsedDocument(
            file_type="docx",
            text=text,
            is_image=False,
            char_count=len(text),
            metadata={
                "paragraph_count": para_count,
                "table_count": table_count,
                "truncated": truncated,
            },
        )
    except Exception as exc:
        return ParsedDocument(
            file_type="docx",
            text="",
            parse_error=f"Failed to parse DOCX: {exc}",
        )


def _parse_xlsx(path: Path, max_chars: int) -> ParsedDocument:
    try:
        import openpyxl  # type: ignore[import-untyped]
    except ImportError as exc:
        return ParsedDocument(
            file_type="xlsx",
            text="",
            parse_error=f"Excel parser dependency missing: {exc}",
        )

    wb = None
    try:
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        sheet_names = list(wb.sheetnames)
        sections: list[str] = []
        truncated_sheets = False
        for name in sheet_names:
            ws = wb[name]
            rows: list[list[str]] = []
            row_count = 0
            for raw_row in ws.iter_rows(values_only=True):
                if row_count >= MAX_TABLE_ROWS:
                    truncated_sheets = True
                    break
                if raw_row is None:
                    continue
                cells = [_escape_md_cell(v) for v in raw_row[:MAX_TABLE_COLS]]
                if not any(cells):
                    continue
                rows.append(cells)
                row_count += 1
            if rows:
                md_table = _format_markdown_table(rows)
                note = (
                    f"\n\n_(Truncated at {MAX_TABLE_ROWS} rows / {MAX_TABLE_COLS} cols)_"
                    if truncated_sheets
                    else ""
                )
                sections.append(f"## Sheet: {name}\n\n{md_table}{note}")
        joined = "\n\n".join(sections).strip()
        text, truncated = _truncate_text(joined, max_chars)
        return ParsedDocument(
            file_type="xlsx",
            text=text,
            is_image=False,
            char_count=len(text),
            metadata={
                "sheet_count": len(sheet_names),
                "sheets": sheet_names[:20],
                "truncated": truncated or truncated_sheets,
            },
        )
    except Exception as exc:
        return ParsedDocument(
            file_type="xlsx",
            text="",
            parse_error=f"Failed to parse Excel workbook: {exc}",
        )
    finally:
        if wb is not None:
            wb.close()


def _parse_csv(path: Path, *, delimiter: str, file_type: str, max_chars: int) -> ParsedDocument:
    try:
        raw_text = path.read_text(encoding="utf-8", errors="replace")
        reader = csv.reader(io.StringIO(raw_text), delimiter=delimiter)
        rows: list[list[str]] = []
        truncated_rows = False
        for idx, raw_row in enumerate(reader):
            if idx >= MAX_TABLE_ROWS:
                truncated_rows = True
                break
            cells = [_escape_md_cell(c) for c in raw_row[:MAX_TABLE_COLS]]
            if any(cells):
                rows.append(cells)
        md = _format_markdown_table(rows)
        if truncated_rows:
            md += f"\n\n_(Truncated at {MAX_TABLE_ROWS} rows)_"
        text, truncated = _truncate_text(md.strip(), max_chars)
        return ParsedDocument(
            file_type=file_type,
            text=text,
            is_image=False,
            char_count=len(text),
            metadata={"row_count": len(rows), "truncated": truncated or truncated_rows},
        )
    except Exception as exc:
        return ParsedDocument(
            file_type=file_type,
            text="",
            parse_error=f"Failed to parse {file_type.upper()}: {exc}",
        )


def parse_document(path: Path, *, max_chars: int = 400_000) -> ParsedDocument:
    """Parse a local file into clean Markdown/text or image metadata without crashing."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _parse_pdf(path, max_chars=max_chars)
    if suffix == ".docx":
        return _parse_docx(path, max_chars=max_chars)
    if suffix in {".xlsx", ".xlsm"}:
        return _parse_xlsx(path, max_chars=max_chars)
    if suffix == ".csv":
        return _parse_csv(path, delimiter=",", file_type="csv", max_chars=max_chars)
    if suffix == ".tsv":
        return _parse_csv(path, delimiter="\t", file_type="tsv", max_chars=max_chars)
    if suffix in IMAGE_EXTENSIONS:
        width, height = _extract_image_dimensions(path)
        dims = f"{width}x{height}" if width and height else "unknown dimensions"
        summary = f"Image file: {path.name} ({dims}) in folder {path.parent.name}"
        return ParsedDocument(
            file_type=suffix.lstrip("."),
            text=summary,
            is_image=True,
            char_count=len(summary),
            metadata={"width": width, "height": height, "extension": suffix},
        )
    if suffix in TEXT_EXTENSIONS:
        try:
            raw = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
            text, truncated = _truncate_text(raw.strip(), max_chars)
            return ParsedDocument(
                file_type=suffix.lstrip(".") or "text",
                text=text,
                is_image=False,
                char_count=len(text),
                metadata={"line_count": len(raw.splitlines()), "truncated": truncated},
            )
        except Exception as exc:
            return ParsedDocument(
                file_type=suffix.lstrip(".") or "text",
                text="",
                parse_error=f"Failed to read text file: {exc}",
            )

    return ParsedDocument(
        file_type=suffix.lstrip(".") or "binary",
        text="",
        is_image=False,
        char_count=0,
        parse_error=f"Unsupported file type {suffix or '(no extension)'!r}",
    )


def chunk_text(text: str, *, chunk_size: int = 1200, overlap: int = 150) -> list[str]:
    """Deterministically split text into overlapping paragraph/line-aware chunks."""
    cleaned = text.strip()
    if not cleaned:
        return []
    size = max(100, int(chunk_size))
    step_overlap = max(0, min(size // 2, int(overlap)))
    if len(cleaned) <= size:
        return [cleaned]

    chunks: list[str] = []
    start = 0
    total_len = len(cleaned)
    while start < total_len:
        end = min(total_len, start + size)
        if end < total_len:
            # Prefer paragraph boundary, then newline, then whitespace
            split_at = cleaned.rfind("\n\n", start + size // 2, end)
            if split_at == -1:
                split_at = cleaned.rfind("\n", start + size // 2, end)
            if split_at == -1:
                split_at = cleaned.rfind(" ", start + size // 2, end)
            if split_at != -1 and split_at > start:
                end = split_at
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= total_len:
            break
        next_start = max(start + 1, end - step_overlap)
        start = next_start
    return chunks
