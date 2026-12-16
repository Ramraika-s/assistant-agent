import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ActivityView } from "../src/components/ActivityView";
import { DaemonApiClient } from "../src/lib/api";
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

describe("ActivityView (Task 8.6B)", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("renders Agent Chat Actions by default, supports scope/filter/sort, exports JSON/CSV, deletes entries safely, jumps to session, and uses unique id/name controls", async () => {
    const user = userEvent.setup();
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
        const targetId = decodeURIComponent(parsed.pathname.slice("/activity/".length));
        entries = entries.filter((e) => e.id !== targetId);
        return jsonResponse({ deleted: true, id: targetId });
      }

      if (parsed.pathname === "/activity" && method === "DELETE") {
        const olderDays = parsed.searchParams.get("older_than_days");
        const fromDate = parsed.searchParams.get("from_date");
        const toDate = parsed.searchParams.get("to_date");
        const delScope = (parsed.searchParams.get("scope") ?? "all") as ActivityScope;

        const before = entries.length;
        if (olderDays) {
          entries = entries.filter(
            (e) =>
              !(
                (delScope === "all" || e.event_scope === delScope) &&
                e.created_at < "2026-12-12T00:00:00+00:00"
              ),
          );
          return jsonResponse({
            deleted_count: before - entries.length,
            mode: "older_than_days",
            scope: delScope,
            from_date: null,
            to_date: null,
            older_than_days: Number(olderDays),
            cutoff_iso: "2026-12-12T00:00:00+00:00",
          });
        }
        entries = entries.filter((e) => {
          const inScope = delScope === "all" || e.event_scope === delScope;
          const day = e.created_at.slice(0, 10);
          const inFrom = !fromDate || day >= fromDate;
          const inTo = !toDate || day <= toDate;
          return !(inScope && inFrom && inTo);
        });
        return jsonResponse({
          deleted_count: before - entries.length,
          mode: "range",
          scope: delScope,
          from_date: fromDate,
          to_date: toDate,
          older_than_days: null,
          cutoff_iso: null,
        });
      }

      if (parsed.pathname === "/activity" && method === "GET") {
        const scope = (parsed.searchParams.get("scope") ?? "agent_chat") as ActivityScope;
        const actionType = parsed.searchParams.get("action_type") ?? "";
        const sessionId = parsed.searchParams.get("session_id") ?? "";
        const q = (parsed.searchParams.get("q") ?? "").toLowerCase();
        const fromDate = parsed.searchParams.get("from_date") ?? "";
        const toDate = parsed.searchParams.get("to_date") ?? "";
        const sortBy = parsed.searchParams.get("sort_by") ?? "created_at";
        const sortDir = parsed.searchParams.get("sort_dir") ?? "desc";

        const byBase = entries.filter((e) => {
          if (sessionId && e.session_id !== sessionId) return false;
          if (
            q &&
            !`${e.tool_name} ${e.target_resource} ${e.arguments_json}`
              .toLowerCase()
              .includes(q)
          ) {
            return false;
          }
          const day = e.created_at.slice(0, 10);
          if (fromDate && day < fromDate) return false;
          if (toDate && day > toDate) return false;
          return true;
        });

        const byScope = byBase.filter((e) => scope === "all" || e.event_scope === scope);
        const filtered = byScope.filter((e) => !actionType || e.action_type === actionType);

        const sorted = [...filtered].sort((a, b) => {
          let cmp = 0;
          if (sortBy === "duration_ms") {
            cmp = (a.duration_ms ?? -1) - (b.duration_ms ?? -1);
          } else if (sortBy === "tool_name") {
            cmp = a.tool_name.localeCompare(b.tool_name);
          } else {
            cmp = a.created_at.localeCompare(b.created_at);
          }
          return sortDir === "asc" ? cmp : -cmp;
        });

        return jsonResponse({
          items: sorted,
          total: sorted.length,
          limit: 50,
          offset: 0,
          scope,
          counts_by_action: {
            read: byScope.filter((e) => e.action_type === "read").length,
            local_write: byScope.filter((e) => e.action_type === "local_write").length,
            external_send: 0,
            privileged: 0,
            system: byScope.filter((e) => e.action_type === "system").length,
          },
          counts_by_scope: {
            agent_chat: byBase.filter((e) => e.event_scope === "agent_chat").length,
            system_ops: byBase.filter((e) => e.event_scope === "system_ops").length,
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
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "act-ui-tok");
    const { container } = render(<ActivityView client={client} onOpenSession={onOpenSession} />);

    // Default scope = agent_chat -> shows act-1 and act-2, hides act-3 (system_ops)
    expect(await screen.findByText("fedora_sys.get_current_time")).toBeInTheDocument();
    expect(screen.getByText("dev_ops.git_commit")).toBeInTheDocument();
    expect(screen.queryByText("ops.backup_create")).not.toBeInTheDocument();

    // Unique id + non-empty name across all inputs/selects
    const controls = Array.from(container.querySelectorAll("input, select, textarea"));
    const ids = controls.map((el) => el.getAttribute("id"));
    expect(controls.length).toBe(12);
    for (const el of controls) {
      expect(el.getAttribute("id")).toBeTruthy();
      expect(el.getAttribute("name")).toBeTruthy();
    }
    expect(new Set(ids).size).toBe(ids.length);

    // Jump to chat session when clicking session title
    await user.click(screen.getByRole("button", { name: "Fedora Health Check" }));
    expect(onOpenSession).toHaveBeenCalledWith("sess-1");

    // Switch to System & Ops -> shows ops.backup_create
    await user.click(screen.getByRole("tab", { name: /System & Ops/i }));
    expect(await screen.findByText("ops.backup_create")).toBeInTheDocument();
    expect(screen.queryByText("fedora_sys.get_current_time")).not.toBeInTheDocument();

    // Switch to All Events -> shows all 3
    await user.click(screen.getByRole("tab", { name: /All Events/i }));
    expect(await screen.findByText("fedora_sys.get_current_time")).toBeInTheDocument();
    expect(screen.getByText("ops.backup_create")).toBeInTheDocument();

    // Filter by session, action, search, date, and sort
    await user.selectOptions(screen.getByLabelText("Chat Session"), "sess-1");
    await waitFor(() => {
      expect(screen.queryByText("dev_ops.git_commit")).not.toBeInTheDocument();
    });
    await user.click(screen.getByRole("button", { name: "Reset Filters" }));
    expect(await screen.findByText("dev_ops.git_commit")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Action Type"), "local_write");
    await waitFor(() => {
      expect(screen.queryByText("fedora_sys.get_current_time")).not.toBeInTheDocument();
    });
    await user.click(screen.getByRole("button", { name: "Reset Filters" }));

    await user.type(screen.getByLabelText("Search"), "backup_create");
    await waitFor(() => {
      expect(screen.queryByText("fedora_sys.get_current_time")).not.toBeInTheDocument();
    });
    expect(screen.getByText("ops.backup_create")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Reset Filters" }));

    await user.type(screen.getByLabelText("From Date"), "2026-12-15");
    await user.type(screen.getByLabelText("To Date"), "2026-12-16");
    await waitFor(() => {
      expect(screen.queryByText("ops.backup_create")).not.toBeInTheDocument();
    });
    await user.click(screen.getByRole("button", { name: "Reset Filters" }));
    expect(await screen.findByText("ops.backup_create")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Sort By"), "duration_ms");
    await user.selectOptions(screen.getByLabelText("Direction"), "asc");
    await waitFor(() => {
      expect(
        requestedUrls.some((u) => u.includes("sort_by=duration_ms") && u.includes("sort_dir=asc")),
      ).toBe(true);
    });

    // Export JSON & CSV
    await user.click(screen.getByRole("button", { name: "Export JSON" }));
    await user.click(screen.getByRole("button", { name: "Export CSV" }));
    await waitFor(() => {
      expect(createObjUrlSpy).toHaveBeenCalledTimes(2);
      expect(revokeObjUrlSpy).toHaveBeenCalledTimes(2);
      expect(anchorClickSpy).toHaveBeenCalledTimes(2);
    });

    // Single-entry 2-step delete (act-2)
    await user.click(screen.getByRole("button", { name: "Delete entry dev_ops.git_commit" }));
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => {
      expect(screen.queryByText("dev_ops.git_commit")).not.toBeInTheDocument();
    });
    expect(screen.getByRole("status")).toHaveTextContent("Deleted 1 activity entry.");

    // 2-step Prune Older Than X Days (removes act-3 from 2026-12-10)
    await user.click(screen.getByRole("button", { name: "Prune Older Entries" }));
    await user.click(screen.getByRole("button", { name: "Confirm Prune" }));
    await waitFor(() => {
      expect(screen.queryByText("ops.backup_create")).not.toBeInTheDocument();
    });
    expect(screen.getByRole("status")).toHaveTextContent("Pruned 1 entry older than 30 days.");

    // 2-step Delete Range (removes remaining act-1 from 2026-12-16)
    await user.type(screen.getByLabelText("Range From"), "2026-12-16");
    await user.type(screen.getByLabelText("Range To"), "2026-12-16");
    await user.click(screen.getByRole("button", { name: "Delete Range" }));
    await user.click(screen.getByRole("button", { name: "Confirm Delete Range" }));
    await waitFor(() => {
      expect(screen.queryByText("fedora_sys.get_current_time")).not.toBeInTheDocument();
    });
    expect(screen.getByRole("status")).toHaveTextContent("Deleted 1 activity entry in date range.");

    URL.createObjectURL = origCreateObjectURL;
    URL.revokeObjectURL = origRevokeObjectURL;
  });
});
