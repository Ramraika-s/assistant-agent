import * as fs from "node:fs";
import * as path from "node:path";
import { act, render, screen, waitFor } from "@testing-library/react";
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

    // One-click workspace sync chip ensures allowed_directories includes workspaceFolder (no active_workspace).
    await user.click(screen.getByRole("button", { name: "repo" }));
    await waitFor(() => {
      expect(calls).toContainEqual({
        method: "patchCodingPolicy",
        params: { body: { allowed_directories: ["/home/user/repo"] } },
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
      const sentBody = (sendCall!.params as { body: Record<string, unknown> }).body;
      // BUG-01: never send coding_mode on POST /sessions/{id}/chat.
      expect(sentBody).not.toHaveProperty("coding_mode");
      const sentContent = sentBody.content as string;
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

    await user.click(await screen.findByText("main.rs"));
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

  it("shows Restricted Mode banner and locks Code mode & auto-apply when untrusted", async () => {
    const user = userEvent.setup();
    const { bridge, calls } = createMockBridge({
      workspaceTrusted: false,
      codingPolicy: {
        allowed_directories: [],
        protected_directories: [],
        block_git_hooks_write: true,
        allowed_commands: [],
        blocked_commands: [],
        sandbox_enabled: true,
        sandbox_network_enabled: false,
        default_coding_mode: "code",
        default_auto_apply_edits: true,
      },
    });

    render(<AgentPanelApp bridge={bridge} />);

    expect(await screen.findByText(/Restricted Mode/i)).toBeInTheDocument();
    // Code mode must be clamped to Plan when untrusted.
    expect(screen.getByRole("button", { name: /Coding mode: Plan/i })).toBeInTheDocument();

    // Opening coding mode dropdown shows Code disabled.
    await user.click(screen.getByRole("button", { name: /Coding mode: Plan/i }));
    const codeItem = await screen.findByRole("menuitemradio", { name: /^Code/i });
    expect(codeItem).toBeDisabled();

    // Opening permissions popover shows Auto-apply file edits switch disabled & off.
    await user.click(screen.getByRole("button", { name: /Local Permissions/i }));
    const autoSwitch = await screen.findByRole("switch", { name: /Auto-apply file edits/i });
    expect(autoSwitch).toBeDisabled();
    expect(autoSwitch).toHaveAttribute("aria-checked", "false");

    // Manage Trust button invokes manageWorkspaceTrust RPC.
    await user.click(screen.getByRole("button", { name: "Manage Trust" }));
    await waitFor(() => {
      expect(calls).toContainEqual({ method: "manageWorkspaceTrust", params: {} });
    });
  });

  it("restores per-window lastSessionId, renders workspaceBranch, and supports /fix command", async () => {
    const user = userEvent.setup();
    const savedSession: SessionResponse = {
      id: "sess-win-a",
      title: "Repo A Thread",
      model_profile: "primary",
      last_model_id: "primary",
      last_model_available: true,
      mode: "solo",
      coding_mode: "ask",
      client_source: "ide",
      created_at: "2026-12-20T00:00:00Z",
      updated_at: "2026-12-20T00:00:00Z",
    };

    const { bridge, calls } = createMockBridge(
      {
        workspaceBranch: "feat/ide-superpowers",
        lastSessionId: "sess-win-a",
        sessions: [savedSession],
      },
      {
        getActiveDiagnostics: () => ({
          id: "diag-1",
          kind: "diagnostics",
          label: "Problems: app.ts (1)",
          title: "src/app.ts — 1 error",
          text: "Fix the following diagnostic in `src/app.ts`:\n- Line 5:1 [error] Cannot find name 'foo'",
        }),
      },
    );

    render(<AgentPanelApp bridge={bridge} />);

    // Restores pinned session title and displays Git branch pill.
    expect(await screen.findByRole("button", { name: /Repo A Thread/i })).toBeInTheDocument();
    expect(screen.getByText("feat/ide-superpowers")).toBeInTheDocument();

    // Typing /fix opens slash autocomplete; first Enter selects /fix, second Enter executes it.
    const textarea = screen.getByRole("textbox");
    await user.type(textarea, "/fix");
    await user.keyboard("{Enter}{Enter}");

    await waitFor(() => {
      expect(calls).toContainEqual({ method: "getActiveDiagnostics", params: {} });
    });
    expect(await screen.findByText("Problems: app.ts (1)")).toBeInTheDocument();
  });

  it("hydrates ChangedFilesTray, opens native openChangeDiff RPC, and runs Undo/Keep", async () => {
    const user = userEvent.setup();
    let unreviewed = [
      {
        session_id: "sess-cp-1",
        path: "/home/user/repo/src/lib.ts",
        canonical_path: "/home/user/repo/src/lib.ts",
        rel_path: "src/lib.ts",
        status: "modified" as const,
        existed_before: true,
        sha256_before: "111",
        additions: 4,
        deletions: 1,
        first_turn_id: "turn-42",
        last_turn_id: "turn-42",
        updated_at: 1700000000,
      },
    ];
    const { bridge, calls } = createMockBridge(
      {
        lastSessionId: "sess-cp-1",
        sessions: [
          {
            id: "sess-cp-1",
            title: "Checkpoint Chat",
            model_profile: "primary",
            last_model_id: "primary",
            last_model_available: true,
            mode: "solo",
            coding_mode: "code",
            client_source: "ide",
            created_at: "2026-12-20T00:00:00Z",
            updated_at: "2026-12-20T00:00:00Z",
          },
        ],
      },
      {
        getSessionChanges: () => ({
          session_id: "sess-cp-1",
          unreviewed_files: unreviewed,
          staged_changes: [],
          turn_summaries: [],
        }),
        undoChanges: () => {
          unreviewed = [];
          return {
            ok: true,
            action: "undo",
            affected_paths: ["/home/user/repo/src/lib.ts"],
            restored_paths: ["/home/user/repo/src/lib.ts"],
            removed_paths: [],
            remaining_count: 0,
          };
        },
      },
    );

    render(<AgentPanelApp bridge={bridge} />);

    // Tray starts expanded with exact file row and +4 -1 stats.
    expect(await screen.findByText("1 File With Changes")).toBeInTheDocument();
    expect(screen.getByText("+4")).toBeInTheDocument();
    expect(screen.getByText("-1")).toBeInTheDocument();

    // Clicking the file row opens native vscode.diff via openChangeDiff RPC.
    await user.click(screen.getByText("lib.ts"));
    await waitFor(() => {
      expect(calls).toContainEqual({
        method: "openChangeDiff",
        params: { sessionId: "sess-cp-1", path: "/home/user/repo/src/lib.ts" },
      });
    });

    // Clicking Undo all calls undoChanges and clears the tray.
    await user.click(screen.getByRole("button", { name: "Undo all" }));
    await waitFor(() => {
      expect(calls).toContainEqual({
        method: "undoChanges",
        params: { sessionId: "sess-cp-1", paths: undefined },
      });
      expect(screen.queryByText("1 File With Changes")).not.toBeInTheDocument();
    });
  });

  it("satisfies BUG-03, BUG-04, and BUG-20 package.json manifest invariants", () => {
    const pkgPath = path.resolve(__dirname, "../package.json");
    const pkg = JSON.parse(fs.readFileSync(pkgPath, "utf8")) as {
      enabledApiProposals?: string[];
      capabilities?: { untrustedWorkspaces?: { supported?: string } };
      contributes?: {
        viewsContainers?: { activitybar?: Array<{ id?: string }> };
        menus?: Record<string, Array<{ command?: string }>>;
      };
    };
    expect(pkg.enabledApiProposals).toBeUndefined();
    expect(pkg.contributes?.menus?.["scm/inputBox"]).toBeUndefined();
    const scmTitleCmds = (pkg.contributes?.menus?.["scm/title"] ?? []).map((m) => m.command);
    expect(scmTitleCmds).toContain("assistantAgent.generateCommitMessage");
    expect(pkg.capabilities?.untrustedWorkspaces?.supported).toBe("limited");
    const activityIds = (pkg.contributes?.viewsContainers?.activitybar ?? []).map((c) => c.id);
    expect(activityIds).not.toContain("assistantAgentActivity");
  });

  it("preserves per-session reasoning_effort across model switches (Task 20C; daemon clamps/omits per model)", async () => {
    const user = userEvent.setup();
    const noThinkModel: ModelProfileSummary = {
      ...MOCK_MODELS[0],
      name: "no-think-cloud",
      model: "no-think-cloud",
      display_name: "Plain Cloud",
      short_label: "Plain Cloud",
      supports_reasoning_effort: false,
      reasoning_efforts: [],
      default_reasoning_effort: null,
      thinking_mode: "none",
      thinking_options: [],
      default_thinking: null,
      is_cloud: true,
    };

    const { bridge, calls } = createMockBridge({ models: [MOCK_MODELS[0], noThinkModel] });
    render(<AgentPanelApp bridge={bridge} />);
    await screen.findByText("Where should we pick up?");

    await user.click(screen.getByRole("button", { name: /active model selector/i }));
    await user.click(await screen.findByText("Plain Cloud"));

    await user.type(screen.getByRole("textbox"), "Hello cloud");
    await user.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => {
      const sendCall = calls.find((c) => c.method === "sendMessage");
      expect(sendCall).toBeDefined();
      const body = (sendCall!.params as { body: Record<string, unknown> }).body;
      expect(body.model_profile).toBe("no-think-cloud");
      // Task 20C: session effort stays "high" across model switches for subagent parity;
      // daemon clamps/omits reasoning_effort per model capability.
      expect(body.reasoning_effort).toBe("high");
      expect(body).not.toHaveProperty("coding_mode");
    });
  });

  it("streams incremental reasoning/content chunks, handles subagent/connector/busy events, reattaches active runs, and binds session workspace_path (BUG-07, BUG-09)", async () => {
    const user = userEvent.setup();
    const activeSession: SessionResponse = {
      id: "sess-stream-1",
      title: "Streaming Chat",
      model_profile: "primary",
      last_model_id: "primary",
      last_model_available: true,
      mode: "solo",
      coding_mode: "plan",
      client_source: "ide",
      workspace_path: "/other/repo",
      created_at: "2026-12-20T00:00:00Z",
      updated_at: "2026-12-20T00:00:00Z",
    };

    const { bridge, calls, emit } = createMockBridge(
      {
        lastSessionId: "sess-stream-1",
        sessions: [activeSession],
        connectors: [
          {
            id: "github",
            mention: "@github",
            label: "GitHub",
            kind: "mcp",
            description: "GitHub tools",
            requires_argument: false,
            argument_hint: "",
            tool_count: 5,
            available: true,
          },
        ],
        availableSkills: [
          {
            slug: "audit-skill",
            name: "audit-skill",
            description: "Audit helper",
            tags: [],
            enabled: true,
            path: "/tmp/audit-skill/SKILL.md",
            references: [],
            updated_at: "2026-12-20T00:00:00Z",
            line_count: 8,
            char_count: 80,
            argument_hint: "",
            license: "",
            compatibility: "",
            parse_error: null,
            revision: 1,
          },
        ],
      },
      {
        getSessionRun: () => ({
          active: true,
          run_id: "run-live-1",
          session_id: "sess-stream-1",
          resource_pool: "local",
          status: "running",
          started_at: "2026-12-20T00:00:00Z",
          finished_at: null,
          partial_content: "",
          partial_reasoning: "",
          tool_trace: [],
          events: [],
        }),
      },
    );

    render(<AgentPanelApp bridge={bridge} />);
    expect(await screen.findByRole("button", { name: /Streaming Chat/i })).toBeInTheDocument();

    // Active run reattach queried on session load.
    await waitFor(() => {
      expect(calls).toContainEqual({
        method: "getSessionRun",
        params: { sessionId: "sess-stream-1" },
      });
    });

    // Incremental reasoning_chunk deltas concatenate smoothly without injecting \n\n per token.
    act(() => {
      emit({
        type: "ws_event",
        sessionId: "sess-stream-1",
        event: { type: "reasoning_chunk", text: "Think", step: 1 } as never,
      });
      emit({
        type: "ws_event",
        sessionId: "sess-stream-1",
        event: { type: "reasoning_chunk", text: "ing smoothly", step: 1 } as never,
      });
      emit({
        type: "ws_event",
        sessionId: "sess-stream-1",
        event: { type: "content_chunk", text: "Hello " } as never,
      });
      emit({
        type: "ws_event",
        sessionId: "sess-stream-1",
        event: { type: "content_chunk", text: "stream!" } as never,
      });
    });

    expect(await screen.findByText(/Hello stream!/)).toBeInTheDocument();

    // Streaming thinking dropdown auto-expands with smooth incremental concatenation (no \n\n split)
    // and collapses cleanly when toggled.
    expect(await screen.findByText("Thinking smoothly")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Thinking/i }));
    expect(screen.queryByText("Thinking smoothly")).not.toBeInTheDocument();

    // subagent_batch_started & connectors_resolved do not crash and render cleanly.
    act(() => {
      emit({
        type: "ws_event",
        sessionId: "sess-stream-1",
        event: {
          type: "subagent_batch_started",
          batch_id: "batch-1",
          agents: [{ subagent_id: "sub-1", role: "Researcher", goal: "Check logs" }],
        } as never,
      });
      emit({
        type: "ws_event",
        sessionId: "sess-stream-1",
        event: {
          type: "connectors_resolved",
          connectors: ["@github"],
        } as never,
      });
    });
    expect(await screen.findByText(/Researcher/i)).toBeInTheDocument();

    // BUG-09: clicking workspace sync chip on active session binds allowed_directories + session workspace_path (never active_workspace).
    await user.click(screen.getByRole("button", { name: "repo" }));
    await waitFor(() => {
      expect(calls).toContainEqual({
        method: "patchCodingPolicy",
        params: { body: { allowed_directories: ["/home/user/repo"] } },
      });
      expect(calls).toContainEqual({
        method: "patchSession",
        params: {
          sessionId: "sess-stream-1",
          body: { workspace_path: "/home/user/repo" },
        },
      });
    });

    // Complete the run so composer unlocks, then verify BUG-07 live connector autocomplete.
    act(() => {
      emit({
        type: "ws_event",
        sessionId: "sess-stream-1",
        event: {
          type: "assistant_message",
          message: {
            id: "msg-done-1",
            session_id: "sess-stream-1",
            role: "assistant",
            content: "Hello stream!",
            model_profile: "primary",
            created_at: "2026-12-20T00:00:05Z",
          },
        } as never,
      });
    });
    const textarea = screen.getByRole("textbox");
    await waitFor(() => expect(textarea).not.toBeDisabled());
    await user.type(textarea, "@git");
    expect(await screen.findByText("@github")).toBeInTheDocument();
  });

  it("handles approval_resolved -> turn_started -> chained approval_required without locking composer", async () => {
    const { bridge, emit } = createMockBridge({
      sessions: [
        {
          id: "sess-chain-18e",
          title: "Chain Build",
          model_profile: "primary",
          last_model_id: "primary",
          last_model_available: true,
          mode: "solo",
          coding_mode: "code",
          permission_mode: "turbo",
          auto_apply_edits: false,
          created_at: "2026-12-23T00:00:00Z",
          updated_at: "2026-12-23T00:00:00Z",
        },
      ],
      lastSessionId: "sess-chain-18e",
    });

    render(<AgentPanelApp bridge={bridge} />);
    await screen.findByRole("textbox");

    act(() => {
      emit({
        type: "ws_event",
        sessionId: "sess-chain-18e",
        event: {
          type: "approval_resolved",
          approval_id: "ap-1",
          session_id: "sess-chain-18e",
          status: "approved",
        } as never,
      });
      emit({
        type: "ws_event",
        sessionId: "sess-chain-18e",
        event: {
          type: "turn_started",
          session_id: "sess-chain-18e",
          model_profile: "primary",
        } as never,
      });
      emit({
        type: "ws_event",
        sessionId: "sess-chain-18e",
        event: {
          type: "approval_required",
          approval_id: "ap-2",
          audit_id: "aud-2",
          session_id: "sess-chain-18e",
          tool_name: "coding.code_run",
          policy_tier: "tier_1_network",
          dry_run_preview: '{"command":"npm run build"}',
          payload_sha256: "",
          payload_preview: {
            kind: "coding_network",
            command: "npm run build",
            choices: ["allow_once", "deny_once"],
          },
          requires_send_pin: false,
        } as never,
      });
    });

    expect(await screen.findByText(/npm run build/i)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("textbox")).not.toBeDisabled());
  });
});
