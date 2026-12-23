import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { ModelProfileSummary, SessionResponse } from "@assistant-agent/ui";

import type {
  HostBootstrapPayload,
  HostToWebviewMessage,
  RpcMethod,
  RpcMethodMap,
} from "../src/protocol";
import { AgentPanelApp } from "../webview/AgentPanelApp";
import type { AgentHostBridge } from "../webview/vscodeApi";

const MOCK_MODEL: ModelProfileSummary = {
  name: "primary",
  model: "primary",
  temperature: 0.2,
  top_p: 0.9,
  top_k: 40,
  min_p: 0.05,
  repeat_penalty: 1.0,
  presence_penalty: 0.0,
  reasoning_effort: "medium",
  enable_thinking: null,
  display_name: "Primary",
  short_label: "Primary",
  supports_vision: false,
  supports_tools: true,
};

function createMockBridge(
  bootstrap: Partial<HostBootstrapPayload> = {},
  overrides: Partial<{
    [M in RpcMethod]: (
      params: RpcMethodMap[M]["params"],
    ) => Promise<RpcMethodMap[M]["result"]> | RpcMethodMap[M]["result"];
  }> = {},
) {
  const listeners = new Set<(msg: HostToWebviewMessage) => void>();
  const calls: Array<{ method: RpcMethod; params: unknown }> = [];

  const defaultBootstrap: HostBootstrapPayload = {
    socketPath: "/tmp/test.sock",
    workspaceFolder: "/home/user/Desktop/calculator",
    workspaceExists: true,
    workspaceBranch: "main",
    workspaceTrusted: true,
    workspaceWarning: null,
    lastSessionId: null,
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
    models: [MOCK_MODEL],
    sessions: [],
    codingPolicy: {
      allowed_directories: ["/home/user/Desktop/calculator"],
      protected_directories: [],
      block_git_hooks_write: true,
      allowed_commands: [],
      blocked_commands: [],
      sandbox_enabled: true,
      sandbox_network_enabled: false,
      default_coding_mode: "ask",
    },
    pendingApprovals: [],
    pendingChanges: [],
    activeRuns: [],
    connectors: [],
    slashCommands: [],
    availableSkills: [],
    webLlmStatus: null,
    ...bootstrap,
  };

  const bridge: AgentHostBridge = {
    rpc: vi.fn(async (method: RpcMethod, params: unknown) => {
      calls.push({ method, params });
      const custom = overrides[method] as
        | ((p: unknown) => Promise<unknown> | unknown)
        | undefined;
      if (custom) {
        return (await custom(params)) as never;
      }
      switch (method) {
        case "bootstrap":
          return defaultBootstrap as never;
        case "listSessions":
          return defaultBootstrap.sessions as never;
        case "getMessages":
        case "listApprovals":
        case "getPendingChanges":
        case "listCheckpoints":
          return [] as never;
        case "getSessionSubagents":
          return { session_id: "s1", batches: [] } as never;
        case "getSessionRun":
          return {
            active: false,
            run_id: null,
            session_id: "s1",
            resource_pool: null,
            status: "idle",
            started_at: null,
            finished_at: null,
            partial_content: "",
            partial_reasoning: "",
            tool_trace: [],
            events: [],
          } as never;
        case "createSession": {
          const p = params as RpcMethodMap["createSession"]["params"];
          return {
            id: "sess-ide-new",
            title: p.title,
            model_profile: "primary",
            last_model_id: "primary",
            last_model_available: true,
            mode: p.mode ?? "solo",
            coding_mode: p.coding_mode ?? "code",
            client_source: "ide",
            workspace_path: p.workspace_path ?? null,
            workspace_exists: p.workspace_path ? true : null,
            workspace_trusted: p.workspace_trusted ?? true,
            created_at: "2026-12-23T00:00:00Z",
            updated_at: "2026-12-23T00:00:00Z",
          } as never;
        }
        case "patchSession": {
          const p = params as RpcMethodMap["patchSession"]["params"];
          return {
            id: p.sessionId,
            title: "IDE Chat",
            model_profile: "primary",
            coding_mode: p.body.coding_mode ?? "ask",
            workspace_path:
              "workspace_path" in p.body ? p.body.workspace_path : defaultBootstrap.workspaceFolder,
            workspace_exists: p.body.workspace_path === null ? null : true,
            created_at: "2026-12-23T00:00:00Z",
            updated_at: "2026-12-23T00:00:00Z",
          } as never;
        }
        case "sendMessage":
          return {
            session_id: "sess-ide-new",
            status: "completed",
            assistant_message: {
              id: "m1",
              session_id: "sess-ide-new",
              role: "assistant",
              content: "ok",
              reasoning_content: null,
              tool_calls_json: null,
              created_at: "2026-12-23T00:00:01Z",
            },
            tool_events: [],
            pending_approvals: [],
          } as never;
        case "openFolder":
          return { ok: true } as never;
        case "recreateWorkspaceFolder": {
          const p = params as { path: string };
          return { ok: true, path: p.path, branch: null } as never;
        }
        default:
          return { ok: true } as never;
      }
    }),
    onHostMessage(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    notifyReady: vi.fn(),
  };

  return {
    bridge,
    calls,
    emit(msg: HostToWebviewMessage) {
      for (const listener of listeners) {
        listener(msg);
      }
    },
  };
}

describe("Task 19C — VSCodium IDE polish, missing-workspace recovery & live session sync", () => {
  it("removes duplicate + button from webview header and defaults valid IDE workspace to Code mode", async () => {
    const user = userEvent.setup();
    const { bridge, calls } = createMockBridge({
      workspaceFolder: "/home/user/Desktop/calculator",
      workspaceExists: true,
      workspaceTrusted: true,
    });

    render(<AgentPanelApp bridge={bridge} />);
    await screen.findByText("Where should we pick up?");

    // Zero duplicate '+' buttons in webview header (only native view-title '+' remains).
    expect(screen.queryByRole("button", { name: "New agent chat" })).not.toBeInTheDocument();

    // Valid trusted workspace defaults to Code mode even if daemon global default is ask.
    expect(screen.getByRole("button", { name: "Coding mode: Code" })).toBeInTheDocument();

    await user.type(screen.getByLabelText("Message"), "Build helper{Enter}");
    await waitFor(() => {
      const createCall = calls.find((c) => c.method === "createSession");
      expect(createCall).toBeDefined();
      expect((createCall!.params as Record<string, unknown>).coding_mode).toBe("code");
    });
  });

  it("handles missing workspace with (missing) pill, 3-action recovery banner, Ask fallback, and no ghost chip", async () => {
    const user = userEvent.setup();
    const missingPath = "/home/user/Desktop/deleted-calc";
    const { bridge, calls } = createMockBridge({
      workspaceFolder: missingPath,
      workspaceExists: false,
      workspaceTrusted: true,
    });

    render(<AgentPanelApp bridge={bridge} />);

    // Pill displays '{name} (missing)' and composer does NOT auto-attach the missing folder shelf.
    expect(await screen.findByRole("button", { name: "deleted-calc (missing)" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Active workspace")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Coding mode: Ask" })).toBeInTheDocument();

    // Recovery banner offers all 3 actions.
    const banner = screen.getByRole("region", { name: "Missing workspace folder" });
    expect(banner).toHaveTextContent(missingPath);
    expect(screen.getByRole("button", { name: "Open Folder…" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Recreate Folder" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Detach Workspace" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Open Folder…" }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "openFolder")).toBe(true);
    });

    await user.click(screen.getByRole("button", { name: "Recreate Folder" }));
    await waitFor(() => {
      expect(calls).toContainEqual({
        method: "recreateWorkspaceFolder",
        params: { path: missingPath },
      });
    });
    expect(screen.queryByRole("region", { name: "Missing workspace folder" })).not.toBeInTheDocument();
  });

  it("surfaces actionable rejection when Recreate Folder is outside $HOME", async () => {
    const user = userEvent.setup();
    const outsidePath = "/tmp/outside-home-dir";
    const { bridge } = createMockBridge(
      {
        workspaceFolder: outsidePath,
        workspaceExists: false,
        workspaceTrusted: true,
      },
      {
        recreateWorkspaceFolder: () => {
          throw new Error(`Refusing to recreate '${outsidePath}': path must be strictly inside /home/user.`);
        },
      },
    );

    render(<AgentPanelApp bridge={bridge} />);
    await user.click(await screen.findByRole("button", { name: "Recreate Folder" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("path must be strictly inside /home/user");
    expect(screen.getByRole("region", { name: "Missing workspace folder" })).toBeInTheDocument();
  });

  it("refreshes Recent Chats on open, removes deleted sessions live, and handles 404 gracefully", async () => {
    const user = userEvent.setup();
    const s1: SessionResponse = {
      id: "sess-live-1",
      title: "First Chat",
      model_profile: "primary",
      last_model_id: "primary",
      last_model_available: true,
      mode: "solo",
      coding_mode: "ask",
      client_source: "web",
      created_at: "2026-12-23T00:00:00Z",
      updated_at: "2026-12-23T00:00:00Z",
    };
    const s2: SessionResponse = {
      ...s1,
      id: "sess-ghost-404",
      title: "Already Deleted Chat",
    };

    const { bridge, calls, emit } = createMockBridge(
      { sessions: [s1, s2] },
      {
        getMessages: (params) => {
          if (params.sessionId === "sess-ghost-404") {
            const err = new Error("Not found") as Error & { status: number };
            err.status = 404;
            throw err;
          }
          return [];
        },
      },
    );

    render(<AgentPanelApp bridge={bridge} />);
    await screen.findByText("Where should we pick up?");

    // Opening Recent Chats triggers a live listSessions refresh.
    await user.click(screen.getByRole("button", { name: "New Chat" }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "listSessions")).toBe(true);
    });
    expect(await screen.findByRole("option", { name: /First Chat/i })).toBeInTheDocument();

    // Global WS session_deleted immediately removes s1 from the list.
    act(() => {
      emit({
        type: "ws_event",
        sessionId: null,
        event: { type: "session_deleted", session_id: "sess-live-1" },
      });
    });
    await waitFor(() => {
      expect(screen.queryByRole("option", { name: /First Chat/i })).not.toBeInTheDocument();
    });

    // Clicking a stale 404 session prunes it and shows a subtle notice.
    await user.click(screen.getByRole("option", { name: /Already Deleted Chat/i }));
    expect(await screen.findByText("That chat was already deleted")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New Chat" })).toBeInTheDocument();
  });
});
