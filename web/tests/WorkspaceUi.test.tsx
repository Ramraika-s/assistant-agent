import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import type {
  HealthResponse,
  ModelProfileSummary,
  SessionResponse,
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

const SAMPLE_HEALTH: HealthResponse = {
  status: "ok",
  daemon_host: "127.0.0.1",
  daemon_port: 8787,
  db_path: "runtime/assistant_agent.db",
  llm_base_url: "http://127.0.0.1:8080/v1",
  llm_reachable: true,
  mcp_servers: { fedora_sys: 9 },
};

const SAMPLE_MODELS: ModelProfileSummary[] = [
  {
    name: "primary",
    model: "primary",
    temperature: 1.0,
    top_p: 1.0,
    top_k: 0,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 0.0,
    reasoning_effort: "medium",
    enable_thinking: null,
    display_name: "GPT-OSS",
    parameter_size: "20B",
    short_label: "GPT-OSS (20B)",
    thinking_mode: "effort",
    thinking_options: ["low", "medium", "high"],
    default_thinking: "medium",
    context_window: 32768,
    supports_vision: false,
    supports_tools: true,
    hidden_in_selector: false,
  },
  {
    name: "fast",
    model: "fast",
    temperature: 0.7,
    top_p: 0.8,
    top_k: 20,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 1.5,
    reasoning_effort: null,
    enable_thinking: false,
    display_name: "Qwen 3.5",
    parameter_size: "4B",
    short_label: "Qwen 3.5 (4B)",
    thinking_mode: "toggle",
    thinking_options: ["off", "on"],
    default_thinking: "off",
    context_window: 32768,
    supports_vision: true,
    supports_tools: true,
    hidden_in_selector: false,
  },
];

describe("Unified Chat + Menu, GitHub Clone Modal & Session Workspace Chips (Task 8.4C)", () => {
  beforeEach(() => {
    vi.stubGlobal("WebSocket", undefined);
  });

  it("uploads workspace files/images on GPT-OSS and Qwen 3.5, handles GitHub private auth gate, tree, unshallow, and 2-step delete", async () => {
    const user = userEvent.setup();
    const sessions: SessionResponse[] = [
      {
        id: "sess-ws",
        title: "Workspace Chat",
        model_profile: "primary",
        created_at: "2026-12-16T12:00:00Z",
        updated_at: "2026-12-16T12:00:00Z",
      },
    ];
    let attachments: WorkspaceAttachmentResponse[] = [];
    let repos: WorkspaceRepoResponse[] = [];
    const clonePayloads: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.includes("/sessions?limit=")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse([]);
      if (url.endsWith("/profile")) {
        return jsonResponse({
          display_name: "Shivam",
          preferred_model: "primary",
          default_reasoning_effort: "medium",
          auto_episodic_summary: true,
          memory_enabled: true,
        });
      }
      if (url.endsWith("/sessions/sess-ws/messages")) return jsonResponse([]);
      if (url.includes("/sessions/sess-ws/context")) {
        return jsonResponse({
          session_id: "sess-ws",
          context_usage: {
            prompt_tokens: 400,
            context_window: 32768,
            fill_ratio: 0.012,
            auto_compact_threshold: 0.8,
            compaction_count: 0,
            last_compacted_at: null,
          },
          compactions: [],
        });
      }
      if (url.endsWith("/sessions/sess-ws/workspace") && method === "GET") {
        return jsonResponse({ session_id: "sess-ws", attachments, repos });
      }
      if (url.endsWith("/sessions/sess-ws/attachments/file") && method === "POST") {
        const fd = init?.body as FormData;
        const f = fd.get("file") as File;
        const isImg = f.type.startsWith("image/");
        const rec: WorkspaceAttachmentResponse = {
          id: `att-${attachments.length + 1}`,
          session_id: "sess-ws",
          session_title: "Workspace Chat",
          filename: f.name,
          rel_path: `sess-ws/${f.name}`,
          abs_path: `/tmp/runtime/workspace/attachments/sess-ws/${f.name}`,
          file_type: isImg ? "png" : "pdf",
          is_image: isImg,
          size_bytes: 1024,
          char_count: isImg ? 20 : 180,
          extracted_preview: isImg ? "Image" : "Spec content",
          parse_error: null,
          created_at: "2026-12-16T12:05:00Z",
        };
        attachments = [...attachments, rec];
        return jsonResponse(rec, 201);
      }
      if (url.includes("/sessions/sess-ws/attachments/") && method === "DELETE") {
        const attId = url.split("/").pop() ?? "";
        const found = attachments.find((a) => a.id === attId);
        attachments = attachments.filter((a) => a.id !== attId);
        return jsonResponse({
          deleted: true,
          attachment_id: attId,
          session_id: "sess-ws",
          filename: found?.filename ?? "file",
        });
      }
      if (url.endsWith("/workspace/repos/clone") && method === "POST") {
        const payload = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        clonePayloads.push(payload);
        if (!payload.allow_private_auth) {
          return jsonResponse(
            {
              detail: "Repository may be private or require authentication.",
              code: "private_repo_auth_required",
            },
            403,
          );
        }
        const rec: WorkspaceRepoResponse = {
          id: "repo-1",
          owner: "octocat",
          repo: "secret-app",
          slug: "octocat__secret-app",
          repo_url: "https://github.com/octocat/secret-app.git",
          local_path: "/tmp/runtime/workspace/repos/octocat__secret-app",
          branch: "main",
          is_full_clone: Boolean(payload.full_clone),
          used_private_auth: true,
          file_count: 2,
          dir_count: 1,
          size_bytes: 8192,
          tree_text: "src/\n  index.ts\nREADME.md",
          tree_truncated: false,
          linked_session_ids: ["sess-ws"],
          created_at: "2026-12-16T12:06:00Z",
          updated_at: "2026-12-16T12:06:00Z",
        };
        repos = [rec];
        return jsonResponse(rec, 201);
      }
      if (url.endsWith("/workspace/repos/repo-1/unshallow") && method === "POST") {
        repos = repos.map((r) => ({ ...r, is_full_clone: true }));
        return jsonResponse(repos[0]);
      }
      if (url.endsWith("/sessions/sess-ws/repos/repo-1") && method === "DELETE") {
        repos = [];
        return jsonResponse({ detached: true, session_id: "sess-ws", repo_id: "repo-1" });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "ws-ui-tok");
    const { container } = render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await screen.findByText("Workspace Chat");
    await user.click(screen.getByText("Workspace Chat"));

    // 1. + menu works on GPT-OSS (20B)
    const plusBtn = screen.getByRole("button", { name: "Add files, images, or GitHub repo" });
    await user.click(plusBtn);
    expect(
      screen.getByRole("menuitem", { name: /Upload File \(PDF, DOCX, XLSX, MD, Code\)/i }),
    ).toBeInTheDocument();

    // Upload a PDF via hidden workspace file input
    const pdfFile = new File(["%PDF-1.4"], "spec.pdf", { type: "application/pdf" });
    const wsInput = document.getElementById("console-workspace-file-input") as HTMLInputElement;
    await user.upload(wsInput, pdfFile);
    expect(await screen.findByText("spec.pdf")).toBeInTheDocument();

    // Attach Image via + on GPT-OSS (20B) routes to session workspace
    const pngFile = new File(["png"], "arch.png", { type: "image/png" });
    const plusImgInput = document.getElementById("console-plus-image-input") as HTMLInputElement;
    await user.upload(plusImgInput, pngFile);
    expect(await screen.findByText("arch.png")).toBeInTheDocument();

    // 2-step delete on spec.pdf chip
    await user.click(screen.getByRole("button", { name: "Delete workspace file spec.pdf" }));
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => {
      expect(screen.queryByText("spec.pdf")).not.toBeInTheDocument();
    });

    // 2. Switch to Qwen 3.5 (4B) -> + menu still works, open GitHub Clone Modal
    await user.click(screen.getByRole("button", { name: "Active model selector" }));
    const listbox = await screen.findByRole("listbox", { name: "Available models" });
    await user.click(listbox.querySelector('[data-model-name="fast"]') as HTMLElement);
    await user.click(plusBtn);
    await user.click(screen.getByRole("menuitem", { name: "Clone GitHub Repo" }));

    const dialog = await screen.findByRole("dialog", { name: "Clone GitHub Repository" });
    assertUniqueFormIdsAndNames(container);

    expect(
      within(dialog).getByText(/core\.hooksPath=\/dev\/null/i),
    ).toBeInTheDocument();

    await user.type(
      within(dialog).getByLabelText("GitHub Repository URL"),
      "https://github.com/octocat/secret-app",
    );
    await user.click(within(dialog).getByRole("button", { name: "Confirm & Clone" }));

    // 403 private_repo_auth_required gate -> one-click Enable Private Auth & Retry Clone
    expect(
      await within(dialog).findByText(/Private Repository Permission Required:/i),
    ).toBeInTheDocument();
    await user.click(
      within(dialog).getByRole("button", { name: "Enable Private Auth & Retry Clone" }),
    );

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(clonePayloads).toHaveLength(2);
    expect(clonePayloads[0]?.allow_private_auth).toBe(false);
    expect(clonePayloads[1]?.allow_private_auth).toBe(true);

    // 3. Repo chip appears with shallow badge, expandable Tree, Full Clone (unshallow), and Detach
    expect(await screen.findByText("octocat/secret-app")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Tree" }));
    expect(await screen.findByText(/index\.ts/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Full Clone" }));
    expect(await screen.findByText("full")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Detach" }));
    await waitFor(() => {
      expect(screen.queryByText("octocat/secret-app")).not.toBeInTheDocument();
    });
  });
});
