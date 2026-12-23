import fs from "node:fs";
import path from "node:path";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  ChatComposer,
  LocalPermissionsPopover,
  type ModelProfileSummary,
} from "../src";

const VISION_MODEL: ModelProfileSummary = {
  name: "vision",
  model: "qwen3.5-9b",
  temperature: 0.2,
  top_p: 0.9,
  top_k: 40,
  min_p: 0.05,
  repeat_penalty: 1.0,
  presence_penalty: 0.0,
  reasoning_effort: null,
  enable_thinking: false,
  display_name: "Qwen 3.5 Vision",
  short_label: "Qwen 3.5 Vision",
  supports_vision: true,
  supports_tools: true,
};

function renderComposer(
  overrides: Partial<React.ComponentProps<typeof ChatComposer>> = {},
) {
  const props: React.ComponentProps<typeof ChatComposer> = {
    draft: "",
    onChangeDraft: vi.fn(),
    sessionMode: "solo",
    updatingMode: false,
    onChangeSessionMode: vi.fn(),
    codingMode: "code",
    updatingCodingMode: false,
    onChangeCodingMode: vi.fn(),
    permissionMode: "request_review",
    onChangePermissionMode: vi.fn(),
    autoApplyEdits: false,
    onChangeAutoApplyEdits: vi.fn(),
    workspacePath: "/home/user/Desktop/calculator",
    models: [VISION_MODEL],
    selectedProfile: "vision",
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
  return render(<ChatComposer {...props} />);
}

describe("Task 19C — @assistant-agent/ui composer polish & clamping", () => {
  it("shows image placeholder only when real image attachments exist (never for folder chips alone)", async () => {
    const user = userEvent.setup();
    renderComposer({
      workspacePath: "/home/user/Desktop/calculator",
      contextChips: [{ id: "folder:calc", label: "calculator", title: "/home/user/Desktop/calculator" }],
    });

    const input = screen.getByLabelText("Message");
    expect(input).toHaveAttribute(
      "placeholder",
      "Ask anything, or type / for commands & @ for connectors...",
    );

    // Attaching an actual image path switches the placeholder to image wording.
    await user.click(screen.getByRole("button", { name: /Add files, images/i }));
    await user.type(screen.getByLabelText("Attach Local Image Path"), "runtime/screenshots/a.png");
    await user.click(screen.getByRole("button", { name: "Attach Path" }));

    expect(input).toHaveAttribute(
      "placeholder",
      "Ask about the attached image, or type / for commands & @ for connectors...",
    );
  });

  it("locks Auto-apply file edits ON in Turbo without mutating stored autoApplyEdits", async () => {
    const user = userEvent.setup();
    const onChangeAutoApplyEdits = vi.fn();

    const { rerender } = render(
      <LocalPermissionsPopover
        permissionMode="turbo"
        onChangePermissionMode={vi.fn()}
        autoApplyEdits={false}
        onChangeAutoApplyEdits={onChangeAutoApplyEdits}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Local Permissions: Turbo" }));
    const dialog = screen.getByRole("dialog", { name: "Local Permissions" });
    expect(dialog).toHaveClass("agent-popover-clamped");
    expect(
      within(dialog).getByText("Always on in Turbo · 1-click Turn Checkpoints"),
    ).toBeInTheDocument();

    const toggle = within(dialog).getByRole("switch", { name: "Auto-apply file edits" });
    expect(toggle).toHaveAttribute("aria-checked", "true");
    expect(toggle).toBeDisabled();
    expect(toggle).toHaveClass("is-on", "is-locked");

    await user.click(toggle);
    expect(onChangeAutoApplyEdits).not.toHaveBeenCalled();

    // Switching back to Request Review preserves stored autoApplyEdits=false.
    rerender(
      <LocalPermissionsPopover
        permissionMode="request_review"
        onChangePermissionMode={vi.fn()}
        autoApplyEdits={false}
        onChangeAutoApplyEdits={onChangeAutoApplyEdits}
      />,
    );
    const restoredToggle = within(dialog).getByRole("switch", { name: "Auto-apply file edits" });
    expect(restoredToggle).toHaveAttribute("aria-checked", "false");
    expect(restoredToggle).not.toBeDisabled();
  });

  it("defines container-bounded clamping classes on composer popovers", async () => {
    const user = userEvent.setup();
    renderComposer();

    await user.click(screen.getByRole("button", { name: /Add files, images/i }));
    expect(screen.getByRole("menu")).toHaveClass("agent-popover-clamped");
    await user.keyboard("{Escape}");

    await user.click(screen.getByRole("button", { name: /Coding mode:/i }));
    expect(screen.getByRole("menu", { name: "Coding mode" })).toHaveClass("agent-popover-clamped");
    await user.keyboard("{Escape}");

    await user.click(screen.getByRole("button", { name: "Active model selector" }));
    expect(screen.getByRole("dialog", { name: "Select model profile" })).toHaveClass(
      "agent-popover-clamped",
    );

    const cssPath = path.resolve(__dirname, "../src/styles/agent-ui.css");
    const css = fs.readFileSync(cssPath, "utf-8");
    expect(css).toContain(".agent-popover-clamped");
    expect(css).toContain(".agent-switch.is-locked");
    expect(css).toContain("@media (max-width: 640px)");
  });
});
