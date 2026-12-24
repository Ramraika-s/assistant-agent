import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";

describe("Phase 20B Web UI — Two-Part Diff Tray & Drawer", () => {
  it("hydrates persisted unreviewed_files, opens FileDiffDrawer on Review, and clears tray on Keep all", async () => {
    const user = userEvent.setup();
    const client = new DaemonApiClient("http://127.0.0.1:8787");
    const summary = {
      id: "sum-1",
      session_id: "s-20b",
      message_id: "m-2",
      turn_id: "t-1",
      total_files: 1,
      total_additions: 5,
      total_deletions: 1,
      files: [
        {
          path: "/tmp/ws/src/main.ts",
          rel_path: "src/main.ts",
          status: "modified" as const,
          additions: 5,
          deletions: 1,
          diff_preview: "@@ -1,1 +1,5 @@\n-old\n+new",
        },
      ],
      created_at: 1700000000,
      expires_at: 1702592000,
    };
    let unreviewed = [
      {
        session_id: "s-20b",
        path: "/tmp/ws/src/main.ts",
        canonical_path: "/tmp/ws/src/main.ts",
        rel_path: "src/main.ts",
        status: "modified" as const,
        existed_before: true,
        sha256_before: "abc",
        additions: 5,
        deletions: 1,
        first_turn_id: "t-1",
        last_turn_id: "t-1",
        updated_at: 1700000000,
      },
    ];

    vi.spyOn(client, "getHealth").mockResolvedValue({
      status: "ok",
      daemon_host: "127.0.0.1",
      daemon_port: 8787,
      db_path: "runtime/test.db",
      llm_base_url: "http://127.0.0.1:8080/v1",
      llm_reachable: true,
      mcp_servers: {},
    });
    vi.spyOn(client, "getModels").mockResolvedValue([
      {
        name: "primary",
        display_name: "Primary",
        model: "local",
        temperature: 0.2,
        top_p: 0.9,
        top_k: 40,
        min_p: 0.05,
        repeat_penalty: 1.0,
        presence_penalty: 0.0,
        reasoning_effort: "low",
        enable_thinking: null,
        is_cloud: false,
        supports_tools: true,
        supports_vision: false,
        supports_reasoning_effort: false,
        reasoning_efforts: [],
        default_reasoning_effort: "low",
        context_window: 32768,
        hidden_in_selector: false,
        resource_pool: "local_gpu",
      },
    ]);
    vi.spyOn(client, "listSessions").mockResolvedValue([
      {
        id: "s-20b",
        title: "Diff Tray Test",
        model_profile: "primary",
        last_model_id: "primary",
        last_model_available: true,
        mode: "solo",
        coding_mode: "code",
        permission_mode: "turbo",
        client_source: "web",
        workspace_path: "/tmp/ws",
        workspace_exists: true,
        created_at: "2026-12-24T00:00:00Z",
        updated_at: "2026-12-24T00:00:00Z",
      },
    ]);
    vi.spyOn(client, "getMessages").mockResolvedValue([
      {
        id: "m-1",
        session_id: "s-20b",
        role: "user",
        content: "Edit main.ts",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-24T00:00:01Z",
      },
      {
        id: "m-2",
        session_id: "s-20b",
        role: "assistant",
        content: "Updated main.ts.",
        reasoning_content: null,
        tool_calls_json: null,
        duration_ms: 2100,
        turn_diff_summary: summary,
        created_at: "2026-12-24T00:00:03Z",
      },
    ]);
    vi.spyOn(client, "getSessionChanges").mockImplementation(async () => ({
      session_id: "s-20b",
      unreviewed_files: unreviewed,
      staged_changes: [],
      turn_summaries: [summary],
    }));
    const diffSpy = vi.spyOn(client, "getSessionChangeDiff").mockResolvedValue({
      session_id: "s-20b",
      path: "/tmp/ws/src/main.ts",
      rel_path: "src/main.ts",
      source: "unreviewed",
      status: "modified",
      existed_before: true,
      content_before: "old\n",
      content_after: "new\n",
      unified_diff: "--- a/src/main.ts\n+++ b/src/main.ts\n@@ -1,1 +1,1 @@\n-old\n+new",
      additions: 5,
      deletions: 1,
    });
    const keepSpy = vi.spyOn(client, "keepSessionChanges").mockImplementation(async () => {
      unreviewed = [];
      return {
        ok: true,
        action: "keep",
        affected_paths: ["/tmp/ws/src/main.ts"],
        restored_paths: [],
        removed_paths: [],
        remaining_count: 0,
      };
    });
    vi.spyOn(client, "listApprovals").mockResolvedValue([]);
    vi.spyOn(client, "getActiveRuns").mockResolvedValue([]);
    vi.spyOn(client, "getSessionRun").mockResolvedValue({
      active: false,
      run_id: null,
      session_id: "s-20b",
      resource_pool: null,
      status: "",
      started_at: null,
      finished_at: null,
      partial_content: "",
      partial_reasoning: "",
      tool_trace: [],
      events: [],
    });
    vi.spyOn(client, "getConnectors").mockResolvedValue({
      connectors: [],
      commands: [],
      total: 0,
      mcp_count: 0,
      builtin_count: 0,
    });
    vi.spyOn(client, "listSkills").mockResolvedValue({
      skills_dir: "/tmp/skills",
      revision: 1,
      total: 0,
      enabled_count: 0,
      skills: [],
    });
    vi.spyOn(client, "getCodingPolicy").mockResolvedValue({
      allowed_directories: [],
      protected_directories: [],
      block_git_hooks_write: true,
      allowed_commands: [],
      blocked_commands: [],
      sandbox_enabled: true,
      sandbox_network_enabled: false,
      default_coding_mode: "code",
      default_permission_mode: "turbo",
      default_auto_apply_edits: false,
    });
    vi.spyOn(client, "getCodingChanges").mockResolvedValue({ changes: [] });
    vi.spyOn(client, "getSessionSubagents").mockResolvedValue({
      session_id: "s-20b",
      batches: [],
    });
    vi.spyOn(client, "getSessionContext").mockResolvedValue({
      session_id: "s-20b",
      context_usage: {
        prompt_tokens: 100,
        context_window: 32768,
        fill_ratio: 0.004,
        auto_compact_threshold: 0.8,
        compaction_count: 0,
        last_compacted_at: null,
      },
      compactions: [],
    });
    vi.spyOn(client, "getSessionWorkspace").mockResolvedValue({
      session_id: "s-20b",
      attachments: [],
      repos: [],
    });
    vi.spyOn(client, "listCheckpoints").mockResolvedValue({ checkpoints: [] });
    vi.spyOn(client, "getWebLlmStatus").mockResolvedValue({
      enabled: false,
      default_provider: "gemini",
      idle_close_seconds: 300,
      max_concurrent_tabs: 1,
      redact_pii: false,
      chrome_installed: false,
      chrome_path: null,
      chrome_initialized: false,
      browser_open: false,
      active_tabs: 0,
      profile_path: "/tmp/profile",
      providers: {},
    });
    vi.spyOn(client, "connectSessionWebSocket").mockReturnValue(null);
    vi.spyOn(client, "connectGlobalEventsWebSocket").mockReturnValue(null);

    render(
      <MemoryRouter initialEntries={["/chat/s-20b"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    expect(await screen.findByText("1 file changed")).toBeInTheDocument();
    expect(screen.getByText("Worked for 2s")).toBeInTheDocument();
    expect(screen.getByText("1 File With Changes")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Undo Turn" })).not.toBeInTheDocument();

    // Open FileDiffDrawer via Review button
    await user.click(screen.getByRole("button", { name: "Review" }));
    await waitFor(() => {
      expect(diffSpy).toHaveBeenCalledWith("s-20b", "/tmp/ws/src/main.ts");
      expect(screen.getByRole("dialog", { name: /Diff viewer: src\/main\.ts/i })).toBeInTheDocument();
    });
    await user.click(screen.getByRole("button", { name: "Close diff viewer" }));

    // Keep all empties docked tray while keeping inline summary bar visible
    await user.click(screen.getByRole("button", { name: "Keep all" }));
    await waitFor(() => {
      expect(keepSpy).toHaveBeenCalledWith("s-20b", undefined);
      expect(screen.queryByText("1 File With Changes")).not.toBeInTheDocument();
      expect(screen.getByText("1 file changed")).toBeInTheDocument();
    });
  });
});
