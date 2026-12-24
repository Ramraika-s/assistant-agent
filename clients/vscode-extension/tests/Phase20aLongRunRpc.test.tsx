import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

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
    workspaceFolder: "/home/user/repo",
    workspaceExists: true,
    workspaceBranch: "main",
    workspaceTrusted: true,
    workspaceWarning: null,
    lastSessionId: "sess-1",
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
    sessions: [
      {
        id: "sess-1",
        title: "Long Build",
        model_profile: "primary",
        last_model_id: "primary",
        last_model_available: true,
        mode: "orchestrator",
        coding_mode: "code",
        client_source: "ide",
        workspace_path: "/home/user/repo",
        workspace_exists: true,
        workspace_trusted: true,
        permission_mode: "turbo",
        auto_apply_edits: true,
        created_at: "2026-12-24T00:00:00Z",
        updated_at: "2026-12-24T00:00:00Z",
      } satisfies SessionResponse,
    ],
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
        case "getMessages":
          return [] as never;
        case "getSessionRun":
          return {
            active: false,
            run_id: null,
            session_id: "sess-1",
            resource_pool: null,
            status: "idle",
            started_at: null,
            finished_at: null,
            partial_content: "",
            partial_reasoning: "",
            tool_trace: [],
            events: [],
          } as never;
        case "getSessionSubagents":
          return { session_id: "sess-1", batches: [] } as never;
        case "listApprovals":
          return [] as never;
        case "getPendingChanges":
          return [] as never;
        case "listCheckpoints":
          return [] as never;
        case "subscribeSession":
        case "reportStatus":
        case "setActiveSessionMemory":
          return { ok: true } as never;
        case "sendMessage":
          return {
            session_id: "sess-1",
            status: "running",
            run_id: "run-long-1",
            assistant_message: null,
            tool_events: [],
            pending_approvals: [],
            tool_trace: [],
          } as never;
        case "cancelRun":
          return {
            ok: true,
            session_id: "sess-1",
            stopped: true,
            status: "stopped",
            run_id: "run-long-1",
          } as never;
        default:
          return {} as never;
      }
    }),
    notifyReady: vi.fn(),
    onHostMessage: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };

  const emitHost = (msg: HostToWebviewMessage) => {
    for (const listener of listeners) {
      listener(msg);
    }
  };

  return { bridge, calls, emitHost };
}

afterEach(() => {
  vi.useRealTimers();
});

describe("Task 20A — VSCodium fire-and-stream RPC, heartbeats, reconnect, and Soft Stop", () => {
  it("streams past 130s with zero RPC timeout and shows reconnect banner without [Stopped by user]", async () => {
    vi.useFakeTimers();
    const { bridge, emitHost } = createMockBridge();

    render(<AgentPanelApp bridge={bridge} />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    const textarea = screen.getByLabelText("Message") as HTMLTextAreaElement;
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(
        HTMLTextAreaElement.prototype,
        "value",
      )?.set;
      setter?.call(textarea, "Build the full-stack app");
      textarea.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const sendBtn = screen.getByRole("button", { name: /send message/i });
    await act(async () => {
      sendBtn.click();
      await Promise.resolve();
    });

    // Advance 135 seconds across heartbeats and transient WS reconnect.
    await act(async () => {
      emitHost({
        type: "ws_event",
        sessionId: "sess-1",
        event: {
          type: "run_heartbeat",
          session_id: "sess-1",
          run_id: "run-long-1",
          phase: "running_command",
          detail: "coding.code_run: npm test",
          elapsed_ms: 15_000,
        },
      });
      vi.advanceTimersByTime(135_000);
      await Promise.resolve();
    });

    expect(screen.queryByText(/RPC timeout/i)).not.toBeInTheDocument();
    expect(screen.getAllByText(/Running command/i).length).toBeGreaterThanOrEqual(1);

    await act(async () => {
      emitHost({ type: "ws_status", sessionId: "sess-1", state: "reconnecting", attempt: 1 });
    });
    expect(screen.getByText(/Connection interrupted — Reconnecting/i)).toBeInTheDocument();
    expect(screen.queryByText(/\[Stopped by user\]/i)).not.toBeInTheDocument();

    await act(async () => {
      emitHost({ type: "ws_status", sessionId: "sess-1", state: "connected" });
      emitHost({
        type: "ws_event",
        sessionId: "sess-1",
        event: {
          type: "assistant_message",
          session_id: "sess-1",
          message_id: "m-final",
          content: "Build complete!",
          reasoning_content: null,
        },
      });
      await Promise.resolve();
    });

    expect(screen.queryByText(/Connection interrupted — Reconnecting/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/RPC timeout/i)).not.toBeInTheDocument();
  });

  it("doom-loop Soft Stop clears and focuses empty composer with hint and routes follow-up to main session", async () => {
    const user = userEvent.setup();
    const { bridge, calls, emitHost } = createMockBridge();

    render(<AgentPanelApp bridge={bridge} />);
    const textarea = (await screen.findByLabelText("Message")) as HTMLTextAreaElement;

    act(() => {
      emitHost({
        type: "ws_event",
        sessionId: "sess-1",
        event: {
          type: "turn_started",
          session_id: "sess-1",
          model_profile: "primary",
        },
      });
    });

    act(() => {
      emitHost({
        type: "ws_event",
        sessionId: "sess-1",
        event: {
          type: "run_paused",
          session_id: "sess-1",
          reason: "doom_loop",
          message: "Paused due to repeated failing call.",
        },
      });
    });

    expect(await screen.findByText(/Paused — send a message to guide the main agent/i)).toBeInTheDocument();
    expect(textarea.value).toBe("");
    expect(textarea).toBeEnabled();
    expect(document.activeElement).toBe(textarea);

    await user.type(textarea, "Try another approach{Enter}");
    const sendCall = calls.find((c) => c.method === "sendMessage");
    expect(sendCall).toBeDefined();
    expect((sendCall?.params as { sessionId: string; body: { mode: string } }).sessionId).toBe(
      "sess-1",
    );
    expect((sendCall?.params as { sessionId: string; body: { mode: string } }).body.mode).toBe(
      "orchestrator",
    );
  });
});
