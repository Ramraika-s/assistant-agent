import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ChatWorkspace } from "../src/components/chat/ChatWorkspace";
import { DraftApprovalPreview } from "../src/components/DraftApprovalPreview";
import type { ApprovalResponse, ModelProfileSummary } from "../src/types";

const SAMPLE_MODELS: ModelProfileSummary[] = [
  {
    name: "primary",
    model: "primary",
    temperature: 1.0,
    top_p: 1.0,
    top_k: 0,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 0.0,
    reasoning_effort: "medium",
    enable_thinking: null,
    display_name: "GPT-OSS",
    parameter_size: "20B",
    short_label: "GPT-OSS (20B)",
    supports_reasoning_effort: true,
    reasoning_efforts: ["low", "medium", "high"],
    default_reasoning_effort: "medium",
    thinking_mode: "effort",
    thinking_options: ["low", "medium", "high"],
    default_thinking: "medium",
    context_window: 32768,
    supports_vision: false,
    supports_tools: true,
    hidden_in_selector: false,
  },
];

const BASE_CONSOLE_PROPS = {
  activeSessionId: "s-draft",
  messages: [],
  toolEvents: [],
  models: SAMPLE_MODELS,
  selectedProfile: "primary",
  onSelectProfile: vi.fn(),
  reasoningEffort: "medium" as const,
  onChangeReasoningEffort: vi.fn(),
  sending: false,
  liveReasoning: null,
  liveToolTrace: [],
  diagnosticError: null,
  onSendMessage: vi.fn().mockResolvedValue(undefined),
  onInspectVision: vi.fn(),
  onUploadImage: vi.fn(),
  onFetchAttachmentPreview: vi.fn(),
};

describe("DraftApprovalPreview & Request Changes Flow (Task 10.2B)", () => {
  it("renders Gmail Send, Draft, and Reply cards with From, To, CC, BCC, Subject, Body, and Raw Payload & SHA-256 drawer", async () => {
    const user = userEvent.setup();
    const sha = "a".repeat(64);
    const gmailSend: ApprovalResponse = {
      id: "ap-gmail-send",
      audit_id: "aud-1",
      session_id: "s-draft",
      tool_name: "google.gmail_send",
      arguments_json: JSON.stringify({
        to: "alice@example.com",
        cc: "lead@example.com",
        bcc: "audit@example.com",
        subject: "Q4 Release Checklist",
        body: "Hi Alice,\n\nEverything is ready for sign-off.\n\nBest,\nShivam",
        account: "work",
      }),
      policy_tier: "tier_3_external_send",
      dry_run_preview: JSON.stringify({
        account_name: "Work",
        account_email: "shivam@corp.com",
      }),
      status: "pending",
      created_at: "2026-12-17T03:00:00Z",
      resolved_at: null,
      payload_sha256: sha,
      requires_send_pin: true,
    };

    const gmailDraft: ApprovalResponse = {
      ...gmailSend,
      id: "ap-gmail-draft",
      tool_name: "google.gmail_create_draft",
      policy_tier: "tier_1_local_write",
      requires_send_pin: false,
    };

    const gmailReply: ApprovalResponse = {
      ...gmailSend,
      id: "ap-gmail-reply",
      tool_name: "google.gmail_reply",
      arguments_json: JSON.stringify({
        to: "bob@example.com",
        subject: "Re: Architecture review",
        body: "Sounds good!",
        thread_id: "thr-99",
      }),
    };

    render(
      <div>
        <DraftApprovalPreview approval={gmailSend} />
        <DraftApprovalPreview approval={gmailDraft} />
        <DraftApprovalPreview approval={gmailReply} />
      </div>,
    );

    expect(screen.getByText("Gmail Send")).toBeInTheDocument();
    expect(screen.getByText("Gmail Draft")).toBeInTheDocument();
    expect(screen.getByText("Gmail Reply")).toBeInTheDocument();
    expect(screen.getAllByText("Work <shivam@corp.com>")).toHaveLength(3);
    expect(screen.getAllByText("alice@example.com")).toHaveLength(2);
    expect(screen.getAllByText("lead@example.com")).toHaveLength(2);
    expect(screen.getAllByText("audit@example.com")).toHaveLength(2);
    expect(screen.getAllByText("Q4 Release Checklist")).toHaveLength(2);
    expect(screen.getByText("thread:thr-99")).toBeInTheDocument();
    expect(screen.getByText("Sounds good!")).toBeInTheDocument();

    // Collapsible Raw Payload & SHA-256 drawer is closed until clicked
    expect(screen.queryByText(sha)).not.toBeInTheDocument();
    await user.click(screen.getAllByText("Raw Payload & SHA-256")[0]);
    expect(screen.getByText(sha)).toBeInTheDocument();
  });

  it("renders Google Calendar create/update preview cards with Account, Summary, Start -> End, Location, Attendees, and Description", () => {
    const calApproval: ApprovalResponse = {
      id: "ap-cal-1",
      audit_id: "aud-cal-1",
      session_id: "s-draft",
      tool_name: "google.calendar_create_event",
      arguments_json: JSON.stringify({
        summary: "Fedora 45 Infra Sync",
        start_iso: "2026-12-18T10:00:00+05:30",
        end_iso: "2026-12-18T11:00:00+05:30",
        location: "KDE Meet / Room 4",
        attendees: ["alice@example.com", "bob@example.com"],
        description: "Review llama-swap memory limits.",
      }),
      policy_tier: "tier_3_external_send",
      dry_run_preview: JSON.stringify({
        account_name: "Personal",
        account_email: "shivam@gmail.com",
      }),
      status: "pending",
      created_at: "2026-12-17T03:00:00Z",
      resolved_at: null,
      payload_sha256: "b".repeat(64),
      requires_send_pin: true,
    };

    render(<DraftApprovalPreview approval={calApproval} />);

    expect(screen.getByText("New Calendar Event")).toBeInTheDocument();
    expect(screen.getByText("Fedora 45 Infra Sync")).toBeInTheDocument();
    expect(screen.getByText("Personal <shivam@gmail.com>")).toBeInTheDocument();
    expect(screen.getByText("2026-12-18T10:00:00+05:30")).toBeInTheDocument();
    expect(screen.getByText("2026-12-18T11:00:00+05:30")).toBeInTheDocument();
    expect(screen.getByText("KDE Meet / Room 4")).toBeInTheDocument();
    expect(screen.getByText("alice@example.com")).toBeInTheDocument();
    expect(screen.getByText("bob@example.com")).toBeInTheDocument();
    expect(screen.getByText("Review llama-swap memory limits.")).toBeInTheDocument();
  });

  it("renders GitHub Issue and PR preview cards with Account, Repo, Base <- Head, Labels, and Markdown body", () => {
    const issueApproval: ApprovalResponse = {
      id: "ap-gh-issue",
      audit_id: "aud-gh-1",
      session_id: "s-draft",
      tool_name: "github.create_issue",
      arguments_json: JSON.stringify({
        owner: "shivam",
        repo: "assistant-agent",
        title: "Add Markdown preview tests",
        labels: ["enhancement", "web-ui"],
        body: "## Summary\n\nIncludes **Markdown** and `vitest` coverage.",
      }),
      policy_tier: "tier_3_external_send",
      dry_run_preview: JSON.stringify({
        account_name: "Personal",
        account_username: "shivam",
      }),
      status: "pending",
      created_at: "2026-12-17T03:00:00Z",
      resolved_at: null,
      payload_sha256: "c".repeat(64),
      requires_send_pin: true,
    };

    const prApproval: ApprovalResponse = {
      id: "ap-gh-pr",
      audit_id: "aud-gh-2",
      session_id: "s-draft",
      tool_name: "github.create_pr",
      arguments_json: JSON.stringify({
        owner: "shivam",
        repo: "assistant-agent",
        title: "feat(web): Task 10.2B rich Markdown & draft previews",
        base: "main",
        head: "feat/web-10-2b",
        draft: true,
        body: "- Added `MarkdownContent`\n- Added `DraftApprovalPreview`",
      }),
      policy_tier: "tier_3_external_send",
      dry_run_preview: JSON.stringify({
        account: "Personal (@shivam)",
      }),
      status: "pending",
      created_at: "2026-12-17T03:00:00Z",
      resolved_at: null,
      payload_sha256: "d".repeat(64),
      requires_send_pin: true,
    };

    const { container } = render(
      <div>
        <DraftApprovalPreview approval={issueApproval} />
        <DraftApprovalPreview approval={prApproval} />
      </div>,
    );

    expect(screen.getByText("New Issue")).toBeInTheDocument();
    expect(screen.getByText("Pull Request")).toBeInTheDocument();
    expect(screen.getAllByText("Personal (@shivam)")).toHaveLength(2);
    expect(screen.getAllByText("shivam/assistant-agent")).toHaveLength(2);
    expect(screen.getByText("enhancement")).toBeInTheDocument();
    expect(screen.getByText("web-ui")).toBeInTheDocument();
    expect(screen.getByText("main")).toBeInTheDocument();
    expect(screen.getByText("feat/web-10-2b")).toBeInTheDocument();
    expect(screen.getByText("Draft PR")).toBeInTheDocument();

    const markdownBodies = container.querySelectorAll(".draft-markdown-body");
    expect(markdownBodies).toHaveLength(2);
    expect(within(markdownBodies[0] as HTMLElement).getByText("Markdown").tagName.toLowerCase()).toBe(
      "strong",
    );
    expect(within(markdownBodies[1] as HTMLElement).getByText("MarkdownContent")).toBeInTheDocument();
  });

  it("supports inline Request Changes feedback submission via ApprovalDeck for both Tier 3 and Tier 1 draft cards", async () => {
    const user = userEvent.setup();
    const onResolve = vi.fn().mockResolvedValue(undefined);
    const sha = "e".repeat(64);

    const tier3Draft: ApprovalResponse = {
      id: "ap-req-t3",
      audit_id: "aud-req-1",
      session_id: "s-draft",
      tool_name: "google.gmail_send",
      arguments_json: JSON.stringify({
        to: "team@example.com",
        subject: "Deploy Update",
        body: "Deploying at 5 PM.",
      }),
      policy_tier: "tier_3_external_send",
      dry_run_preview: null,
      status: "pending",
      created_at: "2026-12-17T03:00:00Z",
      resolved_at: null,
      payload_sha256: sha,
      requires_send_pin: true,
    };

    const tier1Draft: ApprovalResponse = {
      id: "ap-req-t1",
      audit_id: "aud-req-2",
      session_id: "s-draft",
      tool_name: "google.gmail_create_draft",
      arguments_json: JSON.stringify({
        to: "draft@example.com",
        subject: "Draft Subject",
        body: "Draft body",
      }),
      policy_tier: "tier_1_local_write",
      dry_run_preview: null,
      status: "pending",
      created_at: "2026-12-17T03:00:00Z",
      resolved_at: null,
    };

    const { container } = render(
      <ChatWorkspace
        {...BASE_CONSOLE_PROPS}
        pendingApprovals={[tier3Draft, tier1Draft]}
        onResolveApproval={onResolve}
      />,
    );

    expect(screen.getByText("Pending Approvals · 1 of 2")).toBeInTheDocument();

    // Open Request Changes on Card #1 (Tier 3 draft)
    await user.click(screen.getByRole("button", { name: "Request Changes" }));
    const feedbackBox1 = screen.getByLabelText("Requested Changes Feedback");
    await user.type(feedbackBox1, "Change deploy time to 6 PM");

    const controls = Array.from(container.querySelectorAll("input, select, textarea"));
    const ids = controls.map((el) => el.getAttribute("id"));
    for (const el of controls) {
      expect(el.getAttribute("id")).toBeTruthy();
      expect(el.getAttribute("name")).toBeTruthy();
    }
    expect(new Set(ids).size).toBe(ids.length);

    await user.click(screen.getByRole("button", { name: "Send Change Request" }));
    await waitFor(() => {
      expect(onResolve).toHaveBeenCalledWith("ap-req-t3", "request_changes", {
        feedback: "Change deploy time to 6 PM",
        payload_sha256: sha,
      });
    });

    // Switch to Card #2 (Tier 1 draft) and submit Request Changes
    await user.click(screen.getByRole("tab", { name: /2 · google · gmail_create_draft/i }));
    await user.click(screen.getByRole("button", { name: "Request Changes" }));
    const feedbackBox2 = screen.getByLabelText("Requested Changes Feedback");
    expect(feedbackBox2).toHaveValue("");
    await user.type(feedbackBox2, "Use friendlier greeting");
    await user.click(screen.getByRole("button", { name: "Send Change Request" }));
    await waitFor(() => {
      expect(onResolve).toHaveBeenCalledWith("ap-req-t1", "request_changes", {
        feedback: "Use friendlier greeting",
      });
    });
  });
});
