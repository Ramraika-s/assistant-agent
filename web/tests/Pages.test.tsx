import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import type {
  HealthResponse,
  MemoryItemResponse,
  ModelProfileSummary,
  PromptSettingsResponse,
  SystemToolsResponse,
  UserProfileResponse,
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
  mcp_servers: { fedora_sys: 9, dev_ops: 8 },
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

describe("Sidebar Navigation & Dedicated Pages (Task 6.4)", () => {
  beforeEach(() => {
    vi.stubGlobal("WebSocket", undefined);
  });

  it("navigates between Profile, System, Settings, and Console; manages memories, security prompt lock, and tools catalog", async () => {
    const user = userEvent.setup();

    let profile: UserProfileResponse = {
      display_name: "Shivam",
      preferred_model: "primary",
      default_reasoning_effort: "medium",
      auto_episodic_summary: true,
      memory_enabled: true,
    };

    let memories: MemoryItemResponse[] = [
      {
        id: "mem-1",
        memory_type: "semantic",
        content: "Workstation runs Fedora 45 with KDE Plasma 6.",
        tags: ["fedora", "kde"],
        source: "user",
        session_id: null,
        importance: 4,
        has_embedding: true,
        created_at: "2026-12-16T10:00:00Z",
        updated_at: "2026-12-16T10:00:00Z",
        last_accessed_at: null,
        score: null,
        retrieval_mode: null,
      },
    ];

    let promptState: PromptSettingsResponse = {
      sections: [
        {
          key: "persona",
          title: "Persona & Style",
          description: "Assistant identity",
          content: "Default persona.",
          default_content: "Default persona.",
          warn_on_edit: false,
          is_customized: false,
        },
        {
          key: "tool_guidance",
          title: "Tool Usage & Live Truth",
          description: "Tool guidance",
          content: "Default tool guidance.",
          default_content: "Default tool guidance.",
          warn_on_edit: false,
          is_customized: false,
        },
        {
          key: "security_guardrails",
          title: "Security & Policy Guardrails",
          description: "Policy honesty",
          content: "Default security guardrails.",
          default_content: "Default security guardrails.",
          warn_on_edit: true,
          is_customized: false,
        },
        {
          key: "custom_instructions",
          title: "Custom Instructions",
          description: "User custom rules",
          content: "",
          default_content: "",
          warn_on_edit: false,
          is_customized: false,
        },
      ],
      composed_preview: "Default persona.\n\nDefault tool guidance.\n\nDefault security guardrails.",
    };

    const systemTools: SystemToolsResponse = {
      total_tools: 3,
      tier_counts: { tier_0_read_only: 2, tier_1_local_write: 1 },
      servers: [
        {
          server: "fedora_sys",
          tool_count: 2,
          tools: [
            {
              canonical_name: "fedora_sys.get_current_time",
              short_name: "get_current_time",
              server: "fedora_sys",
              description: "Return current local date and time.",
              tier: "tier_0_read_only",
              decision: "auto_allow",
              requires_dry_run: false,
              category: "Read-Only",
              parameters_summary: "none",
            },
            {
              canonical_name: "fedora_sys.systemd_user_action",
              short_name: "systemd_user_action",
              server: "fedora_sys",
              description: "Control a user systemd unit.",
              tier: "tier_1_local_write",
              decision: "require_approval",
              requires_dry_run: true,
              category: "Local Write / Sensitive Read",
              parameters_summary: "unit*: string, action*: string",
            },
          ],
        },
        {
          server: "memory",
          tool_count: 1,
          tools: [
            {
              canonical_name: "memory.search",
              short_name: "search",
              server: "memory",
              description: "Hybrid search local memories.",
              tier: "tier_0_read_only",
              decision: "auto_allow",
              requires_dry_run: false,
              category: "Read-Only",
              parameters_summary: "query*: string",
            },
          ],
        },
      ],
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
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
      if (url.includes("/audit") && !url.includes("/ops/")) return jsonResponse([]);
      if (url.includes("/messages")) return jsonResponse([]);
      if (url.includes("/sessions")) {
        return jsonResponse([
          {
            id: "s-1",
            title: "Active Work",
            model_profile: "primary",
            created_at: "2026-12-16T10:00:00Z",
            updated_at: "2026-12-16T10:00:00Z",
          },
        ]);
      }

      if (url.endsWith("/profile") && method === "GET") return jsonResponse(profile);
      if (url.endsWith("/profile") && method === "PUT") {
        const patch = JSON.parse(String(init?.body)) as Partial<UserProfileResponse>;
        profile = { ...profile, ...patch };
        return jsonResponse(profile);
      }

      if (url.includes("/memories") && method === "GET") {
        const parsedUrl = new URL(url);
        const typeFilter = parsedUrl.searchParams.get("memory_type");
        const q = parsedUrl.searchParams.get("q");
        const counts: Record<string, number> = {
          core: 0,
          semantic: 0,
          procedural: 0,
          episodic: 0,
        };
        for (const m of memories) counts[m.memory_type] = (counts[m.memory_type] ?? 0) + 1;
        let filtered = memories;
        if (typeFilter) filtered = filtered.filter((m) => m.memory_type === typeFilter);
        if (q) {
          filtered = filtered
            .filter((m) => m.content.toLowerCase().includes(q.toLowerCase()))
            .map((m) => ({ ...m, retrieval_mode: "hybrid", score: 0.88 }));
        }
        return jsonResponse({
          memories: filtered,
          counts_by_type: counts,
          total: memories.length,
        });
      }
      if (url.endsWith("/memories") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as {
          memory_type: MemoryItemResponse["memory_type"];
          content: string;
          tags: string[];
          importance: number;
        };
        if (body.content.includes("sk-")) {
          return jsonResponse({ detail: "Memory rejected by DLP guard: API key" }, 422);
        }
        const created: MemoryItemResponse = {
          id: `mem-${memories.length + 1}`,
          memory_type: body.memory_type,
          content: body.content,
          tags: body.tags,
          source: "user",
          session_id: null,
          importance: body.importance,
          has_embedding: true,
          created_at: "2026-12-16T10:05:00Z",
          updated_at: "2026-12-16T10:05:00Z",
          last_accessed_at: null,
          score: null,
          retrieval_mode: null,
        };
        memories = [...memories, created];
        return jsonResponse(created, 201);
      }
      if (url.includes("/memories/") && method === "PATCH") {
        const id = url.split("/").pop() ?? "";
        const patch = JSON.parse(String(init?.body)) as Partial<MemoryItemResponse>;
        memories = memories.map((m) => (m.id === id ? { ...m, ...patch } : m));
        return jsonResponse(memories.find((m) => m.id === id));
      }
      if (url.includes("/memories/") && method === "DELETE") {
        const id = url.split("/").pop() ?? "";
        memories = memories.filter((m) => m.id !== id);
        return jsonResponse({ deleted: true, memory_id: id });
      }

      if (url.endsWith("/settings/prompts") && method === "GET") return jsonResponse(promptState);
      if (url.endsWith("/security/external-send") && method === "GET") {
        return jsonResponse({
          external_send_enabled: false,
          pin_configured: false,
          pin_updated_at: null,
          failed_pin_attempts: 0,
          is_locked: false,
          locked_until: null,
          retry_after_seconds: 0,
          polkit_available: true,
        });
      }
      if (url.endsWith("/settings/prompts") && method === "PUT") {
        const body = JSON.parse(String(init?.body)) as {
          tier?: string;
          updates?: Record<string, string>;
          sections?: Record<string, string>;
        };
        const patch = body.updates ?? body.sections ?? {};
        promptState = {
          sections: promptState.sections.map((s) =>
            s.key in patch
              ? {
                ...s,
                content: patch[s.key],
                is_customized: patch[s.key] !== s.default_content,
              }
              : s,
          ),
          composed_preview: Object.values({
            ...Object.fromEntries(promptState.sections.map((s) => [s.key, s.content])),
            ...patch,
          })
            .filter(Boolean)
            .join("\n\n"),
        };
        return jsonResponse(promptState);
      }
      if (url.endsWith("/settings/prompts/reset") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as {
          section?: string | null;
          section_key?: string | null;
        };
        const targetKey = body.section_key ?? body.section ?? null;
        promptState = {
          ...promptState,
          sections: promptState.sections.map((s) =>
            targetKey === null || targetKey === s.key
              ? { ...s, content: s.default_content, is_customized: false }
              : s,
          ),
        };
        return jsonResponse(promptState);
      }

      if (url.endsWith("/system/tools")) return jsonResponse(systemTools);
      if (url.endsWith("/mcps/google")) {
        return jsonResponse({
          client_secret_configured: false,
          client_id_hint: null,
          connected: false,
          tool_count: 0,
          accounts: [],
        });
      }
      if (url.endsWith("/mcps/github")) {
        return jsonResponse({
          connected: false,
          tool_count: 0,
          gh_cli_available: false,
          accounts: [],
        });
      }
      if (url.endsWith("/mcps/custom")) {
        return jsonResponse({
          servers: [],
          builtin_external: [
            {
              id: "google",
              label: "Google Workspace",
              configured: false,
              connected: false,
              tool_count: 0,
              credentials_path: "runtime/credentials/google_token.json",
              setup_command: "daemon/.venv/bin/python scripts/setup_google_oauth.py",
            },
            {
              id: "github",
              label: "GitHub",
              configured: false,
              connected: false,
              tool_count: 0,
              credentials_path: "runtime/credentials/github_token",
              setup_command: "daemon/.venv/bin/python scripts/setup_github_auth.py",
            },
          ],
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
      if (url.endsWith("/skills")) {
        return jsonResponse({
          skills: [],
          skills_dir: "skills",
          revision: 1,
          total: 0,
          enabled_count: 0,
        });
      }
      if (url.endsWith("/cloud/presets")) {
        return jsonResponse({ presets: [] });
      }
      if (url.endsWith("/cloud/overview")) {
        return jsonResponse({
          providers: [],
          models: [],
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
      if (url.endsWith("/ops/status")) {
        return jsonResponse({
          ok: true,
          runtime_dir: "/tmp/runtime",
          databases: {
            "assistant_agent.db": {
              exists: true,
              size_bytes: 65536,
              wal_bytes: 0,
              shm_bytes: 0,
              total_bytes: 65536,
            },
          },
          directories: {
            backups: { exists: true, size_bytes: 65536, item_count: 1 },
            screenshots: { exists: true, size_bytes: 0, item_count: 0 },
            uploads: { exists: true, size_bytes: 0, item_count: 0 },
            "browser-artifacts": { exists: true, size_bytes: 0, item_count: 0 },
            workspace: { exists: true, size_bytes: 0, item_count: 0 },
            "browser-profile": { exists: true, size_bytes: 0, item_count: 0 },
          },
          backups_summary: { count: 0, latest_backup: null, latest_backup_utc: null },
          backups: [],
          daemon_token: { exists: true, mode: "0600" },
          audit_running: false,
        });
      }
      if (url.endsWith("/ops/backups")) {
        return jsonResponse({ ok: true, count: 0, backups: [] });
      }
      if (url.includes("/ops/cleanup/preview")) {
        return jsonResponse({
          ok: true,
          dry_run: true,
          days: 7,
          count: 0,
          reclaimed_bytes: 0,
          items: [],
          summary_by_category: {},
          protected_paths: ["daemon.token", "searxng"],
          skipped_referenced_uploads: 0,
          db_stats: {},
        });
      }
      if (url.endsWith("/ops/audit/status")) {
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
      if (url.includes("/ops/logs/")) {
        return jsonResponse({
          service: "daemon",
          unit: "assistant-agent-daemon.service",
          lines: 50,
          log_text: "Daemon ready.",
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

    // Verify Left Rail navigation exposes Activity and Settings, and Settings Hub exposes all 5 categories
    const nav = await screen.findByRole("navigation", { name: "Workspace navigation" });
    expect(nav.querySelector('a[href="/activity"]')).toBeInTheDocument();
    expect(nav.querySelector('a[href="/settings"]')).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "Audit Log" })).not.toBeInTheDocument();

    // Open Settings split rail and verify categories
    await user.click(nav.querySelector('a[href="/settings"]') as HTMLElement);
    expect(await screen.findByTestId("settings-nav-models")).toBeInTheDocument();
    expect(screen.getByTestId("settings-nav-workspace")).toBeInTheDocument();
    expect(screen.getByTestId("settings-nav-connectors")).toBeInTheDocument();
    expect(screen.getByTestId("settings-nav-browser")).toBeInTheDocument();
    expect(screen.getByTestId("settings-nav-general")).toBeInTheDocument();

    // 1. Navigate to General & Data -> Profile & Memory tab
    await user.click(screen.getByTestId("settings-nav-general"));
    await user.click(await screen.findByRole("tab", { name: "Profile & Memory" }));
    expect(await screen.findByRole("heading", { name: /Profile & Local Memory/i })).toBeInTheDocument();
    expect(screen.getByText("Workstation runs Fedora 45 with KDE Plasma 6.")).toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    // Save display name
    const nameInput = screen.getByLabelText("Display Name");
    await user.clear(nameInput);
    await user.type(nameInput, "Alex");
    await user.click(screen.getByRole("button", { name: "Save Profile" }));
    expect(await screen.findByText("Profile saved.")).toBeInTheDocument();

    // Open Add Memory form: test DLP 422 error then valid save
    await user.click(screen.getByRole("button", { name: "+ Add Memory" }));
    await user.type(screen.getByLabelText(/Content/i), "Secret sk-1234567890abcdef");
    await user.click(screen.getByRole("button", { name: "Save Memory" }));
    expect(await screen.findByText(/DLP guard/i)).toBeInTheDocument();

    await user.clear(screen.getByLabelText(/Content/i));
    await user.type(screen.getByLabelText(/Content/i), "Always use uv for Python on Fedora 45.");
    await user.click(screen.getByRole("button", { name: "Save Memory" }));
    expect(await screen.findByText("Always use uv for Python on Fedora 45.")).toBeInTheDocument();

    // 2-step delete on mem-1
    const deleteButtons = screen.getAllByRole("button", { name: "Delete" });
    await user.click(deleteButtons[0]);
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => {
      expect(
        screen.queryByText("Workstation runs Fedora 45 with KDE Plasma 6."),
      ).not.toBeInTheDocument();
    });

    // 2. Navigate to System & Tools tab (focused on Local Models & Service Health)
    await user.click(screen.getByRole("tab", { name: "System & Tools" }));
    expect(await screen.findByText("Local Model Profiles")).toBeInTheDocument();
    expect(screen.getAllByText("32K ctx").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("64K ctx")).toBeInTheDocument();
    expect(screen.getByText("Thinking (Low / Med / High)")).toBeInTheDocument();
    expect(screen.getAllByText("Thinking (Off / On)").length).toBe(2);
    expect(screen.queryByText("Registered Tools & Policy Tiers")).not.toBeInTheDocument();

    // 2b. Jump to Connectors & MCPs page & filter Registered Tools in slide-over drawer
    await user.click(screen.getByRole("button", { name: "Manage MCPs & Tools" }));
    await user.click(await screen.findByRole("button", { name: /View Registered Tools/i }));
    const toolsDrawer = await screen.findByRole("dialog", { name: "Registered Tools Explorer" });
    expect(await screen.findByText("Total Tools: 3")).toBeInTheDocument();
    expect(screen.getByText("fedora_sys.get_current_time")).toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    await user.selectOptions(screen.getByLabelText("Filter by tier"), "tier_1_local_write");
    expect(screen.queryByText("fedora_sys.get_current_time")).not.toBeInTheDocument();
    expect(screen.getByText("fedora_sys.systemd_user_action")).toBeInTheDocument();
    await user.click(toolsDrawer.querySelector('button[aria-label="Close drawer"]') as HTMLElement);

    // 3. Navigate to dedicated System Prompts page & verify compact prompt cards + edit drawer
    await user.click(await screen.findByTestId("settings-nav-prompts"));
    expect(await screen.findByText("Persona & Style")).toBeInTheDocument();
    expect(screen.getByText("Tool Usage & Live Truth")).toBeInTheDocument();
    expect(screen.getByText("Custom Instructions")).toBeInTheDocument();
    // Raw prompt textareas are NOT permanently expanded in the default view
    expect(screen.queryByLabelText("Security & Policy Guardrails")).not.toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    // Open Security Guardrails drawer -> verify locked -> unlock
    await user.click(screen.getByRole("button", { name: "Edit Security & Policy Guardrails" }));
    const secBox = (await screen.findByLabelText("Security & Policy Guardrails")) as HTMLTextAreaElement;
    expect(secBox).toBeDisabled();
    await user.click(screen.getByLabelText(/Unlock to edit/i));
    expect(secBox).not.toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Close drawer" }));

    // Open Custom Instructions drawer -> edit -> save
    await user.click(screen.getByRole("button", { name: "Edit Custom Instructions" }));
    await user.type(await screen.findByLabelText("Custom Instructions"), "Be concise.");
    await user.click(screen.getByRole("button", { name: "Save (Full)" }));
    expect(await screen.findAllByText(/Saved "Custom Instructions"/)).not.toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Close drawer" }));

    // 4. Navigate to General & Data -> Operations & Data tab
    await user.click(await screen.findByTestId("settings-nav-general"));
    await user.click(screen.getByRole("tab", { name: "Operations & Data" }));
    expect(await screen.findByRole("heading", { name: /Operations & Maintenance/i })).toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    // 5. Navigate to Activity page
    await user.click(nav.querySelector('a[href="/activity"]') as HTMLElement);
    expect(await screen.findByRole("heading", { name: "Activity" })).toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    // 6. Navigate to Models & Providers page
    await user.click(nav.querySelector('a[href="/settings"]') as HTMLElement);
    expect(
      await screen.findByRole("heading", { name: "Models & Providers" }),
    ).toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    // Clicking a session row returns to Console
    await user.click(screen.getByText("Active Work"));
    expect(await screen.findByLabelText("Message")).toBeInTheDocument();
  });
});
