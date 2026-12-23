import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  ApprovalCard,
  ApprovalDeck,
  ToolCallsDropdown,
  type ApprovalResponse,
  type ToolTraceItem,
} from "../src";

const NETWORK_APPROVAL: ApprovalResponse = {
  id: "ap-net-1",
  audit_id: "aud-net-1",
  session_id: "sess-1",
  tool_name: "coding.code_run",
  arguments_json: JSON.stringify({
    command: "npm install",
    cwd: "/home/user/proj",
    allow_network: true,
  }),
  policy_tier: "tier_1_network",
  dry_run_preview: null,
  payload_preview: {
    kind: "coding_network",
    tool_name: "coding.code_run",
    summary: "Allow one-time network access for this sandboxed command",
    command: "npm install",
    cwd: "/home/user/proj",
    allow_network: true,
    sandboxed: true,
    coding_mode: "code",
    permission_mode: "turbo",
    choices: ["allow_once", "deny_once"],
  },
  status: "pending",
  created_at: "2026-12-23T00:00:00Z",
  resolved_at: null,
};

describe("Task 18C — ToolCallsDropdown status pills & coding_network approval card", () => {
  it("renders denied, failed, and completed per-item pills matching output payloads", async () => {
    const user = userEvent.setup();
    const trace: ToolTraceItem[] = [
      {
        call_id: "c1",
        tool_name: "coding.code_read",
        arguments: { path: "README.md" },
        output: JSON.stringify({ ok: true, content: "# Hello" }),
        tier: "tier_0_read_only",
        decision: "auto_allow",
        duration_ms: 8,
        status: "completed",
      },
      {
        call_id: "c2",
        tool_name: "code_run",
        arguments: { command: "ls" },
        output: JSON.stringify({
          ok: false,
          policy_denied: true,
          reason: "Tool 'code_run' is not active.",
        }),
        tier: "unregistered",
        decision: "auto_allow",
        duration_ms: 2,
        status: "completed",
      },
      {
        call_id: "c3",
        tool_name: "coding.code_run",
        arguments: { command: "npm install" },
        output: JSON.stringify({ ok: false, exit_code: 1, stderr: "EAI_AGAIN" }),
        tier: "tier_1_local_write",
        decision: "auto_allow",
        duration_ms: 120,
        status: "completed",
      },
      {
        call_id: "c4",
        tool_name: "coding.code_run",
        arguments: { command: "exit 2" },
        output: JSON.stringify({ exit_code: 2 }),
        tier: "tier_1_local_write",
        decision: "auto_allow",
        duration_ms: 15,
        status: "completed",
      },
    ];

    render(<ToolCallsDropdown toolTrace={trace} />);
    const toggle = screen.getByRole("button", { name: /Tool Calls \(4 · 3 failed\)/i });
    await user.click(toggle);

    const pills = Array.from(document.querySelectorAll(".tool-status-pill")).map((el) => ({
      text: el.textContent,
      cls: el.className,
    }));
    expect(pills).toEqual([
      { text: "completed", cls: "tool-status-pill status-completed" },
      { text: "denied", cls: "tool-status-pill status-denied" },
      { text: "failed", cls: "tool-status-pill status-failed" },
      { text: "failed", cls: "tool-status-pill status-failed" },
    ]);
  });

  it("renders coding_network ApprovalDeck with Allow Once and Deny only (no Always Allow)", async () => {
    const user = userEvent.setup();
    const onResolve = vi.fn().mockResolvedValue(undefined);
    render(<ApprovalDeck approvals={[NETWORK_APPROVAL]} onResolve={onResolve} />);

    const card = screen.getByRole("region", {
      name: /One-time network access approval for npm install/i,
    });
    expect(
      within(card).getByText("Allow one-time network access for this sandboxed command"),
    ).toBeInTheDocument();
    expect(within(card).getByText("npm install")).toBeInTheDocument();
    expect(within(card).getByText("/home/user/proj")).toBeInTheDocument();
    expect(within(card).getByText("Tier 1 · Network")).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Allow Once" })).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Deny" })).toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "Always Allow" })).not.toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "Block" })).not.toBeInTheDocument();

    await user.click(within(card).getByRole("button", { name: "Allow Once" }));
    expect(onResolve).toHaveBeenCalledWith("ap-net-1", "allow_once", undefined);
  });

  it("renders coding_network ApprovalCard with Allow Once and Deny only", async () => {
    const user = userEvent.setup();
    const onResolve = vi.fn().mockResolvedValue(undefined);
    render(<ApprovalCard approval={NETWORK_APPROVAL} onResolve={onResolve} />);

    expect(
      screen.getByText("Allow one-time network access for this sandboxed command"),
    ).toBeInTheDocument();
    expect(screen.getByText("npm install")).toBeInTheDocument();
    expect(screen.getByText("/home/user/proj")).toBeInTheDocument();
    expect(screen.getByText("Tier 1 · Network")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Always Allow" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Block" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Deny" }));
    expect(onResolve).toHaveBeenCalledWith("ap-net-1", "deny_once");
  });
});
