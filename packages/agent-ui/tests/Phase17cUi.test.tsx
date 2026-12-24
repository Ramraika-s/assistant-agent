import fs from "node:fs";
import path from "node:path";
import { createRef } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  appendReasoningDelta,
  ChatComposer,
  getModelThinkingOptions,
  MessageList,
  reconcileThinkingLevel,
  type ModelProfileSummary,
  type TimelineEntry,
} from "../src";

const CLOUD_REASONING_MODEL: ModelProfileSummary = {
  name: "cloud:nvidia_nim:nemotron-3-nano-omni-30b-a3b-reasoning",
  model: "nemotron-3-nano-omni-30b-a3b-reasoning",
  temperature: 0.6,
  top_p: 0.95,
  top_k: 0,
  min_p: 0,
  repeat_penalty: 1,
  presence_penalty: 0,
  reasoning_effort: null,
  enable_thinking: true,
  display_name: "Nemotron 3 Nano",
  short_label: "Nemotron 3 Nano",
  parameter_size: "30B",
  supports_reasoning_effort: false,
  reasoning_efforts: [],
  default_reasoning_effort: null,
  thinking_mode: "toggle",
  thinking_options: ["off", "on"],
  default_thinking: "on",
  context_window: 128000,
  supports_vision: false,
  supports_tools: true,
  is_cloud: true,
  provider_id: "nvidia_nim",
  pool: "free",
};

const LOCAL_VISION_MODEL: ModelProfileSummary = {
  name: "vision",
  model: "qwen3.5-9b",
  temperature: 0.7,
  top_p: 0.8,
  top_k: 20,
  min_p: 0,
  repeat_penalty: 1,
  presence_penalty: 1.5,
  reasoning_effort: null,
  enable_thinking: false,
  display_name: "Qwen 3.5 (9B)",
  short_label: "Qwen 3.5 (9B)",
  parameter_size: "9B",
  supports_reasoning_effort: false,
  reasoning_efforts: [],
  default_reasoning_effort: null,
  thinking_mode: "toggle",
  thinking_options: ["off", "on"],
  default_thinking: "off",
  context_window: 65536,
  supports_vision: true,
  supports_tools: true,
};

function extractDefinedCssClasses(cssText: string): Set<string> {
  const withoutComments = cssText.replace(/\/\*[\s\S]*?\*\//g, "");
  const classes = new Set<string>();
  const selectorRegex = /\.([a-zA-Z_][a-zA-Z0-9_-]*)/g;
  let match: RegExpExecArray | null;
  while ((match = selectorRegex.exec(withoutComments)) !== null) {
    classes.add(match[1]);
  }
  return classes;
}

function extractStaticComponentClasses(tsxText: string): Set<string> {
  const classes = new Set<string>();
  const staticAttr = /className\s*=\s*"([^"]+)"/g;
  let m: RegExpExecArray | null;
  while ((m = staticAttr.exec(tsxText)) !== null) {
    for (const tok of m[1].split(/\s+/)) {
      if (tok) classes.add(tok);
    }
  }
  const ternaryAttr = /className\s*=\s*\{([^}]+)\}/g;
  while ((m = ternaryAttr.exec(tsxText)) !== null) {
    const quoted = m[1].matchAll(/"([^"]+)"/g);
    for (const q of quoted) {
      for (const tok of q[1].split(/\s+/)) {
        if (tok && !tok.includes("${") && !tok.endsWith("-")) {
          classes.add(tok);
        }
      }
    }
  }
  return classes;
}

describe("Task 17C — @assistant-agent/ui CSS coverage & streaming UX fixes", () => {
  it("BUG-11: defines every CSS class used by MessageActions, ChatComposer, ThinkingDropdown, and ToolCallsDropdown", () => {
    const repoRoot = path.resolve(__dirname, "../../..");
    const cssFiles = [
      path.join(repoRoot, "packages/agent-ui/src/styles/agent-ui.css"),
      path.join(repoRoot, "packages/agent-ui/src/styles/chat-base.css"),
      path.join(repoRoot, "web/src/styles/tokens.css"),
      path.join(repoRoot, "web/src/styles/primitives.css"),
      path.join(repoRoot, "web/src/styles/shell.css"),
      path.join(repoRoot, "web/src/styles/settings.css"),
      path.join(repoRoot, "web/src/styles/chat.css"),
    ];
    const defined = new Set<string>();
    for (const file of cssFiles) {
      for (const cls of extractDefinedCssClasses(fs.readFileSync(file, "utf-8"))) {
        defined.add(cls);
      }
    }

    const auditedComponents = [
      path.join(repoRoot, "packages/agent-ui/src/components/MessageActions.tsx"),
      path.join(repoRoot, "packages/agent-ui/src/components/chat/ChatComposer.tsx"),
      path.join(repoRoot, "packages/agent-ui/src/components/ThinkingDropdown.tsx"),
      path.join(repoRoot, "packages/agent-ui/src/components/ToolCallsDropdown.tsx"),
    ];
    const missing: Array<{ file: string; cls: string }> = [];
    for (const file of auditedComponents) {
      const used = extractStaticComponentClasses(fs.readFileSync(file, "utf-8"));
      for (const cls of used) {
        if (!defined.has(cls)) {
          missing.push({ file: path.basename(file), cls });
        }
      }
    }
    expect(missing).toEqual([]);
  });

  it("BUG-08: exposes thinking controls for reasoning-capable cloud models and exports shared helpers", async () => {
    const user = userEvent.setup();
    expect(getModelThinkingOptions(CLOUD_REASONING_MODEL)).toEqual(["off", "on"]);
    expect(reconcileThinkingLevel(CLOUD_REASONING_MODEL, "medium")).toBe("on");

    const baseComposerProps: React.ComponentProps<typeof ChatComposer> = {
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
      models: [CLOUD_REASONING_MODEL],
      selectedProfile: CLOUD_REASONING_MODEL.name,
      onSelectProfile: vi.fn(),
      webLlmMainActive: false,
      reasoningEffort: "on",
      onChangeReasoningEffort: vi.fn(),
      sending: false,
      stopping: false,
      localGpuLocked: false,
      currentModelPool: "cloud_api",
      onSendMessage: vi.fn().mockResolvedValue(undefined),
      onUploadImage: vi.fn().mockResolvedValue({ path: "runtime/uploads/a.png" }),
      workspaceAttachments: [],
      workspaceRepos: [],
      availableSkills: [],
      connectors: [],
      slashCommands: [],
      pinnedSkills: [],
      webLlmStatus: null,
      visionOpen: false,
    };

    render(<ChatComposer {...baseComposerProps} />);

    await user.click(screen.getByRole("button", { name: /Add files, images/i }));
    const select = screen.getByLabelText("Thinking level") as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.value)).toEqual(["off", "on"]);
  });

  it("BUG-16: keeps vision-attachment-bar out of the main composer and inside the + menu", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <ChatComposer
        draft=""
        onChangeDraft={vi.fn()}
        sessionMode="solo"
        updatingMode={false}
        onChangeSessionMode={vi.fn()}
        codingMode="ask"
        updatingCodingMode={false}
        onChangeCodingMode={vi.fn()}
        permissionMode="request_review"
        onChangePermissionMode={vi.fn()}
        autoApplyEdits={false}
        onChangeAutoApplyEdits={vi.fn()}
        workspacePath={null}
        models={[LOCAL_VISION_MODEL]}
        selectedProfile={LOCAL_VISION_MODEL.name}
        onSelectProfile={vi.fn()}
        webLlmMainActive={false}
        reasoningEffort="off"
        onChangeReasoningEffort={vi.fn()}
        sending={false}
        stopping={false}
        localGpuLocked={false}
        currentModelPool="local_gpu"
        onSendMessage={vi.fn().mockResolvedValue(undefined)}
        onUploadImage={vi.fn().mockResolvedValue({ path: "runtime/uploads/a.png" })}
        workspaceAttachments={[]}
        workspaceRepos={[]}
        availableSkills={[]}
        connectors={[]}
        slashCommands={[]}
        pinnedSkills={[]}
        webLlmStatus={null}
        visionOpen={false}
      />,
    );

    // Not cluttering the main composer above textarea by default
    expect(container.querySelector(".vision-attachment-bar")).toBeNull();
    expect(screen.queryByRole("button", { name: "Attach Path" })).not.toBeInTheDocument();

    // Available cleanly inside the + menu
    await user.click(screen.getByRole("button", { name: /Add files, images/i }));
    expect(screen.getByLabelText("Attach Local Image Path")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Attach Local Image Path"), "runtime/screenshots/a.png");
    await user.click(screen.getByRole("button", { name: "Attach Path" }));

    // Only the compact attachment chip renders inline after attaching
    expect(container.querySelector(".vision-attachment-bar")).toBeNull();
    expect(screen.getByText("runtime/screenshots/a.png")).toBeInTheDocument();
  });

  it("BUG-10 & BUG-17: suppresses duplicate intermediate tool-step card and phantom Thinking... flash", () => {
    const intermediate: TimelineEntry = {
      key: "stub-1",
      kind: "assistant",
      message: {
        id: "stub-1",
        session_id: "s1",
        role: "assistant",
        content: "",
        reasoning_content: null,
        tool_calls_json: "[]",
        created_at: "2026-12-21T00:00:00Z",
      },
      toolTrace: [
        {
          call_id: "tc-1",
          tool_name: "fedora_sys.get_current_time",
          arguments: {},
          output: '{"time":"21:00"}',
          tier: "tier_0_readonly",
          decision: "allow",
          duration_ms: 5,
          status: "completed",
        },
      ],
      subagentBatches: [],
      reasoningContent: null,
      foldedMessageIds: ["stub-1"],
      isIntermediateOnly: true,
    };

    const { rerender } = render(
      <MessageList
        activeSessionId="s1"
        timelineEntries={[intermediate]}
        compactionsByMessageId={new Map()}
        editingMessageId={null}
        onStartEditMessage={vi.fn()}
        onCancelEditMessage={vi.fn()}
        actionLocked={false}
        sending={true}
        liveContent=""
        liveReasoning={null}
        liveToolTrace={[
          {
            call_id: "tc-1",
            tool_name: "fedora_sys.get_current_time",
            arguments: {},
            output: '{"time":"21:00"}',
            tier: "tier_0_readonly",
            decision: "allow",
            duration_ms: 5,
            status: "completed",
          },
        ]}
        liveBrowserRun={null}
        browserRunBusy={null}
        unattachedBatches={[]}
        hasStructuredToolTrace={true}
        toolEvents={[]}
        pendingChanges={[]}
        pendingApprovals={[]}
        pendingApprovalIdSet={new Set()}
        onResolveApproval={vi.fn().mockResolvedValue(undefined)}
        onReviewApproval={vi.fn()}
        focusedApprovalId={null}
        focusRequestNonce={0}
        approvalDeckRef={createRef<HTMLDivElement>()}
        onFetchAttachmentPreview={vi.fn().mockResolvedValue("")}
      />,
    );

    const timeline = screen.getByLabelText("Conversation timeline");
    // Only ONE live Assistant article renders (no duplicate "Tool Step" stub above "Generating...")
    expect(within(timeline).queryByText("Tool Step")).not.toBeInTheDocument();
    expect(within(timeline).getByText(/Thinking · \d+m \d{2}s/)).toBeInTheDocument();
    // Only one Tool Calls (1) toggle
    expect(within(timeline).getAllByText(/Tool Calls \(1\)/)).toHaveLength(1);
    // BUG-17: No phantom Thinking... when liveReasoning is null
    expect(within(timeline).queryByText("Thinking...")).not.toBeInTheDocument();

    // Once real reasoning arrives, Thinking... renders cleanly
    rerender(
      <MessageList
        activeSessionId="s1"
        timelineEntries={[intermediate]}
        compactionsByMessageId={new Map()}
        editingMessageId={null}
        onStartEditMessage={vi.fn()}
        onCancelEditMessage={vi.fn()}
        actionLocked={false}
        sending={true}
        liveContent=""
        liveReasoning="Checking host clock."
        liveToolTrace={[]}
        liveBrowserRun={null}
        browserRunBusy={null}
        unattachedBatches={[]}
        hasStructuredToolTrace={true}
        toolEvents={[]}
        pendingChanges={[]}
        pendingApprovals={[]}
        pendingApprovalIdSet={new Set()}
        onResolveApproval={vi.fn().mockResolvedValue(undefined)}
        onReviewApproval={vi.fn()}
        focusedApprovalId={null}
        focusRequestNonce={0}
        approvalDeckRef={createRef<HTMLDivElement>()}
        onFetchAttachmentPreview={vi.fn().mockResolvedValue("")}
      />,
    );
    expect(within(timeline).getByText("Thinking...")).toBeInTheDocument();
  });

  it("appendReasoningDelta concatenates same-step tokens smoothly and breaks paragraphs only across steps", () => {
    let acc: string | null = null;
    acc = appendReasoningDelta(acc, "Let me ", { step: 1, lastStep: null, afterDone: false });
    acc = appendReasoningDelta(acc, "check.", { step: 1, lastStep: 1, afterDone: false });
    expect(acc).toBe("Let me check.");

    acc = appendReasoningDelta(acc, "Done checking.", { step: 2, lastStep: 1, afterDone: false });
    expect(acc).toBe("Let me check.\n\nDone checking.");

    acc = appendReasoningDelta(acc, "Final thought.", { step: 2, lastStep: 2, afterDone: true });
    expect(acc).toBe("Let me check.\n\nDone checking.\n\nFinal thought.");
  });
});
