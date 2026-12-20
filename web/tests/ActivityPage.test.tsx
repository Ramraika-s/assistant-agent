import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DaemonApiClient } from "../src/lib/api";
import { ActivityPage } from "../src/pages/ActivityPage";
import { useAppStore } from "../src/store/useAppStore";
import type { ActivityEntry, ActivityScope } from "../src/types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const INITIAL_ENTRIES: ActivityEntry[] = [
  {
    id: "act-1",
    session_id: "sess-1",
    session_title: "Fedora Health Check",
    event_scope: "agent_chat",
    action_type: "read",
    tool_name: "fedora_sys.get_current_time",
    target_resource: "local_clock",
    arguments_json: "{}",
    policy_tier: "tier_0_read_only",
    decision: "auto_allow",
    status: "completed",
    dry_run_preview: null,
    approval_status: "auto_allowed",
    approved_by: null,
    result_summary: '{"date":"2026-12-16"}',
    error_text: null,
    duration_ms: 4,
    model_profile: "fast",
    created_at: "2026-12-16T12:00:00+00:00",
  },
  {
    id: "act-2",
    session_id: "sess-2",
    session_title: "Repo Commit Session",
    event_scope: "agent_chat",
    action_type: "local_write",
    tool_name: "dev_ops.git_commit",
    target_resource: "/tmp/demo",
    arguments_json: '{"repo_path":"/tmp/demo"}',
    policy_tier: "tier_1_local_write",
    decision: "require_approval",
    status: "completed",
    dry_run_preview: "git commit",
    approval_status: "approved",
    approved_by: "web-ui",
    result_summary: '{"ok":true}',
    error_text: null,
    duration_ms: 85,
    model_profile: "primary",
    created_at: "2026-12-16T12:05:00+00:00",
  },
  {
    id: "act-3",
    session_id: null,
    session_title: null,
    event_scope: "system_ops",
    action_type: "system",
    tool_name: "ops.backup_create",
    target_resource: "keep=7",
    arguments_json: '{"keep":7}',
    policy_tier: "tier_1_local_write",
    decision: "auto_allow",
    status: "completed",
    dry_run_preview: null,
    approval_status: "approved",
    approved_by: "operator",
    result_summary: '{"ok":true}',
    error_text: null,
    duration_ms: 210,
    model_profile: "",
    created_at: "2026-12-10T08:00:00+00:00",
  },
];

describe("ActivityPage (Task 15B.4)", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("renders single h1 with no nested main, supports scope/filter/sort, exports JSON/CSV, deletes entries safely, shows Pending Approvals & Active Runs tabs, and jumps to session", async () => {
    const user = userEvent.setup({ delay: null });
    let entries = [...INITIAL_ENTRIES];
    const requestedUrls: string[] = [];

    const origCreateObjectURL = URL.createObjectURL;
    const origRevokeObjectURL = URL.revokeObjectURL;
    const createObjUrlSpy = vi.fn().mockReturnValue("blob:http://127.0.0.1:8787/mock-export");
    const revokeObjUrlSpy = vi.fn();
    URL.createObjectURL = createObjUrlSpy;
    URL.revokeObjectURL = revokeObjUrlSpy;
    const anchorClickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      requestedUrls.push(`${method} ${url}`);
      const parsed = new URL(url);

      if (parsed.pathname === "/activity/export") {
        const fmt = parsed.searchParams.get("format") ?? "json";
        if (fmt === "csv") {
          return new Response("id,tool_name\nact-1,fedora_sys.get_current_time\n", {
            status: 200,
            headers: {
              "Content-Type": "text/csv; charset=utf-8",
              "Content-Disposition": 'attachment; filename="assistant-activity.csv"',
            },
          });
        }
        return new Response(JSON.stringify({ count: 1, items: [entries[0]] }), {
          status: 200,
          headers: {
            "Content-Type": "application/json",
            "Content-Disposition": 'attachment; filename="assistant-activity.json"',
          },
        });
      }

      if (parsed.pathname.startsWith("/activity/") && method === "DELETE") {
        const id = parsed.pathname.split("/activity/")[1] ?? "";
        entries = entries.filter((e) => e.id !== id);
        return jsonResponse({ deleted: true, id });
      }

      if (parsed.pathname === "/activity" && method === "DELETE") {
        const deleted = entries.length;
        entries = [];
        return jsonResponse({ deleted_count: deleted });
      }

      if (parsed.pathname === "/activity" && method === "GET") {
        const scope = (parsed.searchParams.get("scope") ?? "agent_chat") as ActivityScope;
        const actionType = parsed.searchParams.get("action_type") ?? "";
        const q = (parsed.searchParams.get("q") ?? "").toLowerCase();
        const filtered = entries.filter((e) => {
          if (scope !== "all" && e.event_scope !== scope) return false;
          if (actionType && e.action_type !== actionType) return false;
          if (q && !`${e.tool_name} ${e.target_resource} ${e.session_title ?? ""}`.toLowerCase().includes(q)) {
            return false;
          }
          return true;
        });
        return jsonResponse({
          items: filtered,
          total: filtered.length,
          limit: 50,
          offset: 0,
          scope,
          counts_by_scope: {
            agent_chat: entries.filter((e) => e.event_scope === "agent_chat").length,
            system_ops: entries.filter((e) => e.event_scope === "system_ops").length,
          },
          counts_by_action: {
            read: entries.filter((e) => e.action_type === "read").length,
            local_write: entries.filter((e) => e.action_type === "local_write").length,
            external_send: 0,
            privileged: 0,
            system: entries.filter((e) => e.action_type === "system").length,
          },
          sessions: [
            { id: "sess-1", title: "Fedora Health Check" },
            { id: "sess-2", title: "Repo Commit Session" },
          ],
        });
      }

      return jsonResponse({}, 404);
    });

    const onOpenSession = vi.fn();
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    useAppStore.getState().resetForClient(client);
    useAppStore.getState().setPendingApprovals([
      {
        id: "ap-1",
        audit_id: "aud-1",
        session_id: "sess-2",
        tool_name: "coding.run_command",
        arguments_json: "{}",
        policy_tier: "tier_1_local_write",
        dry_run_preview: "Run npm test",
        status: "pending",
        created_at: "2026-12-16T12:10:00Z",
        resolved_at: null,
      },
    ]);
    useAppStore.getState().setActiveRuns([
      {
        run_id: "run-99",
        session_id: "sess-1",
        resource_pool: "local_gpu",
        status: "running",
        started_at: "2026-12-16T12:12:00Z",
        partial_content: "",
        partial_reasoning: "",
        tool_trace: [],
      },
    ]);

    const { container } = render(
      <MemoryRouter>
        <ActivityPage client={client} onOpenSession={onOpenSession} />
      </MemoryRouter>,
    );

    expect(await screen.findByText("fedora_sys.get_current_time")).toBeInTheDocument();
    expect(container.querySelectorAll("h1")).toHaveLength(1);
    expect(container.querySelectorAll("main")).toHaveLength(0);
    expect(screen.queryByText("ops.backup_create")).not.toBeInTheDocument();

    // Verify all controls have unique id & name
    const controls = Array.from(container.querySelectorAll("input, select, textarea"));
    const ids = controls.map((el) => el.getAttribute("id"));
    expect(new Set(ids).size).toBe(ids.length);

    // Scope switch to System & Ops
    await user.click(screen.getByRole("tab", { name: /System & Ops/i }));
    expect(await screen.findByText("ops.backup_create")).toBeInTheDocument();

    // Switch back to Agent Chat Actions
    await user.click(screen.getByRole("tab", { name: /Agent Chat Actions/i }));
    expect(await screen.findByText("fedora_sys.get_current_time")).toBeInTheDocument();

    // Jump to session link
    await user.click(screen.getByRole("button", { name: "Fedora Health Check" }));
    expect(onOpenSession).toHaveBeenCalledWith("sess-1");

    // Export JSON & CSV
    await user.click(screen.getByRole("button", { name: "Export JSON" }));
    await user.click(screen.getByRole("button", { name: "Export CSV" }));
    await waitFor(() => expect(anchorClickSpy).toHaveBeenCalledTimes(2));

    // Inspect & 2-step delete
    const deleteBtn = screen.getByRole("button", { name: "Delete entry fedora_sys.get_current_time" });
    await user.click(deleteBtn);
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByText("Deleted 1 activity entry.")).toBeInTheDocument();

    // Pending Approvals tab
    await user.click(screen.getByRole("tab", { name: /Pending Approvals/i }));
    expect(await screen.findByText("coding.run_command")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Open Session" }));
    expect(onOpenSession).toHaveBeenCalledWith("sess-2");

    // Active Runs tab
    await user.click(screen.getByRole("tab", { name: /Active Runs/i }));
    expect(await screen.findByText("run-99")).toBeInTheDocument();

    URL.createObjectURL = origCreateObjectURL;
    URL.revokeObjectURL = origRevokeObjectURL;
  });
});
