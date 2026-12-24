import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { ModelProfileSummary, SessionResponse } from "@assistant-agent/ui";

import type { HostBootstrapPayload, HostToWebviewMessage, RpcMethod } from "../src/protocol";
import { AgentPanelApp } from "../webview/AgentPanelApp";
import type { AgentHostBridge } from "../webview/vscodeApi";

const MODEL: ModelProfileSummary = {
  name: "primary",
  model: "primary",
  temperature: 1,
  top_p: 1,
  top_k: 0,
  min_p: 0.01,
  repeat_penalty: 1,
  presence_penalty: 0,
  reasoning_effort: "medium",
  enable_thinking: null,
  display_name: "GPT-OSS",
  short_label: "GPT-OSS (20B)",
  supports_reasoning_effort: true,
  reasoning_efforts: ["low", "medium", "high"],
  supported_reasoning_efforts: ["low", "medium", "high"],
  default_reasoning_effort: "medium",
  thinking_mode: "effort",
  thinking_options: ["low", "medium", "high"],
  default_thinking: "medium",
};

describe("Task 20C — VSCodium IDE effort persistence, zero mic buttons, and live thinking parity", () => {
  it("renders 0 mic buttons, persists reasoning_effort via patchSession RPC, and streams thinking live before collapsing", async () => {
    const user = userEvent.setup();
    const listeners = new Set<(msg: HostToWebviewMessage) => void>();
    const calls: Array<{ method: RpcMethod; params: unknown }> = [];

    const session: SessionResponse = {
      id: "sess-20c-ide",
      title: "IDE Effort",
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
      reasoning_effort: "high",
      created_at: "2026-12-24T00:00:00Z",
      updated_at: "2026-12-24T00:00:00Z",
    };

    const bootstrap: HostBootstrapPayload = {
      socketPath: "/tmp/test.sock",
      workspaceFolder: "/home/user/repo",
      workspaceExists: true,
      workspaceBranch: "main",
      workspaceTrusted: true,
      workspaceWarning: null,
      lastSessionId: session.id,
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
      models: [MODEL],
      sessions: [session],
      codingPolicy: null,
      pendingApprovals: [],
      pendingChanges: [],
      activeRuns: [],
      connectors: [],
      slashCommands: [],
      availableSkills: [],
      webLlmStatus: null,
    };

    const bridge: AgentHostBridge = {
      rpc: vi.fn(async (method: RpcMethod, params: unknown) => {
        calls.push({ method, params });
        if (method === "bootstrap") return bootstrap as never;
        if (method === "patchSession") {
          const p = params as { sessionId: string; body: { reasoning_effort?: string } };
          return { ...session, reasoning_effort: p.body.reasoning_effort ?? session.reasoning_effort } as never;
        }
        if (method === "getMessages") return [] as never;
        if (method === "getSessionSubagents") return { session_id: session.id, batches: [] } as never;
        if (method === "getSessionRun") {
          return {
            active: false,
            run_id: null,
            session_id: session.id,
            resource_pool: null,
            status: "idle",
            started_at: null,
            finished_at: null,
            partial_content: "",
            partial_reasoning: "",
            tool_trace: [],
            events: [],
          } as never;
        }
        if (method === "listApprovals" || method === "getPendingChanges" || method === "listCheckpoints") {
          return [] as never;
        }
        return { ok: true } as never;
      }),
      notifyReady: vi.fn(),
      onHostMessage: (listener) => {
        listeners.add(listener);
        return () => listeners.delete(listener);
      },
    };

    const emitHost = (msg: HostToWebviewMessage) => {
      for (const l of listeners) l(msg);
    };

    render(<AgentPanelApp bridge={bridge} />);
    expect(await screen.findByRole("button", { name: "Active model selector" })).toHaveTextContent(
      "· High",
    );

    // Zero mic buttons in VSCodium IDE
    expect(screen.queryByRole("button", { name: /voice dictation/i })).not.toBeInTheDocument();
    expect(document.getElementById("console-mic-dictation-btn")).toBeNull();

    // Switch reasoning effort inside ModelPickerPopover
    await user.click(screen.getByRole("button", { name: "Active model selector" }));
    const group = screen.getByRole("radiogroup", { name: "Reasoning effort" });
    await user.click(within(group).getByRole("radio", { name: "Med" }));
    expect(calls).toContainEqual({
      method: "patchSession",
      params: { sessionId: session.id, body: { reasoning_effort: "medium" } },
    });
    expect(screen.getByRole("button", { name: "Active model selector" })).toHaveTextContent(
      "· Medium",
    );

    // Live reasoning_chunk streams visibly with single timer, then collapses on completion
    act(() => {
      emitHost({
        type: "ws_event",
        sessionId: session.id,
        event: { type: "turn_started", session_id: session.id, model_profile: "primary" },
      });
      emitHost({
        type: "ws_event",
        sessionId: session.id,
        event: {
          type: "run_heartbeat",
          session_id: session.id,
          run_id: "r1",
          phase: "thinking",
          detail: "",
          elapsed_ms: 75_000,
        },
      });
      emitHost({
        type: "ws_event",
        sessionId: session.id,
        event: { type: "reasoning_chunk", text: "Checking architecture.", step: 1 } as never,
      });
    });

    expect(screen.getByText("Checking architecture.")).toBeInTheDocument();
    expect(screen.queryByText(/\(\d+s\)\s*·/)).not.toBeInTheDocument();

    act(() => {
      emitHost({
        type: "ws_event",
        sessionId: session.id,
        event: {
          type: "assistant_message",
          session_id: session.id,
          message_id: "m1",
          content: "Done.",
          reasoning_content: "Checking architecture.",
        },
      });
    });

    expect(screen.queryByText("Checking architecture.")).not.toBeInTheDocument();
  });
});
