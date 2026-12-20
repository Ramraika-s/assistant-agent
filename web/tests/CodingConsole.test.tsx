import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { ApprovalDeck } from "@assistant-agent/ui";
import { ChatWorkspace } from "../src/components/chat/ChatWorkspace";
import { PendingChangesCard } from "@assistant-agent/ui";
import { ToolCallsDropdown } from "@assistant-agent/ui";
import { DaemonApiClient } from "../src/lib/api";
import type {
  ApprovalResponse,
  CodingStagedChange,
  ModelProfileSummary,
  ToolTraceItem,
} from "../src/types";

const MODELS: ModelProfileSummary[] = [
  {
    name: "primary",
    model: "gpt-oss-20b",
    temperature: 1.0,
    top_p: 1.0,
    top_k: 0,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 0.0,
    reasoning_effort: "medium",
    enable_thinking: null,
    display_name: "GPT-OSS",
    short_label: "GPT-OSS (20B)",
    is_cloud: false,
  },
];

describe("Phase 14C Console, Tool Failure Badge, 4-Choice Approvals & Pending Changes", () => {
  it("shows failed count badge on collapsed ToolCallsDropdown when ok===false or exit_code!==0", () => {
    const trace: ToolTraceItem[] = [
      {
        call_id: "c1",
        tool_name: "coding.code_read",
        arguments: { path: "a.py" },
        output: JSON.stringify({ ok: true }),
        tier: "tier_0_read_only",
        decision: "auto_allow",
        duration_ms: 10,
        status: "completed",
      },
      {
        call_id: "c2",
        tool_name: "coding.code_run",
        arguments: { command: "pytest" },
        output: JSON.stringify({ ok: false, exit_code: 1 }),
        tier: "tier_1_local_write",
        decision: "allow_once",
        duration_ms: 120,
        status: "completed",
      },
      {
        call_id: "c3",
        tool_name: "coding.code_run",
        arguments: { command: "false" },
        output: JSON.stringify({ exit_code: 2 }),
        tier: "tier_1_local_write",
        decision: "allow_once",
        duration_ms: 5,
        status: "completed",
      },
    ];
    render(<ToolCallsDropdown toolTrace={trace} />);
    expect(screen.getByText("Tool Calls (3 · 2 failed)")).toBeInTheDocument();
    expect(screen.getByText("2 failed")).toBeInTheDocument();
  });

  it("renders 4-choice coding approval card with sandboxed badge and suggested pattern", async () => {
    const user = userEvent.setup();
    const onResolve = vi.fn().mockResolvedValue(undefined);
    const approval: ApprovalResponse = {
      id: "ap-code-1",
      audit_id: "aud-1",
      session_id: "s1",
      tool_name: "coding.code_run",
      arguments_json: "{}",
      policy_tier: "tier_1_local_write",
      dry_run_preview: null,
      status: "pending",
      created_at: "2026-12-20T04:00:00Z",
      resolved_at: null,
      payload_preview: {
        kind: "coding_command",
        tool_name: "coding.code_run",
        command: "cargo test --workspace",
        cwd: "/home/shivam/Projects/demo",
        suggested_pattern: "cargo test",
        sandboxed: true,
        coding_mode: "ask",
        choices: ["allow_once", "always_allow", "deny_once", "block"],
      },
    };

    render(<ApprovalDeck approvals={[approval]} onResolve={onResolve} />);
    expect(screen.getByText("Sandboxed (bwrap)")).toBeInTheDocument();
    expect(screen.getByText("cargo test --workspace")).toBeInTheDocument();
    expect(screen.getByText("cargo test")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Always Allow" }));
    expect(onResolve).toHaveBeenCalledWith("ap-code-1", "always_allow", undefined);

    await user.click(screen.getByRole("button", { name: "Deny Once" }));
    expect(onResolve).toHaveBeenCalledWith("ap-code-1", "deny_once", undefined);

    await user.click(screen.getByRole("button", { name: "Block" }));
    expect(onResolve).toHaveBeenCalledWith("ap-code-1", "block", undefined);
  });

  it("handles PendingChangesCard accept and revert conflict -> Force Revert / Keep Manual Edit", async () => {
    const user = userEvent.setup();
    const change: CodingStagedChange = {
      change_id: "chg-1",
      run_id: "r1",
      session_id: "s1",
      path: "/home/shivam/Projects/demo/src/app.py",
      operation: "edit",
      existed_before: true,
      sha256_before: "aaa",
      sha256_after: "bbb",
      unified_diff: "-old\n+new\n",
      created_at: "2026-12-20T04:00:00Z",
    };

    const onAccept = vi.fn().mockResolvedValue({ ok: true });
    const onRevert = vi
      .fn()
      .mockResolvedValueOnce({
        ok: false,
        conflict: true,
        change_id: "chg-1",
        reason: "External edit detected",
      })
      .mockResolvedValueOnce({ ok: true });

    render(
      <PendingChangesCard
        changes={[change]}
        onAccept={onAccept}
        onRevert={onRevert}
        onAcceptAll={vi.fn().mockResolvedValue({ ok: true, accepted: 1 })}
        onRevertAll={vi.fn().mockResolvedValue({ ok: true, reverted: 1, conflicts: [] })}
      />,
    );

    // Inline diff expands cleanly
    await user.click(screen.getByRole("button", { name: /edit/i }));
    expect(screen.getByText(/-old/)).toBeInTheDocument();

    // Revert triggers conflict -> shows Force Revert & Keep Manual Edit
    await user.click(screen.getByRole("button", { name: "Revert" }));
    expect(await screen.findByText(/External edit detected/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Keep Manual Edit" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Force Revert" }));
    expect(onRevert).toHaveBeenLastCalledWith("chg-1", { force: true });
  });

  it("renders Coding Mode, Execution Mode, Main Model (with @web_llm), and Workspace pill in ChatWorkspace composer", async () => {
    const user = userEvent.setup();
    const onChangeCodingMode = vi.fn();
    const onChangeSessionMode = vi.fn();
    const onOpenWorkspace = vi.fn();
    const onSelectWebLlmMain = vi.fn();

    render(
      <ChatWorkspace
        activeSessionId="s1"
        sessionMode="orchestrator"
        onChangeSessionMode={onChangeSessionMode}
        codingMode="ask"
        onChangeCodingMode={onChangeCodingMode}
        activeWorkspace="/home/shivam/Projects/my-repo"
        onOpenWorkspace={onOpenWorkspace}
        webLlmMainActive={false}
        onSelectWebLlmMain={onSelectWebLlmMain}
        messages={[]}
        toolEvents={[]}
        pendingApprovals={[]}
        models={MODELS}
        selectedProfile="primary"
        onSelectProfile={vi.fn()}
        reasoningEffort="medium"
        onChangeReasoningEffort={vi.fn()}
        sending={false}
        liveReasoning={null}
        liveToolTrace={[]}
        diagnosticError={null}
        onSendMessage={vi.fn().mockResolvedValue(undefined)}
        onResolveApproval={vi.fn().mockResolvedValue(undefined)}
        onInspectVision={vi.fn()}
        onUploadImage={vi.fn()}
        onFetchAttachmentPreview={vi.fn()}
      />,
    );

    // Coding mode compact dropdown
    await user.click(screen.getByRole("button", { name: "Coding mode: Ask" }));
    const codingMenu = screen.getByRole("menu", { name: "Coding mode" });
    await user.click(within(codingMenu).getByRole("menuitemradio", { name: /Code/i }));
    expect(onChangeCodingMode).toHaveBeenCalledWith("code");

    // Execution mode switched cleanly via ModelPickerPopover (regular model -> solo)
    const modelTrigger = screen.getByRole("button", { name: "Active model selector" });
    expect(modelTrigger).toHaveTextContent("Orch ·");
    await user.click(modelTrigger);
    await user.click(await screen.findByRole("option", { name: /@web_llm/i }));
    expect(onChangeSessionMode).toHaveBeenCalledWith("solo");
    expect(onSelectWebLlmMain).toHaveBeenCalledWith(true);

    // Active Workspace pill jumps to Workspace view
    await user.click(screen.getByRole("button", { name: "my-repo" }));
    expect(onOpenWorkspace).toHaveBeenCalledTimes(1);
  });

  it("updates draft Coding Mode pill cleanly with no active session even when policy defaults to ask", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) {
        return new Response(
          JSON.stringify({
            status: "ok",
            daemon_host: "127.0.0.1",
            daemon_port: 8787,
            db_path: "runtime/assistant_agent.db",
            llm_base_url: "http://127.0.0.1:8080/v1",
            llm_reachable: true,
            mcp_servers: {},
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/models")) {
        return new Response(JSON.stringify(MODELS), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/coding/policy")) {
        return new Response(
          JSON.stringify({
            allowed_directories: ["/home/shivam/Projects"],
            protected_directories: [],
            block_git_hooks_write: true,
            allowed_commands: ["ls"],
            blocked_commands: [],
            sandbox_enabled: true,
            sandbox_network_enabled: true,
            default_coding_mode: "ask",
            active_workspace: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/orchestrator/settings")) {
        return new Response(
          JSON.stringify({
            default_execution_mode: "individual",
            custom_subagent_models_enabled: false,
            subagent_model_pool: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/coding/changes")) {
        return new Response(JSON.stringify({ changes: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/profile")) {
        return new Response(
          JSON.stringify({
            display_name: "Tester",
            preferred_model: "primary",
            default_reasoning_effort: "medium",
            auto_episodic_summary: false,
            memory_enabled: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/sessions") || url.includes("/approvals") || url.includes("/runs/active")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    const modeTrigger = await screen.findByRole("button", { name: "Coding mode: Ask" });
    await user.click(modeTrigger);
    let codingMenu = screen.getByRole("menu", { name: "Coding mode" });
    expect(within(codingMenu).getByRole("menuitemradio", { name: /Ask/i })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    await user.click(within(codingMenu).getByRole("menuitemradio", { name: /Plan/i }));
    expect(screen.getByRole("button", { name: "Coding mode: Plan" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Coding mode: Plan" }));
    codingMenu = screen.getByRole("menu", { name: "Coding mode" });
    await user.click(within(codingMenu).getByRole("menuitemradio", { name: /Code/i }));
    expect(screen.getByRole("button", { name: "Coding mode: Code" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Coding mode: Code" }));
    codingMenu = screen.getByRole("menu", { name: "Coding mode" });
    await user.click(within(codingMenu).getByRole("menuitemradio", { name: /Ask/i }));
    expect(screen.getByRole("button", { name: "Coding mode: Ask" })).toBeInTheDocument();
  });
});
