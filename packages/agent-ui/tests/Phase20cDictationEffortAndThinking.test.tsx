import fs from "node:fs";
import path from "node:path";
import { createRef } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ChatComposer,
  MessageList,
  ModelPickerPopover,
  ThinkingDropdown,
  TurnDurationBadge,
  type ModelProfileSummary,
} from "../src";

const EFFORT_MODEL: ModelProfileSummary = {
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
  parameter_size: "20B",
  short_label: "GPT-OSS (20B)",
  supports_reasoning_effort: true,
  reasoning_efforts: ["low", "medium", "high"],
  supported_reasoning_efforts: ["low", "medium", "high"],
  default_reasoning_effort: "medium",
  thinking_mode: "effort",
  thinking_options: ["low", "medium", "high"],
  default_thinking: "medium",
};

function makeComposerProps(overrides: Partial<React.ComponentProps<typeof ChatComposer>> = {}) {
  return {
    draft: "",
    onChangeDraft: vi.fn(),
    sessionMode: "solo" as const,
    updatingMode: false,
    onChangeSessionMode: vi.fn(),
    codingMode: "code" as const,
    updatingCodingMode: false,
    onChangeCodingMode: vi.fn(),
    permissionMode: "turbo" as const,
    onChangePermissionMode: vi.fn(),
    autoApplyEdits: true,
    onChangeAutoApplyEdits: vi.fn(),
    workspacePath: "/home/user/ws",
    models: [EFFORT_MODEL],
    selectedProfile: "primary",
    onSelectProfile: vi.fn(),
    webLlmMainActive: false,
    reasoningEffort: "high" as const,
    onChangeReasoningEffort: vi.fn(),
    sending: false,
    stopping: false,
    localGpuLocked: false,
    currentModelPool: "local_gpu",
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
    ...overrides,
  };
}

function extractClassNames(source: string): string[] {
  const found = new Set<string>();
  const staticAttr = /className\s*=\s*"([^"]+)"/g;
  let m: RegExpExecArray | null;
  while ((m = staticAttr.exec(source)) !== null) {
    for (const token of m[1].split(/\s+/)) {
      if (token && !token.includes("${")) found.add(token);
    }
  }
  const tplAttr = /className\s*=\s*\{`([^`]+)`\}/g;
  while ((m = tplAttr.exec(source)) !== null) {
    const cleaned = m[1].replace(/\$\{[^}]+\}/g, " ");
    for (const token of cleaned.split(/\s+/)) {
      if (token) found.add(token);
    }
  }
  return [...found];
}

afterEach(() => {
  delete (window as unknown as Record<string, unknown>).SpeechRecognition;
  delete (window as unknown as Record<string, unknown>).webkitSpeechRecognition;
});

describe("Task 20C — ModelPicker effort, on-device en-IN dictation, live thinking & single timer", () => {
  it("renders Low | Med | High | XHigh inside ModelPickerPopover with compact trigger pill tag", async () => {
    const user = userEvent.setup();
    const onChangeReasoningEffort = vi.fn();

    const { rerender } = render(
      <ModelPickerPopover
        models={[EFFORT_MODEL]}
        selectedProfile="primary"
        onSelectProfile={vi.fn()}
        reasoningEffort="high"
        onChangeReasoningEffort={onChangeReasoningEffort}
      />,
    );

    expect(screen.getByRole("button", { name: "Active model selector" })).toHaveTextContent(
      "GPT-OSS (20B)· High",
    );

    await user.click(screen.getByRole("button", { name: "Active model selector" }));
    const group = screen.getByRole("radiogroup", { name: "Reasoning effort" });
    expect(within(group).getByRole("radio", { name: "Low" })).toHaveAttribute("aria-checked", "false");
    expect(within(group).getByRole("radio", { name: "Med" })).toHaveAttribute("aria-checked", "false");
    expect(within(group).getByRole("radio", { name: "High" })).toHaveAttribute("aria-checked", "true");
    expect(within(group).getByRole("radio", { name: "XHigh" })).toHaveAttribute("aria-checked", "false");

    await user.click(within(group).getByRole("radio", { name: "Med" }));
    expect(onChangeReasoningEffort).toHaveBeenCalledWith("medium");

    rerender(
      <ModelPickerPopover
        models={[EFFORT_MODEL]}
        selectedProfile="primary"
        onSelectProfile={vi.fn()}
        reasoningEffort="xhigh"
        onChangeReasoningEffort={onChangeReasoningEffort}
      />,
    );
    expect(screen.getByText("Clamps to High on this model")).toBeInTheDocument();
  });

  it("hides mic button completely when enableDictation={false}", () => {
    render(<ChatComposer {...makeComposerProps({ enableDictation: false })} />);
    expect(screen.queryByRole("button", { name: /voice dictation/i })).not.toBeInTheDocument();
  });

  it("handles all 4 on-device SpeechRecognition paths without ever falling back to cloud", async () => {
    const user = userEvent.setup();

    function installMockCtor(
      availableImpl: (opts?: { langs?: string[]; processLocally?: boolean }) => Promise<string>,
      installImpl: (opts?: { langs?: string[]; processLocally?: boolean }) => Promise<boolean>,
    ) {
      const instances: Array<{ lang: string; processLocally?: boolean; start: ReturnType<typeof vi.fn> }> = [];
      class MockSpeech {
        continuous = false;
        interimResults = false;
        lang = "";
        processLocally?: boolean = false;
        onresult = null;
        onerror = null;
        onend = null;
        start = vi.fn();
        stop = vi.fn();
        static available = vi.fn(availableImpl);
        static install = vi.fn(installImpl);
        constructor() {
          instances.push(this);
        }
      }
      (window as unknown as Record<string, unknown>).SpeechRecognition = MockSpeech;
      return { MockSpeech, instances };
    }

    // 1. en-IN available locally
    const p1 = installMockCtor(
      async ({ langs } = {}) => (langs?.[0] === "en-IN" ? "available" : "unavailable"),
      async () => true,
    );
    const { unmount: u1 } = render(<ChatComposer {...makeComposerProps({ enableDictation: true })} />);
    await user.click(screen.getByRole("button", { name: "Start live voice dictation" }));
    expect(p1.instances).toHaveLength(1);
    expect(p1.instances[0]?.lang).toBe("en-IN");
    expect(p1.instances[0]?.processLocally).toBe(true);
    expect(p1.instances[0]?.start).toHaveBeenCalledTimes(1);
    u1();

    // 2. en-IN downloadable -> installs en-IN then starts locally
    const p2 = installMockCtor(
      async ({ langs } = {}) => (langs?.[0] === "en-IN" ? "downloadable" : "unavailable"),
      async () => true,
    );
    const { unmount: u2 } = render(<ChatComposer {...makeComposerProps({ enableDictation: true })} />);
    await user.click(screen.getByRole("button", { name: "Start live voice dictation" }));
    expect(p2.MockSpeech.install).toHaveBeenCalledWith({ langs: ["en-IN"], processLocally: true });
    expect(p2.instances).toHaveLength(1);
    expect(p2.instances[0]?.lang).toBe("en-IN");
    expect(p2.instances[0]?.processLocally).toBe(true);
    u2();

    // 3. en-IN unavailable -> falls back to local en-US with notice
    const p3 = installMockCtor(
      async ({ langs } = {}) => (langs?.[0] === "en-US" ? "available" : "unavailable"),
      async () => true,
    );
    const { unmount: u3 } = render(<ChatComposer {...makeComposerProps({ enableDictation: true })} />);
    await user.click(screen.getByRole("button", { name: "Start live voice dictation" }));
    expect(p3.instances).toHaveLength(1);
    expect(p3.instances[0]?.lang).toBe("en-US");
    expect(p3.instances[0]?.processLocally).toBe(true);
    expect(
      screen.getByText("Using local en-US speech pack (en-IN unavailable on-device)"),
    ).toBeInTheDocument();
    u3();

    // 4. Both unavailable -> actionable error & NEVER calls start()
    const p4 = installMockCtor(
      async () => "unavailable",
      async () => false,
    );
    render(<ChatComposer {...makeComposerProps({ enableDictation: true })} />);
    await user.click(screen.getByRole("button", { name: "Start live voice dictation" }));
    expect(p4.instances).toHaveLength(0);
    expect(
      screen.getByText(
        "On-device speech pack (en-IN / en-US) is unavailable in this Chrome build.",
      ),
    ).toBeInTheDocument();
  });

  it("renders a single elapsed timer and auto-expands streaming thinking before collapsing", () => {
    render(
      <TurnDurationBadge
        isRunning={true}
        startedAtMs={Date.now() - 782_000}
        activityLabel="Thinking… (780s)"
      />,
    );
    const badgeText = screen.getByRole("status").textContent ?? "";
    expect(badgeText).toMatch(/^Thinking · 13m 0\ds$/);
    expect(badgeText).not.toContain("(780s)");

    const { rerender: rerenderDrop } = render(
      <ThinkingDropdown reasoningContent="Planning files..." isStreaming={true} />,
    );
    expect(screen.getByText("Planning files...")).toBeInTheDocument();
    expect(document.querySelector(".thinking-body.is-streaming")).not.toBeNull();

    rerenderDrop(<ThinkingDropdown reasoningContent="Planning files..." isStreaming={false} />);
    expect(screen.queryByText("Planning files...")).not.toBeInTheDocument();

    // MessageList keeps live thinking visible while running
    render(
      <MessageList
        activeSessionId="s1"
        timelineEntries={[]}
        compactionsByMessageId={new Map()}
        editingMessageId={null}
        onStartEditMessage={vi.fn()}
        onCancelEditMessage={vi.fn()}
        actionLocked={false}
        sending={true}
        liveContent=""
        liveReasoning="Live thought delta."
        liveToolTrace={[]}
        liveBrowserRun={null}
        browserRunBusy={null}
        unattachedBatches={[]}
        hasStructuredToolTrace={false}
        toolEvents={[]}
        pendingChanges={[]}
        pendingApprovals={[]}
        pendingApprovalIdSet={new Set()}
        onResolveApproval={vi.fn()}
        onReviewApproval={vi.fn()}
        focusedApprovalId={null}
        focusRequestNonce={0}
        approvalDeckRef={createRef<HTMLDivElement>()}
        onFetchAttachmentPreview={async () => ""}
        liveRunStartedAtMs={Date.now() - 10_000}
        liveActivityLabel="Thinking (10s)"
      />,
    );
    expect(screen.getByText("Live thought delta.")).toBeInTheDocument();
    expect(screen.getByText(/Thinking · 0m 10s/)).toBeInTheDocument();
  });

  it("defines every CSS class used by Phase 20C touched components", () => {
    const pkgRoot = path.resolve(__dirname, "..");
    const repoRoot = path.resolve(pkgRoot, "../..");
    const css = [
      "packages/agent-ui/src/styles/agent-ui.css",
      "packages/agent-ui/src/styles/chat-base.css",
      "web/src/styles/tokens.css",
      "web/src/styles/primitives.css",
      "web/src/styles/shell.css",
      "web/src/styles/settings.css",
      "web/src/styles/chat.css",
    ]
      .map((rel) => fs.readFileSync(path.join(repoRoot, rel), "utf8"))
      .join("\n");
    const files = [
      "src/components/chat/ModelPickerPopover.tsx",
      "src/components/ThinkingDropdown.tsx",
      "src/components/chat/TurnDurationBadge.tsx",
      "src/components/chat/ChatComposer.tsx",
    ];
    const missing: string[] = [];
    for (const rel of files) {
      const src = fs.readFileSync(path.join(pkgRoot, rel), "utf8");
      for (const cls of extractClassNames(src)) {
        if (!css.includes(`.${cls}`)) {
          missing.push(`${rel}: .${cls}`);
        }
      }
    }
    expect(missing).toEqual([]);
  });
});
