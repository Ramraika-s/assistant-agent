import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  ChatComposer,
  LocalPermissionsPopover,
  ModelPickerPopover,
  TurnCheckpointBar,
  type CheckpointRecord,
  type ModelProfileSummary,
} from "../src";

const MOCK_MODELS: ModelProfileSummary[] = [
  {
    name: "primary",
    model: "gpt-oss-20b",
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
  {
    name: "cloud:openrouter:claude",
    model: "anthropic/claude-sonnet",
    temperature: 0.2,
    top_p: 0.9,
    top_k: 40,
    min_p: 0.05,
    repeat_penalty: 1.0,
    presence_penalty: 0.0,
    reasoning_effort: null,
    enable_thinking: null,
    display_name: "Claude Sonnet",
    short_label: "Claude Sonnet",
    is_cloud: true,
    provider_id: "openrouter",
    pool: "paid",
    health_status: "healthy",
    hidden_in_selector: false,
  },
  {
    name: "cloud:gemini:flash",
    model: "gemini-2.5-flash",
    temperature: 0.2,
    top_p: 0.9,
    top_k: 40,
    min_p: 0.05,
    repeat_penalty: 1.0,
    presence_penalty: 0.0,
    reasoning_effort: null,
    enable_thinking: null,
    display_name: "Gemini Flash",
    short_label: "Gemini Flash",
    is_cloud: true,
    provider_id: "gemini",
    pool: "free",
    health_status: "healthy",
    hidden_in_selector: false,
  },
];

function renderComposer(
  overrides: Partial<React.ComponentProps<typeof ChatComposer>> = {},
) {
  const props: React.ComponentProps<typeof ChatComposer> = {
    draft: "",
    onChangeDraft: vi.fn(),
    sessionMode: "solo",
    updatingMode: false,
    onChangeSessionMode: vi.fn(),
    codingMode: "ask",
    updatingCodingMode: false,
    onChangeCodingMode: vi.fn(),
    permissionMode: "request_review",
    onChangePermissionMode: vi.fn(),
    autoApplyEdits: false,
    onChangeAutoApplyEdits: vi.fn(),
    workspacePath: null,
    models: MOCK_MODELS,
    selectedProfile: "primary",
    onSelectProfile: vi.fn(),
    webLlmMainActive: false,
    reasoningEffort: "medium",
    onChangeReasoningEffort: vi.fn(),
    sending: false,
    stopping: false,
    localGpuLocked: false,
    currentModelPool: "local_gpu",
    onSendMessage: vi.fn(),
    onUploadImage: vi.fn(),
    workspaceAttachments: [],
    workspaceRepos: [],
    availableSkills: [],
    connectors: [],
    slashCommands: [],
    pinnedSkills: [],
    webLlmStatus: null,
    visionOpen: false,
    ...overrides,
  };
  return { ...render(<ChatComposer {...props} />), props };
}

describe("@assistant-agent/ui shared chat components", () => {
  it("hides workspace shelf when workspacePath is null and shows it when set", () => {
    const { unmount } = renderComposer({ workspacePath: null });
    expect(screen.queryByLabelText("Active workspace")).not.toBeInTheDocument();
    unmount();

    const onClear = vi.fn();
    renderComposer({
      workspacePath: "/home/user/projects/assistant-agent",
      workspaceBranch: "main",
      onClearWorkspaceFolder: onClear,
    });
    const shelf = screen.getByLabelText("Active workspace");
    expect(shelf).toHaveTextContent("assistant-agent");
    expect(shelf).toHaveTextContent("main");
  });

  it("renders compact mode dropdown (Ask / Plan / Code) with no Individual|Orchestrator toggle", async () => {
    const user = userEvent.setup();
    const onChangeCodingMode = vi.fn();
    renderComposer({ codingMode: "ask", onChangeCodingMode });

    // No separate Individual / Orchestrator segmented toggle anywhere.
    expect(screen.queryByRole("button", { name: "Individual" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Orchestrator" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Coding mode: Ask" }));
    const menu = screen.getByRole("menu", { name: "Coding mode" });
    await user.click(within(menu).getByRole("menuitemradio", { name: /Code/i }));
    expect(onChangeCodingMode).toHaveBeenCalledWith("code");
  });

  it("switches between Orchestrator and Individual mode via ModelPickerPopover Orchestrator flyout", async () => {
    const user = userEvent.setup();
    const onChangeSessionMode = vi.fn();
    const onSelectProfile = vi.fn();

    const { rerender } = render(
      <ModelPickerPopover
        models={MOCK_MODELS}
        selectedProfile="primary"
        onSelectProfile={onSelectProfile}
        sessionMode="solo"
        onChangeSessionMode={onChangeSessionMode}
        includeWebLlm={true}
        webLlmActive={false}
        onSelectWebLlm={vi.fn()}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Active model selector" }));
    const orchTrigger = screen.getByRole("button", { name: /Orchestrator/i });
    await user.hover(orchTrigger);

    const flyout = await screen.findByRole("listbox", {
      name: "Orchestrator lead models",
    });
    await user.click(within(flyout).getByRole("option", { name: /Claude Sonnet/i }));

    expect(onChangeSessionMode).toHaveBeenCalledWith("orchestrator");
    expect(onSelectProfile).toHaveBeenCalledWith("cloud:openrouter:claude");

    // Re-render in orchestrator mode and confirm trigger prefix "Orch ·" + switching back to solo.
    rerender(
      <ModelPickerPopover
        models={MOCK_MODELS}
        selectedProfile="cloud:openrouter:claude"
        onSelectProfile={onSelectProfile}
        sessionMode="orchestrator"
        onChangeSessionMode={onChangeSessionMode}
        includeWebLlm={true}
        webLlmActive={false}
        onSelectWebLlm={vi.fn()}
      />,
    );
    const trigger = screen.getByRole("button", { name: "Active model selector" });
    expect(trigger).toHaveTextContent("Orch · Claude Sonnet");

    await user.click(trigger);
    const list = screen.getByRole("listbox", { name: "Available models" });
    await user.click(within(list).getByRole("option", { name: /Gemini Flash/i }));

    expect(onChangeSessionMode).toHaveBeenCalledWith("solo");
    expect(onSelectProfile).toHaveBeenCalledWith("cloud:gemini:flash");
  });

  it("blocks Send when selectedModelUnavailable is true", () => {
    renderComposer({
      draft: "Hello",
      selectedModelUnavailable: true,
    });
    expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();
  });

  it("switches LocalPermissionsPopover modes and toggles auto_apply_edits", async () => {
    const user = userEvent.setup();
    const onChangePermissionMode = vi.fn();
    const onChangeAutoApplyEdits = vi.fn();

    render(
      <LocalPermissionsPopover
        permissionMode="request_review"
        onChangePermissionMode={onChangePermissionMode}
        autoApplyEdits={false}
        onChangeAutoApplyEdits={onChangeAutoApplyEdits}
      />,
    );

    await user.click(
      screen.getByRole("button", { name: "Local Permissions: Request Review" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Local Permissions" });
    await user.click(within(dialog).getByRole("radio", { name: /^Auto\b/i }));
    expect(onChangePermissionMode).toHaveBeenCalledWith("auto");

    await user.click(within(dialog).getByRole("radio", { name: /^Turbo\b/i }));
    expect(onChangePermissionMode).toHaveBeenCalledWith("turbo");

    await user.click(
      within(dialog).getByRole("switch", { name: "Auto-apply file edits" }),
    );
    expect(onChangeAutoApplyEdits).toHaveBeenCalledWith(true);
  });

  it("executes built-in slash commands and caller-supplied /fix command", async () => {
    const user = userEvent.setup();
    const onChangeCodingMode = vi.fn();
    const onChangeSessionMode = vi.fn();
    const onNewChat = vi.fn();
    const onCompactSession = vi.fn();
    const onFix = vi.fn();
    const onSendMessage = vi.fn();

    const { rerender } = renderComposer({
      draft: "/plan",
      onChangeCodingMode,
      onChangeSessionMode,
      onNewChat,
      onCompactSession,
      onSendMessage,
      extraSlashCommands: [
        {
          name: "fix",
          command: "/fix",
          argument_hint: "[issue]",
          description: "Fix current editor diagnostic",
          onExecute: onFix,
        },
      ],
    });

    await user.click(screen.getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(onChangeCodingMode).toHaveBeenCalledWith("plan"));
    expect(onSendMessage).not.toHaveBeenCalled();

    const baseProps = {
      onChangeDraft: vi.fn(),
      sessionMode: "solo" as const,
      updatingMode: false,
      onChangeSessionMode,
      codingMode: "ask" as const,
      updatingCodingMode: false,
      onChangeCodingMode,
      onNewChat,
      onCompactSession,
      models: MOCK_MODELS,
      selectedProfile: "primary",
      onSelectProfile: vi.fn(),
      webLlmMainActive: false,
      reasoningEffort: "medium" as const,
      onChangeReasoningEffort: vi.fn(),
      sending: false,
      stopping: false,
      localGpuLocked: false,
      currentModelPool: "local_gpu",
      onSendMessage,
      onUploadImage: vi.fn(),
      workspaceAttachments: [],
      workspaceRepos: [],
      availableSkills: [],
      connectors: [],
      slashCommands: [],
      extraSlashCommands: [
        {
          name: "fix",
          command: "/fix",
          argument_hint: "[issue]",
          description: "Fix current editor diagnostic",
          onExecute: onFix,
        },
      ],
      pinnedSkills: [],
      webLlmStatus: null,
      visionOpen: false,
    };

    rerender(<ChatComposer {...baseProps} draft="/orch" />);
    await user.click(screen.getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(onChangeSessionMode).toHaveBeenCalledWith("orchestrator"));

    rerender(<ChatComposer {...baseProps} draft="/new" />);
    await user.click(screen.getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(onNewChat).toHaveBeenCalledTimes(1));

    rerender(<ChatComposer {...baseProps} draft="/compact" />);
    await user.click(screen.getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(onCompactSession).toHaveBeenCalledTimes(1));

    rerender(<ChatComposer {...baseProps} draft="/fix TS2322" />);
    await user.click(screen.getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(onFix).toHaveBeenCalledWith("TS2322"));
  });

  it("handles TurnCheckpointBar clean restore and 409 Conflict drift confirmation", async () => {
    const user = userEvent.setup();
    const cp: CheckpointRecord = {
      turn_id: "turn-42",
      session_id: "sess-1",
      created_at: "2026-12-21T00:00:00Z",
      restored_at: null,
      files: [
        {
          path: "/home/user/repo/src/index.ts",
          existed: true,
          pre_sha256: "aaa",
          post_sha256: "bbb",
        },
      ],
    };

    const onRestoreCheckpoint = vi
      .fn()
      .mockResolvedValueOnce({
        conflict: true,
        detail: {
          message: "File changed externally since checkpoint.",
          drifted_files: ["/home/user/repo/src/index.ts"],
        },
      })
      .mockResolvedValueOnce({
        ok: true,
        turn_id: "turn-42",
        restored_files: ["/home/user/repo/src/index.ts"],
        removed_files: [],
      });

    render(
      <TurnCheckpointBar
        checkpoints={[cp]}
        onRestoreCheckpoint={onRestoreCheckpoint}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Undo Turn" }));
    expect(onRestoreCheckpoint).toHaveBeenNthCalledWith(1, "turn-42", {
      force: false,
    });

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("File changed externally since checkpoint.");
    expect(alert).toHaveTextContent("index.ts");

    await user.click(
      screen.getByRole("button", { name: "Overwrite with Checkpoint" }),
    );
    await waitFor(() =>
      expect(onRestoreCheckpoint).toHaveBeenNthCalledWith(2, "turn-42", {
        force: true,
      }),
    );
    expect(await screen.findByRole("status")).toHaveTextContent("Restored checkpoint (1 file).");
  });
});
