import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type {
  HostBootstrapPayload,
  HostToWebviewMessage,
  RpcMethod,
  RpcMethodMap,
} from "../src/protocol";
import { AgentPanelApp } from "../webview/AgentPanelApp";
import type { AgentHostBridge } from "../webview/vscodeApi";

function createMockBridge(
  handlers: Partial<{
    [M in RpcMethod]: (
      params: RpcMethodMap[M]["params"],
    ) => Promise<RpcMethodMap[M]["result"]> | RpcMethodMap[M]["result"];
  }>,
) {
  const calls: Array<{ method: RpcMethod; params: unknown }> = [];
  const listeners = new Set<(msg: HostToWebviewMessage) => void>();
  const defaultBootstrap: HostBootstrapPayload = {
    socketPath: "/tmp/test.sock",
    workspaceFolder: "/tmp/ws",
    workspaceExists: true,
    workspaceBranch: "main",
    workspaceTrusted: true,
    workspaceWarning: null,
    lastSessionId: "ide-20b",
    health: {
      status: "ok",
      daemon_host: "127.0.0.1",
      daemon_port: 8787,
      db_path: "runtime/test.db",
      llm_base_url: "http://127.0.0.1:8080/v1",
      llm_reachable: true,
      mcp_servers: { coding: 10 },
    },
    healthError: null,
    models: [],
    sessions: [
      {
        id: "ide-20b",
        title: "IDE Diff 20B",
        model_profile: "primary",
        last_model_id: "primary",
        last_model_available: true,
        mode: "solo",
        coding_mode: "code",
        permission_mode: "turbo",
        client_source: "ide",
        workspace_path: "/tmp/ws",
        workspace_exists: true,
        created_at: "2026-12-24T00:00:00Z",
        updated_at: "2026-12-24T00:00:00Z",
      },
    ],
    codingPolicy: {
      allowed_directories: [],
      protected_directories: [],
      block_git_hooks_write: true,
      allowed_commands: [],
      blocked_commands: [],
      sandbox_enabled: true,
      sandbox_network_enabled: false,
      default_coding_mode: "code",
    },
    pendingApprovals: [],
    pendingChanges: [],
    activeRuns: [],
    connectors: [],
    slashCommands: [],
    availableSkills: [],
    webLlmStatus: null,
  };

  const bridge: AgentHostBridge = {
    async rpc<M extends RpcMethod>(method: M, params: RpcMethodMap[M]["params"]) {
      calls.push({ method, params });
      const h = handlers[method];
      if (h) {
        return (await h(params)) as RpcMethodMap[M]["result"];
      }
      switch (method) {
        case "bootstrap":
          return defaultBootstrap as RpcMethodMap[M]["result"];
        case "getMessages":
          return [
            {
              id: "m1",
              session_id: "ide-20b",
              role: "user",
              content: "Create utils.ts",
              reasoning_content: null,
              tool_calls_json: null,
              created_at: "2026-12-24T00:00:01Z",
            },
            {
              id: "m2",
              session_id: "ide-20b",
              role: "assistant",
              content: "Done.",
              reasoning_content: null,
              tool_calls_json: null,
              duration_ms: 4200,
              created_at: "2026-12-24T00:00:05Z",
            },
          ] as RpcMethodMap[M]["result"];
        case "getSessionSubagents":
          return { session_id: "ide-20b", batches: [] } as RpcMethodMap[M]["result"];
        case "listCheckpoints":
          return [] as RpcMethodMap[M]["result"];
        case "getPendingChanges":
          return [] as RpcMethodMap[M]["result"];
        case "listApprovals":
          return [] as RpcMethodMap[M]["result"];
        case "getSessionRun":
          return { active: false } as RpcMethodMap[M]["result"];
        default:
          return { ok: true } as RpcMethodMap[M]["result"];
      }
    },
    onHostMessage(cb) {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    notifyReady() {},
  };
  return { bridge, calls };
}

describe("Phase 20B VSCodium — Two-Part Diff Tray & Native Diff", () => {
  it("hydrates persisted tray, opens native openChangeDiff on Review, and clears on Keep all", async () => {
    const user = userEvent.setup();
    const summary = {
      id: "sum-ide",
      session_id: "ide-20b",
      message_id: "m2",
      turn_id: "t1",
      total_files: 1,
      total_additions: 8,
      total_deletions: 0,
      files: [
        {
          path: "/tmp/ws/src/utils.ts",
          rel_path: "src/utils.ts",
          status: "created" as const,
          additions: 8,
          deletions: 0,
          diff_preview: "@@ -0,0 +1,8 @@\n+export const ok = true;",
        },
      ],
      created_at: 1700000000,
      expires_at: 1702592000,
    };
    let unreviewed = [
      {
        session_id: "ide-20b",
        path: "/tmp/ws/src/utils.ts",
        canonical_path: "/tmp/ws/src/utils.ts",
        rel_path: "src/utils.ts",
        status: "created" as const,
        existed_before: false,
        sha256_before: null,
        additions: 8,
        deletions: 0,
        first_turn_id: "t1",
        last_turn_id: "t1",
        updated_at: 1700000000,
      },
    ];

    const { bridge, calls } = createMockBridge({
      getSessionChanges: () => ({
        session_id: "ide-20b",
        unreviewed_files: unreviewed,
        staged_changes: [],
        turn_summaries: [summary],
      }),
      keepChanges: () => {
        unreviewed = [];
        return {
          ok: true,
          action: "keep",
          affected_paths: ["/tmp/ws/src/utils.ts"],
          restored_paths: [],
          removed_paths: [],
          remaining_count: 0,
        };
      },
    });

    render(<AgentPanelApp bridge={bridge} />);

    expect(await screen.findByText("1 file changed")).toBeInTheDocument();
    expect(screen.getByText("Worked for 4s")).toBeInTheDocument();
    expect(screen.getByText("1 File With Changes")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Undo Turn" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Review" }));
    await waitFor(() => {
      expect(calls).toContainEqual({
        method: "openChangeDiff",
        params: { sessionId: "ide-20b", path: "/tmp/ws/src/utils.ts" },
      });
    });

    await user.click(screen.getByRole("button", { name: "Keep all" }));
    await waitFor(() => {
      expect(calls).toContainEqual({
        method: "keepChanges",
        params: { sessionId: "ide-20b", paths: undefined },
      });
      expect(screen.queryByText("1 File With Changes")).not.toBeInTheDocument();
      expect(screen.getByText("1 file changed")).toBeInTheDocument();
    });
  });
});
