import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type {
  ModelProfileSummary,
  SessionResponse,
  SkillListResponse,
} from "@assistant-agent/ui";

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

const UNTRUSTED_SKILLS: SkillListResponse = {
  skills_dir: "skills",
  revision: 1,
  total: 1,
  enabled_count: 1,
  agents_md: {
    exists: false,
    path: "/home/user/repo/AGENTS.md",
    status: "skipped_untrusted",
    mode: null,
    chars: 0,
    lines: 0,
    est_tokens: 0,
    budget_compact: 6000,
    budget_full: 20000,
    headings_count: 0,
    warning: {
      code: "workspace_untrusted",
      message: "Workspace AGENTS.md was skipped because the workspace is not trusted.",
    },
  },
  warnings: [
    {
      code: "workspace_untrusted",
      message: "Workspace AGENTS.md was skipped because the workspace is not trusted.",
    },
    {
      code: "workspace_untrusted",
      message: "Workspace .assistant-agent/skills/ was skipped because the workspace is not trusted.",
    },
  ],
  skills: [
    {
      slug: "fedora-ops",
      name: "fedora-ops",
      description: "System Fedora guide.",
      tags: [],
      enabled: true,
      path: "skills/fedora-ops/SKILL.md",
      references: [],
      resources: [],
      source: "system",
      updated_at: "2026-12-23T00:00:00Z",
      line_count: 10,
      char_count: 100,
      argument_hint: "",
      license: "",
      compatibility: "",
      parse_error: null,
      revision: 1,
    },
  ],
};

const TRUSTED_SKILLS: SkillListResponse = {
  skills_dir: "skills",
  revision: 1,
  total: 2,
  enabled_count: 2,
  agents_md: {
    exists: true,
    path: "/home/user/repo/AGENTS.md",
    status: "loaded",
    mode: "full",
    chars: 400,
    lines: 12,
    est_tokens: 100,
    budget_compact: 6000,
    budget_full: 20000,
    headings_count: 2,
    warning: null,
  },
  warnings: [],
  skills: [
    ...UNTRUSTED_SKILLS.skills,
    {
      slug: "repo-skill",
      name: "repo-skill",
      description: "Repo-specific helper guide.",
      tags: [],
      enabled: true,
      path: "/home/user/repo/.assistant-agent/skills/repo-skill/SKILL.md",
      references: ["references/guide.md"],
      resources: ["references/guide.md"],
      source: "workspace",
      updated_at: "2026-12-23T00:00:00Z",
      line_count: 12,
      char_count: 240,
      argument_hint: "",
      license: "",
      compatibility: "",
      parse_error: null,
      revision: 0,
    },
  ],
};

function createMockTrustBridge(bootstrap: Partial<HostBootstrapPayload>) {
  const listeners = new Set<(msg: HostToWebviewMessage) => void>();
  const calls: Array<{ method: RpcMethod; params: unknown }> = [];

  const defaultBootstrap: HostBootstrapPayload = {
    socketPath: "/tmp/test.sock",
    workspaceFolder: "/home/user/repo",
    workspaceBranch: "main",
    workspaceTrusted: false,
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
    codingPolicy: null,
    pendingApprovals: [],
    pendingChanges: [],
    activeRuns: [],
    connectors: [],
    slashCommands: [],
    availableSkills: UNTRUSTED_SKILLS.skills,
    agentsMd: UNTRUSTED_SKILLS.agents_md,
    skillWarnings: UNTRUSTED_SKILLS.warnings,
    webLlmStatus: null,
    ...bootstrap,
  };

  const bridge: AgentHostBridge = {
    rpc: vi.fn(async (method: RpcMethod, params: unknown) => {
      calls.push({ method, params });
      switch (method) {
        case "bootstrap":
          return defaultBootstrap as never;
        case "listSkills":
          return ((params as RpcMethodMap["listSkills"]["params"]).workspaceTrusted
            ? TRUSTED_SKILLS
            : UNTRUSTED_SKILLS) as never;
        case "createSession": {
          const p = params as RpcMethodMap["createSession"]["params"];
          const sess: SessionResponse = {
            id: "sess-ide-1",
            title: p.title,
            model_profile: p.model_profile ?? "primary",
            last_model_id: p.last_model_id ?? "primary",
            last_model_available: true,
            mode: p.mode ?? "solo",
            coding_mode: p.coding_mode ?? "plan",
            client_source: "ide",
            workspace_path: p.workspace_path ?? null,
            workspace_trusted: p.workspace_trusted,
            created_at: "2026-12-23T00:00:00Z",
            updated_at: "2026-12-23T00:00:00Z",
          };
          return sess as never;
        }
        case "patchSession": {
          const p = params as RpcMethodMap["patchSession"]["params"];
          return {
            id: p.sessionId,
            title: "IDE Chat",
            model_profile: "primary",
            workspace_trusted: p.body.workspace_trusted ?? true,
            created_at: "2026-12-23T00:00:00Z",
            updated_at: "2026-12-23T00:00:00Z",
          } as never;
        }
        case "sendMessage":
          return {
            session_id: "sess-ide-1",
            status: "completed",
            assistant_message: {
              id: "m-1",
              session_id: "sess-ide-1",
              role: "assistant",
              content: "Done",
              reasoning_content: null,
              tool_calls_json: null,
              created_at: "2026-12-23T00:00:01Z",
            },
            tool_events: [],
            pending_approvals: [],
          } as never;
        case "getMessages":
        case "listApprovals":
        case "getPendingChanges":
        case "listCheckpoints":
          return [] as never;
        case "getSessionSubagents":
          return { session_id: "sess-ide-1", batches: [] } as never;
        case "getSessionRun":
          return {
            active: false,
            run_id: null,
            session_id: "sess-ide-1",
            resource_pool: null,
            status: "idle",
            started_at: null,
            finished_at: null,
            partial_content: "",
            partial_reasoning: "",
            tool_trace: [],
            events: [],
          } as never;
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

describe("Task 19B — VSCodium workspace_trusted pass-through & live trust grant", () => {
  it("sends workspace_trusted=false when untrusted, shows Untrusted pill/banner, and activates workspace skills on trust grant", async () => {
    const user = userEvent.setup();
    const { bridge, calls, emit } = createMockTrustBridge({ workspaceTrusted: false });

    render(<AgentPanelApp bridge={bridge} />);

    expect(await screen.findByText("AGENTS.md · Untrusted")).toBeInTheDocument();
    expect(
      screen.getByText(/Workspace is untrusted — AGENTS\.md and \.assistant-agent\/skills\//i),
    ).toBeInTheDocument();

    const input = screen.getByLabelText("Message");
    await user.type(input, "Hello{Enter}");

    await waitFor(() => {
      const createCall = calls.find((c) => c.method === "createSession");
      expect(createCall).toBeDefined();
      expect((createCall!.params as Record<string, unknown>).workspace_trusted).toBe(false);

      const sendCall = calls.find((c) => c.method === "sendMessage");
      expect(sendCall).toBeDefined();
      expect(
        ((sendCall!.params as Record<string, unknown>).body as Record<string, unknown>)
          .workspace_trusted,
      ).toBe(false);
    });

    // Simulate user clicking "Trust Folder" in VSCodium (onDidGrantWorkspaceTrust -> workspace_trust)
    act(() => {
      emit({ type: "workspace_trust", trusted: true });
    });

    await waitFor(() => {
      expect(screen.getByText("AGENTS.md · ~100 tok")).toBeInTheDocument();
    });
    expect(
      calls.some(
        (c) =>
          c.method === "patchSession" &&
          ((c.params as Record<string, unknown>).body as Record<string, unknown>)
            .workspace_trusted === true,
      ),
    ).toBe(true);
    expect(
      calls.some(
        (c) =>
          c.method === "listSkills" &&
          (c.params as Record<string, unknown>).workspaceTrusted === true,
      ),
    ).toBe(true);

    await user.type(input, "/");
    expect(await screen.findByText("/repo-skill")).toBeInTheDocument();
    expect(screen.getByText("Workspace")).toBeInTheDocument();
    expect(screen.getByText("System")).toBeInTheDocument();
  });
});
