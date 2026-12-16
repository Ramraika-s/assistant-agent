import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import type {
  ApprovalResponse,
  AuditEventResponse,
  ChatResponse,
  HealthResponse,
  MessageResponse,
  ModelProfileSummary,
  SessionResponse,
} from "../src/types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const SAMPLE_HEALTH: HealthResponse = {
  status: "ok",
  daemon_host: "127.0.0.1",
  daemon_port: 8787,
  db_path: "runtime/assistant_agent.db",
  llm_base_url: "http://127.0.0.1:8080/v1",
  llm_reachable: true,
  mcp_servers: { fedora_sys: 8, dev_ops: 8 },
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
    reasoning_effort: "low",
    enable_thinking: null,
  },
  {
    name: "fast",
    model: "fast",
    temperature: 1.0,
    top_p: 0.95,
    top_k: 20,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 0.0,
    reasoning_effort: null,
    enable_thinking: false,
  },
];

describe("Operator Console App", () => {
  beforeEach(() => {
    vi.stubGlobal("WebSocket", undefined);
  });

  it("renders status bar health indicators and model selector from /health and /models", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.includes("/sessions")) return jsonResponse([]);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(<App client={client} />);

    expect(await screen.findByText(/Daemon 127\.0\.0\.1:8787/i)).toBeInTheDocument();
    expect(screen.getByText(/LLM Router 127\.0\.0\.1:8080/i)).toBeInTheDocument();
    expect(screen.getByText(/fedora_sys \(8\)/i)).toBeInTheDocument();
    expect(screen.getByText(/dev_ops \(8\)/i)).toBeInTheDocument();

    const select = screen.getByLabelText("Model Profile") as HTMLSelectElement;
    expect(select.options).toHaveLength(2);
  });

  it("creates a session, sends a chat turn, and displays Tier 0 tool trace and answer", async () => {
    const user = userEvent.setup();
    const sessions: SessionResponse[] = [];
    const messages: MessageResponse[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/sessions") && init?.method === "POST") {
        const created: SessionResponse = {
          id: "s-1",
          title: "Session 1",
          model_profile: "fast",
          created_at: "2026-12-16T04:00:00Z",
          updated_at: "2026-12-16T04:00:00Z",
        };
        sessions.push(created);
        return jsonResponse(created, 201);
      }
      if (url.includes("/sessions/s-1/messages")) return jsonResponse(messages);
      if (url.endsWith("/sessions/s-1/chat")) {
        messages.push(
          {
            id: "m-1",
            session_id: "s-1",
            role: "user",
            content: "Check disk usage",
            reasoning_content: null,
            tool_calls_json: null,
            created_at: "2026-12-16T04:00:01Z",
          },
          {
            id: "m-2",
            session_id: "s-1",
            role: "assistant",
            content: "349 GiB free on /.",
            reasoning_content: "Inspected root filesystem.",
            tool_calls_json: null,
            created_at: "2026-12-16T04:00:02Z",
          },
        );
        const chatResp: ChatResponse = {
          session_id: "s-1",
          status: "completed",
          assistant_message: messages[1],
          tool_events: [
            {
              audit_id: "aud-1",
              tool_name: "fedora_sys.disk_usage",
              policy_tier: "tier_0_read_only",
              decision: "auto_allow",
              approval_status: "auto_allowed",
              result_summary: '{"free_gib": 349.0}',
              error_text: null,
              duration_ms: 14,
            },
          ],
          pending_approvals: [],
        };
        return jsonResponse(chatResp);
      }
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(<App client={client} />);

    await screen.findByText(/Daemon 127\.0\.0\.1:8787/i);
    await user.click(screen.getByRole("button", { name: "+ New Session" }));

    const input = screen.getByPlaceholderText(/Ask about systemd/i);
    await user.type(input, "Check disk usage{Enter}");

    expect(await screen.findByText("349 GiB free on /.")).toBeInTheDocument();
    expect(screen.getByText("fedora_sys.disk_usage")).toBeInTheDocument();
    expect(screen.getByText("Tier 0 Read-Only")).toBeInTheDocument();
    expect(screen.getByText("14 ms")).toBeInTheDocument();
  });

  it("renders Tier 2 approval card with pkexec notice and disables duplicate approve clicks", async () => {
    const user = userEvent.setup();
    let resolveResolver: ((val: Response) => void) | null = null;
    let isResolved = false;
    const pendingApproval: ApprovalResponse = {
      id: "ap-1",
      audit_id: "aud-2",
      session_id: null,
      tool_name: "fedora_sys.dnf_install_upgrade",
      arguments_json: '{"action":"install","packages":["ripgrep"]}',
      policy_tier: "tier_2_privileged",
      dry_run_preview: "pkexec dnf5 install -y ripgrep",
      status: "pending",
      created_at: "2026-12-16T04:00:00Z",
      resolved_at: null,
    };

    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/health")) return Promise.resolve(jsonResponse(SAMPLE_HEALTH));
      if (url.endsWith("/models")) return Promise.resolve(jsonResponse(SAMPLE_MODELS));
      if (url.includes("/approvals/ap-1/resolve") && init?.method === "POST") {
        isResolved = true;
        return new Promise<Response>((resolve) => {
          resolveResolver = resolve;
        });
      }
      if (url.includes("/approvals")) {
        return Promise.resolve(jsonResponse(isResolved ? [] : [pendingApproval]));
      }
      if (url.includes("/sessions")) return Promise.resolve(jsonResponse([]));
      if (url.includes("/audit")) return Promise.resolve(jsonResponse([]));
      return Promise.resolve(jsonResponse({}, 404));
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(<App client={client} />);

    expect(await screen.findByText("pkexec dnf5 install -y ripgrep")).toBeInTheDocument();
    expect(screen.getByText(/Polkit \//i)).toBeInTheDocument();

    const approveBtn = screen.getByRole("button", { name: "Approve & Execute" });
    await user.click(approveBtn);

    expect(approveBtn).toBeDisabled();
    expect(screen.getByRole("button", { name: "Deny" })).toBeDisabled();

    const resolveCalls = fetchMock.mock.calls.filter(([u]) =>
      String(u).includes("/approvals/ap-1/resolve"),
    );
    expect(resolveCalls).toHaveLength(1);
    expect(JSON.parse(String(resolveCalls[0][1]?.body))).toEqual({
      decision: "approved",
      approved_by: "web-ui",
    });

    resolveResolver!(
      jsonResponse({
        approval: { ...pendingApproval, status: "approved", resolved_at: "2026-12-16T04:01:00Z" },
        assistant_message: null,
        result_summary: "Installed",
        error_text: null,
        duration_ms: 1200,
      }),
    );

    await waitFor(() => {
      expect(screen.queryByText("pkexec dnf5 install -y ripgrep")).not.toBeInTheDocument();
    });
  });

  it("displays diagnostic banner on HTTP 503 LocalLLMUnavailableError", async () => {
    const user = userEvent.setup();
    const sessions: SessionResponse[] = [
      {
        id: "s-503",
        title: "Offline test",
        model_profile: "primary",
        created_at: "2026-12-16T04:00:00Z",
        updated_at: "2026-12-16T04:00:00Z",
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/sessions/s-503/chat")) {
        return jsonResponse({ detail: "Local LLM unreachable at 127.0.0.1:8080" }, 503);
      }
      if (url.includes("/sessions/s-503/messages")) return jsonResponse([]);
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(<App client={client} />);

    await user.click(await screen.findByText("Offline test"));
    const input = screen.getByPlaceholderText(/Ask about systemd/i);
    await user.type(input, "Hello{Enter}");

    expect(await screen.findByRole("alert")).toHaveTextContent(/HTTP 503/i);
  });

  it("filters Audit Log rows by search text and policy tier", async () => {
    const user = userEvent.setup();
    const auditRows: AuditEventResponse[] = [
      {
        id: "a1",
        session_id: "s1",
        tool_name: "fedora_sys.disk_usage",
        arguments_json: '{"path":"/"}',
        policy_tier: "tier_0_read_only",
        decision: "auto_allow",
        dry_run_preview: null,
        approval_status: "auto_allowed",
        approved_by: null,
        result_summary: "ok",
        error_text: null,
        duration_ms: 10,
        created_at: "2026-12-16T04:00:00Z",
      },
      {
        id: "a2",
        session_id: "s1",
        tool_name: "dev_ops.git_commit",
        arguments_json: '{"message":"feat: ui"}',
        policy_tier: "tier_1_local_write",
        decision: "require_approval",
        dry_run_preview: "git commit -m 'feat: ui'",
        approval_status: "approved",
        approved_by: "web-ui",
        result_summary: "committed",
        error_text: null,
        duration_ms: 35,
        created_at: "2026-12-16T04:01:00Z",
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.includes("/sessions")) return jsonResponse([]);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse(auditRows);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(<App client={client} />);

    await user.click(await screen.findByRole("tab", { name: "Audit Log" }));
    expect(await screen.findByText("fedora_sys.disk_usage")).toBeInTheDocument();
    expect(screen.getByText("dev_ops.git_commit")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Filter by policy tier"), "tier_1_local_write");
    expect(screen.queryByText("fedora_sys.disk_usage")).not.toBeInTheDocument();
    expect(screen.getByText("dev_ops.git_commit")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Filter by policy tier"), "all");
    await user.type(screen.getByLabelText("Search audit log"), "disk_usage");
    expect(screen.getByText("fedora_sys.disk_usage")).toBeInTheDocument();
    expect(screen.queryByText("dev_ops.git_commit")).not.toBeInTheDocument();
  });

  it("supports inline session rename, 2-step delete, Vision panel, and unique form id/name attributes", async () => {
    const user = userEvent.setup();
    let sessions: SessionResponse[] = [
      {
        id: "s-1",
        title: "First Session",
        model_profile: "fast",
        created_at: "2026-12-16T04:00:00Z",
        updated_at: "2026-12-16T04:00:00Z",
      },
      {
        id: "s-2",
        title: "Second Session",
        model_profile: "primary",
        created_at: "2026-12-16T04:01:00Z",
        updated_at: "2026-12-16T04:01:00Z",
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/sessions/s-1") && method === "PATCH") {
        const body = JSON.parse(String(init?.body)) as { title: string };
        sessions = sessions.map((s) => (s.id === "s-1" ? { ...s, title: body.title } : s));
        return jsonResponse(sessions[0]);
      }
      if (url.endsWith("/sessions/s-1") && method === "DELETE") {
        sessions = sessions.filter((s) => s.id !== "s-1");
        return jsonResponse({ deleted: true, session_id: "s-1" });
      }
      if (url.includes("/messages")) return jsonResponse([]);
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse([]);
      if (url.endsWith("/vision/inspect") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as { path: string };
        if (body.path === "/etc/shadow") {
          return jsonResponse({ detail: "Hard-denied path" }, 403);
        }
        if (body.path.includes("Desktop")) {
          return jsonResponse({
            ok: true,
            status: "approval_required",
            policy_tier: "tier_1_local_write",
            decision: "require_approval",
            path: body.path,
            mime_type: "image/png",
            size_bytes: 512,
            model_profile: null,
            analysis: null,
            usage: {},
            message: "Elevated path requires approval.",
          });
        }
        return jsonResponse({
          ok: true,
          status: "completed",
          policy_tier: "tier_0_read_only",
          decision: "auto_allow",
          path: body.path,
          mime_type: "image/png",
          size_bytes: 256,
          model_profile: "vision",
          analysis: "Blue test rectangle.",
          usage: {},
          message: null,
        });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { container } = render(<App client={client} />);

    await user.click(await screen.findByText("First Session"));

    // Rename inline + Escape cancel first
    await user.click(screen.getByRole("button", { name: "Rename First Session" }));
    const renameInput = screen.getByLabelText("Rename session First Session");
    expect(renameInput).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByLabelText("Rename session First Session")).not.toBeInTheDocument();

    // Open Vision panel and check form id/name uniqueness while rename input is also open
    await user.click(screen.getByRole("button", { name: "Inspect Image" }));
    await user.click(screen.getByRole("button", { name: "Rename First Session" }));

    const controls = Array.from(container.querySelectorAll("input, select, textarea"));
    const ids = controls.map((el) => el.getAttribute("id"));
    expect(controls.length).toBeGreaterThanOrEqual(5);
    for (const el of controls) {
      expect(el.getAttribute("id")).toBeTruthy();
      expect(el.getAttribute("name")).toBeTruthy();
    }
    expect(new Set(ids).size).toBe(ids.length);

    // Save renamed title
    await user.clear(screen.getByLabelText("Rename session First Session"));
    await user.type(screen.getByLabelText("Rename session First Session"), "Renamed One{Enter}");
    expect(await screen.findByText("Renamed One")).toBeInTheDocument();

    // 2-step delete active session -> switches cleanly to Second Session
    await user.click(screen.getByRole("button", { name: "Delete Renamed One" }));
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => {
      expect(screen.queryByText("Renamed One")).not.toBeInTheDocument();
    });
    expect(screen.getByText("Second Session")).toBeInTheDocument();

    // Vision panel: completed, approval_required, 403, and Capture & Inspect Screen prefill
    await user.type(screen.getByLabelText("Local Image Path"), "runtime/screenshots/shot.png");
    await user.click(screen.getByRole("button", { name: "Run Local Vision" }));
    expect(await screen.findByText("Blue test rectangle.")).toBeInTheDocument();

    await user.clear(screen.getByLabelText("Local Image Path"));
    await user.type(screen.getByLabelText("Local Image Path"), "~/Desktop/pic.png");
    await user.click(screen.getByRole("button", { name: "Run Local Vision" }));
    expect(await screen.findByText(/Approval Required/i)).toBeInTheDocument();

    await user.clear(screen.getByLabelText("Local Image Path"));
    await user.type(screen.getByLabelText("Local Image Path"), "/etc/shadow");
    await user.click(screen.getByRole("button", { name: "Run Local Vision" }));
    expect(await screen.findByText(/Policy denied \(HTTP 403\)/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Capture & Inspect Screen/i }));
    expect(screen.getByPlaceholderText(/Ask about systemd/i)).toHaveValue(
      "Take an active window screenshot and inspect it with the local vision model.",
    );

    // Audit Log form controls also have unique id & name
    await user.click(screen.getByRole("tab", { name: "Audit Log" }));
    const auditControls = Array.from(container.querySelectorAll("input, select, textarea"));
    const auditIds = auditControls.map((el) => el.getAttribute("id"));
    for (const el of auditControls) {
      expect(el.getAttribute("id")).toBeTruthy();
      expect(el.getAttribute("name")).toBeTruthy();
    }
    expect(new Set(auditIds).size).toBe(auditIds.length);
  });
});
