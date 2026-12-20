import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { ApprovalCard } from "@assistant-agent/ui";
import { ToolStepGroup } from "@assistant-agent/ui";
import { DaemonApiClient } from "../src/lib/api";
import type {
  ApprovalResponse,
  HealthResponse,
  ModelProfileSummary,
  SessionResponse,
  ToolTraceItem,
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
    reasoning_effort: "medium",
    enable_thinking: null,
    display_name: "GPT-OSS",
    short_label: "GPT-OSS (20B)",
    parameter_size: "20B",
    context_window: 32768,
    supports_vision: false,
    supports_tools: true,
    is_cloud: false,
    hidden_in_selector: false,
  },
  {
    name: "cloud:nvidia_nim:llama-3.3-70b",
    model: "meta/llama-3.3-70b-instruct",
    temperature: 0.7,
    top_p: 1.0,
    top_k: 0,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 0.0,
    reasoning_effort: null,
    enable_thinking: null,
    display_name: "Llama 3.3 70B",
    short_label: "Llama 3.3 70B",
    context_window: 131072,
    supports_vision: false,
    supports_tools: true,
    is_cloud: true,
    provider_id: "nvidia_nim",
    pool: "free",
    health_status: "healthy",
    hidden_in_selector: false,
  },
];

const SESSION_LOCAL: SessionResponse = {
  id: "sess-local",
  title: "Local Kernel Chat",
  model_profile: "primary",
  last_model_id: "primary",
  last_model_available: true,
  client_source: "web",
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
};

const SESSION_CLOUD: SessionResponse = {
  id: "sess-cloud",
  title: "Cloud Research Chat",
  model_profile: "cloud:nvidia_nim:llama-3.3-70b",
  last_model_id: "cloud:nvidia_nim:llama-3.3-70b",
  last_model_available: true,
  client_source: "web",
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
};

const SESSION_UNAVAILABLE: SessionResponse = {
  id: "sess-disabled",
  title: "Old Groq Chat",
  model_profile: "primary",
  last_model_id: "cloud:groq:llama-deprecated",
  last_model_available: false,
  client_source: "web",
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
};

function createMockFetch(sessions: SessionResponse[]) {
  const sessionStore = sessions.map((s) => ({ ...s }));
  const patchCalls: Array<{ id: string; body: Record<string, unknown> }> = [];

  const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input);
    const parsed = new URL(url);
    const method = (init?.method ?? "GET").toUpperCase();

    if (parsed.pathname === "/health") return jsonResponse(SAMPLE_HEALTH);
    if (parsed.pathname === "/models") return jsonResponse(SAMPLE_MODELS);
    if (parsed.pathname === "/sessions" && method === "GET") {
      return jsonResponse(sessionStore);
    }
    if (parsed.pathname.startsWith("/sessions/") && method === "PATCH") {
      const id = decodeURIComponent(parsed.pathname.split("/")[2] ?? "");
      const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      patchCalls.push({ id, body });
      const idx = sessionStore.findIndex((s) => s.id === id);
      if (idx >= 0) {
        sessionStore[idx] = {
          ...sessionStore[idx],
          ...body,
          ...(typeof body.last_model_id === "string"
            ? { last_model_id: body.last_model_id, last_model_available: true }
            : {}),
        } as SessionResponse;
        return jsonResponse(sessionStore[idx]);
      }
      return jsonResponse({}, 404);
    }
    if (parsed.pathname.endsWith("/messages")) return jsonResponse([]);
    if (parsed.pathname.endsWith("/subagents")) return jsonResponse({ session_id: "", batches: [] });
    if (parsed.pathname.endsWith("/context")) {
      return jsonResponse({
        session_id: "",
        context_usage: {
          prompt_tokens: 400,
          context_window: 32768,
          fill_ratio: 0.01,
          auto_compact_threshold: 0.8,
          compaction_count: 0,
          last_compacted_at: null,
        },
        compactions: [],
      });
    }
    if (parsed.pathname.endsWith("/workspace")) {
      return jsonResponse({ session_id: "", attachments: [], repos: [] });
    }
    if (parsed.pathname.endsWith("/run")) {
      return jsonResponse({
        active: false,
        run_id: null,
        session_id: "",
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
    if (parsed.pathname === "/approvals") return jsonResponse([]);
    if (parsed.pathname === "/runs/active") return jsonResponse([]);
    if (parsed.pathname === "/coding/policy") {
      return jsonResponse({
        allowed_directories: ["/home/shivam/Desktop/assistant-agent"],
        protected_directories: ["runtime/credentials"],
        block_git_hooks_write: true,
        allowed_commands: [],
        blocked_commands: [],
        sandbox_enabled: true,
        sandbox_network_enabled: false,
        default_coding_mode: "ask",
        active_workspace: "/home/shivam/Desktop/assistant-agent",
      });
    }
    if (parsed.pathname === "/coding/changes") return jsonResponse({ changes: [] });
    if (parsed.pathname === "/orchestrator/settings") {
      return jsonResponse({
        default_execution_mode: "individual",
        custom_subagent_models_enabled: false,
        subagent_model_pool: [],
      });
    }
    if (parsed.pathname === "/web-llm/status") return jsonResponse({ enabled: false, providers: {} });
    if (parsed.pathname === "/connectors") return jsonResponse({ connectors: [], commands: [] });
    if (parsed.pathname === "/skills") return jsonResponse({ skills: [] });
    if (parsed.pathname === "/profile") {
      return jsonResponse({
        display_name: "Shivam",
        preferred_model: "primary",
        default_reasoning_effort: "medium",
        auto_episodic_summary: false,
        memory_enabled: true,
      });
    }
    return jsonResponse({}, 404);
  });

  return { fetchMock, patchCalls };
}

describe("ChatWorkspace — Gemini-Style Layout, Exact last_model_id Restore & Obsidian Cards", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("renders the Gemini-style welcome hero and floating composer on /chat", async () => {
    const user = userEvent.setup();
    const { fetchMock } = createMockFetch([SESSION_LOCAL]);
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole("heading", { level: 1, name: "What should we work on?" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Active model selector" })).toBeInTheDocument();

    // Quick-start chip prefills the floating composer cleanly
    await user.click(screen.getByRole("button", { name: /Review workspace changes/i }));
    const textarea = screen.getByLabelText("Message") as HTMLTextAreaElement;
    expect(textarea.value).toMatch(/git status/i);
  });

  it("restores each chat's exact last_model_id when switching between local and cloud chats", async () => {
    const user = userEvent.setup();
    const { fetchMock } = createMockFetch([SESSION_LOCAL, SESSION_CLOUD]);
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    const rail = screen.getByLabelText("Primary navigation");
    await user.click(await within(rail).findByRole("button", { name: /^Cloud Research Chat/i }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Active model selector" })).toHaveTextContent(
        "Llama 3.3 70B",
      );
    });
    expect(
      screen.getByRole("button", { name: "Active model selector" }).querySelector(".model-picker-trigger-name"),
    ).toHaveAttribute("title", expect.stringContaining("Cloud · Free"));

    await user.click(within(rail).getByRole("button", { name: /^Local Kernel Chat/i }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Active model selector" })).toHaveTextContent(
        "GPT-OSS (20B)",
      );
    });
    expect(
      screen.getByRole("button", { name: "Active model selector" }).querySelector(".model-picker-trigger-name"),
    ).toHaveAttribute("title", expect.stringContaining("Local"));
  });

  it("shows unavailable-model warning and disables Send without silent fallback until an active model is chosen", async () => {
    const user = userEvent.setup();
    const { fetchMock, patchCalls } = createMockFetch([SESSION_UNAVAILABLE]);
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/chat/sess-disabled"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("cloud:groq:llama-deprecated");
    expect(alert).toHaveTextContent(/currently unavailable or disabled/i);

    // Picker displays the exact unavailable model (never silently swapped to primary!)
    const picker = screen.getByRole("button", { name: "Active model selector" });
    expect(picker).toHaveTextContent("cloud:groq:llama-deprecated");
    expect(picker).toHaveTextContent("Unavailable");

    // Typing a message keeps Send disabled while the model is unavailable
    await user.type(screen.getByLabelText("Message"), "Hello there");
    const sendBtn = screen.getByRole("button", { name: "Send message" });
    expect(sendBtn).toBeDisabled();

    // Selecting an active model clears the guard, enables Send, and persists last_model_id via PATCH
    await user.click(picker);
    const listbox = await screen.findByRole("listbox", { name: "Available models" });
    await user.click(within(listbox).getByRole("option", { name: /GPT-OSS/i }));

    await waitFor(() => {
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });
    expect(sendBtn).not.toBeDisabled();
    await waitFor(() => {
      expect(patchCalls).toContainEqual({
        id: "sess-disabled",
        body: { last_model_id: "primary" },
      });
    });
  });

  it("renders inline 4-choice obsidian ApprovalCard and failed badge in ToolStepGroup", async () => {
    const user = userEvent.setup();
    const onResolve = vi.fn().mockResolvedValue(undefined);
    const approval: ApprovalResponse = {
      id: "ap-coding-4",
      audit_id: "aud-4",
      session_id: "sess-local",
      tool_name: "coding.code_run",
      arguments_json: "{}",
      policy_tier: "tier_1_local_write",
      dry_run_preview: null,
      status: "pending",
      created_at: new Date().toISOString(),
      resolved_at: null,
      payload_preview: {
        kind: "coding_command",
        command: "pytest -q",
        cwd: "/home/shivam/Desktop/assistant-agent",
        suggested_pattern: "pytest",
        sandboxed: true,
        choices: ["allow_once", "always_allow", "deny_once", "block"],
      },
    };

    const trace: ToolTraceItem[] = [
      {
        call_id: "t1",
        tool_name: "coding.code_run",
        arguments: { command: "pytest" },
        output: JSON.stringify({ ok: false, exit_code: 1 }),
        tier: "tier_1_local_write",
        decision: "allow_once",
        duration_ms: 42,
        status: "completed",
      },
    ];

    render(
      <div>
        <ToolStepGroup toolTrace={trace} />
        <ApprovalCard approval={approval} onResolve={onResolve} />
      </div>,
    );

    expect(screen.getByText("1 failed")).toBeInTheDocument();
    expect(screen.getByText("Sandboxed (bwrap)")).toBeInTheDocument();
    expect(screen.getByText("pytest -q")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Allow Once" }));
    expect(onResolve).toHaveBeenCalledWith("ap-coding-4", "allow_once");

    await user.click(screen.getByRole("button", { name: "Always Allow" }));
    expect(onResolve).toHaveBeenCalledWith("ap-coding-4", "always_allow");

    await user.click(screen.getByRole("button", { name: "Deny Once" }));
    expect(onResolve).toHaveBeenCalledWith("ap-coding-4", "deny_once");

    await user.click(screen.getByRole("button", { name: "Block" }));
    expect(onResolve).toHaveBeenCalledWith("ap-coding-4", "block");
  });
});
