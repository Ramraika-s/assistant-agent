import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { WorkspaceView } from "../src/components/WorkspaceView";
import { DaemonApiClient } from "../src/lib/api";
import type {
  CodingDoctorResponse,
  CodingPolicyResponse,
  ModelProfileSummary,
  OrchestratorSettingsResponse,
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

const MODELS: ModelProfileSummary[] = [
  {
    name: "primary",
    model: "gpt-oss-20b",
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
    is_cloud: false,
  },
  {
    name: "cloud:openrouter:gpt-4o",
    model: "openai/gpt-4o",
    temperature: 1.0,
    top_p: 1.0,
    top_k: 0,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 0.0,
    reasoning_effort: null,
    enable_thinking: null,
    display_name: "GPT-4o",
    short_label: "GPT-4o",
    is_cloud: true,
    pool: "paid",
    provider_id: "openrouter",
  },
];

function makePolicy(overrides?: Partial<CodingPolicyResponse>): CodingPolicyResponse {
  return {
    allowed_directories: ["/home/shivam/Desktop", "/home/shivam/Projects"],
    protected_directories: ["/home/shivam/Desktop/assistant-agent/runtime/credentials", "/home/shivam/.ssh"],
    block_git_hooks_write: true,
    allowed_commands: ["ls", "git status"],
    blocked_commands: ["rm -rf /"],
    sandbox_enabled: true,
    sandbox_network_enabled: true,
    zed_window_mode: "sidebar",
    default_coding_mode: "ask",
    active_workspace: "/home/shivam/Projects/demo",
    ...overrides,
  };
}

function makeDoctor(): CodingDoctorResponse {
  return {
    ok: true,
    bwrap: { ok: true, path: "/usr/bin/bwrap", version: "bubblewrap 0.13.1" },
    rustc: { ok: true, version: "rustc 1.96.0" },
    cargo: { ok: true, version: "cargo 1.96.0" },
    assistant_code: { ok: true, path: "bin/assistant-code", status: "ready", executable: true },
    assistant_acp: { ok: false, path: "bin/assistant-acp", status: "not built yet", executable: false },
    zed_launcher: { ok: true, path: "bin/zed", status: "ready", executable: true },
    zed_bin: { ok: true, path: "zed/bin/zed", status: "ready", executable: true },
    zed_editor: { ok: true, path: "zed/libexec/zed-editor", status: "ready", executable: true },
    inotify_max_user_watches: { ok: true, value: 524288, error: null },
    runtime_acp_dir: { ok: true, path: "runtime/acp", exists: true, mode: "0o700", expected_mode: "0o700" },
    runtime_sandbox_cache_dir: { ok: true, path: "runtime/sandbox-cache", exists: true, mode: "0o700", expected_mode: null },
    zed_settings_sync: { ok: true, synced: true, template_path: "config/zed/settings.json", target_path: "runtime/zed-data/config/settings.json", reason: null },
    coding_mcp: { connected: true, tool_count: 10 },
  };
}

describe("WorkspaceView", () => {
  it("supports clearing active workspace to null, sandbox toggles, protected modal double-guard, history allow/block, orchestrator sub-agent pool, and Zed controls", async () => {
    const user = userEvent.setup();
    let currentPolicy = makePolicy();
    let currentOrch: OrchestratorSettingsResponse = {
      default_execution_mode: "individual",
      custom_subagent_models_enabled: false,
      subagent_model_pool: [],
    };
    const recordedPatches: Array<{ url: string; body: unknown }> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.endsWith("/coding/policy") && method === "GET") {
        return jsonResponse(currentPolicy);
      }
      if (url.endsWith("/coding/policy") && method === "PATCH") {
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        recordedPatches.push({ url, body });
        currentPolicy = { ...currentPolicy, ...body } as CodingPolicyResponse;
        return jsonResponse(currentPolicy);
      }
      if (url.endsWith("/coding/policy/protected") && method === "PATCH") {
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        recordedPatches.push({ url, body });
        if (Array.isArray(body.protected_directories)) {
          currentPolicy = {
            ...currentPolicy,
            protected_directories: body.protected_directories as string[],
          };
        }
        if (typeof body.block_git_hooks_write === "boolean") {
          currentPolicy = {
            ...currentPolicy,
            block_git_hooks_write: body.block_git_hooks_write,
          };
        }
        return jsonResponse(currentPolicy);
      }
      if (url.includes("/coding/history") && method === "GET") {
        return jsonResponse({
          entries: [
            {
              id: 1,
              command: "cargo test",
              cwd: "/home/shivam/Projects/demo",
              exit_code: 0,
              duration_ms: 850,
              decision: "allow_once",
              sandboxed: true,
              created_at: "2026-12-20T04:00:00Z",
            },
          ],
        });
      }
      if (url.endsWith("/coding/doctor")) {
        return jsonResponse(makeDoctor());
      }
      if (url.endsWith("/coding/cache/clear") && method === "POST") {
        return jsonResponse({ ok: true, removed_entries: 4 });
      }
      if (url.endsWith("/coding/zed/sync") && method === "POST") {
        return jsonResponse({ ok: true, settings: {} });
      }
      if (url.endsWith("/coding/zed/reset") && method === "POST") {
        return jsonResponse({ ok: true, settings: {} });
      }
      if (url.endsWith("/coding/zed/open") && method === "POST") {
        return jsonResponse({ ok: true, launched: true, zed_available: true, argv: ["bin/zed"], message: null, fallback_diffs: [] });
      }
      if (url.endsWith("/orchestrator/settings") && method === "GET") {
        return jsonResponse(currentOrch);
      }
      if (url.endsWith("/orchestrator/settings") && method === "PATCH") {
        const body = JSON.parse(String(init?.body ?? "{}")) as Partial<OrchestratorSettingsResponse>;
        recordedPatches.push({ url, body });
        currentOrch = { ...currentOrch, ...body };
        return jsonResponse(currentOrch);
      }
      return jsonResponse({ detail: `unhandled ${method} ${url}` }, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { container } = render(<WorkspaceView client={client} models={MODELS} />);

    expect(await screen.findByRole("heading", { name: /Workspace, Coding & Zed/i })).toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    // 1. Clear active workspace -> sends { active_workspace: null }
    await user.click(screen.getByRole("button", { name: "Clear" }));
    expect(await screen.findByText("Active workspace cleared.")).toBeInTheDocument();
    expect(recordedPatches.some((p) => p.url.endsWith("/coding/policy") && (p.body as Record<string, unknown>).active_workspace === null)).toBe(true);

    // 2. Sandbox network toggle & clear cache
    const netToggle = screen.getByLabelText(/Sandbox Network Access/i);
    expect(netToggle).toBeChecked();
    await user.click(netToggle);
    expect(recordedPatches.some((p) => p.url.endsWith("/coding/policy") && (p.body as Record<string, unknown>).sandbox_network_enabled === false)).toBe(true);

    await user.click(screen.getByRole("button", { name: "Clear Sandbox Cache" }));
    expect(await screen.findByText(/Cleared 4 sandbox cache entry/)).toBeInTheDocument();

    // 3. Protected Path Confirm Modal requires BOTH checkbox AND typed CONFIRM PROTECTED
    await user.click(screen.getByRole("button", { name: "Remove protected path /home/shivam/.ssh" }));
    const dialog = await screen.findByRole("dialog", { name: "Confirm Protected Path Change" });
    const confirmBtn = within(dialog).getByRole("button", { name: "Confirm Protected Change" });
    expect(confirmBtn).toBeDisabled();

    await user.click(within(dialog).getByLabelText(/I understand this changes sensitive path isolation/i));
    expect(confirmBtn).toBeDisabled();

    await user.type(within(dialog).getByPlaceholderText("CONFIRM PROTECTED"), "CONFIRM PROTECTED");
    expect(confirmBtn).toBeEnabled();
    await user.click(confirmBtn);
    expect(await screen.findByText(/Removed \/home\/shivam\/.ssh from protected directories/)).toBeInTheDocument();
    expect(recordedPatches.some((p) => p.url.endsWith("/coding/policy/protected") && (p.body as Record<string, unknown>).confirm_protected_override === true)).toBe(true);

    // 4. Command History Allow action
    const historyRow = screen.getByText("cargo test").closest("tr")!;
    await user.click(within(historyRow).getByRole("button", { name: "Allow" }));
    expect(await screen.findByText('Allowed "cargo test".')).toBeInTheDocument();

    // 5. Orchestrator Custom Sub-Agent Models OFF -> Smart Auto, ON -> multi-select including @web_llm
    expect(screen.getByText(/Smart Auto/)).toBeInTheDocument();
    await user.click(screen.getByLabelText("Custom Sub-Agent Models"));
    const poolGroup = await screen.findByRole("group", { name: "Sub-agent model pool" });
    await user.click(within(poolGroup).getByLabelText(/GPT-4o/i));
    await user.click(within(poolGroup).getByLabelText(/@web_llm/i));
    expect(
      recordedPatches.some(
        (p) =>
          p.url.endsWith("/orchestrator/settings") &&
          Array.isArray((p.body as Record<string, unknown>).subagent_model_pool) &&
          ((p.body as Record<string, unknown>).subagent_model_pool as string[]).includes("@web_llm"),
      ),
    ).toBe(true);

    // 6. Zed Window Behavior dropdown, Sync, Reset (2-step), and Doctor
    await user.selectOptions(screen.getByLabelText("Window Behavior"), "replace");
    expect(recordedPatches.some((p) => p.url.endsWith("/coding/policy") && (p.body as Record<string, unknown>).zed_window_mode === "replace")).toBe(true);

    await user.click(screen.getByRole("button", { name: "Sync Zed Config" }));
    expect(await screen.findByText(/Synced enforced Zed security settings/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Reset to Template" }));
    await user.click(screen.getByRole("button", { name: "Confirm Reset" }));
    expect(await screen.findByText("Reset Zed settings.json to template defaults.")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Run Doctor" }));
    expect(await screen.findByText("Zed Launcher (./bin/zed)")).toBeInTheDocument();
  });

  it("fetches initial data only once even when parent passes inline callbacks and re-renders", async () => {
    const policyCalls: number[] = [];
    const doctorCalls: number[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.endsWith("/coding/policy") && method === "GET") {
        policyCalls.push(1);
        return jsonResponse(makePolicy());
      }
      if (url.endsWith("/orchestrator/settings") && method === "GET") {
        return jsonResponse({
          default_execution_mode: "individual",
          custom_subagent_models_enabled: false,
          subagent_model_pool: [],
        });
      }
      if (url.includes("/coding/history") && method === "GET") {
        return jsonResponse({ entries: [] });
      }
      if (url.endsWith("/coding/doctor")) {
        doctorCalls.push(1);
        return jsonResponse(makeDoctor());
      }
      return jsonResponse({ detail: `unhandled ${method} ${url}` }, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { rerender } = render(
      <WorkspaceView
        client={client}
        models={MODELS}
        onCodingPolicyChanged={() => {}}
        onOrchestratorSettingsChanged={() => {}}
      />,
    );
    expect(await screen.findByRole("heading", { name: /Workspace, Coding & Zed/i })).toBeInTheDocument();
    // Force multiple re-renders with brand-new inline callback references
    rerender(
      <WorkspaceView
        client={client}
        models={MODELS}
        onCodingPolicyChanged={() => {}}
        onOrchestratorSettingsChanged={() => {}}
      />,
    );
    rerender(
      <WorkspaceView
        client={client}
        models={MODELS}
        onCodingPolicyChanged={() => {}}
        onOrchestratorSettingsChanged={() => {}}
      />,
    );
    await new Promise((r) => setTimeout(r, 50));
    expect(policyCalls).toHaveLength(1);
    expect(doctorCalls).toHaveLength(1);
  });
});
