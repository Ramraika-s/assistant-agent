import { useState } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ApprovalDeck, type ResolveApprovalOptions } from "../src/components/ApprovalDeck";
import type { ApprovalDecision, ApprovalResponse } from "../src/types";

function assertUniqueFormIdsAndNames(container: HTMLElement) {
  const controls = Array.from(container.querySelectorAll("input, select, textarea"));
  const ids = controls.map((el) => el.getAttribute("id"));
  for (const el of controls) {
    expect(el.getAttribute("id")).toBeTruthy();
    expect(el.getAttribute("name")).toBeTruthy();
  }
  expect(new Set(ids).size).toBe(ids.length);
}

const CARD_1: ApprovalResponse = {
  id: "ap-sub-1",
  audit_id: "aud-sub-1",
  session_id: "s-orch",
  tool_name: "google.gmail_send",
  arguments_json: JSON.stringify({
    to: "alice@example.com",
    subject: "Release Notes",
    body: "Ready to ship.",
  }),
  policy_tier: "tier_3_external_send",
  dry_run_preview: null,
  status: "pending",
  created_at: "2026-12-17T10:00:00Z",
  resolved_at: null,
  payload_sha256: "a".repeat(64),
  requires_send_pin: true,
  batch_id: "batch-1",
  subagent_id: "sub-1",
  subagent_role: "Mail Subagent",
  subagent_model: "cloud:nvidia_nim:kimi-k3.1-pro",
};

const CARD_2: ApprovalResponse = {
  id: "ap-sub-2",
  audit_id: "aud-sub-2",
  session_id: "s-orch",
  tool_name: "github.create_issue",
  arguments_json: JSON.stringify({
    repo: "org/app",
    title: "Track v1.2 rollout",
    body: "Checklist for v1.2.",
  }),
  policy_tier: "tier_1_local_write",
  dry_run_preview: null,
  status: "pending",
  created_at: "2026-12-17T10:00:01Z",
  resolved_at: null,
  batch_id: "batch-1",
  subagent_id: "sub-2",
  subagent_role: "Repo Subagent",
  subagent_model: "cloud:nvidia_nim:llama-3.3-70b",
};

const CARD_3: ApprovalResponse = {
  id: "ap-sub-3",
  audit_id: "aud-sub-3",
  session_id: "s-orch",
  tool_name: "browser.browser_click",
  arguments_json: JSON.stringify({ element: "Submit button", ref: "e12" }),
  policy_tier: "tier_1_local_write",
  dry_run_preview: "Click element e12 (Submit button)",
  status: "pending",
  created_at: "2026-12-17T10:00:02Z",
  resolved_at: null,
  batch_id: "batch-1",
  subagent_id: "sub-3",
  subagent_role: "Browser",
  subagent_model: "primary",
};

describe("ApprovalDeck — Glitch-Free Multi-Card Switcher (Task 11.3B)", () => {
  it("renders a single approval card directly with subagent origin badge and no deck tabs", () => {
    render(<ApprovalDeck approvals={[CARD_1]} onResolve={vi.fn()} />);

    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    expect(screen.queryByText(/Pending Approvals ·/i)).not.toBeInTheDocument();
    expect(screen.getByText("Subagent: Mail Subagent · kimi-k3.1-pro")).toBeInTheDocument();
    expect(screen.getByText("Tier 3 · External Send / Write")).toBeInTheDocument();
  });

  it("isolates per-approval_id PIN & Request Changes state across tab switches and passes strict DOM hygiene", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <ApprovalDeck approvals={[CARD_1, CARD_2, CARD_3]} onResolve={vi.fn()} />,
    );

    expect(screen.getByText("Pending Approvals · 1 of 3")).toBeInTheDocument();
    const tabs = screen.getAllByRole("tab");
    expect(tabs).toHaveLength(3);
    expect(tabs[0]).toHaveTextContent(/1 · Mail Subagent · gmail_send/);
    expect(tabs[0]).toHaveAttribute("aria-selected", "true");
    expect(screen.getByLabelText("Requires Send PIN")).toBeInTheDocument();
    expect(tabs[1]).toHaveTextContent(/2 · Repo Subagent · create_issue/);
    expect(tabs[2]).toHaveTextContent(/3 · Browser · browser_click/);

    // Type Send PIN and open Request Changes draft on Card #1
    await user.type(screen.getByLabelText("Step-Up Send PIN"), "pin-card-1");
    await user.click(screen.getByRole("button", { name: "Request Changes" }));
    await user.type(screen.getByLabelText("Requested Changes Feedback"), "Send to bob instead");
    assertUniqueFormIdsAndNames(container);

    // Switch to Card #2 via Next button
    await user.click(screen.getByRole("button", { name: "Next approval" }));
    expect(screen.getByText("Pending Approvals · 2 of 3")).toBeInTheDocument();
    expect(screen.getByText("Subagent: Repo Subagent · llama-3.3-70b")).toBeInTheDocument();
    expect(screen.queryByLabelText("Step-Up Send PIN")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Requested Changes Feedback")).not.toBeInTheDocument();

    // Open Request Changes on Card #2 -> completely isolated draft
    await user.click(screen.getByRole("button", { name: "Request Changes" }));
    const card2Feedback = screen.getByLabelText("Requested Changes Feedback");
    expect(card2Feedback).toHaveValue("");
    await user.type(card2Feedback, "Add label urgent");
    assertUniqueFormIdsAndNames(container);

    // Switch back to Card #1 via tab -> Card #1 PIN & Request Changes draft are preserved!
    await user.click(tabs[0]);
    expect(screen.getByText("Pending Approvals · 1 of 3")).toBeInTheDocument();
    expect(screen.getByLabelText("Step-Up Send PIN")).toHaveValue("pin-card-1");
    expect(screen.getByLabelText("Requested Changes Feedback")).toHaveValue(
      "Send to bob instead",
    );

    // Switch back to Card #2 via Prev/tab -> Card #2 draft is preserved!
    await user.click(screen.getByRole("button", { name: "Next approval" }));
    expect(screen.getByLabelText("Requested Changes Feedback")).toHaveValue("Add label urgent");
  });

  it("performs surgical partial resolution with auto-advance and supports request_changes + feedback", async () => {
    const user = userEvent.setup();
    const calls: Array<{
      id: string;
      decision: ApprovalDecision;
      options?: ResolveApprovalOptions;
    }> = [];

    let releaseApprove!: () => void;

    function DeckHarness() {
      const [approvals, setApprovals] = useState<ApprovalResponse[]>([CARD_1, CARD_2, CARD_3]);

      const handleResolve = async (
        id: string,
        decision: ApprovalDecision,
        options?: ResolveApprovalOptions,
      ) => {
        calls.push({ id, decision, options });
        if (id === "ap-sub-1") {
          await new Promise<void>((resolve) => {
            releaseApprove = resolve;
          });
        }
        setApprovals((prev) => prev.filter((a) => a.id !== id));
      };

      return <ApprovalDeck approvals={approvals} onResolve={handleResolve} />;
    }

    render(<DeckHarness />);

    // Card #1: Approve & Send with PIN -> disables ONLY Card #1 while in-flight, then auto-advances to Card #2
    await user.type(screen.getByLabelText("Step-Up Send PIN"), "my-pin-99");
    await user.click(screen.getByRole("button", { name: "Approve & Send" }));

    expect(screen.getByRole("button", { name: "Verifying & Sending..." })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled();
    // Tab switcher remains interactive so user isn't locked out of inspecting siblings
    expect(screen.getByRole("button", { name: "Next approval" })).toBeEnabled();

    releaseApprove();

    // Auto-advanced smoothly to Card #2 ("1 of 2")
    expect(await screen.findByText("Pending Approvals · 1 of 2")).toBeInTheDocument();
    expect(screen.getByText("Subagent: Repo Subagent · llama-3.3-70b")).toBeInTheDocument();
    expect(calls[0]).toEqual({
      id: "ap-sub-1",
      decision: "approved",
      options: { send_pin: "my-pin-99", payload_sha256: "a".repeat(64) },
    });

    // Card #2: Deny -> auto-advances to Card #3 (only 1 card left, renders directly without tabs)
    await user.click(screen.getByRole("button", { name: "Deny" }));
    await waitFor(() => {
      expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    });
    expect(screen.getByText("Subagent: Browser · primary")).toBeInTheDocument();
    expect(calls[1]?.id).toBe("ap-sub-2");
    expect(calls[1]?.decision).toBe("denied");

    // Card #3: Request Changes -> submits decision="request_changes" + feedback
    await user.click(screen.getByRole("button", { name: "Request Changes" }));
    await user.type(
      screen.getByLabelText("Requested Changes Feedback"),
      "Click Confirm button instead",
    );
    await user.click(screen.getByRole("button", { name: "Send Change Request" }));

    await waitFor(() => {
      expect(screen.queryByText("Subagent: Browser · primary")).not.toBeInTheDocument();
    });
    expect(calls[2]).toEqual({
      id: "ap-sub-3",
      decision: "request_changes",
      options: { feedback: "Click Confirm button instead" },
    });
  });

  it("auto-selects a revised approval card produced for the same subagent after Request Changes", async () => {
    const user = userEvent.setup();

    function RevisedHarness() {
      const [approvals, setApprovals] = useState<ApprovalResponse[]>([CARD_1, CARD_2]);

      const handleResolve = async (id: string) => {
        if (id === "ap-sub-1") {
          const revised: ApprovalResponse = {
            ...CARD_1,
            id: "ap-sub-1-rev2",
            arguments_json: JSON.stringify({
              to: "bob@example.com",
              subject: "Revised Release Notes",
              body: "Updated per feedback.",
            }),
          };
          setApprovals([CARD_2, revised]);
        }
      };

      return <ApprovalDeck approvals={approvals} onResolve={handleResolve} />;
    }

    render(<RevisedHarness />);

    await user.click(screen.getByRole("button", { name: "Request Changes" }));
    await user.type(screen.getByLabelText("Requested Changes Feedback"), "Send to bob@example.com");
    await user.click(screen.getByRole("button", { name: "Send Change Request" }));

    // Even though revised card is at index 1 (after CARD_2), ApprovalDeck focuses the revised card!
    expect(await screen.findByText("bob@example.com")).toBeInTheDocument();
    expect(screen.getByText("Pending Approvals · 2 of 2")).toBeInTheDocument();
  });
});
