import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { DaemonApiClient } from "../src/lib/api";
import { WorkspaceSettingsPage } from "../src/pages/settings/WorkspaceSettingsPage";
import type { CodingDoctorResponse, CodingPolicyResponse } from "../src/types";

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

function makePolicy(overrides?: Partial<CodingPolicyResponse>): CodingPolicyResponse {
  return {
    allowed_directories: ["/home/shivam/Desktop", "/home/shivam/Projects"],
    protected_directories: ["/home/shivam/Desktop/assistant-agent/runtime/credentials", "/home/shivam/.ssh"],
    block_git_hooks_write: true,
    allowed_commands: ["ls", "git status"],
    blocked_commands: ["rm -rf /"],
    sandbox_enabled: true,
    sandbox_network_enabled: true,
    default_coding_mode: "ask",
    default_permission_mode: "request_review",
    default_auto_apply_edits: false,
    active_workspace: "/home/shivam/Projects/demo",
    ...overrides,
  };
}

function makeDoctor(): CodingDoctorResponse {
  return {
    ok: true,
    ide_ok: true,
    bwrap: { ok: true, path: "/usr/bin/bwrap", version: "bubblewrap 0.13.1" },
    rustc: { ok: true, version: "rustc 1.96.0" },
    cargo: { ok: true, version: "cargo 1.96.0" },
    assistant_code: { ok: true, path: "bin/assistant-code", status: "ready", executable: true },
    ipc_socket: {
      ok: true,
      path: "runtime/ipc/assistant-agent.sock",
      exists: true,
      is_socket: true,
      mode: "0o600",
      expected_mode: "0o600",
      connectable: true,
      error: null,
    },
    inotify_max_user_watches: { ok: true, value: 524288, error: null },
    runtime_ipc_dir: { ok: true, path: "runtime/ipc", exists: true, mode: "0o700", expected_mode: "0o700" },
    runtime_sandbox_cache_dir: { ok: true, path: "runtime/sandbox-cache", exists: true, mode: "0o700", expected_mode: null },
    coding_mcp: { connected: true, tool_count: 10 },
    vscodium_binary: {
      ok: true,
      path: "vscode/bin/codium",
      status: "ready",
      executable: true,
      portable_data_trap: false,
    },
    ide_launcher: { ok: true, path: "bin/assistant-ide", status: "ready", executable: true },
    ide_proposed_api: {
      ok: true,
      path: "runtime/vscode-data/argv.json",
      status: "enabled",
      executable: false,
      enabled: true,
    },
    ide_extension: {
      ok: true,
      path: "runtime/vscode-extensions",
      status: "installed",
      executable: false,
      installed: true,
      matches: ["assistant-agent.assistant-agent-ide-0.1.0"],
    },
  };
}

describe("WorkspaceSettingsPage (Task 15B.3)", () => {
  it("supports clearing active workspace, sandbox toggles, cache clear, protected paths blocklist modal + double-guard, history allow/block, CodingDoctor, and single h1 / no nested main", async () => {
    const user = userEvent.setup();
    let currentPolicy = makePolicy();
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
      return jsonResponse({ detail: `unhandled ${method} ${url}` }, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { container } = render(
      <MemoryRouter>
        <WorkspaceSettingsPage client={client} />
      </MemoryRouter>,
    );

    expect(await screen.findByRole("heading", { name: "Workspace & Sandbox" })).toBeInTheDocument();
    expect(container.querySelectorAll("h1")).toHaveLength(1);
    expect(container.querySelectorAll("main")).toHaveLength(0);
    assertUniqueFormIdsAndNames(container);

    // 1. Clear active workspace -> sends { active_workspace: null }
    await user.click(screen.getByRole("button", { name: "Clear" }));
    expect(await screen.findByText("Active workspace cleared.")).toBeInTheDocument();
    expect(
      recordedPatches.some(
        (p) =>
          p.url.endsWith("/coding/policy") &&
          (p.body as Record<string, unknown>).active_workspace === null,
      ),
    ).toBe(true);

    // 1b. Task 16A.1 default_permission_mode & default_auto_apply_edits controls
    await user.selectOptions(screen.getByLabelText("Default Permission Mode"), "auto");
    expect(
      recordedPatches.some(
        (p) =>
          p.url.endsWith("/coding/policy") &&
          (p.body as Record<string, unknown>).default_permission_mode === "auto",
      ),
    ).toBe(true);

    await user.click(screen.getByLabelText("Default Auto-Apply File Edits"));
    expect(
      recordedPatches.some(
        (p) =>
          p.url.endsWith("/coding/policy") &&
          (p.body as Record<string, unknown>).default_auto_apply_edits === true,
      ),
    ).toBe(true);

    // 2. Sandbox network toggle & clear cache
    const netToggle = screen.getByLabelText("Sandbox Network Access");
    expect(netToggle).toBeChecked();
    await user.click(netToggle);
    expect(
      recordedPatches.some(
        (p) =>
          p.url.endsWith("/coding/policy") &&
          (p.body as Record<string, unknown>).sandbox_network_enabled === false,
      ),
    ).toBe(true);

    await user.click(screen.getByRole("button", { name: "Clear Sandbox Cache" }));
    expect(await screen.findByText(/Cleared 4 sandbox cache entry/)).toBeInTheDocument();

    // 3. Open Protected Paths Blocklist modal -> Remove -> Double-guard confirm modal
    await user.click(screen.getByRole("button", { name: /Protected Paths Blocklist/i }));
    const blocklistModal = await screen.findByRole("dialog", { name: "Protected Paths Blocklist" });
    await user.click(
      within(blocklistModal).getByRole("button", { name: "Remove protected path /home/shivam/.ssh" }),
    );
    const dialog = await screen.findByRole("dialog", { name: "Confirm Protected Path Change" });
    const confirmBtn = within(dialog).getByRole("button", { name: "Confirm Protected Change" });
    expect(confirmBtn).toBeDisabled();

    await user.click(within(dialog).getByLabelText(/I understand this changes sensitive path isolation/i));
    expect(confirmBtn).toBeDisabled();

    await user.type(within(dialog).getByPlaceholderText("CONFIRM PROTECTED"), "CONFIRM PROTECTED");
    expect(confirmBtn).toBeEnabled();
    await user.click(confirmBtn);
    expect(
      await screen.findByText(/Removed \/home\/shivam\/.ssh from protected directories/),
    ).toBeInTheDocument();
    expect(
      recordedPatches.some(
        (p) =>
          p.url.endsWith("/coding/policy/protected") &&
          (p.body as Record<string, unknown>).confirm_protected_override === true,
      ),
    ).toBe(true);

    await user.click(within(blocklistModal).getByRole("button", { name: "Close" }));

    // 4. Command History Allow action
    const historyRow = screen.getByText("cargo test").closest("tr")!;
    await user.click(within(historyRow).getByRole("button", { name: "Allow" }));
    expect(await screen.findByText('Allowed "cargo test".')).toBeInTheDocument();

    // 5. CodingDoctor (9 Core Sandbox Runtime + 4 VSCodium IDE checks)
    await user.click(screen.getByRole("button", { name: "Run Doctor" }));
    expect(await screen.findByText("IPC socket (0600)")).toBeInTheDocument();
    expect(screen.getByText("runtime/ipc (0700)")).toBeInTheDocument();
    expect(screen.getByText("coding MCP Runtime")).toBeInTheDocument();
    expect(screen.getByText("Core Sandbox Runtime (9)")).toBeInTheDocument();
    expect(screen.getByText("VSCodium IDE (4)")).toBeInTheDocument();
    expect(screen.getByText("VSCodium Binary")).toBeInTheDocument();
    expect(screen.getByText("IDE Launcher")).toBeInTheDocument();
    expect(screen.getByText("IDE Proposed API")).toBeInTheDocument();
    expect(screen.getByText("IDE Agent Extension")).toBeInTheDocument();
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
      <MemoryRouter>
        <WorkspaceSettingsPage
          client={client}
          onCodingPolicyChanged={() => {}}
        />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "Workspace & Sandbox" })).toBeInTheDocument();
    rerender(
      <MemoryRouter>
        <WorkspaceSettingsPage
          client={client}
          onCodingPolicyChanged={() => {}}
        />
      </MemoryRouter>,
    );
    rerender(
      <MemoryRouter>
        <WorkspaceSettingsPage
          client={client}
          onCodingPolicyChanged={() => {}}
        />
      </MemoryRouter>,
    );
    await new Promise((r) => setTimeout(r, 50));
    expect(policyCalls).toHaveLength(1);
    expect(doctorCalls).toHaveLength(1);
  });
});
