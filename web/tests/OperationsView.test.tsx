import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { OperationsView } from "../src/components/OperationsView";
import { DaemonApiClient } from "../src/lib/api";
import type {
  AuditJobResponse,
  BackupItemResponse,
  CleanupResponse,
  DataFileItemResponse,
  OpsDoctorResponse,
  OpsStatusResponse,
  WorkspaceAttachmentResponse,
  WorkspaceRepoResponse,
} from "../src/types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function assertUniqueFormIdsAndNames(container: HTMLElement) {
  const controls = Array.from(container.querySelectorAll("input, select, textarea"));
  const ids = controls.map((el) => el.getAttribute("id"));
  expect(controls.length).toBeGreaterThan(0);
  for (const el of controls) {
    expect(el.getAttribute("id")).toBeTruthy();
    expect(el.getAttribute("name")).toBeTruthy();
  }
  expect(new Set(ids).size).toBe(ids.length);
}

function makeDoctorReport(): OpsDoctorResponse {
  const names = [
    "systemd_services",
    "loopback_sockets",
    "daemon_health_and_auth",
    "llm_router",
    "searxng",
    "sqlite_and_backups",
    "host_resources",
    "kde_dbus",
  ];
  return {
    overall_status: "pass",
    timestamp_utc: "2026-12-16T11:00:00+00:00",
    runtime_dir: "/tmp/runtime",
    checks: names.map((name) => ({
      name,
      status: "pass",
      summary: `${name} ok`,
      details:
        name === "host_resources"
          ? {
              ram_total_gib: 30.6,
              ram_available_gib: 20.6,
              vram_used_mib: 256.0,
              vram_total_mib: 512.0,
              gtt_used_mib: 1024.0,
              gtt_total_mib: 24576.0,
            }
          : { ok: true },
    })),
  };
}

describe("OperationsView (Task 7.2)", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("manages storage checkpoint, backup create/verify/delete, cleanup preview/apply, doctor export, audit polling, and service logs", async () => {
    const user = userEvent.setup();

    let walBytes = 131072;
    let backups: BackupItemResponse[] = [
      {
        name: "backup_20261216_080710Z",
        path: "/tmp/runtime/backups/backup_20261216_080710Z",
        created_at_utc: "2026-12-16T08:07:10+00:00",
        total_size_bytes: 299008,
        databases: [
          {
            filename: "assistant_agent.db",
            size_bytes: 299008,
            sha256: "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
            integrity_check: "ok",
          },
        ],
        manifest_valid: true,
      },
    ];

    let cleanupItems: CleanupResponse["items"] = [
      {
        category: "upload",
        path: "/tmp/runtime/uploads/orphan.png",
        relative_path: "uploads/orphan.png",
        size_bytes: 4096,
        age_days: 12.5,
        kind: "file",
        deleted: false,
      },
    ];

    let auditPollCount = 0;
    let auditState: AuditJobResponse = {
      status: "idle",
      job_id: null,
      started_at: null,
      finished_at: null,
      duration_ms: null,
      exit_code: null,
      output_lines: [],
    };

    const requestedLogUrls: string[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.endsWith("/ops/status") && method === "GET") {
        const statusBody: OpsStatusResponse = {
          ok: true,
          runtime_dir: "/tmp/runtime",
          databases: {
            "assistant_agent.db": {
              exists: true,
              size_bytes: 300000,
              wal_bytes: walBytes,
              shm_bytes: 32768,
              total_bytes: 332768 + walBytes,
            },
          },
          directories: {
            backups: { exists: true, size_bytes: 299008, item_count: backups.length },
            screenshots: { exists: true, size_bytes: 0, item_count: 0 },
            uploads: { exists: true, size_bytes: 4096, item_count: cleanupItems.length },
            "browser-artifacts": { exists: true, size_bytes: 0, item_count: 0 },
            workspace: { exists: true, size_bytes: 0, item_count: 0 },
            "browser-profile": { exists: true, size_bytes: 1024, item_count: 2 },
          },
          backups_summary: {
            count: backups.length,
            latest_backup: backups[0]?.name ?? null,
            latest_backup_utc: backups[0]?.created_at_utc ?? null,
          },
          backups,
          daemon_token: { exists: true, mode: "0600" },
          audit_running: auditState.status === "running",
        };
        return jsonResponse(statusBody);
      }

      if (url.endsWith("/ops/sqlite/checkpoint") && method === "POST") {
        const before = walBytes;
        walBytes = 0;
        return jsonResponse({
          ok: true,
          busy: 0,
          log_frames: 16,
          checkpointed_frames: 16,
          wal_bytes_before: before,
          wal_bytes_after: 0,
        });
      }

      if (url.endsWith("/ops/backups") && method === "GET") {
        return jsonResponse({ ok: true, count: backups.length, backups });
      }

      if (url.endsWith("/ops/backups") && method === "POST") {
        const created: BackupItemResponse = {
          name: "backup_20261216_110000Z",
          path: "/tmp/runtime/backups/backup_20261216_110000Z",
          created_at_utc: "2026-12-16T11:00:00+00:00",
          total_size_bytes: 300000,
          databases: [
            {
              filename: "assistant_agent.db",
              size_bytes: 300000,
              sha256: "1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef",
              integrity_check: "ok",
            },
          ],
          manifest_valid: true,
        };
        backups = [created, ...backups];
        return jsonResponse({
          ok: true,
          backup_dir: created.path,
          created_at_utc: created.created_at_utc,
          databases: created.databases,
          kept_backups: backups.map((b) => b.name),
          pruned_backups: [],
        });
      }

      if (url.includes("/ops/backups/") && url.endsWith("/verify") && method === "POST") {
        const name = url.split("/").slice(-2)[0] ?? "";
        return jsonResponse({
          ok: true,
          backup_name: name,
          backup_dir: `/tmp/runtime/backups/${name}`,
          created_at_utc: "2026-12-16T08:07:10+00:00",
          verified_databases: [
            {
              filename: "assistant_agent.db",
              size_bytes: 299008,
              sha256: "abcdef1234567890",
              integrity_check: "ok",
            },
          ],
          error: null,
        });
      }

      if (url.includes("/ops/backups/") && method === "DELETE") {
        const name = url.split("/").pop() ?? "";
        backups = backups.filter((b) => b.name !== name);
        return jsonResponse({
          ok: true,
          deleted: true,
          name,
          reclaimed_bytes: 299008,
          remaining_backups: backups.map((b) => b.name),
        });
      }

      if (url.includes("/ops/cleanup/preview") && method === "GET") {
        return jsonResponse({
          ok: true,
          dry_run: true,
          days: 7,
          count: cleanupItems.length,
          reclaimed_bytes: cleanupItems.reduce((acc, i) => acc + i.size_bytes, 0),
          items: cleanupItems,
          summary_by_category:
            cleanupItems.length > 0 ? { upload: { count: 1, size_bytes: 4096 } } : {},
          protected_paths: ["daemon.token", "searxng", "browser-profile"],
          skipped_referenced_uploads: 2,
          db_stats: {},
        });
      }

      if (url.endsWith("/ops/cleanup/apply") && method === "POST") {
        const deleted = cleanupItems.map((i) => ({ ...i, deleted: true }));
        cleanupItems = [];
        return jsonResponse({
          ok: true,
          dry_run: false,
          days: 7,
          count: deleted.length,
          reclaimed_bytes: 4096,
          items: deleted,
          summary_by_category: { upload: { count: 1, size_bytes: 4096 } },
          protected_paths: ["daemon.token", "searxng", "browser-profile"],
          skipped_referenced_uploads: 2,
          db_stats: {},
        });
      }

      if (url.endsWith("/ops/doctor") && method === "POST") {
        return jsonResponse(makeDoctorReport());
      }

      if (url.endsWith("/ops/audit/run") && method === "POST") {
        auditState = {
          status: "running",
          job_id: "job-audit-1",
          started_at: "2026-12-16T11:01:00+00:00",
          finished_at: null,
          duration_ms: null,
          exit_code: null,
          output_lines: ["[1/4] Services OK"],
        };
        return jsonResponse(auditState, 202);
      }

      if (url.endsWith("/ops/audit/status") && method === "GET") {
        if (auditState.status === "running") {
          auditPollCount += 1;
          if (auditPollCount >= 1) {
            auditState = {
              status: "passed",
              job_id: "job-audit-1",
              started_at: "2026-12-16T11:01:00+00:00",
              finished_at: "2026-12-16T11:01:05+00:00",
              duration_ms: 5000,
              exit_code: 0,
              output_lines: ["[1/4] Services OK", "FULL-STACK AUDIT PASSED."],
            };
          }
        }
        return jsonResponse(auditState);
      }

      if (url.includes("/ops/logs/") && method === "GET") {
        requestedLogUrls.push(url);
        const service = url.includes("/ops/logs/llm") ? "llm" : "daemon";
        return jsonResponse({
          service,
          unit: `assistant-agent-${service}.service`,
          lines: 50,
          log_text: `2026-12-16T16:20:00+0530 host ${service}[1]: healthy`,
        });
      }

      return jsonResponse({}, 404);
    });

    const createObjectUrlMock = vi.fn(() => "blob:doctor-json");
    const revokeObjectUrlMock = vi.fn();
    Object.defineProperty(URL, "createObjectURL", {
      writable: true,
      configurable: true,
      value: createObjectUrlMock,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      writable: true,
      configurable: true,
      value: revokeObjectUrlMock,
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "ops-tok");
    const { container } = render(<OperationsView client={client} />);

    // 1. Storage & WAL Checkpoint
    expect(await screen.findByText("daemon.token: 0600")).toBeInTheDocument();
    expect(screen.getAllByText("assistant_agent.db").length).toBeGreaterThanOrEqual(1);
    assertUniqueFormIdsAndNames(container);

    await user.click(screen.getByRole("button", { name: "Checkpoint SQLite WAL" }));
    expect(await screen.findByText(/WAL checkpoint complete: 16\/16 frames/i)).toBeInTheDocument();

    // 2. Backup Manager: Create, Verify, 2-step Delete
    expect(screen.getByText("backup_20261216_080710Z")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Create Backup Now" }));
    expect((await screen.findAllByText("backup_20261216_110000Z")).length).toBeGreaterThanOrEqual(
      1,
    );

    const verifyBtns = screen.getAllByRole("button", { name: "Verify" });
    await user.click(verifyBtns[0]);
    expect(await screen.findByText(/Verified OK \(1 DB\)/i)).toBeInTheDocument();

    const deleteBtns = screen.getAllByRole("button", { name: "Delete" });
    await user.click(deleteBtns[0]);
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByText(/Deleted backup_20261216_110000Z/i)).toBeInTheDocument();

    // 3. Cleanup Preview & 2-step Apply
    expect(screen.getByText("uploads/orphan.png")).toBeInTheDocument();
    expect(screen.getByText(/Protected Chat Uploads Skipped: 2/i)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Apply Cleanup" }));
    await user.click(screen.getByRole("button", { name: /Confirm Delete \(1 items/i }));
    expect(await screen.findByText(/Deleted 1 item\(s\), reclaimed 4\.0 KiB/i)).toBeInTheDocument();

    // 4. Doctor & Export JSON
    const exportBtn = screen.getByRole("button", { name: "Export Diagnostics JSON" });
    expect(exportBtn).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Run Doctor" }));
    expect(await screen.findByText("Overall: PASS")).toBeInTheDocument();
    expect(screen.getByText("systemd_services")).toBeInTheDocument();
    expect(screen.getByText("kde_dbus")).toBeInTheDocument();
    expect(screen.getByText("System RAM")).toBeInTheDocument();
    expect(screen.getByText("iGPU VRAM")).toBeInTheDocument();
    expect(exportBtn).not.toBeDisabled();
    await user.click(exportBtn);
    expect(createObjectUrlMock).toHaveBeenCalledTimes(1);
    expect(revokeObjectUrlMock).toHaveBeenCalledWith("blob:doctor-json");

    // 5. Full-Stack Audit Runner
    await user.click(screen.getByRole("button", { name: "Run Full-Stack Audit" }));
    expect(await screen.findByText("Status: RUNNING")).toBeInTheDocument();
    await waitFor(
      () => {
        expect(screen.getByText("Status: PASSED")).toBeInTheDocument();
      },
      { timeout: 5000 },
    );
    expect(screen.getByText(/FULL-STACK AUDIT PASSED\./)).toBeInTheDocument();

    // 6. Service Logs Viewer (switch daemon -> llm)
    expect(await screen.findByText(/host daemon\[1\]: healthy/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Service"), "llm");
    expect(await screen.findByText(/host llm\[1\]: healthy/)).toBeInTheDocument();
    expect(requestedLogUrls.some((u) => u.includes("/ops/logs/llm?lines=50"))).toBe(true);
  });

  it("manages personal data/ vault (upload, filter, reindex, 2-step delete) and workspace attachments/clones (unshallow, tree, 2-step delete)", async () => {
    const user = userEvent.setup();

    let vaultFiles: DataFileItemResponse[] = [
      {
        rel_path: "pdfs/guide.pdf",
        category: "pdfs",
        file_type: "pdf",
        is_image: false,
        size_bytes: 2048,
        mtime_ns: 1000,
        sha256: "abc123",
        chunk_count: 3,
        char_count: 1500,
        metadata: { page_count: 2 },
        parse_error: null,
        indexed_at: "2026-12-16T12:00:00Z",
      },
    ];
    let wsAttachments: WorkspaceAttachmentResponse[] = [
      {
        id: "att-ops-1",
        session_id: "sess-1",
        session_title: "Debug Session",
        filename: "trace.log",
        rel_path: "sess-1/trace.log",
        abs_path: "/tmp/runtime/workspace/attachments/sess-1/trace.log",
        file_type: "log",
        is_image: false,
        size_bytes: 512,
        char_count: 512,
        extracted_preview: "log",
        parse_error: null,
        created_at: "2026-12-16T12:01:00Z",
      },
    ];
    let wsRepos: WorkspaceRepoResponse[] = [
      {
        id: "repo-ops-1",
        owner: "octocat",
        repo: "hello-world",
        slug: "octocat__hello-world",
        repo_url: "https://github.com/octocat/hello-world.git",
        local_path: "/tmp/runtime/workspace/repos/octocat__hello-world",
        branch: "main",
        is_full_clone: false,
        used_private_auth: false,
        file_count: 2,
        dir_count: 1,
        size_bytes: 4096,
        tree_text: "src/\n  app.py\nREADME.md",
        tree_truncated: false,
        linked_session_ids: ["sess-1"],
        created_at: "2026-12-16T12:02:00Z",
        updated_at: "2026-12-16T12:02:00Z",
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.endsWith("/ops/status") && method === "GET") {
        return jsonResponse({
          ok: true,
          runtime_dir: "/tmp/runtime",
          databases: {},
          directories: {},
          backups_summary: { count: 0, latest_backup: null, latest_backup_utc: null },
          backups: [],
          daemon_token: { exists: true, mode: "0600" },
          audit_running: false,
        } satisfies OpsStatusResponse);
      }
      if (url.endsWith("/ops/backups") && method === "GET") {
        return jsonResponse({ ok: true, count: 0, backups: [] });
      }
      if (url.includes("/ops/cleanup/preview") && method === "GET") {
        return jsonResponse({
          ok: true,
          dry_run: true,
          days: 7,
          count: 0,
          reclaimed_bytes: 0,
          items: [],
          summary_by_category: {},
          protected_paths: [],
          skipped_referenced_uploads: 0,
          db_stats: {},
        });
      }
      if (url.endsWith("/ops/audit/status") && method === "GET") {
        return jsonResponse({
          status: "idle",
          job_id: null,
          started_at: null,
          finished_at: null,
          duration_ms: null,
          exit_code: null,
          output_lines: [],
        });
      }
      if (url.includes("/ops/logs/") && method === "GET") {
        return jsonResponse({
          service: "daemon",
          unit: "assistant-agent-daemon.service",
          lines: 50,
          log_text: "ok",
        });
      }
      if (url.endsWith("/data/files") && method === "GET") {
        return jsonResponse({
          data_dir: "data",
          total: vaultFiles.length,
          total_bytes: vaultFiles.reduce((a, b) => a + b.size_bytes, 0),
          counts_by_category: { pdfs: vaultFiles.length },
          files: vaultFiles,
        });
      }
      if (url.endsWith("/data/reindex") && method === "POST") {
        return jsonResponse({
          data_dir: "data",
          indexed: 1,
          skipped: 0,
          removed: 0,
          errors: 0,
          total: vaultFiles.length,
          total_bytes: vaultFiles.reduce((a, b) => a + b.size_bytes, 0),
          counts_by_category: { pdfs: vaultFiles.length },
          files: vaultFiles,
        });
      }
      if (url.endsWith("/data/upload") && method === "POST") {
        const added: DataFileItemResponse = {
          rel_path: "docs/notes.md",
          category: "docs",
          file_type: "md",
          is_image: false,
          size_bytes: 128,
          mtime_ns: 2000,
          sha256: "def456",
          chunk_count: 1,
          char_count: 80,
          metadata: {},
          parse_error: null,
          indexed_at: "2026-12-16T12:03:00Z",
        };
        vaultFiles = [...vaultFiles, added];
        return jsonResponse(added, 201);
      }
      if (url.includes("/data/files/") && method === "DELETE") {
        const rel = decodeURIComponent(url.split("/data/files/")[1] ?? "");
        vaultFiles = vaultFiles.filter((f) => f.rel_path !== rel);
        return jsonResponse({ deleted: true, rel_path: rel });
      }
      if (url.endsWith("/workspace/attachments") && method === "GET") {
        return jsonResponse({
          attachments: wsAttachments,
          total: wsAttachments.length,
          total_bytes: wsAttachments.reduce((a, b) => a + b.size_bytes, 0),
        });
      }
      if (url.includes("/workspace/attachments/") && method === "DELETE") {
        const id = url.split("/").pop() ?? "";
        const found = wsAttachments.find((a) => a.id === id);
        wsAttachments = wsAttachments.filter((a) => a.id !== id);
        return jsonResponse({
          deleted: true,
          attachment_id: id,
          session_id: found?.session_id ?? "sess-1",
          filename: found?.filename ?? "trace.log",
        });
      }
      if (url.endsWith("/workspace/repos") && method === "GET") {
        return jsonResponse({
          repos: wsRepos,
          total: wsRepos.length,
          total_bytes: wsRepos.reduce((a, b) => a + b.size_bytes, 0),
        });
      }
      if (url.endsWith("/workspace/repos/repo-ops-1/unshallow") && method === "POST") {
        wsRepos = wsRepos.map((r) => ({ ...r, is_full_clone: true }));
        return jsonResponse(wsRepos[0]);
      }
      if (url.endsWith("/workspace/repos/repo-ops-1") && method === "DELETE") {
        wsRepos = [];
        return jsonResponse({
          deleted: true,
          repo_id: "repo-ops-1",
          slug: "octocat__hello-world",
        });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "ops-vault-tok");
    const { container } = render(<OperationsView client={client} />);

    expect(await screen.findByText("pdfs/guide.pdf")).toBeInTheDocument();
    expect(await screen.findByText("trace.log")).toBeInTheDocument();
    expect(await screen.findByText("octocat/hello-world")).toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    // Vault upload, reindex, search filter, and 2-step delete
    const vaultSection = screen.getByRole("region", { name: "Personal Data Knowledge Vault" });
    await user.selectOptions(within(vaultSection).getByLabelText("Folder"), "docs");
    const uploadInput = document.getElementById("ops-data-upload-input") as HTMLInputElement;
    await user.upload(uploadInput, new File(["# Notes"], "notes.md", { type: "text/markdown" }));
    await user.click(within(vaultSection).getByRole("button", { name: "Upload to Vault" }));
    expect(await within(vaultSection).findByText("docs/notes.md")).toBeInTheDocument();

    await user.click(within(vaultSection).getByRole("button", { name: "Reindex Vault" }));
    expect(await within(vaultSection).findByText(/Reindexed vault:/i)).toBeInTheDocument();

    await user.type(within(vaultSection).getByLabelText("Filter vault"), "notes");
    expect(within(vaultSection).queryByText("pdfs/guide.pdf")).not.toBeInTheDocument();
    expect(within(vaultSection).getByText("docs/notes.md")).toBeInTheDocument();

    await user.click(within(vaultSection).getByRole("button", { name: "Delete" }));
    await user.click(within(vaultSection).getByRole("button", { name: "Confirm" }));
    expect(await within(vaultSection).findByText(/Deleted docs\/notes\.md/i)).toBeInTheDocument();

    // Workspace attachments 2-step delete + Cloned repos tree, unshallow, 2-step delete
    const wsSection = screen.getByRole("region", {
      name: "Workspace Attachments and Cloned Repositories",
    });
    await user.click(within(wsSection).getByRole("button", { name: "File Tree" }));
    expect(await within(wsSection).findByText(/app\.py/)).toBeInTheDocument();

    await user.click(within(wsSection).getByRole("button", { name: "Upgrade to Full Clone" }));
    expect(await within(wsSection).findByText("full")).toBeInTheDocument();

    await user.click(within(wsSection).getByRole("button", { name: "Delete" }));
    await user.click(within(wsSection).getByRole("button", { name: "Confirm" }));
    expect(
      await within(wsSection).findByText(/Deleted workspace attachment trace\.log/i),
    ).toBeInTheDocument();

    await user.click(within(wsSection).getByRole("button", { name: "Delete Clone" }));
    await user.click(within(wsSection).getByRole("button", { name: "Confirm" }));
    expect(
      await within(wsSection).findByText(/Deleted cloned repository octocat__hello-world/i),
    ).toBeInTheDocument();
  });
});
