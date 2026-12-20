import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type {
  ApprovalResponse,
  CodingStagedChange,
  ModelProfileSummary,
  SessionResponse,
} from "@assistant-agent/ui";

import type {
  HostBootstrapPayload,
  HostToWebviewMessage,
  RpcMethod,
  RpcMethodMap,
} from "../src/protocol";
import { AgentPanelApp } from "../webview/AgentPanelApp";
import type { AgentHostBridge } from "../webview/vscodeApi";

const MOCK_MODELS: ModelProfileSummary[] = [
  {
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
    display_name: "GPT-OSS",
    short_label: "GPT-OSS (20B)",
    parameter_size: "20B",
    supports_reasoning_effort: true,
    reasoning_efforts: ["low", "medium", "high"],
    default_reasoning_effort: "medium",
    thinking_mode: "effort",
    thinking_options: ["low", "medium", "high"],
    default_thinking: "medium",
    context_window: 32768,
    supports_vision: false,
    hidden_in_selector: false,
    is_cloud: false,
  },
];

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
    models: MOCK_MODELS,
    sessions: [],
    codingPolicy: {
      allowed_directories: [],
      protected_directories: [],
      block_git_hooks_write: true,
      allowed_commands: [],
      blocked_commands: [],
      sandbox_enabled: true,
      sandbox_network_enabled: false,
      default_coding_mode: "plan",
      active_workspace: "/other/ws",
    },
    pendingApprovals: [],
    pendingChanges: [],
    activeRuns: [],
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
        case "getSessionSubagents":
          return { session_id: "s1", batches: [] } as never;
        case "listApprovals":
          return [] as never;
        case "getPendingChanges":
          return [] as never;
        case "listCheckpoints":
          return [] as never;
        case "subscribeSession":
        case "openStagedDiff":
          return { ok: true } as never;
        case "createSession":
          return {
            id: "sess-ide-1",
            title: (params as { title: string }).title,
            model_profile: "primary",
            last_model_id: "primary",
            last_model_available: true,
            mode: "solo",
            coding_mode: "plan",
            client_source: "ide",
            created_at: "2026-12-20T00:00:00Z",
            updated_at: "2026-12-20T00:00:00Z",
          } as never;
        case "sendMessage":
          return {
            session_id: "sess-ide-1",
            status: "completed",
            assistant_message: {
              id: "msg-a1",
              session_id: "sess-ide-1",
              role: "assistant",
              content: "Done.",
              model_profile: "primary",
              created_at: "2026-12-20T00:00:01Z",
            },
            tool_events: [],
            pending_approvals: [],
            tool_trace: [],
          } as never;
        case "patchCodingPolicy":
          return {
            ...defaultBootstrap.codingPolicy!,
            ...(params as { body: object }).body,
          } as never;
        case "resolveApproval":
          return {
            approval: { id: "ap-1", status: "approved" },
            pending_approvals: [],
            tool_trace: [],
            status: "completed",
          } as never;
        default:
          return {} as never;
      }
    }),
    notifyReady: vi.fn(),
    onHostMessage: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };

  const emit = (msg: HostToWebviewMessage) => {
    for (const listener of listeners) {
      listener(msg);
    }
  };

  return { bridge, calls, emit };
}

describe("AgentPanelApp Webview bridge & UI", () => {
  it("renders minimal welcome hero, syncs workspace, injects sendSelection chip, and creates chats with client_source='ide'", async () => {
    const user = userEvent.setup();
    const { bridge, calls, emit } = createMockBridge();

    render(<AgentPanelApp bridge={bridge} />);

    expect(await screen.findByText("Where should we pick up?")).toBeInTheDocument();
    expect(bridge.notifyReady).toHaveBeenCalledTimes(1);

    // One-click workspace sync chip calls patchCodingPolicy.
    await user.click(screen.getByRole("button", { name: "repo" }));
    await waitFor(() => {
      expect(calls).toContainEqual({
        method: "patchCodingPolicy",
        params: { body: { active_workspace: "/home/user/repo" } },
      });
    });

    // Editor selection command injects a context chip straight into composer.
    emit({
      type: "selection_context",
      selection: {
        id: "sel-1",
        filePath: "/home/user/repo/src/app.ts",
        displayPath: "src/app.ts",
        startLine: 10,
        endLine: 15,
        languageId: "ts",
        text: "const x = 42;",
      },
    });
    expect(await screen.findByText("@src/app.ts:L10-L15")).toBeInTheDocument();

    const textarea = screen.getByRole("textbox");
    await user.type(textarea, "Explain this");
    await user.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => {
      const createCall = calls.find((c) => c.method === "createSession");
      expect(createCall).toBeDefined();
      expect((createCall!.params as Record<string, unknown>).client_source).toBe("ide");
      expect((createCall!.params as Record<string, unknown>).cwd).toBe("/home/user/repo");

      const sendCall = calls.find((c) => c.method === "sendMessage");
      expect(sendCall).toBeDefined();
      const sentContent = ((sendCall!.params as { body: { content: string } }).body.content);
      expect(sentContent).toContain("src/app.ts:L10-L15");
      expect(sentContent).toContain("const x = 42;");
      expect(sentContent).toContain("Explain this");
    });
  });

  it("restores saved last_model_id and blocks send when last_model_available is false", async () => {
    const user = userEvent.setup();
    const unavailableSession: SessionResponse = {
      id: "sess-cloud-missing",
      title: "Old Cloud Chat",
      model_profile: "primary",
      last_model_id: "cloud:openrouter:retired-model",
      last_model_available: false,
      mode: "solo",
      coding_mode: "plan",
      client_source: "ide",
      created_at: "2026-12-20T00:00:00Z",
      updated_at: "2026-12-20T00:00:00Z",
    };

    const { bridge } = createMockBridge({ sessions: [unavailableSession] });
    render(<AgentPanelApp bridge={bridge} />);

    await screen.findByText("Where should we pick up?");
    await user.click(screen.getByRole("button", { name: /new chat/i }));
    await user.click(await screen.findByRole("option", { name: /old cloud chat/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("cloud:openrouter:retired-model");
    expect(screen.getByRole("button", { name: /active model selector/i })).toHaveTextContent(
      "cloud:openrouter:retired-model",
    );
    expect(screen.getByRole("button", { name: /send/i })).toBeDisabled();
  });

  it("forwards 4-choice coding approval and native View Diff RPC", async () => {
    const user = userEvent.setup();
    const approval: ApprovalResponse = {
      id: "ap-coding-1",
      audit_id: "aud-1",
      session_id: null,
      tool_name: "coding.run_command",
      arguments_json: '{"command":"cargo check"}',
      policy_tier: "tier_1_local_write",
      dry_run_preview: "$ cargo check",
      status: "pending",
      created_at: "2026-12-20T00:00:00Z",
      resolved_at: null,
      payload_preview: {
        kind: "coding_command",
        command: "cargo check",
        choices: ["allow_once", "always_allow", "deny_once", "block"],
      },
    };
    const change: CodingStagedChange = {
      change_id: "chg-1",
      run_id: "run-1",
      session_id: null,
      path: "/home/user/repo/src/main.rs",
      operation: "edit",
      existed_before: true,
      sha256_before: "aaa",
      sha256_after: "bbb",
      unified_diff: "@@ -1,1 +1,1 @@\n-fn a(){}\n+fn b(){}",
      created_at: "2026-12-20T00:00:00Z",
    };

    const { bridge, calls } = createMockBridge({
      pendingApprovals: [approval],
      pendingChanges: [change],
    });
    render(<AgentPanelApp bridge={bridge} />);

    await user.click(await screen.findByRole("button", { name: "View Diff" }));
    await waitFor(() => {
      expect(calls).toContainEqual({
        method: "openStagedDiff",
        params: { change },
      });
    });

    await user.click(await screen.findByRole("button", { name: "Always Allow" }));
    await waitFor(() => {
      const resolveCall = calls.find((c) => c.method === "resolveApproval");
      expect(resolveCall).toBeDefined();
      expect((resolveCall!.params as Record<string, unknown>).approvalId).toBe("ap-coding-1");
      expect((resolveCall!.params as Record<string, unknown>).decision).toBe("always_allow");
    });
  });
});
