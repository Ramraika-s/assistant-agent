import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import type {
  ActivityListResponse,
  ApprovalResponse,
  ChatResponse,
  HealthResponse,
  MessageResponse,
  ModelProfileSummary,
  SessionResponse,
  WebLlmStatusResponse,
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
    display_name: "GPT-OSS",
    parameter_size: "20B",
    short_label: "GPT-OSS (20B)",
    supports_reasoning_effort: true,
    reasoning_efforts: ["low", "medium", "high"],
    default_reasoning_effort: "medium",
    thinking_mode: "effort",
    thinking_options: ["low", "medium", "high"],
    default_thinking: "medium",
    context_window: 32768,
    supports_vision: false,
    supports_tools: true,
    hidden_in_selector: false,
  },
  {
    name: "primary_deep",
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
    supports_reasoning_effort: true,
    reasoning_efforts: ["low", "medium", "high"],
    default_reasoning_effort: "high",
    thinking_mode: "effort",
    thinking_options: ["low", "medium", "high"],
    default_thinking: "high",
    context_window: 32768,
    supports_vision: false,
    supports_tools: true,
    hidden_in_selector: true,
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
    supports_reasoning_effort: false,
    reasoning_efforts: [],
    default_reasoning_effort: null,
    thinking_mode: "toggle",
    thinking_options: ["off", "on"],
    default_thinking: "off",
    context_window: 32768,
    supports_vision: true,
    supports_tools: true,
    hidden_in_selector: false,
  },
  {
    name: "vision",
    model: "vision",
    temperature: 0.7,
    top_p: 0.8,
    top_k: 20,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 1.5,
    reasoning_effort: null,
    enable_thinking: false,
    display_name: "Qwen 3.5",
    parameter_size: "9B",
    short_label: "Qwen 3.5 (9B)",
    supports_reasoning_effort: false,
    reasoning_efforts: [],
    default_reasoning_effort: null,
    thinking_mode: "toggle",
    thinking_options: ["off", "on"],
    default_thinking: "off",
    context_window: 65536,
    supports_vision: true,
    supports_tools: true,
    hidden_in_selector: false,
  },
];

async function selectConsoleModel(
  user: ReturnType<typeof userEvent.setup>,
  modelName: string,
) {
  await user.click(screen.getByRole("button", { name: "Active model selector" }));
  const listbox = await screen.findByRole("listbox", { name: "Available models" });
  const option = listbox.querySelector(`[data-model-name="${modelName}"]`) as HTMLElement | null;
  if (!option) {
    throw new Error(`Model option ${modelName} not found in ModelPicker`);
  }
  await user.click(option);
}

describe("Operator Console App", () => {
  beforeEach(() => {
    vi.stubGlobal("WebSocket", undefined);
  });

  it("renders status bar health indicators, removes Sidebar Model Profile list, and exposes visible models in Console ModelPicker", async () => {
    const user = userEvent.setup();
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
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole("status", { name: /Daemon 127\.0\.0\.1:8787 · LLM online/i }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/fedora_sys \(8\)/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/dev_ops \(8\)/i)).not.toBeInTheDocument();

    // Redundant Sidebar Model Profile selector is removed
    expect(screen.queryByLabelText("Model Profile")).not.toBeInTheDocument();

    // Console ModelPicker remains the sole model switcher (primary_deep is hidden_in_selector=true)
    await user.click(screen.getByRole("button", { name: "Active model selector" }));
    const listbox = await screen.findByRole("listbox", { name: "Available models" });
    const options = Array.from(listbox.querySelectorAll('[role="option"]'));
    expect(options).toHaveLength(4);
    expect(options.map((o) => o.getAttribute("data-model-name"))).toEqual([
      "@web_llm",
      "primary",
      "fast",
      "vision",
    ]);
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
      if (url.includes("/sessions/") && (init?.method ?? "GET").toUpperCase() === "PATCH") {
        const sid = url.split("/sessions/")[1]?.split("?")[0] ?? "";
        const found = sessions.find((s) => s.id === sid) ?? sessions[0];
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return jsonResponse({ ...found, ...body });
      }
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await screen.findByRole("status", { name: /Daemon 127\.0\.0\.1:8787/i });
    await user.click(screen.getByRole("button", { name: "New Chat" }));

    const input = screen.getByLabelText("Message");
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
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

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

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/sessions/s-503/chat")) {
        return jsonResponse({ detail: "Local LLM unreachable at 127.0.0.1:8080" }, 503);
      }
      if (url.includes("/sessions/s-503/messages")) return jsonResponse([]);
      if (url.includes("/sessions/") && (init?.method ?? "GET").toUpperCase() === "PATCH") {
        const sid = url.split("/sessions/")[1]?.split("?")[0] ?? "";
        const found = sessions.find((s) => s.id === sid) ?? sessions[0];
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return jsonResponse({ ...found, ...body });
      }
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await user.click(await screen.findByText("Offline test"));
    const input = screen.getByLabelText("Message");
    await user.type(input, "Hello{Enter}");

    expect(await screen.findByRole("alert")).toHaveTextContent(/HTTP 503/i);
  });

  it("navigates to Activity sidebar page without top-bar Audit Log tab and filters entries", async () => {
    const user = userEvent.setup();
    const activityEntries = [
      {
        id: "a1",
        session_id: "s1",
        session_title: "Disk Check",
        event_scope: "agent_chat",
        action_type: "read",
        tool_name: "fedora_sys.disk_usage",
        target_resource: "/",
        arguments_json: '{"path":"/"}',
        policy_tier: "tier_0_read_only",
        decision: "auto_allow",
        status: "completed",
        dry_run_preview: null,
        approval_status: "auto_allowed",
        approved_by: null,
        result_summary: "ok",
        error_text: null,
        duration_ms: 10,
        model_profile: "fast",
        created_at: "2026-12-16T04:00:00Z",
      },
      {
        id: "a2",
        session_id: "s1",
        session_title: "Disk Check",
        event_scope: "agent_chat",
        action_type: "local_write",
        tool_name: "dev_ops.git_commit",
        target_resource: "/tmp/repo",
        arguments_json: '{"message":"feat: ui"}',
        policy_tier: "tier_1_local_write",
        decision: "require_approval",
        status: "completed",
        dry_run_preview: "git commit -m 'feat: ui'",
        approval_status: "approved",
        approved_by: "web-ui",
        result_summary: "committed",
        error_text: null,
        duration_ms: 35,
        model_profile: "primary",
        created_at: "2026-12-16T04:01:00Z",
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.includes("/sessions")) return jsonResponse([]);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/activity")) {
        const parsed = new URL(url);
        const actionFilter = parsed.searchParams.get("action_type");
        const q = (parsed.searchParams.get("q") ?? "").toLowerCase();
        const filtered = activityEntries.filter((ev) => {
          if (actionFilter && ev.action_type !== actionFilter) return false;
          if (q && !ev.tool_name.toLowerCase().includes(q)) return false;
          return true;
        });
        const resp: ActivityListResponse = {
          items: filtered,
          total: filtered.length,
          limit: 50,
          offset: 0,
          scope: "agent_chat",
          counts_by_action: {
            read: 1,
            local_write: 1,
            external_send: 0,
            privileged: 0,
            system: 0,
          },
          counts_by_scope: { agent_chat: 2, system_ops: 0 },
          sessions: [{ id: "s1", title: "Disk Check" }],
        };
        return jsonResponse(resp);
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await screen.findByRole("status", { name: /Daemon 127\.0\.0\.1:8787/i });
    expect(screen.queryByRole("tab", { name: "Audit Log" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("link", { name: /Activity/i }));
    expect(await screen.findByText("fedora_sys.disk_usage")).toBeInTheDocument();
    expect(screen.getByText("dev_ops.git_commit")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Action Type"), "local_write");
    await waitFor(() => {
      expect(screen.queryByText("fedora_sys.disk_usage")).not.toBeInTheDocument();
    });
    expect(screen.getByText("dev_ops.git_commit")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Action Type"), "");
    await user.type(screen.getByLabelText("Search"), "disk_usage");
    await waitFor(() => {
      expect(screen.queryByText("dev_ops.git_commit")).not.toBeInTheDocument();
    });
    expect(screen.getByText("fedora_sys.disk_usage")).toBeInTheDocument();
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
      if (url.includes("/sessions/") && (init?.method ?? "GET").toUpperCase() === "PATCH") {
        const sid = url.split("/sessions/")[1]?.split("?")[0] ?? "";
        const found = sessions.find((s) => s.id === sid) ?? sessions[0];
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return jsonResponse({ ...found, ...body });
      }
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/activity")) {
        return jsonResponse({
          items: [],
          total: 0,
          limit: 50,
          offset: 0,
          scope: "agent_chat",
          counts_by_action: {},
          counts_by_scope: { agent_chat: 0, system_ops: 0 },
          sessions: [],
        });
      }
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
    const { container } = render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await user.click(await screen.findByText("First Session"));

    // Rename inline + Escape cancel first
    await user.click(screen.getByRole("button", { name: "Rename First Session" }));
    const renameInput = screen.getByLabelText("Rename session First Session");
    expect(renameInput).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByLabelText("Rename session First Session")).not.toBeInTheDocument();

    // Open Vision panel and check form id/name uniqueness while rename input is also open
    await user.click(screen.getByRole("button", { name: /Add files, images/i }));
    await user.click(screen.getByRole("menuitem", { name: "Inspect Image Path" }));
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
    const rail = screen.getByLabelText("Primary navigation");
    await user.clear(within(rail).getByLabelText("Rename session First Session"));
    await user.type(within(rail).getByLabelText("Rename session First Session"), "Renamed One{Enter}");
    expect(await within(rail).findByText("Renamed One")).toBeInTheDocument();

    // 2-step delete active session -> switches cleanly to Second Session
    await user.click(within(rail).getByRole("button", { name: "Delete Renamed One" }));
    await user.click(within(rail).getByRole("button", { name: "Confirm" }));
    await waitFor(() => {
      expect(within(rail).queryByText("Renamed One")).not.toBeInTheDocument();
    });
    expect(within(rail).getByText("Second Session")).toBeInTheDocument();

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
    expect(screen.getByLabelText("Message")).toHaveValue(
      "Take an active window screenshot and inspect it with the local vision model.",
    );

    // Activity Ledger form controls also have unique id & name
    await user.click(screen.getByRole("link", { name: /Activity/i }));
    await screen.findByRole("heading", { name: "Activity" });
    const activityControls = Array.from(container.querySelectorAll("input, select, textarea"));
    const activityIds = activityControls.map((el) => el.getAttribute("id"));
    for (const el of activityControls) {
      expect(el.getAttribute("id")).toBeTruthy();
      expect(el.getAttribute("name")).toBeTruthy();
    }
    expect(new Set(activityIds).size).toBe(activityIds.length);
  });

  it("renders closed-by-default Thinking & nested Tool Calls dropdowns, dynamic Thinking selector, and Vision composer", async () => {
    const user = userEvent.setup();
    const sessions: SessionResponse[] = [
      {
        id: "s-ux",
        title: "UX Test",
        model_profile: "primary",
        created_at: "2026-12-16T04:00:00Z",
        updated_at: "2026-12-16T04:00:00Z",
      },
    ];
    let messages: MessageResponse[] = [
      {
        id: "m-u1",
        session_id: "s-ux",
        role: "user",
        content: "What date is it?",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-16T04:00:01Z",
      },
      {
        id: "m-a1",
        session_id: "s-ux",
        role: "assistant",
        content: "Today is 2026-12-16.",
        reasoning_content: "Checked local system clock first.",
        tool_calls_json: null,
        tool_trace: [
          {
            call_id: "c1",
            tool_name: "fedora_sys.get_current_time",
            arguments: {},
            output: '{"ok": true, "date": "2026-12-16"}',
            tier: "tier_0_read_only",
            decision: "auto_allow",
            duration_ms: 2,
            status: "completed",
          },
        ],
        created_at: "2026-12-16T04:00:02Z",
      },
    ];

    const chatBodies: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.includes("/sessions/s-ux/messages")) return jsonResponse(messages);
      if (url.endsWith("/sessions/s-ux/chat")) {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        chatBodies.push(body);
        messages = [
          ...messages,
          {
            id: `m-${messages.length + 1}`,
            session_id: "s-ux",
            role: "user",
            content: String(body.content),
            reasoning_content: null,
            tool_calls_json: null,
            attachments: (body.attachments as string[] | undefined) ?? [],
            created_at: "2026-12-16T04:01:00Z",
          },
        ];
        return jsonResponse({
          session_id: "s-ux",
          status: "completed",
          assistant_message: null,
          tool_events: [],
          pending_approvals: [],
          tool_trace: [],
        });
      }
      if (url.includes("/sessions/") && (init?.method ?? "GET").toUpperCase() === "PATCH") {
        const sid = url.split("/sessions/")[1]?.split("?")[0] ?? "";
        const found = sessions.find((s) => s.id === sid) ?? sessions[0];
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return jsonResponse({ ...found, ...body });
      }
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { container } = render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await user.click(await screen.findByText("UX Test"));

    // Thinking dropdown is closed by default and expands on click
    const thinkingToggle = await screen.findByRole("button", { name: /Thinking/i });
    expect(thinkingToggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("Checked local system clock first.")).not.toBeInTheDocument();
    await user.click(thinkingToggle);
    expect(thinkingToggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Checked local system clock first.")).toBeInTheDocument();

    // Nested Tool Calls dropdown: closed by default -> Tool Calls (1) -> call -> Requested Tool Call + Tool Output
    const toolsToggle = screen.getByRole("button", { name: /Tool Calls \(1\)/i });
    expect(toolsToggle).toHaveAttribute("aria-expanded", "false");
    await user.click(toolsToggle);
    const callToggle = screen.getByRole("button", { name: /fedora_sys\.get_current_time/i });
    await user.click(callToggle);
    await user.click(screen.getByRole("button", { name: /Requested Tool Call/i }));
    await user.click(screen.getByRole("button", { name: /Tool Output/i }));
    expect(screen.getByText(/"date": "2026-12-16"/)).toBeInTheDocument();

    // Unified Thinking selector lives inside the + menu: Low/Medium/High for GPT-OSS (20B)
    await user.click(screen.getByRole("button", { name: /Add files, images/i }));
    const reasoningSelect = screen.getByLabelText("Thinking level") as HTMLSelectElement;
    expect(reasoningSelect).toBeInTheDocument();
    expect(Array.from(reasoningSelect.options).map((o) => o.text)).toEqual([
      "Thinking: Low",
      "Thinking: Medium",
      "Thinking: High",
    ]);
    await user.selectOptions(reasoningSelect, "high");
    await user.keyboard("{Escape}");

    await user.type(screen.getByLabelText("Message"), "Check again{Enter}");
    await waitFor(() => {
      expect(chatBodies).toHaveLength(1);
    });
    expect(chatBodies[0].reasoning_effort).toBe("high");

    // Switch to Qwen 3.5 (4B): auto-reconciles to "off", shows Off/On, unlocks Image Attachment Bar
    await selectConsoleModel(user, "fast");
    await user.click(screen.getByRole("button", { name: /Add files, images/i }));
    const fastThinkingSelect = screen.getByLabelText("Thinking level") as HTMLSelectElement;
    expect(Array.from(fastThinkingSelect.options).map((o) => o.text)).toEqual([
      "Thinking: Off",
      "Thinking: On",
    ]);
    expect(fastThinkingSelect.value).toBe("off");
    expect(screen.getByLabelText("Attach Local Image Path")).toBeInTheDocument();
    await user.selectOptions(fastThinkingSelect, "on");
    expect(fastThinkingSelect.value).toBe("on");
    await user.keyboard("{Escape}");

    // Switch to Qwen 3.5 (9B): keeps Off/On selector, Image Attachment Bar stays unlocked
    await selectConsoleModel(user, "vision");
    await user.click(screen.getByRole("button", { name: /Add files, images/i }));
    const visionThinkingSelect = screen.getByLabelText("Thinking level") as HTMLSelectElement;
    expect(Array.from(visionThinkingSelect.options).map((o) => o.text)).toEqual([
      "Thinking: Off",
      "Thinking: On",
    ]);
    await user.selectOptions(visionThinkingSelect, "off");
    await user.keyboard("{Escape}");

    // BUG-16: Attach local image path lives inside the + menu instead of cluttering the composer.
    await user.click(screen.getByRole("button", { name: /Add files, images/i }));
    const attachInput = screen.getByLabelText("Attach Local Image Path");
    await user.type(attachInput, "runtime/screenshots/shot.png");
    await user.click(screen.getByRole("button", { name: "Attach Path" }));
    expect(screen.getByText("runtime/screenshots/shot.png")).toBeInTheDocument();

    // All form controls in Vision mode have unique id and non-empty name
    const controls = Array.from(container.querySelectorAll("input, select, textarea"));
    const ids = controls.map((el) => el.getAttribute("id"));
    for (const el of controls) {
      expect(el.getAttribute("id")).toBeTruthy();
      expect(el.getAttribute("name")).toBeTruthy();
    }
    expect(new Set(ids).size).toBe(ids.length);

    await user.type(
      screen.getByPlaceholderText(/Ask about the attached image/i),
      "What is in this screenshot?{Enter}",
    );
    await waitFor(() => {
      expect(chatBodies).toHaveLength(2);
    });
    expect(chatBodies[1].model_profile).toBe("vision");
    expect(chatBodies[1].reasoning_effort).toBe("off");
    expect(chatBodies[1].attachments).toEqual(["runtime/screenshots/shot.png"]);

    // Switching back to GPT-OSS (20B) auto-reconciles from "off" to "medium"
    await selectConsoleModel(user, "primary");
    await user.click(screen.getByRole("button", { name: /Add files, images/i }));
    expect((screen.getByLabelText("Thinking level") as HTMLSelectElement).value).toBe("medium");
  });

  it("renders live Context Meter, triggers manual Compact, and shows collapsible divider without hiding older messages", async () => {
    const user = userEvent.setup();
    const sessions: SessionResponse[] = [
      {
        id: "s-ctx",
        title: "Compaction Session",
        model_profile: "fast",
        created_at: "2026-12-16T22:00:00Z",
        updated_at: "2026-12-16T22:00:00Z",
      },
    ];
    const messages: MessageResponse[] = [
      {
        id: "m-old-1",
        session_id: "s-ctx",
        role: "user",
        content: "Older user message that must remain visible.",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-16T22:00:01Z",
      },
      {
        id: "m-old-2",
        session_id: "s-ctx",
        role: "assistant",
        content: "Older assistant reply.",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-16T22:00:02Z",
      },
      {
        id: "m-new-1",
        session_id: "s-ctx",
        role: "user",
        content: "Recent follow-up message.",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-16T22:00:03Z",
      },
    ];

    let contextState = {
      session_id: "s-ctx",
      context_usage: {
        prompt_tokens: 22000,
        context_window: 32768,
        fill_ratio: 0.6714,
        auto_compact_threshold: 0.8,
        compaction_count: 0,
        last_compacted_at: null as string | null,
      },
      compactions: [] as Array<{
        id: string;
        session_id: string;
        compacted_through_message_id: string;
        summary_text: string;
        tokens_before: number;
        tokens_after: number;
        messages_compacted: number;
        tool_outputs_pruned: number;
        trigger: string;
        model_profile: string;
        created_at: string;
      }>,
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.includes("/sessions/s-ctx/context")) return jsonResponse(contextState);
      if (url.endsWith("/sessions/s-ctx/compact") && init?.method === "POST") {
        const comp = {
          id: "comp-1",
          session_id: "s-ctx",
          compacted_through_message_id: "m-old-2",
          summary_text: "## Goal & Decisions\nPreserved all details.",
          tokens_before: 22000,
          tokens_after: 3100,
          messages_compacted: 2,
          tool_outputs_pruned: 0,
          trigger: "manual",
          model_profile: "fast",
          created_at: "2026-12-16T22:05:00Z",
        };
        contextState = {
          session_id: "s-ctx",
          context_usage: {
            prompt_tokens: 3100,
            context_window: 32768,
            fill_ratio: 0.0946,
            auto_compact_threshold: 0.8,
            compaction_count: 1,
            last_compacted_at: comp.created_at,
          },
          compactions: [comp],
        };
        return jsonResponse({
          session_id: "s-ctx",
          compacted: true,
          reason: "Compacted 2 messages.",
          compaction: comp,
          context_usage: contextState.context_usage,
          tokens_before: 22000,
          tokens_after: 3100,
          messages_compacted: 2,
          tool_outputs_pruned: 0,
        });
      }
      if (url.includes("/sessions/s-ctx/messages")) return jsonResponse(messages);
      if (url.includes("/sessions/") && (init?.method ?? "GET").toUpperCase() === "PATCH") {
        const sid = url.split("/sessions/")[1]?.split("?")[0] ?? "";
        const found = sessions.find((s) => s.id === sid) ?? sessions[0];
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return jsonResponse({ ...found, ...body });
      }
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await user.click(await screen.findByText("Compaction Session"));

    // Context meter renders amber warning tone at 67%
    const meter = await screen.findByLabelText("Context window usage");
    expect(meter).toHaveTextContent("22k / 32.8k · 67%");
    expect(meter.className).toContain("context-meter-warn");

    // Click Compact -> meter updates to 9%, notice banner appears, collapsible divider renders
    await user.click(screen.getByRole("button", { name: "Compact" }));
    expect(await screen.findByText(/Context compacted: 22\.0k -> 3\.1k tokens/i)).toBeInTheDocument();
    expect(screen.getByLabelText("Context window usage")).toHaveTextContent("3.1k / 32.8k · 9%");

    // Older raw messages remain visible (lossless UI)
    expect(screen.getByText("Older user message that must remain visible.")).toBeInTheDocument();

    // Collapsible divider is closed by default and expands on click to show handoff summary
    const dividerBtn = screen.getByRole("button", {
      name: /Context compacted · 22k -> 3\.1k tokens · manual/i,
    });
    expect(dividerBtn).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/Preserved all details\./i)).not.toBeInTheDocument();
    await user.click(dividerBtn);
    expect(dividerBtn).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/Preserved all details\./i)).toBeInTheDocument();
  });

  it("renders Tier 3 approval card in App, retries after 403 wrong PIN, and succeeds with send_pin + payload_sha256", async () => {
    const user = userEvent.setup();
    let isResolved = false;
    const resolveBodies: Array<Record<string, unknown>> = [];
    const pendingTier3: ApprovalResponse = {
      id: "ap-t3-app",
      audit_id: "aud-t3-app",
      session_id: null,
      tool_name: "github.create_comment",
      arguments_json: '{"repo":"octo/app","body":"LGTM"}',
      policy_tier: "tier_3_external_send",
      dry_run_preview: '{"repo":"octo/app","body":"LGTM"}',
      status: "pending",
      created_at: "2026-12-17T01:00:00Z",
      resolved_at: null,
      payload_sha256: "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
      payload_preview: {
        tool_name: "github.create_comment",
        summary_fields: { repo: "octo/app", body_preview: "LGTM" },
        payload_sha256: "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
        short_fingerprint: "abcdef123456",
      },
      requires_send_pin: true,
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/approvals/ap-t3-app/resolve") && init?.method === "POST") {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        resolveBodies.push(body);
        if (body.send_pin === "badpin") {
          return jsonResponse(
            {
              detail: "Invalid Send PIN (4 attempt(s) remaining).",
              code: "invalid_send_pin",
              remaining_attempts: 4,
            },
            403,
          );
        }
        isResolved = true;
        return jsonResponse({
          approval: { ...pendingTier3, status: "approved", resolved_at: "2026-12-17T01:01:00Z" },
          assistant_message: null,
          result_summary: "Posted comment",
          error_text: null,
          duration_ms: 150,
        });
      }
      if (url.includes("/approvals")) return jsonResponse(isResolved ? [] : [pendingTier3]);
      if (url.includes("/sessions")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    expect(await screen.findByText("Tier 3 · External Send / Write")).toBeInTheDocument();
    expect(screen.getByText("abcdef123456")).toBeInTheDocument();
    expect(screen.getByText("octo/app")).toBeInTheDocument();

    const pinInput = screen.getByLabelText("Step-Up Send PIN");
    await user.type(pinInput, "badpin");
    await user.click(screen.getByRole("button", { name: "Approve & Send" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Invalid Send PIN \(4 attempt\(s\) remaining\)\./i,
    );
    expect(screen.getByText("Tier 3 · External Send / Write")).toBeInTheDocument();

    await user.type(pinInput, "goodpin");
    await user.click(screen.getByRole("button", { name: "Approve & Send" }));

    await waitFor(() => {
      expect(screen.queryByText("Tier 3 · External Send / Write")).not.toBeInTheDocument();
    });
    expect(resolveBodies).toEqual([
      {
        decision: "approved",
        approved_by: "web-ui",
        send_pin: "badpin",
        payload_sha256: "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
      },
      {
        decision: "approved",
        approved_by: "web-ui",
        send_pin: "goodpin",
        payload_sha256: "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
      },
    ]);
  });

  it("navigates to MCPs page from sidebar and refreshes /connectors when an account is added", async () => {
    const user = userEvent.setup();
    let githubAccounts: Array<Record<string, unknown>> = [];
    let connectorMentions = ["@fedora_sys", "@dev_ops"];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/health")) {
        return jsonResponse({
          ...SAMPLE_HEALTH,
          mcp_servers: {
            ...SAMPLE_HEALTH.mcp_servers,
            ...(githubAccounts.length > 0 ? { github: 6 } : {}),
          },
        });
      }
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.includes("/sessions")) return jsonResponse([]);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.endsWith("/skills")) {
        return jsonResponse({ skills: [], skills_dir: "skills", revision: 1, total: 0, enabled_count: 0 });
      }
      if (url.endsWith("/connectors")) {
        return jsonResponse({
          connectors: connectorMentions.map((mention) => ({
            id: mention.slice(1),
            mention,
            label: mention,
            kind: "mcp",
            description: "MCP",
            requires_argument: false,
            argument_hint: "",
            tool_count: 6,
            available: true,
          })),
          commands: [],
          total: connectorMentions.length,
          mcp_count: connectorMentions.length,
          builtin_count: 0,
        });
      }
      if (url.endsWith("/mcps/google")) {
        return jsonResponse({
          client_secret_configured: false,
          client_id_hint: null,
          connected: false,
          tool_count: 0,
          accounts: [],
        });
      }
      if (url.endsWith("/mcps/github") && method === "GET") {
        return jsonResponse({
          connected: githubAccounts.length > 0,
          tool_count: githubAccounts.length > 0 ? 6 : 0,
          gh_cli_available: false,
          accounts: githubAccounts,
        });
      }
      if (url.endsWith("/mcps/github/accounts") && method === "POST") {
        const acct = {
          id: "personal",
          name: "Personal GitHub",
          username: "shivam",
          display_name: "Shivam",
          token_type: "pat_fine_grained",
          scopes: [],
          is_default: true,
          enabled: true,
          allow_writes: false,
          health: "active",
          last_error: null,
          last_checked_at: "2026-12-17T02:00:00Z",
          created_at: "2026-12-17T02:00:00Z",
          updated_at: "2026-12-17T02:00:00Z",
        };
        githubAccounts = [acct];
        connectorMentions = ["@fedora_sys", "@dev_ops", "@github"];
        return jsonResponse(acct, 201);
      }
      if (url.endsWith("/mcps/custom")) {
        return jsonResponse({ servers: [], builtin_external: [] });
      }
      if (url.endsWith("/system/tools")) {
        return jsonResponse({ total_tools: 0, tier_counts: {}, servers: [] });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await screen.findByRole("status", { name: /Daemon 127\.0\.0\.1:8787/i });
    await user.click(screen.getByRole("link", { name: /Settings/i }));
    await user.click(await screen.findByTestId("settings-nav-connectors"));

    expect(
      await screen.findByRole("heading", { name: "Connectors & MCPs" }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "+ Add GitHub Account" }));
    await user.type(screen.getByLabelText("Account Slug ID (optional)"), "personal");
    await user.type(screen.getByLabelText("Display Name"), "Personal GitHub");
    await user.type(
      screen.getByLabelText("GitHub Personal Access Token (Write-Only)"),
      "github_pat_live_999",
    );
    await user.click(screen.getByRole("button", { name: "Connect GitHub PAT" }));

    expect(
      await screen.findByText(/Connected GitHub account @shivam \(personal\)\./i),
    ).toBeInTheDocument();

    // Verify /connectors was refreshed dynamically after account mutation
    const connectorCalls = fetchMock.mock.calls.filter(([u]) => String(u).endsWith("/connectors"));
    expect(connectorCalls.length).toBeGreaterThanOrEqual(2);
  });

  it("refreshes grouped Local/Cloud Console model selector immediately when a cloud model is added on APIs page", async () => {
    const user = userEvent.setup();
    let cloudModels: ModelProfileSummary[] = [];
    let overviewModels: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/cloud/models") && method === "POST") {
        cloudModels = [
          {
            name: "cloud:nvidia_nim:llama-3.3-70b",
            model: "meta/llama-3.3-70b-instruct",
            temperature: 1.0,
            top_p: 1.0,
            top_k: 0,
            min_p: 0.0,
            repeat_penalty: 1.0,
            presence_penalty: 0.0,
            reasoning_effort: null,
            enable_thinking: null,
            display_name: "Llama 3.3 70B",
            parameter_size: "FREE",
            short_label: "Llama 3.3 70B",
            supports_reasoning_effort: false,
            reasoning_efforts: [],
            default_reasoning_effort: null,
            thinking_mode: "none",
            thinking_options: [],
            default_thinking: null,
            context_window: 128000,
            supports_vision: false,
            supports_tools: true,
            resource_pool: "cloud:nvidia_nim",
            hidden_in_selector: false,
            is_cloud: true,
            provider_id: "nvidia_nim",
            pool: "free",
            health_status: "healthy",
          },
        ];
        const created = {
          id: "cloud:nvidia_nim:llama-3.3-70b",
          provider_id: "nvidia_nim",
          display_name: "Llama 3.3 70B",
          model_id: "meta/llama-3.3-70b-instruct",
          pool: "free",
          priority: 100,
          enabled: true,
          context_window: 128000,
          max_output_tokens: 4096,
          input_cost_per_1m_usd: 0,
          output_cost_per_1m_usd: 0,
          supports_tools: true,
          supports_vision: false,
          allow_in_chat: true,
          allow_in_consult: true,
          health_status: "healthy",
          last_error: null,
          last_status_code: null,
          last_error_at: null,
          retry_after_seconds: null,
          consecutive_failures: 0,
          rpm_current: 0,
          rpm_limit: 40,
          created_at: "2026-12-17T00:00:00Z",
          updated_at: "2026-12-17T00:00:00Z",
        };
        overviewModels = [created];
        return jsonResponse(created, 201);
      }
      if (url.endsWith("/models")) return jsonResponse([...SAMPLE_MODELS, ...cloudModels]);
      if (url.includes("/sessions")) return jsonResponse([]);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.endsWith("/connectors")) {
        return jsonResponse({
          connectors: [],
          commands: [],
          total: 0,
          mcp_count: 0,
          builtin_count: 0,
        });
      }
      if (url.endsWith("/skills")) {
        return jsonResponse({ skills: [], skills_dir: "skills", revision: 1, total: 0, enabled_count: 0 });
      }
      if (url.endsWith("/cloud/presets")) {
        return jsonResponse({ presets: [] });
      }
      if (url.endsWith("/cloud/overview")) {
        return jsonResponse({
          providers: [
            {
              id: "nvidia_nim",
              name: "NVIDIA NIM",
              preset: "nvidia_nim",
              adapter: "openai_compatible",
              base_url: "https://integrate.api.nvidia.com/v1",
              api_key_set: true,
              api_key_masked: "nvapi-...1234",
              enabled: true,
              rpm_limit_enabled: true,
              rpm_limit: 40,
              rpd_limit_enabled: false,
              rpd_limit: null,
              redact_pii: true,
              anthropic_version: "2023-06-01",
              extra_headers: {},
              rpm_current: 0,
              rpm_limit_effective: 40,
              created_at: "2026-12-17T00:00:00Z",
              updated_at: "2026-12-17T00:00:00Z",
            },
          ],
          models: overviewModels,
          budgets: {
            daily_usd_cap: 2.0,
            daily_token_cap: 200000,
            auto_spillover_to_paid: false,
          },
          paid_within_budget: true,
          today_usage: {
            utc_date: "2026-12-17",
            free: {
              utc_date: "2026-12-17",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            paid: {
              utc_date: "2026-12-17",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            remaining_paid_usd: 2.0,
            remaining_paid_tokens: 200000,
          },
        });
      }
      if (url.includes("/cloud/usage")) {
        return jsonResponse({
          days: 7,
          today: {
            utc_date: "2026-12-17",
            free: {
              utc_date: "2026-12-17",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            paid: {
              utc_date: "2026-12-17",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            remaining_paid_usd: 2.0,
            remaining_paid_tokens: 200000,
          },
          daily_breakdown: [],
          entries: [],
        });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await screen.findByRole("status", { name: /Daemon 127\.0\.0\.1:8787/i });
    await user.click(screen.getByRole("link", { name: /Settings/i }));
    await user.click(await screen.findByTestId("settings-nav-models"));
    expect(await screen.findByText("NVIDIA NIM")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "+ Add Model" }));
    await user.type(screen.getByLabelText("Upstream Model ID"), "meta/llama-3.3-70b-instruct");
    await user.type(screen.getByLabelText("Display Name (optional)"), "Llama 3.3 70B");
    await user.click(screen.getByRole("button", { name: "Add Model" }));

    expect(
      await screen.findByText("Added model cloud:nvidia_nim:llama-3.3-70b (meta/llama-3.3-70b-instruct)."),
    ).toBeInTheDocument();

    // Return to Console -> grouped searchable picker already includes the new Cloud Free model
    await user.click(screen.getByRole("button", { name: "New Chat" }));
    await user.click(await screen.findByRole("button", { name: "Active model selector" }));
    const listbox = await screen.findByRole("listbox", { name: "Available models" });
    expect(listbox.querySelector('[role="group"][aria-label="Local Models"]')).toBeInTheDocument();
    const freeGroup = listbox.querySelector('[role="group"][aria-label="Cloud Models — Free"]');
    expect(freeGroup).toBeInTheDocument();
    expect(freeGroup?.textContent).toContain("Llama 3.3 70B");

    const cloudOption = listbox.querySelector(
      '[data-model-name="cloud:nvidia_nim:llama-3.3-70b"]',
    ) as HTMLElement;
    await user.click(cloudOption);
    expect(
      screen.getByRole("button", { name: "Active model selector" }).querySelector(".model-picker-trigger-name"),
    ).toHaveAttribute("title", expect.stringContaining("Cloud · Free"));
  });

  it("loads /subagents on session switch, defaults execution mode to Solo, and renders ApprovalDeck for 2+ approvals", async () => {
    const user = userEvent.setup();
    const subagentFetches: string[] = [];
    const sessions: SessionResponse[] = [
      {
        id: "s-mode-1",
        title: "Mode Check",
        model_profile: "primary",
        mode: "solo",
        created_at: "2026-12-17T00:00:00Z",
        updated_at: "2026-12-17T00:00:00Z",
      },
    ];
    const twoApprovals: ApprovalResponse[] = [
      {
        id: "ap-a1",
        audit_id: "aud-a1",
        session_id: "s-mode-1",
        tool_name: "dev_ops.git_commit",
        arguments_json: '{"message":"one"}',
        policy_tier: "tier_1_local_write",
        dry_run_preview: "git commit -m 'one'",
        status: "pending",
        created_at: "2026-12-17T00:00:00Z",
        resolved_at: null,
      },
      {
        id: "ap-a2",
        audit_id: "aud-a2",
        session_id: "s-mode-1",
        tool_name: "dev_ops.git_push",
        arguments_json: '{"remote":"origin"}',
        policy_tier: "tier_1_local_write",
        dry_run_preview: "git push origin main",
        status: "pending",
        created_at: "2026-12-17T00:00:01Z",
        resolved_at: null,
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/sessions/s-mode-1/subagents")) {
        subagentFetches.push(url);
        return jsonResponse({ session_id: "s-mode-1", batches: [] });
      }
      if (url.endsWith("/sessions/s-mode-1/messages")) return jsonResponse([]);
      if (url.includes("/sessions/") && (init?.method ?? "GET").toUpperCase() === "PATCH") {
        const sid = url.split("/sessions/")[1]?.split("?")[0] ?? "";
        const found = sessions.find((s) => s.id === sid) ?? sessions[0];
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return jsonResponse({ ...found, ...body });
      }
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse(twoApprovals);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await user.click(await screen.findByText("Mode Check"));
    await waitFor(() => expect(subagentFetches).toHaveLength(1));

    // Solo mode has no "Orch ·" prefix on model selector trigger.
    expect(screen.getByRole("button", { name: "Active model selector" })).not.toHaveTextContent(
      "Orch ·",
    );
    expect(screen.getByText("Pending Approvals · 1 of 2")).toBeInTheDocument();
  });

  it("offers @web_llm autocomplete hints, inline routing pill, Enable Web-LLM warning, and Console CAPTCHA alert banner", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/web-llm/status")) {
        return jsonResponse({
          enabled: false,
          default_provider: "gemini",
          idle_close_seconds: 300,
          max_concurrent_tabs: 2,
          redact_pii: true,
          engine: "agent-browser",
          chrome_installed: true,
          chrome_path: "/usr/bin/google-chrome-stable",
          chrome_initialized: true,
          browser_open: true,
          active_tabs: 1,
          profile_path: "runtime/browser-profiles/web_llm",
          providers: {
            gemini: {
              id: "gemini",
              label: "Google Gemini",
              url: "https://gemini.google.com/app",
              enabled: true,
              status: "needs_human_login",
              last_error: "CAPTCHA gate",
              last_error_at: null,
              retry_after_seconds: null,
            },
            chatgpt: {
              id: "chatgpt",
              label: "ChatGPT",
              url: "https://chatgpt.com",
              enabled: true,
              status: "healthy",
              last_error: null,
              last_error_at: null,
              retry_after_seconds: null,
            },
          },
        });
      }
      if (url.endsWith("/connectors")) {
        return jsonResponse({
          connectors: [],
          commands: [],
          total: 0,
          mcp_count: 0,
          builtin_count: 0,
        });
      }
      if (url.includes("/sessions")) return jsonResponse([]);
      if (url.includes("/approvals")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    // Global CAPTCHA banner above Console composer
    expect(
      await screen.findByText(/Action Needed: Solve CAPTCHA \/ Sign in/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Bring Window to Front" })).toBeInTheDocument();

    const composer = screen.getByLabelText("Message");
    await user.type(composer, "@web");
    expect(await screen.findByText("@web_llm")).toBeInTheDocument();
    expect(screen.getByText("@web_llm:gemini")).toBeInTheDocument();
    expect(screen.getByText("@web_llm:chatgpt")).toBeInTheDocument();

    await user.clear(composer);
    await user.type(composer, "Explain this @web_llm:chatgpt");
    expect(screen.getByText("Web-LLM Priority · ChatGPT")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Enable Web-LLM in Browser" }),
    ).toBeInTheDocument();
  });

  it("dismisses Action Needed banner by fingerprint, stays hidden for same last_error_at, reappears on newer error or after healthy reset", async () => {
    const user = userEvent.setup();
    let webLlmStatus: WebLlmStatusResponse = {
      enabled: true,
      default_provider: "gemini",
      idle_close_seconds: 300,
      max_concurrent_tabs: 2,
      redact_pii: true,
      engine: "agent-browser",
      chrome_installed: true,
      chrome_path: "/usr/bin/google-chrome-stable",
      chrome_initialized: true,
      browser_open: true,
      active_tabs: 1,
      profile_path: "runtime/browser-profiles/web_llm",
      providers: {
        gemini: {
          id: "gemini",
          label: "Google Gemini",
          url: "https://gemini.google.com/app",
          enabled: true,
          status: "needs_human_login",
          last_error: "CAPTCHA gate",
          last_error_at: "2026-12-18T01:00:00Z",
          retry_after_seconds: null,
        },
        chatgpt: {
          id: "chatgpt",
          label: "ChatGPT",
          url: "https://chatgpt.com",
          enabled: true,
          status: "healthy",
          last_error: null,
          last_error_at: null,
          retry_after_seconds: null,
        },
      },
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/web-llm/status")) return jsonResponse(webLlmStatus);
      if (url.endsWith("/connectors")) {
        return jsonResponse({
          connectors: [],
          commands: [],
          total: 0,
          mcp_count: 0,
          builtin_count: 0,
        });
      }
      if (url.includes("/sessions")) return jsonResponse([]);
      if (url.includes("/approvals")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    // Banner appears with Dismiss button next to Browser
    const banner = await screen.findByRole("alert");
    expect(banner).toHaveTextContent(/Action Needed: Solve CAPTCHA \/ Sign in/i);
    const browserBtn = within(banner).getByRole("button", { name: "Browser" });
    const dismissBtn = within(banner).getByRole("button", { name: "Dismiss" });
    expect(browserBtn).toBeInTheDocument();
    expect(dismissBtn).toBeInTheDocument();

    // Clicking Dismiss hides the banner immediately
    await user.click(dismissBtn);
    expect(screen.queryByText(/Action Needed: Solve CAPTCHA \/ Sign in/i)).not.toBeInTheDocument();

    // Subsequent status poll with the SAME last_error_at keeps it hidden
    await user.click(screen.getByRole("button", { name: "Refresh status" }));
    await waitFor(() => {
      const statusCalls = fetchMock.mock.calls.filter(([u]) =>
        String(u).endsWith("/web-llm/status"),
      );
      expect(statusCalls.length).toBeGreaterThanOrEqual(2);
    });
    expect(screen.queryByText(/Action Needed: Solve CAPTCHA \/ Sign in/i)).not.toBeInTheDocument();

    // Status poll with a NEWER last_error_at brings the banner back
    webLlmStatus = {
      ...webLlmStatus,
      providers: {
        ...webLlmStatus.providers,
        gemini: {
          ...webLlmStatus.providers.gemini,
          last_error_at: "2026-12-18T01:05:00Z",
        },
      },
    };
    await user.click(screen.getByRole("button", { name: "Refresh status" }));
    expect(
      await screen.findByText(/Action Needed: Solve CAPTCHA \/ Sign in/i),
    ).toBeInTheDocument();

    // Dismiss again, then provider returns to healthy (clears dismissed fingerprints), then hits same error again
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText(/Action Needed: Solve CAPTCHA \/ Sign in/i)).not.toBeInTheDocument();

    webLlmStatus = {
      ...webLlmStatus,
      providers: {
        ...webLlmStatus.providers,
        gemini: {
          ...webLlmStatus.providers.gemini,
          status: "healthy",
          last_error: null,
          last_error_at: null,
        },
      },
    };
    await user.click(screen.getByRole("button", { name: "Refresh status" }));
    await waitFor(() => {
      const statusCalls = fetchMock.mock.calls.filter(([u]) =>
        String(u).endsWith("/web-llm/status"),
      );
      expect(statusCalls.length).toBeGreaterThanOrEqual(4);
    });

    webLlmStatus = {
      ...webLlmStatus,
      providers: {
        ...webLlmStatus.providers,
        gemini: {
          ...webLlmStatus.providers.gemini,
          status: "needs_human_login",
          last_error: "CAPTCHA gate",
          last_error_at: "2026-12-18T01:05:00Z",
        },
      },
    };
    await user.click(screen.getByRole("button", { name: "Refresh status" }));
    expect(
      await screen.findByText(/Action Needed: Solve CAPTCHA \/ Sign in/i),
    ).toBeInTheDocument();
  });

  it("auto-clears Console Action Needed banner on successful cloud.consult failover while preserving real status in Browser", async () => {
    const user = userEvent.setup();
    const sockets: Array<{
      onopen: (() => void) | null;
      onmessage: ((ev: MessageEvent) => void) | null;
      onclose: (() => void) | null;
      onerror: (() => void) | null;
      close: () => void;
      send: (data: string) => void;
    }> = [];

    class MockWebSocket {
      onopen: (() => void) | null = null;
      onmessage: ((ev: MessageEvent) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      readyState = 1;
      close = vi.fn();
      send = vi.fn();
      constructor(url: string) {
        if (url.includes("/ws/sessions/")) {
          sockets.push(this);
        }
      }
    }
    vi.stubGlobal("WebSocket", MockWebSocket as unknown as typeof WebSocket);

    const sessions: SessionResponse[] = [
      {
        id: "s-failover",
        title: "Failover Session",
        model_profile: "primary",
        created_at: "2026-12-18T00:00:00Z",
        updated_at: "2026-12-18T00:00:00Z",
      },
    ];
    let messages: MessageResponse[] = [];
    let webLlmStatus: WebLlmStatusResponse = {
      enabled: true,
      default_provider: "chatgpt",
      idle_close_seconds: 300,
      max_concurrent_tabs: 2,
      redact_pii: true,
      engine: "agent-browser",
      chrome_installed: true,
      chrome_path: "/usr/bin/google-chrome-stable",
      chrome_initialized: true,
      browser_open: true,
      active_tabs: 1,
      profile_path: "runtime/browser-profiles/web_llm",
      providers: {
        gemini: {
          id: "gemini",
          label: "Google Gemini",
          url: "https://gemini.google.com/app",
          enabled: true,
          status: "healthy",
          last_error: null,
          last_error_at: null,
          retry_after_seconds: null,
        },
        chatgpt: {
          id: "chatgpt",
          label: "ChatGPT",
          url: "https://chatgpt.com",
          enabled: true,
          status: "healthy",
          last_error: null,
          last_error_at: null,
          retry_after_seconds: null,
        },
      },
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/web-llm/status")) return jsonResponse(webLlmStatus);
      if (url.endsWith("/cloud/presets")) {
        return jsonResponse({ presets: [] });
      }
      if (url.endsWith("/cloud/overview")) {
        return jsonResponse({
          providers: [],
          models: [],
          budgets: { daily_usd_cap: 5, daily_token_cap: 100000, auto_spillover_to_paid: false },
          paid_within_budget: true,
          today_usage: {
            utc_date: "2026-12-18",
            free: {
              utc_date: "2026-12-18",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            paid: {
              utc_date: "2026-12-18",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            remaining_paid_usd: 5,
            remaining_paid_tokens: 100000,
          },
        });
      }
      if (url.includes("/cloud/usage")) {
        return jsonResponse({
          days: 7,
          today: {
            utc_date: "2026-12-18",
            free: {
              utc_date: "2026-12-18",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            paid: {
              utc_date: "2026-12-18",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            remaining_paid_usd: 5,
            remaining_paid_tokens: 100000,
          },
          daily_breakdown: [],
          entries: [],
        });
      }
      if (url.endsWith("/connectors")) {
        return jsonResponse({
          connectors: [],
          commands: [],
          total: 0,
          mcp_count: 0,
          builtin_count: 0,
        });
      }
      if (url.endsWith("/sessions/s-failover/messages")) return jsonResponse(messages);
      if (url.includes("/sessions/")) {
        const sid = url.split("/sessions/")[1]?.split("?")[0] ?? "";
        if (sid && !sid.includes("/")) {
          const found = sessions.find((s) => s.id === sid) ?? sessions[0];
          if (found) {
            return jsonResponse(found);
          }
        }
      }
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await user.click(await screen.findByText("Failover Session"));
    await waitFor(() => expect(sockets).toHaveLength(1));

    const ws = sockets[0];
    act(() => {
      ws.onopen?.();
    });

    // During the run, chatgpt hits a login wall and fails over to gemini which succeeds
    webLlmStatus = {
      ...webLlmStatus,
      providers: {
        ...webLlmStatus.providers,
        chatgpt: {
          ...webLlmStatus.providers.chatgpt,
          status: "needs_human_login",
          last_error: "Login required on ChatGPT",
          last_error_at: "2026-12-18T02:00:00Z",
        },
      },
    };

    const consultOutput = JSON.stringify({
      ok: true,
      provider_id: "web_llm",
      model_slug: "web_llm:gemini",
      failover_attempts: ["chatgpt: Login required on ChatGPT"],
      content: "Solved via Gemini failover.",
    });

    messages = [
      {
        id: "m-u1",
        session_id: "s-failover",
        role: "user",
        content: "@web_llm hello",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-18T02:00:00Z",
      },
      {
        id: "m-a1",
        session_id: "s-failover",
        role: "assistant",
        content: "Solved via Gemini failover.",
        reasoning_content: null,
        tool_calls_json: null,
        tool_trace: [
          {
            call_id: "call_w1",
            tool_name: "cloud.consult",
            arguments: { task: "hello" },
            output: consultOutput,
            tier: "tier_0_read_only",
            decision: "auto_allow",
            duration_ms: 500,
            status: "completed",
          },
        ],
        created_at: "2026-12-18T02:00:01Z",
      },
    ];

    await act(async () => {
      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "turn_started",
            session_id: "s-failover",
            model_profile: "primary",
          }),
        }),
      );
      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "tool_call_finished",
            session_id: "s-failover",
            call_id: "call_w1",
            tool_name: "cloud.consult",
            arguments: { task: "hello" },
            output: consultOutput,
            tier: "tier_0_read_only",
            decision: "auto_allow",
            duration_ms: 500,
            status: "completed",
          }),
        }),
      );
      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "assistant_message",
            session_id: "s-failover",
            message_id: "m-a1",
            content: "Solved via Gemini failover.",
            reasoning_content: null,
            tool_trace: messages[1].tool_trace,
          }),
        }),
      );
    });

    // Assistant answer + failover badge visible, and global amber banner auto-cleared
    expect(await screen.findByText("Solved via Gemini failover.")).toBeInTheDocument();
    expect(screen.getByText(/web_llm:gemini · failover/i)).toBeInTheDocument();
    expect(screen.queryByText(/Action Needed: Solve CAPTCHA \/ Sign in/i)).not.toBeInTheDocument();

    // Navigating to Browser shows ChatGPT's real needs_human_login status and Resume button
    const sidebarNav = screen.getByRole("navigation", { name: "Workspace navigation" });
    await user.click(within(sidebarNav).getByRole("link", { name: /Settings/i }));
    await user.click(await screen.findByTestId("settings-nav-browser"));
    const webLlmSection = await screen.findByRole("region", {
      name: "Web-LLM Browser Fallback (Tier 3)",
    });
    expect(within(webLlmSection).getByText("Needs Human Login")).toBeInTheDocument();
    expect(
      within(webLlmSection).getByRole("button", { name: "Resume / Mark Ready" }),
    ).toBeInTheDocument();
  });

  it("navigates to Browser from sidebar and APIs callout, renders 3-choice browser_domain approval card, and handles live browser_subagent_step + checkpoint controls", async () => {
    const user = userEvent.setup();
    const sockets: Array<{
      onopen: (() => void) | null;
      onmessage: ((ev: MessageEvent) => void) | null;
      onclose: (() => void) | null;
      onerror: (() => void) | null;
      close: () => void;
      send: (data: string) => void;
    }> = [];

    class MockWebSocket {
      onopen: (() => void) | null = null;
      onmessage: ((ev: MessageEvent) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      readyState = 1;
      close = vi.fn();
      send = vi.fn();
      constructor(url: string) {
        if (url.includes("/ws/sessions/")) {
          sockets.push(this);
        }
      }
    }
    vi.stubGlobal("WebSocket", MockWebSocket as unknown as typeof WebSocket);

    const sessions: SessionResponse[] = [
      {
        id: "s-browser",
        title: "Browser Session",
        model_profile: "primary",
        created_at: "2026-12-18T10:00:00Z",
        updated_at: "2026-12-18T10:00:00Z",
      },
    ];
    let pendingApprovals: ApprovalResponse[] = [
      {
        id: "ap-dom-1",
        audit_id: "aud-dom-1",
        session_id: "s-browser",
        tool_name: "browser.run_task",
        arguments_json: '{"domain":"docs.python.org"}',
        policy_tier: "tier_1_local_write",
        dry_run_preview: "Open https://docs.python.org/3/",
        status: "pending",
        created_at: "2026-12-18T10:00:01Z",
        resolved_at: null,
        payload_preview: {
          kind: "browser_domain",
          domain: "docs.python.org",
          url: "https://docs.python.org/3/",
          allowed_decisions: ["allow_once", "always_allow", "block"],
          reason: "Domain is not on allowlist.",
          browser_run_id: "brun-1",
        },
      },
    ];
    const resolvedDecisions: Array<{ id: string; decision: string }> = [];
    const runActionCalls: string[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const pathname = new URL(url).pathname;
      const method = init?.method ?? "GET";
      if (pathname === "/health") return jsonResponse(SAMPLE_HEALTH);
      if (pathname === "/models") return jsonResponse(SAMPLE_MODELS);
      if (pathname === "/sessions") return jsonResponse(sessions);
      if (pathname === "/sessions/s-browser/messages") return jsonResponse([]);
      if (pathname === "/sessions/s-browser/subagents") return jsonResponse({ session_id: "s-browser", batches: [] });
      if (pathname === "/sessions/s-browser/context") {
        return jsonResponse({
          session_id: "s-browser",
          context_usage: {
            prompt_tokens: 100,
            context_window: 32768,
            fill_ratio: 0.01,
            auto_compact_threshold: 0.78,
            compaction_count: 0,
            last_compacted_at: null,
          },
          compactions: [],
        });
      }
      if (url.includes("/sessions/s-browser/workspace")) {
        return jsonResponse({ session_id: "s-browser", attachments: [], repos: [] });
      }
      if (url.endsWith("/sessions/s-browser/run")) {
        return jsonResponse({
          active: false,
          run_id: null,
          session_id: "s-browser",
          resource_pool: null,
          status: "idle",
          started_at: null,
          finished_at: null,
          partial_content: "",
          partial_reasoning: "",
          tool_trace: [],
          events: [],
        });
      }
      if (url.endsWith("/runs/active")) return jsonResponse([]);
      if (url.includes("/approvals") && method === "GET") return jsonResponse(pendingApprovals);
      if (url.includes("/approvals/") && url.endsWith("/resolve") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as { decision: string };
        const parts = new URL(url).pathname.split("/");
        const apId = parts[2] ?? "";
        resolvedDecisions.push({ id: apId, decision: body.decision });
        pendingApprovals = pendingApprovals.filter((a) => a.id !== apId);
        return jsonResponse({
          approval: {
            id: apId,
            audit_id: "aud-dom-1",
            session_id: "s-browser",
            tool_name: "browser.run_task",
            arguments_json: "{}",
            policy_tier: "tier_1_local_write",
            dry_run_preview: null,
            status: body.decision === "block" ? "denied" : "approved",
            created_at: "2026-12-18T10:00:01Z",
            resolved_at: "2026-12-18T10:00:02Z",
          },
          assistant_message: null,
          result_summary: null,
          error_text: null,
        });
      }
      if (url.endsWith("/connectors")) {
        return jsonResponse({
          connectors: [],
          commands: [],
          total: 0,
          mcp_count: 0,
          builtin_count: 0,
        });
      }
      if (url.endsWith("/skills")) return jsonResponse({ skills: [] });
      if (url.endsWith("/cloud/presets")) return jsonResponse({ presets: [] });
      if (url.endsWith("/cloud/overview")) {
        return jsonResponse({
          providers: [],
          models: [],
          budgets: { daily_usd_cap: 2, daily_token_cap: 200000, auto_spillover_to_paid: false },
          paid_within_budget: true,
          today_usage: {
            utc_date: "2026-12-18",
            free: { utc_date: "2026-12-18", prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, total_cost_usd: 0, request_count: 0, success_count: 0, error_count: 0 },
            paid: { utc_date: "2026-12-18", prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, total_cost_usd: 0, request_count: 0, success_count: 0, error_count: 0 },
            remaining_paid_usd: 2,
            remaining_paid_tokens: 200000,
          },
        });
      }
      if (url.includes("/cloud/usage")) {
        return jsonResponse({
          days: 7,
          today: {
            utc_date: "2026-12-18",
            free: { utc_date: "2026-12-18", prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, total_cost_usd: 0, request_count: 0, success_count: 0, error_count: 0 },
            paid: { utc_date: "2026-12-18", prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, total_cost_usd: 0, request_count: 0, success_count: 0, error_count: 0 },
            remaining_paid_usd: 2,
            remaining_paid_tokens: 200000,
          },
          daily_breakdown: [],
          entries: [],
        });
      }
      if (url.endsWith("/browser/status")) {
        return jsonResponse({
          ready: true,
          error: null,
          binary_available: true,
          binary_path: "/tmp/agent-browser",
          chrome_installed: true,
          chrome_path: "/usr/bin/google-chrome-stable",
          profile_mode: "isolated",
          headless: false,
          idle_close_seconds: 300,
          step_checkpoint: 25,
          max_identical_failures: 4,
          action_guardrails: {
            confirm_uploads: true,
            confirm_downloads: true,
            confirm_auth_or_checkout_submits: true,
          },
          browser_open: false,
          session_name: "browser_agent",
          profile_path: "runtime/browser-profiles/browser_agent",
          active_tabs: [],
          active_run: null,
          policy_summary: { allowlist_count: 4, blocklist_count: 0, history_count: 0 },
        });
      }
      if (url.endsWith("/browser/policy")) {
        return jsonResponse({
          ok: true,
          allowlist: ["localhost", "127.0.0.1", "chatgpt.com", "gemini.google.com"],
          blocklist: [],
          history: [],
          action_guardrails: {
            confirm_uploads: true,
            confirm_downloads: true,
            confirm_auth_or_checkout_submits: true,
          },
        });
      }
      if (url.endsWith("/browser/runs/brun-live/continue") && method === "POST") {
        runActionCalls.push("continue:brun-live");
        return jsonResponse({
          ok: true,
          run_id: "brun-live",
          status: "checkpoint_reached",
          steps_completed: 40,
          step_limit: 40,
          current_url: "https://docs.python.org/3/",
          summary: "Reached 40-step checkpoint",
          error: null,
          repeated_failure: null,
          run_allowed_domains: ["docs.python.org"],
        });
      }
      if (url.endsWith("/browser/runs/brun-live/takeover") && method === "POST") {
        runActionCalls.push("takeover:brun-live");
        return jsonResponse({
          ok: true,
          run_id: "brun-live",
          status: "takeover_requested",
          steps_completed: 40,
          step_limit: 40,
          current_url: "https://docs.python.org/3/",
          summary: "Stopped for human takeover; live Chrome tab left open for manual control.",
          error: null,
          repeated_failure: null,
          run_allowed_domains: ["docs.python.org"],
        });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    // 1. Verify ModelsSettingsPage Cloud APIs tab no longer renders WebLlmSection and links to Browser view
    const sidebarNav = await screen.findByRole("navigation", { name: "Workspace navigation" });
    await user.click(within(sidebarNav).getByRole("link", { name: /Settings/i }));
    await user.click(await screen.findByTestId("settings-nav-models"));
    expect(
      await screen.findByText(/Web-LLM Browser Fallback & domain controls have moved to/i),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("region", { name: "Web-LLM Browser Fallback (Tier 3)" }),
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Open Browser Settings" }));
    expect(
      await screen.findByRole("heading", { name: "Browser Governance" }),
    ).toBeInTheDocument();

    // 2. Navigate back to Console session & resolve 3-choice browser_domain approval
    await user.click(await screen.findByText("Browser Session"));
    await waitFor(() => expect(sockets).toHaveLength(1));

    const domainCard = await screen.findByRole("region", {
      name: "Unknown domain approval for docs.python.org",
    });
    expect(within(domainCard).getByText("https://docs.python.org/3/")).toBeInTheDocument();
    expect(within(domainCard).getByRole("button", { name: "Allow Once (This Run)" })).toBeInTheDocument();
    expect(within(domainCard).getByRole("button", { name: "Always Allow" })).toBeInTheDocument();
    expect(within(domainCard).getByRole("button", { name: "Block Domain" })).toBeInTheDocument();

    await user.click(within(domainCard).getByRole("button", { name: "Allow Once (This Run)" }));
    expect(resolvedDecisions).toEqual([{ id: "ap-dom-1", decision: "allow_once" }]);

    // Send two more approvals via WS to verify Always Allow and Block Domain payloads
    const ws = sockets[0];
    await act(async () => {
      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "approval_required",
            approval_id: "ap-dom-2",
            audit_id: "aud-dom-2",
            session_id: "s-browser",
            tool_name: "browser.open",
            policy_tier: "tier_1_local_write",
            dry_run_preview: "Open https://fastapi.tiangolo.com/",
            payload_preview: {
              kind: "browser_domain",
              domain: "fastapi.tiangolo.com",
              url: "https://fastapi.tiangolo.com/",
            },
          }),
        }),
      );
    });
    await user.click(await screen.findByRole("button", { name: "Always Allow" }));
    expect(resolvedDecisions[1]).toEqual({ id: "ap-dom-2", decision: "always_allow" });

    await act(async () => {
      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "approval_required",
            approval_id: "ap-dom-3",
            audit_id: "aud-dom-3",
            session_id: "s-browser",
            tool_name: "browser.open",
            policy_tier: "tier_1_local_write",
            dry_run_preview: "Open https://spam.example/",
            payload_preview: {
              kind: "browser_domain",
              domain: "spam.example",
              url: "https://spam.example/",
            },
          }),
        }),
      );
    });
    await user.click(await screen.findByRole("button", { name: "Block Domain" }));
    expect(resolvedDecisions[2]).toEqual({ id: "ap-dom-3", decision: "block" });

    // 3. Live browser_subagent_step progress strip -> checkpoint_reached -> Continue (+15 Steps) & Stop & Take Over
    await act(async () => {
      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "turn_started",
            session_id: "s-browser",
            model_profile: "primary",
          }),
        }),
      );
      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "browser_subagent_step",
            run_id: "brun-live",
            session_id: "s-browser",
            step: 3,
            steps_completed: 2,
            step_limit: 25,
            action: "browser_click",
            target: "Submit",
            status: "started",
            url: "https://docs.python.org/3/",
            summary: "Step 3: Clicking Submit",
          }),
        }),
      );
    });

    const stepStrip = await screen.findByRole("status", { name: "Live browser subagent step" });
    expect(within(stepStrip).getByText("Step 3/25")).toBeInTheDocument();
    expect(within(stepStrip).getByText("Step 3: Clicking Submit")).toBeInTheDocument();
    expect(within(stepStrip).getByRole("button", { name: "Stop & Take Over" })).toBeInTheDocument();

    // Reach checkpoint at Step 25
    await act(async () => {
      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "browser_subagent_step",
            run_id: "brun-live",
            session_id: "s-browser",
            step: 25,
            steps_completed: 25,
            step_limit: 25,
            action: "checkpoint",
            target: "https://docs.python.org/3/",
            status: "checkpoint_reached",
            url: "https://docs.python.org/3/",
            summary: "Reached 25-step checkpoint on https://docs.python.org/3/.",
          }),
        }),
      );
      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "assistant_message",
            session_id: "s-browser",
            message_id: "m-cp",
            content: "Paused at 25-step checkpoint.",
            reasoning_content: null,
            tool_trace: [],
          }),
        }),
      );
    });

    const cpCard = await screen.findByRole("region", { name: "Browser Checkpoint Reached" });
    expect(within(cpCard).getByText("Step 25/25")).toBeInTheDocument();
    await user.click(within(cpCard).getByRole("button", { name: "Continue (+15 Steps)" }));
    expect(await within(cpCard).findByText("Step 40/40")).toBeInTheDocument();

    await user.click(within(cpCard).getByRole("button", { name: "Stop & Take Over" }));
    expect(await screen.findByText("Human Takeover Active")).toBeInTheDocument();
    expect(runActionCalls).toEqual(["continue:brun-live", "takeover:brun-live"]);
  });

  it("renders IDE badge and live-syncs session_created events from WebSocket", async () => {
    const sockets: Array<{
      onopen: (() => void) | null;
      onmessage: ((ev: MessageEvent) => void) | null;
      onclose: (() => void) | null;
      onerror: (() => void) | null;
      close: () => void;
      send: (data: string) => void;
    }> = [];

    class LocalMockWebSocket {
      onopen: (() => void) | null = null;
      onmessage: ((ev: MessageEvent) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      readyState = 1;
      close = vi.fn();
      send = vi.fn();
      constructor(url: string) {
        if (url.includes("/ws/sessions/")) {
          sockets.push(this);
        }
      }
    }
    vi.stubGlobal("WebSocket", LocalMockWebSocket as unknown as typeof WebSocket);

    const sessions: SessionResponse[] = [
      {
        id: "s-web-init",
        title: "Web Session",
        model_profile: "primary",
        client_source: "web",
        created_at: "2026-12-20T04:00:00Z",
        updated_at: "2026-12-20T04:00:00Z",
      },
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const pathname = new URL(String(input)).pathname;
        if (pathname === "/health") return jsonResponse(SAMPLE_HEALTH);
        if (pathname === "/models") return jsonResponse(SAMPLE_MODELS);
        if (pathname === "/profile") {
          return jsonResponse({
            display_name: "Operator",
            preferred_model: "primary",
            default_reasoning_effort: "medium",
            auto_episodic_summary: false,
            memory_enabled: true,
          });
        }
        if (pathname === "/sessions") return jsonResponse(sessions);
        if (pathname === "/sessions/s-web-init/messages") return jsonResponse([]);
        if (pathname === "/sessions/s-web-init/run") {
          return jsonResponse({
            active: false,
            run_id: null,
            session_id: "s-web-init",
            resource_pool: null,
            status: "idle",
            started_at: null,
            finished_at: null,
            partial_content: "",
            partial_reasoning: "",
            tool_trace: [],
            events: [],
          });
        }
        if (pathname === "/sessions/s-web-init/subagents") {
          return jsonResponse({ session_id: "s-web-init", batches: [] });
        }
        if (pathname === "/sessions/s-web-init/context") {
          return jsonResponse({
            session_id: "s-web-init",
            context_usage: {
              prompt_tokens: 0,
              context_window: 32768,
              fill_ratio: 0,
              auto_compact_threshold: 0.78,
              compaction_count: 0,
              last_compacted_at: null,
            },
            compactions: [],
          });
        }
        if (pathname === "/approvals") return jsonResponse([]);
        if (pathname === "/runs/active") return jsonResponse([]);
        if (pathname === "/skills") return jsonResponse({ skills: [], total: 0, enabled_count: 0 });
        if (pathname === "/connectors") return jsonResponse({ connectors: [] });
        if (pathname === "/slash-commands") return jsonResponse({ commands: [] });
        if (pathname === "/coding/policy") {
          return jsonResponse({
            allowed_directories: [],
            protected_directories: [],
            block_git_hooks_write: true,
            allowed_commands: [],
            blocked_commands: [],
            sandbox_enabled: true,
            sandbox_network_enabled: true,
            default_coding_mode: "ask",
            active_workspace: null,
          });
        }
        if (pathname === "/coding/changes") return jsonResponse({ changes: [], pending_count: 0 });
        if (pathname === "/orchestrator/settings") {
          return jsonResponse({
            default_execution_mode: "individual",
            custom_subagent_models_enabled: false,
            subagent_model_pool: [],
          });
        }
        return jsonResponse({});
      }),
    );

    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <App />
      </MemoryRouter>,
    );
    await user.click(await screen.findByText("Web Session"));
    await waitFor(() => expect(sockets.length).toBeGreaterThan(0));

    await act(async () => {
      for (const s of sockets) {
        s.onopen?.();
        s.onmessage?.(
          new MessageEvent("message", {
            data: JSON.stringify({
              type: "session_created",
              session: {
                id: "ide-live-1",
                title: "IDE: assistant-agent",
                model_profile: "primary",
                mode: "solo",
                coding_mode: "code",
                client_source: "ide",
                pinned_skills: [],
                created_at: "2026-12-20T05:00:00Z",
                updated_at: "2026-12-20T05:00:00Z",
              },
            }),
          }),
        );
      }
    });

    const titleEl = await screen.findByText("IDE: assistant-agent");
    const row = titleEl.closest(".rail-session-row");
    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getByText("IDE")).toBeInTheDocument();
  });
});
