import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import type { HealthResponse, ModelProfileSummary, SessionResponse } from "../src/types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function LocationProbe() {
  const loc = useLocation();
  return <div data-testid="location-probe">{loc.pathname}</div>;
}

const SAMPLE_HEALTH: HealthResponse = {
  status: "ok",
  daemon_host: "127.0.0.1",
  daemon_port: 8787,
  db_path: "runtime/assistant_agent.db",
  llm_base_url: "http://127.0.0.1:8080/v1",
  llm_reachable: true,
  mcp_servers: { fedora_sys: 8 },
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
    short_label: "Qwen 3.5 (4B)",
    context_window: 32768,
    supports_vision: true,
    supports_tools: true,
    hidden_in_selector: false,
  },
];

const SAMPLE_SESSIONS: SessionResponse[] = [
  {
    id: "sess-1",
    title: "Kernel Audit",
    model_profile: "primary",
    last_model_id: "primary",
    last_model_available: true,
    client_source: "ide",
    coding_mode: "ask",
    permission_mode: "request_review",
    auto_apply_edits: false,
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
  },
  {
    id: "sess-2",
    title: "Telegram Check",
    model_profile: "primary",
    last_model_id: "primary",
    last_model_available: true,
    client_source: "telegram",
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
  },
];

function createMockFetch() {
  const sessionState = new Map(SAMPLE_SESSIONS.map((s) => [s.id, { ...s }]));
  return vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input);
    const parsed = new URL(url);
    const method = (init?.method ?? "GET").toUpperCase();

    if (parsed.pathname === "/health") return jsonResponse(SAMPLE_HEALTH);
    if (parsed.pathname === "/models") return jsonResponse(SAMPLE_MODELS);
    if (parsed.pathname === "/sessions" && method === "GET") {
      return jsonResponse(Array.from(sessionState.values()));
    }
    if (parsed.pathname.startsWith("/sessions/") && method === "PATCH") {
      const sid = decodeURIComponent(parsed.pathname.split("/")[2]);
      const body = JSON.parse(String(init?.body ?? "{}")) as Partial<SessionResponse>;
      const existing = sessionState.get(sid);
      if (!existing) return jsonResponse({}, 404);
      const updated = { ...existing, ...body };
      sessionState.set(sid, updated);
      return jsonResponse(updated);
    }
    if (parsed.pathname.endsWith("/messages")) return jsonResponse([]);
    if (parsed.pathname.endsWith("/subagents")) return jsonResponse({ session_id: "sess-1", batches: [] });
    if (parsed.pathname.endsWith("/context")) {
      return jsonResponse({
        session_id: "sess-1",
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
      return jsonResponse({ session_id: "sess-1", attachments: [], repos: [] });
    }
    if (parsed.pathname.endsWith("/run")) {
      return jsonResponse({
        active: false,
        run_id: null,
        session_id: "sess-1",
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
    if (parsed.pathname === "/coding/checkpoints") return jsonResponse({ checkpoints: [] });
    if (parsed.pathname === "/coding/changes") return jsonResponse({ changes: [] });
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
    if (parsed.pathname === "/orchestrator/settings") {
      return jsonResponse({
        default_execution_mode: "individual",
        custom_subagent_models_enabled: false,
        subagent_model_pool: [],
      });
    }
    if (parsed.pathname === "/telegram/status") {
      return jsonResponse({
        configured: false,
        has_token: false,
        token_hint: null,
        enabled: false,
        running: false,
        state: "unconfigured",
        bot_username: null,
        allowed_user_ids: [],
        default_model_id: null,
        default_coding_mode: "ask",
        last_error: null,
        active_chat_count: 0,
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
    if (parsed.pathname === "/activity") {
      return jsonResponse({
        items: [],
        total: 0,
        page: 1,
        page_size: 50,
        facets: { action_types: [], sources: [], statuses: [], tiers: [] },
      });
    }
    return jsonResponse({}, 404);
  });
}

describe("CommandPalette (Ctrl+K)", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("opens with Ctrl+K, filters navigation items, navigates with ArrowDown + Enter, and closes on Escape", async () => {
    const user = userEvent.setup();
    const client = new DaemonApiClient("http://127.0.0.1:8787", createMockFetch());

    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <App client={client} />
        <LocationProbe />
      </MemoryRouter>,
    );

    await screen.findByText("Kernel Audit");

    await user.keyboard("{Control>}k{/Control}");
    const dialog = screen.getByRole("dialog", { name: "Command palette" });
    expect(dialog).toBeInTheDocument();

    const input = within(dialog).getByLabelText("Filter commands");
    expect(input).toHaveFocus();

    // Filter for "Telegram" (matches both Telegram Check chat and Settings — Telegram Remote)
    await user.type(input, "Telegram");
    expect(within(dialog).getByText("Telegram Check")).toBeInTheDocument();
    expect(within(dialog).getByText("Settings — Telegram Remote")).toBeInTheDocument();

    // ArrowDown highlights the second option (Settings — Telegram Remote) and Enter executes it
    await user.keyboard("{ArrowDown}{Enter}");
    await waitFor(() => {
      expect(screen.getByTestId("location-probe")).toHaveTextContent("/settings/telegram");
    });
    expect(screen.queryByRole("dialog", { name: "Command palette" })).not.toBeInTheDocument();

    // Re-open via LeftRail trigger pill and close with Escape
    await user.click(screen.getByRole("button", { name: "Open command palette" }));
    expect(screen.getByRole("dialog", { name: "Command palette" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Command palette" })).not.toBeInTheDocument();
  });

  it("switches active chat model and permission mode via CommandPalette", async () => {
    const user = userEvent.setup();
    const fetchMock = createMockFetch();
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/chat/sess-1"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    await within(screen.getByLabelText("Primary navigation")).findByText("Kernel Audit");

    // Switch model to Qwen 3.5 (4B)
    await user.keyboard("{Control>}k{/Control}");
    const dialog = screen.getByRole("dialog", { name: "Command palette" });
    await user.type(within(dialog).getByLabelText("Filter commands"), "Qwen 3.5");
    await user.keyboard("{Enter}");

    await waitFor(() => {
      const patchCall = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).endsWith("/sessions/sess-1") &&
          init?.method === "PATCH" &&
          String(init?.body ?? "").includes('"last_model_id":"fast"'),
      );
      expect(patchCall).toBeTruthy();
    });

    // Switch permission mode to Auto
    await user.keyboard("{Control>}k{/Control}");
    const permDialog = screen.getByRole("dialog", { name: "Command palette" });
    await user.type(within(permDialog).getByLabelText("Filter commands"), "Permissions: Auto");
    await user.keyboard("{Enter}");

    await waitFor(() => {
      const patchCall = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).endsWith("/sessions/sess-1") &&
          init?.method === "PATCH" &&
          String(init?.body ?? "").includes('"permission_mode":"auto"'),
      );
      expect(patchCall).toBeTruthy();
    });
  });

  it("closes on backdrop click and shows empty state when no commands match", async () => {
    const user = userEvent.setup();
    const client = new DaemonApiClient("http://127.0.0.1:8787", createMockFetch());

    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    await screen.findByText("Kernel Audit");

    await user.keyboard("{Control>}k{/Control}");
    const dialog = screen.getByRole("dialog", { name: "Command palette" });
    await user.type(within(dialog).getByLabelText("Filter commands"), "zzzz-nonexistent-cmd");
    expect(within(dialog).getByText(/No commands match/i)).toBeInTheDocument();

    // Clicking backdrop closes the dialog
    const backdrop = dialog.parentElement as HTMLElement;
    await user.click(backdrop);
    expect(screen.queryByRole("dialog", { name: "Command palette" })).not.toBeInTheDocument();
  });
});
