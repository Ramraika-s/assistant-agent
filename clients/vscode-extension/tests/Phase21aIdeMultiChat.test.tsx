import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { ActiveRunResponse, ModelProfileSummary, SessionResponse } from "@assistant-agent/ui";

import type {
  HostBootstrapPayload,
  HostToWebviewMessage,
  RpcMethod,
} from "../src/protocol";
import { AgentPanelApp } from "../webview/AgentPanelApp";
import type { AgentHostBridge, RpcClientError } from "../webview/vscodeApi";

const MODELS: ModelProfileSummary[] = [
  {
    name: "primary",
    model: "primary",
    temperature: 0.7,
    top_p: 0.9,
    top_k: 40,
    min_p: 0.05,
    repeat_penalty: 1,
    presence_penalty: 0,
    reasoning_effort: "medium",
    enable_thinking: null,
    display_name: "Primary",
    short_label: "Primary",
    supports_vision: false,
    supports_tools: true,
    is_cloud: false,
    resource_pool: "local_gpu",
  },
  {
    name: "cloud:nim:test",
    model: "cloud:nim:test",
    temperature: 0.7,
    top_p: 1,
    top_k: 0,
    min_p: 0,
    repeat_penalty: 1,
    presence_penalty: 0,
    reasoning_effort: null,
    enable_thinking: null,
    display_name: "Cloud Test",
    short_label: "Cloud Test",
    supports_vision: false,
    supports_tools: true,
    is_cloud: true,
    pool: "free",
    resource_pool: "cloud:nim",
  },
];

describe("Phase 21A — VSCodium IDE Multi-Chat Concurrency", () => {
  it("leaves active cloud run intact on new chat/switch, shows pulse dot in Recent Chats, shows non-blocking same-workspace warning, and preserves draft on local_lane_busy", async () => {
    const user = userEvent.setup();
    const listeners = new Set<(msg: HostToWebviewMessage) => void>();
    const cancelCalls: string[] = [];

    const sessions: SessionResponse[] = [
      {
        id: "s-cloud-a",
        title: "Cloud Alpha",
        model_profile: "cloud:nim:test",
        last_model_id: "cloud:nim:test",
        last_model_available: true,
        mode: "solo",
        coding_mode: "code",
        client_source: "ide",
        workspace_path: "/home/user/repo",
        workspace_exists: true,
        workspace_trusted: true,
        permission_mode: "request_review",
        auto_apply_edits: false,
        created_at: "2026-12-24T00:00:00Z",
        updated_at: "2026-12-24T00:00:00Z",
      },
      {
        id: "s-local-b",
        title: "Local Beta",
        model_profile: "primary",
        last_model_id: "primary",
        last_model_available: true,
        mode: "solo",
        coding_mode: "code",
        client_source: "ide",
        workspace_path: "/home/user/repo",
        workspace_exists: true,
        workspace_trusted: true,
        permission_mode: "request_review",
        auto_apply_edits: false,
        created_at: "2026-12-24T00:01:00Z",
        updated_at: "2026-12-24T00:01:00Z",
      },
    ];

    const activeRuns: ActiveRunResponse[] = [
      {
        run_id: "r-cloud-a",
        session_id: "s-cloud-a",
        session_title: "Cloud Alpha",
        resource_pool: "cloud:nim",
        lane: "cloud",
        workspace_path: "/home/user/repo",
        status: "running",
        started_at: "2026-12-24T00:02:00Z",
        partial_content: "",
        partial_reasoning: "",
        tool_trace: [],
      },
    ];

    const bootstrap: HostBootstrapPayload = {
      socketPath: "/tmp/test.sock",
      workspaceFolder: "/home/user/repo",
      workspaceExists: true,
      workspaceBranch: "main",
      workspaceTrusted: true,
      workspaceWarning: null,
      lastSessionId: "s-cloud-a",
      health: {
        status: "ok",
        daemon_host: "127.0.0.1",
        daemon_port: 8787,
        db_path: "runtime/test.db",
        llm_base_url: "http://127.0.0.1:8080/v1",
        llm_reachable: true,
        mcp_servers: {},
      },
      healthError: null,
      models: MODELS,
      sessions,
      codingPolicy: {
        allowed_directories: ["/home/user/repo"],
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
      activeRuns,
      connectors: [],
      slashCommands: [],
      availableSkills: [],
      webLlmStatus: null,
    };

    const bridge: AgentHostBridge = {
      rpc: vi.fn(async (method: RpcMethod, params: unknown) => {
        if (method === "bootstrap") return bootstrap as never;
        if (method === "listSessions") return sessions as never;
        if (method === "getMessages") return [] as never;
        if (method === "getSessionSubagents") {
          return { session_id: "s-cloud-a", batches: [] } as never;
        }
        if (method === "getSessionChanges") {
          return {
            session_id: "s-cloud-a",
            unreviewed_files: [],
            staged_changes: [],
            turn_summaries: [],
          } as never;
        }
        if (method === "getSessionRun") {
          const sid = (params as { sessionId?: string }).sessionId ?? "";
          const found = activeRuns.find((r) => r.session_id === sid);
          return (
            found
              ? { ...found, active: true, finished_at: null, events: [] }
              : { active: false, session_id: sid, status: "idle", partial_content: "", partial_reasoning: "", tool_trace: [], events: [] }
          ) as never;
        }
        if (method === "cancelRun") {
          cancelCalls.push((params as { sessionId?: string }).sessionId ?? "");
          return { ok: true, stopped: true, status: "stopped" } as never;
        }
        if (method === "sendMessage") {
          const err = new Error(
            "A local model run is already active in 'Local Owner'. Please wait for it to finish before starting another local run, or switch this chat to a cloud model.",
          ) as RpcClientError;
          err.status = 409;
          err.code = "local_lane_busy";
          err.active_session_id = "s-local-owner";
          err.active_session_title = "Local Owner";
          err.active_run_id = "r-local-owner";
          err.resource_pool = "local_gpu";
          throw err;
        }
        return { ok: true } as never;
      }),
      notifyReady: vi.fn(),
      onHostMessage: (listener) => {
        listeners.add(listener);
        return () => {
          listeners.delete(listener);
        };
      },
    };

    render(<AgentPanelApp bridge={bridge} />);
    await screen.findByText("Cloud Alpha");

    // Trigger New Chat via extension host command -> must NOT cancel active cloud run
    await act(async () => {
      for (const l of listeners) {
        l({ type: "new_chat_command" });
      }
    });
    expect(cancelCalls).toEqual([]);

    // Same-workspace warning appears in new draft referencing the same repo
    expect(
      await screen.findByText(/Another chat \(‘Cloud Alpha’\) is actively working in this workspace/i),
    ).toBeInTheDocument();

    // Open Recent Chats popover -> pulse dot appears next to Cloud Alpha
    await user.click(screen.getByRole("button", { name: "New Chat" }));
    expect(await screen.findByRole("status", { name: "Running" })).toBeInTheDocument();

    // Switch to Local Beta -> still no cancelRun, same-workspace warning visible & Send enabled
    await user.click(screen.getByRole("option", { name: /Local Beta/i }));
    expect(cancelCalls).toEqual([]);
    expect(
      await screen.findByText(/Another chat \(‘Cloud Alpha’\) is actively working in this workspace/i),
    ).toBeInTheDocument();

    // Sending on Local Beta hits local_lane_busy -> preserves draft & displays busy banner
    const input = screen.getByLabelText("Message") as HTMLTextAreaElement;
    await user.type(input, "Keep my IDE draft{Enter}");

    expect(
      await screen.findByText(/A local model run is already active in ‘Local Owner’/i),
    ).toBeInTheDocument();
    expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe(
      "Keep my IDE draft",
    );

    // run_finished auto-dismisses the local_lane_busy banner
    await act(async () => {
      for (const l of listeners) {
        l({
          type: "ws_event",
          sessionId: null,
          event: {
            type: "run_finished",
            session_id: "s-local-owner",
            run_id: "r-local-owner",
            lane: "local",
            status: "completed",
          },
        });
      }
    });
    await waitFor(() => {
      expect(
        screen.queryByText(/A local model run is already active in ‘Local Owner’/i),
      ).not.toBeInTheDocument();
    });
  });
});
