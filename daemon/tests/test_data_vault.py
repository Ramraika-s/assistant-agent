"""Hermetic tests for document parser, hot-synced DataVault, data.* tools, and /data/* API."""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path
from typing import Any

import docx
import openpyxl
import pymupdf
import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent import AgentOrchestrator
from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.data_vault import DataVault, DataVaultValidationError
from assistant_agent.documents import chunk_text, parse_document
from assistant_agent.llm import LLMResponse, LLMToolCall, LocalLLMUnavailableError
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database

TEST_API_TOKEN = "data-vault-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


def _make_png(width: int = 32, height: int = 24) -> bytes:
    raw = bytearray()
    row = b"\x00" + (b"\x10\x80\xf0" * width)
    for _ in range(height):
        raw.extend(row)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
    )


class FakeEmbedLLM:
    def __init__(
        self,
        *,
        fail_embed: bool = False,
        responses: list[LLMResponse] | None = None,
    ) -> None:
        self.fail_embed = fail_embed
        self._responses = list(responses or [])
        self.embed_calls = 0

    async def health_check(self) -> bool:
        return True

    async def embed_texts(self, texts: list[str], model: str = "embed") -> list[list[float]]:
        self.embed_calls += 1
        if self.fail_embed:
            raise LocalLLMUnavailableError("embed server offline")
        out: list[list[float]] = []
        for t in texts:
            low = t.lower()
            out.append(
                [
                    1.0 if ("budget" in low or "quarterly" in low or "q4" in low) else 0.05,
                    1.0 if ("fedora" in low or "systemd" in low) else 0.05,
                    1.0 if ("invoice" in low or "pdf" in low) else 0.05,
                ]
            )
        return out

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        if not self._responses:
            raise AssertionError("FakeEmbedLLM has no remaining responses")
        return self._responses.pop(0)


class EmptyHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {}

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        return []

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        return "{}"


def test_parse_document_supports_pdf_docx_xlsx_csv_md_png_and_corrupt_gracefully(
    tmp_path: Path,
) -> None:
    # 1. Real PDF via pymupdf
    pdf_path = tmp_path / "manual.pdf"
    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page()
    page.insert_text((72, 72), "Fedora 45 Vault Guide\nInvoice Total: $420.50")
    pdf_doc.save(str(pdf_path))
    pdf_doc.close()
    parsed_pdf = parse_document(pdf_path)
    assert parsed_pdf.parse_error is None
    assert parsed_pdf.file_type == "pdf"
    assert parsed_pdf.page_count == 1
    assert "Fedora 45 Vault Guide" in parsed_pdf.text
    assert "420.50" in parsed_pdf.text

    # 2. Real DOCX via python-docx
    docx_path = tmp_path / "spec.docx"
    word_doc = docx.Document()
    word_doc.add_heading("Architecture Notes", level=1)
    word_doc.add_paragraph("Use rootless Podman for SearXNG.")
    tbl = word_doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Service"
    tbl.cell(0, 1).text = "Port"
    tbl.cell(1, 0).text = "Daemon"
    tbl.cell(1, 1).text = "8787"
    word_doc.save(str(docx_path))
    parsed_docx = parse_document(docx_path)
    assert parsed_docx.parse_error is None
    assert parsed_docx.file_type == "docx"
    assert "# Architecture Notes" in parsed_docx.text
    assert "| Daemon | 8787 |" in parsed_docx.text

    # 3. Real XLSX via openpyxl
    xlsx_path = tmp_path / "budget.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Q4Budget"
    ws.append(["Category", "Amount"])
    ws.append(["Hardware", 1250])
    wb.save(str(xlsx_path))
    wb.close()
    parsed_xlsx = parse_document(xlsx_path)
    assert parsed_xlsx.parse_error is None
    assert parsed_xlsx.file_type == "xlsx"
    assert "## Sheet: Q4Budget" in parsed_xlsx.text
    assert "| Hardware | 1250 |" in parsed_xlsx.text

    # 4. CSV
    csv_path = tmp_path / "servers.csv"
    csv_path.write_text("host,role\n127.0.0.1,daemon\n", encoding="utf-8")
    parsed_csv = parse_document(csv_path)
    assert parsed_csv.parse_error is None
    assert "| 127.0.0.1 | daemon |" in parsed_csv.text

    # 5. Markdown
    md_path = tmp_path / "notes.md"
    md_path.write_text("# Notes\nKeep everything local-first.\n", encoding="utf-8")
    parsed_md = parse_document(md_path)
    assert parsed_md.parse_error is None
    assert "Keep everything local-first." in parsed_md.text

    # 6. PNG image
    png_path = tmp_path / "diagram.png"
    png_path.write_bytes(_make_png(32, 24))
    parsed_png = parse_document(png_path)
    assert parsed_png.parse_error is None
    assert parsed_png.is_image is True
    assert parsed_png.metadata["width"] == 32
    assert parsed_png.metadata["height"] == 24
    assert "32x24" in parsed_png.text

    # 7. Corrupt PDF produces graceful parse_error (no crash)
    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"not-a-valid-pdf-binary")
    parsed_bad = parse_document(bad_pdf)
    assert parsed_bad.parse_error is not None

    # 8. Deterministic chunker
    chunks = chunk_text("A" * 2500, chunk_size=1000, overlap=100)
    assert len(chunks) >= 3


@pytest.mark.anyio
async def test_data_vault_hot_sync_hybrid_fallback_and_path_guards(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    outside_file = tmp_path / "secret.txt"
    outside_file.write_text("top secret", encoding="utf-8")

    with Database(tmp_path / "vault.db") as db:
        llm = FakeEmbedLLM(fail_embed=False)
        vault = DataVault(db=db, llm_client=llm, data_dir=data_dir, repo_root=tmp_path)

        # Drop files directly on disk + escaping symlink (must be ignored!)
        (data_dir / "docs" / "fedora.md").write_text(
            "Fedora 45 uses systemd --user and dnf5.", encoding="utf-8"
        )
        (data_dir / "files" / "q4_budget.md").write_text(
            "Quarterly Q4 budget allocation is 1250 USD.", encoding="utf-8"
        )
        (data_dir / "files" / "escape_link.txt").symlink_to(outside_file)

        files, counts, total, total_bytes = await vault.list_files()
        assert total == 2
        assert total_bytes > 0
        assert counts == {"docs": 1, "files": 1}
        assert [f.rel_path for f in files] == ["docs/fedora.md", "files/q4_budget.md"]

        # Hybrid search uses vectors + FTS5
        hits, mode = await vault.search("quarterly budget")
        assert mode == "hybrid"
        assert hits and hits[0].rel_path == "files/q4_budget.md"
        assert hits[0].retrieval_mode == "hybrid"

        # Graceful FTS-only fallback when embed endpoint is down
        llm.fail_embed = True
        hits_fts, mode_fts = await vault.search("systemd dnf5")
        assert mode_fts == "fts_only"
        assert hits_fts and hits_fts[0].rel_path == "docs/fedora.md"

        # Modify file -> hot-sync re-indexes it; delete file -> hot-sync prunes DB & FTS
        (data_dir / "docs" / "fedora.md").write_text(
            "Fedora 45 updated note with UNIQUE_TOKEN_84A.", encoding="utf-8"
        )
        hits_mod, _ = await vault.search("UNIQUE_TOKEN_84A")
        assert hits_mod and hits_mod[0].rel_path == "docs/fedora.md"

        (data_dir / "docs" / "fedora.md").unlink()
        files_after, _, total_after, _ = await vault.list_files()
        assert total_after == 1
        assert [f.rel_path for f in files_after] == ["files/q4_budget.md"]
        hits_gone, _ = await vault.search("UNIQUE_TOKEN_84A")
        assert hits_gone == []

        # Path traversal & protected file guards
        for bad in ("../secret.txt", "/etc/passwd", "README.md", ".gitkeep", ".hidden/a.txt"):
            with pytest.raises(DataVaultValidationError):
                await vault.read_file(bad)
            with pytest.raises(DataVaultValidationError):
                await vault.delete_file(bad)


@pytest.mark.anyio
async def test_orchestrator_data_tools_and_rest_api_endpoints(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    cfg = DaemonConfig(
        db_path=tmp_path / "api_vault.db",
        skills_dir=tmp_path / "skills",
        data_dir=data_dir,
    )
    llm = FakeEmbedLLM(
        responses=[
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="d1",
                        name="data__search",
                        arguments_raw='{"query": "quarterly budget"}',
                    ),
                    LLMToolCall(
                        id="d2",
                        name="data__read",
                        arguments_raw='{"rel_path": "files/report.md"}',
                    ),
                ),
                model="fast",
                usage={},
            ),
            LLMResponse(
                content="The quarterly budget is 9900 USD.",
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={},
            ),
        ]
    )

    # 1. Orchestrator tool execution test
    with Database(tmp_path / "orch_vault.db") as db:
        vault = DataVault(db=db, llm_client=llm, data_dir=data_dir, repo_root=tmp_path)
        (data_dir / "files" / "report.md").write_text(
            "Quarterly budget target is 9900 USD.", encoding="utf-8"
        )
        session = db.create_session("Vault Query", model_profile="fast")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=EmptyHub(),  # type: ignore[arg-type]
            data_vault=vault,
            enable_auto_summarize=False,
        )
        turn = await orch.run_turn(session.id, "Check my quarterly budget in data/")
        assert turn.status == "completed"
        assert "9900" in (turn.assistant_message.content if turn.assistant_message else "")
        assert [ev.tool_name for ev in turn.tool_events] == ["data.search", "data.read"]

    # 2. REST API endpoints (/data/files, /data/upload, /data/search, /data/reindex, DELETE)
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=FakeEmbedLLM(),  # type: ignore[arg-type]
        mcp_hub=EmptyHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )
    with TestClient(app, headers=AUTH_HEADERS) as client:
        up = client.post(
            "/data/upload",
            files={"file": ("invoice.md", b"Invoice #7712 total is 420 USD.", "text/markdown")},
            data={"folder": "docs"},
        )
        assert up.status_code == 201
        assert up.json()["rel_path"] == "docs/invoice.md"

        listed = client.get("/data/files")
        assert listed.status_code == 200
        assert listed.json()["total"] >= 2

        searched = client.get("/data/search?q=7712")
        assert searched.status_code == 200
        assert searched.json()["hits"][0]["rel_path"] == "docs/invoice.md"

        reindexed = client.post("/data/reindex")
        assert reindexed.status_code == 200
        assert reindexed.json()["indexed"] >= 2

        # Protected delete -> 400, missing -> 404, valid -> 200
        assert client.delete("/data/files/README.md").status_code == 400
        assert client.delete("/data/files/docs/missing.md").status_code == 404
        deleted = client.delete("/data/files/docs/invoice.md")
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True, "rel_path": "docs/invoice.md"}

        audits = {a["tool_name"] for a in client.get("/audit").json()}
        assert {"data.upload", "data.reindex", "data.delete"}.issubset(audits)
        assert json.loads(json.dumps(listed.json()))["data_dir"] == "data"
