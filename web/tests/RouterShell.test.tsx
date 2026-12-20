import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import { SIDEBAR_COLLAPSED_STORAGE_KEY, useAppStore } from "../src/store/useAppStore";
import type {
  ApprovalResponse,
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
  mcp_servers: { fedora_sys: 8, dev_ops: 8, files_rag: 5 },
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
];

const SAMPLE_SESSIONS: SessionResponse[] = [
  {
    id: "sess-today",
    title: "Fedora Kernel Update",
    model_profile: "primary",
    last_model_id: "primary",
    last_model_available: true,
    client_source: "web",
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
  },
  {
    id: "sess-ide",
    title: "Rust Sandbox Review",
    model_profile: "primary",
    last_model_id: "primary",
    last_model_available: true,
    client_source: "ide",
    created_at: new Date(Date.now() - 2 * 24 * 60 * 60 * 1000).toISOString(),
    updated_at: new Date(Date.now() - 2 * 24 * 60 * 60 * 1000).toISOString(),
  },
  {
    id: "sess-tg",
    title: "Quick Phone Reminder",
    model_profile: "primary",
    client_source: "telegram",
    created_at: new Date(Date.now() - 20 * 24 * 60 * 60 * 1000).toISOString(),
    updated_at: new Date(Date.now() - 20 * 24 * 60 * 60 * 1000).toISOString(),
  },
];

const SAMPLE_MESSAGES: MessageResponse[] = [
  {
    id: "msg-1",
    session_id: "sess-ide",
    role: "user",
    content: "Explain the bwrap mount flags.",
    reasoning_content: null,
    tool_calls_json: null,
    created_at: new Date().toISOString(),
  },
  {
    id: "msg-2",
    session_id: "sess-ide",
    role: "assistant",
    content: "The sandbox mounts workspace paths read-write and isolates network.",
    reasoning_content: null,
    tool_calls_json: null,
    created_at: new Date().toISOString(),
  },
];

const SAMPLE_APPROVAL: ApprovalResponse = {
  id: "ap-100",
  audit_id: "aud-100",
  session_id: "sess-today",
  tool_name: "fedora_sys.restart_unit",
  arguments_json: "{}",
  policy_tier: "tier_2_privileged",
  dry_run_preview: "Restart unit",
  status: "pending",
  created_at: new Date().toISOString(),
  resolved_at: null,
};

function createMockFetch(options?: { approvals?: ApprovalResponse[] }) {
  return vi.fn<typeof fetch>(async (input) => {
    const url = String(input);
    const parsed = new URL(url);
    if (parsed.pathname === "/health") return jsonResponse(SAMPLE_HEALTH);
    if (parsed.pathname === "/models") return jsonResponse(SAMPLE_MODELS);
    if (parsed.pathname === "/sessions/sess-ide/messages") return jsonResponse(SAMPLE_MESSAGES);
    if (parsed.pathname === "/sessions/sess-ide/subagents") {
      return jsonResponse({ session_id: "sess-ide", batches: [] });
    }
    if (parsed.pathname === "/sessions/sess-ide/context") {
      return jsonResponse({
        session_id: "sess-ide",
        context_usage: {
          prompt_tokens: 1200,
          context_window: 32768,
          fill_ratio: 0.04,
          auto_compact_threshold: 0.8,
          compaction_count: 0,
          last_compacted_at: null,
        },
        compactions: [],
      });
    }
    if (parsed.pathname === "/sessions/sess-ide/workspace") {
      return jsonResponse({ session_id: "sess-ide", attachments: [], repos: [] });
    }
    if (parsed.pathname.startsWith("/sessions/") && parsed.pathname.endsWith("/run")) {
      return jsonResponse({
        active: false,
        run_id: null,
        session_id: "sess-ide",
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
    if (parsed.pathname === "/sessions") return jsonResponse(SAMPLE_SESSIONS);
    if (parsed.pathname === "/approvals") return jsonResponse(options?.approvals ?? []);
    if (parsed.pathname === "/runs/active") return jsonResponse([]);
    if (parsed.pathname === "/activity") {
      return jsonResponse({ items: [], total: 0, page: 1, page_size: 50, facets: { action_types: [], sources: [], statuses: [], tiers: [] } });
    }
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
    if (parsed.pathname === "/coding/history") return jsonResponse({ entries: [] });
    if (parsed.pathname === "/orchestrator/settings") {
      return jsonResponse({
        default_execution_mode: "individual",
        custom_subagent_models_enabled: false,
        subagent_model_pool: [],
      });
    }
    if (url.includes("/cloud/overview")) {
      return jsonResponse({
        providers: [],
        models: [],
        budget: {
          monthly_limit_usd: 0,
          daily_limit_usd: 0,
          spent_month_usd: 0,
          spent_today_usd: 0,
        },
        sync_settings: {
          auto_sync_enabled: false,
          sync_interval_hours: 6,
          free_only: true,
          last_sync_at: null,
        },
      });
    }
    if (url.includes("/cloud/presets")) return jsonResponse({ presets: [] });
    if (url.includes("/cloud/usage")) return jsonResponse({ days: 7, total_requests: 0, total_tokens: 0, total_cost_usd: 0, by_provider: [], by_model: [] });
    if (url.includes("/web-llm/status")) return jsonResponse({ enabled: false, providers: {} });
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
    if (url.includes("/connectors")) return jsonResponse({ connectors: [], commands: [] });
    if (url.includes("/skills")) return jsonResponse({ skills: [] });
    if (url.includes("/profile")) {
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
}

describe("RouterShell & Obsidian Multi-Page Layout", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("redirects / to /chat and renders grouped sessions with source badges and pending count", async () => {
    const fetchMock = createMockFetch({ approvals: [SAMPLE_APPROVAL] });
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/"]}>
        <App client={client} />
        <LocationProbe />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("location-probe")).toHaveTextContent("/chat");
    });

    const rail = screen.getByLabelText("Primary navigation");
    expect(await within(rail).findByText("Fedora Kernel Update")).toBeInTheDocument();
    expect(within(rail).getByText("Today")).toBeInTheDocument();
    expect(within(rail).getByText("Previous 7 Days")).toBeInTheDocument();
    expect(within(rail).getByText("Older")).toBeInTheDocument();
    expect(within(rail).getByText("IDE")).toBeInTheDocument();
    expect(within(rail).getByText("Telegram")).toBeInTheDocument();
    expect(within(rail).getByLabelText("1 pending approvals")).toHaveTextContent("1");
  });

  it("loads the matching session when visiting /chat/:sessionId directly", async () => {
    const fetchMock = createMockFetch();
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/chat/sess-ide"]}>
        <App client={client} />
        <LocationProbe />
      </MemoryRouter>,
    );

    expect(
      await screen.findByText("The sandbox mounts workspace paths read-write and isolates network."),
    ).toBeInTheDocument();
    const rail = screen.getByLabelText("Primary navigation");
    const activeBtn = within(rail).getByRole("button", { name: /^Rust Sandbox Review/i });
    expect(activeBtn).toHaveAttribute("aria-current", "page");
  });

  it("collapses and expands the left rail (persisting to localStorage) and filters chats", async () => {
    const user = userEvent.setup();
    const fetchMock = createMockFetch();
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    await screen.findByText("Fedora Kernel Update");

    // Filter sessions via search input
    const searchInput = screen.getByLabelText("Search chats");
    await user.type(searchInput, "sandbox");
    expect(screen.getByText("Rust Sandbox Review")).toBeInTheDocument();
    expect(screen.queryByText("Fedora Kernel Update")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Clear search" }));
    expect(screen.getByText("Fedora Kernel Update")).toBeInTheDocument();

    // Collapse & persist
    const rail = screen.getByLabelText("Primary navigation");
    await user.click(screen.getByRole("button", { name: "Collapse sidebar" }));
    expect(rail).toHaveClass("collapsed");
    expect(window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY)).toBe("1");

    // Expand back
    await user.click(screen.getByRole("button", { name: "Expand sidebar" }));
    expect(rail).not.toHaveClass("collapsed");
    expect(window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY)).toBe("0");
  });

  it("renders all 6 category cards on /settings and navigates to /settings/models and /settings/telegram", async () => {
    const user = userEvent.setup();
    const fetchMock = createMockFetch();
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/settings"]}>
        <App client={client} />
        <LocationProbe />
      </MemoryRouter>,
    );

    expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
    expect(screen.getByTestId("settings-card-models")).toBeInTheDocument();
    expect(screen.getByTestId("settings-card-workspace")).toBeInTheDocument();
    expect(screen.getByTestId("settings-card-connectors")).toBeInTheDocument();
    expect(screen.getByTestId("settings-card-browser")).toBeInTheDocument();
    expect(screen.getByTestId("settings-card-telegram")).toBeInTheDocument();
    expect(screen.getByTestId("settings-card-general")).toBeInTheDocument();
    expect(within(screen.getByTestId("settings-card-telegram")).getByText("Unconfigured")).toBeInTheDocument();

    await user.click(screen.getByTestId("settings-card-telegram"));
    await waitFor(() => {
      expect(screen.getByTestId("location-probe")).toHaveTextContent("/settings/telegram");
    });
    const tgHeading = await screen.findByRole("heading", { name: "Telegram Remote" });
    const tgContainer = tgHeading.closest(".settings-page-container") as HTMLElement;
    await user.click(within(tgContainer).getByRole("link", { name: "Settings" }));
    await waitFor(() => {
      expect(screen.getByTestId("location-probe")).toHaveTextContent("/settings");
    });

    await user.click(screen.getByTestId("settings-card-models"));
    await waitFor(() => {
      expect(screen.getByTestId("location-probe")).toHaveTextContent("/settings/models");
    });
    expect(screen.getByRole("heading", { name: "Models & Providers" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Cloud APIs/i })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Local Models/i })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "@web_llm" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Orchestrator" })).toBeInTheDocument();
  });

  it("renders /activity and /settings/workspace cleanly with back-to-Settings navigation", async () => {
    const user = userEvent.setup();
    const fetchMock = createMockFetch();
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/settings/workspace"]}>
        <App client={client} />
        <LocationProbe />
      </MemoryRouter>,
    );

    const heading = await screen.findByRole("heading", { name: "Workspace & Sandbox" });
    const pageContainer = heading.closest(".settings-page-container") as HTMLElement;
    const backLink = within(pageContainer).getByRole("link", { name: "Settings" });
    expect(backLink).toHaveAttribute("href", "/settings");

    await user.click(backLink);
    await waitFor(() => {
      expect(screen.getByTestId("location-probe")).toHaveTextContent("/settings");
    });

    // Navigate to Activity via Left Rail
    await user.click(screen.getByRole("link", { name: /Activity/i }));
    await waitFor(() => {
      expect(screen.getByTestId("location-probe")).toHaveTextContent("/activity");
    });
    expect(screen.getByRole("heading", { name: "Activity" })).toBeInTheDocument();
  });

  it("updates sessions and pendingApprovalsCount cleanly via handleGlobalWsEvent", () => {
    const client = new DaemonApiClient("http://127.0.0.1:8787", createMockFetch());
    useAppStore.getState().resetForClient(client);

    useAppStore.getState().handleGlobalWsEvent({
      type: "session_created",
      session: SAMPLE_SESSIONS[0],
    });
    expect(useAppStore.getState().sessions).toHaveLength(1);

    useAppStore.getState().handleGlobalWsEvent({
      type: "approval_required",
      approval_id: "ap-ws-1",
      audit_id: "aud-ws-1",
      session_id: "sess-today",
      tool_name: "dev_ops.git_commit",
      policy_tier: "tier_1_local_write",
      dry_run_preview: "commit",
    });
    expect(useAppStore.getState().pendingApprovalsCount).toBe(1);

    useAppStore.getState().handleGlobalWsEvent({
      type: "approval_resolved",
      approval_id: "ap-ws-1",
      status: "approved",
      tool_name: "dev_ops.git_commit",
    });
    expect(useAppStore.getState().pendingApprovalsCount).toBe(0);
  });
});
