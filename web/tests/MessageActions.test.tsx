import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import type {
  ApprovalResponse,
  ChatResponse,
  HealthResponse,
  MessageResponse,
  ModelProfileSummary,
  SessionResponse,
} from "../src/types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const SAMPLE_HEALTH: HealthResponse = {
  status: "ok",
  daemon_host: "127.0.0.1",
  daemon_port: 8787,
  db_path: "runtime/assistant_agent.db",
  llm_base_url: "http://127.0.0.1:8080/v1",
  llm_reachable: true,
  mcp_servers: {},
};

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
    resource_pool: "local_gpu",
    hidden_in_selector: false,
  },
];

describe("MessageActions — Copy, Edit (2-step impact), Regenerate, Branch & Stopped badge", () => {
  beforeEach(() => {
    vi.stubGlobal("WebSocket", undefined);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  function installClipboardSpy() {
    const writeTextMock = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: writeTextMock },
      configurable: true,
    });
    return writeTextMock;
  }

  it("supports user Copy (1.5s Copied state), inline Edit with 2-step impact confirmation, Cancel, and pending approval refresh", async () => {
    const user = userEvent.setup();
    const writeTextMock = installClipboardSpy();
    const sessions: SessionResponse[] = [
      {
        id: "s-edit",
        title: "Edit Flow",
        model_profile: "primary",
        created_at: "2026-12-17T08:00:00Z",
        updated_at: "2026-12-17T08:00:00Z",
      },
    ];
    let messages: MessageResponse[] = [
      {
        id: "m-u1",
        session_id: "s-edit",
        role: "user",
        content: "Initial prompt text",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T08:00:01Z",
      },
      {
        id: "m-a1",
        session_id: "s-edit",
        role: "assistant",
        content: "Initial **Markdown** reply",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T08:00:02Z",
      },
      {
        id: "m-u2",
        session_id: "s-edit",
        role: "user",
        content: "Follow-up prompt",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T08:00:03Z",
      },
    ];
    let pendingApprovals: ApprovalResponse[] = [
      {
        id: "ap-later",
        audit_id: "aud-1",
        session_id: "s-edit",
        tool_name: "dev_ops.git_commit",
        arguments_json: "{}",
        policy_tier: "tier_1_local_write",
        dry_run_preview: "git commit -m test",
        status: "pending",
        created_at: "2026-12-17T08:00:04Z",
        resolved_at: null,
      },
    ];

    const editCalls: Array<{ messageId: string; body: Record<string, unknown> }> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/runs/active")) return jsonResponse([]);
      if (url.endsWith("/sessions/s-edit/run")) {
        return jsonResponse({
          active: false,
          run_id: null,
          session_id: "s-edit",
          resource_pool: null,
          status: "idle",
          started_at: null,
          finished_at: null,
          partial_content: "",
          partial_reasoning: "",
          tool_trace: [],
          events: [],
        });
      }
      if (url.endsWith("/sessions/s-edit/messages")) return jsonResponse(messages);
      if (url.endsWith("/sessions/s-edit/messages/m-u1/edit-impact")) {
        return jsonResponse({
          session_id: "s-edit",
          message_id: "m-u1",
          deleted_messages_count: 3,
          later_messages_count: 2,
          pending_approvals_count: 1,
        });
      }
      if (url.endsWith("/sessions/s-edit/messages/m-u1/edit") && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        editCalls.push({ messageId: "m-u1", body });
        pendingApprovals = [];
        messages = [
          {
            id: "m-u1-new",
            session_id: "s-edit",
            role: "user",
            content: String(body.content),
            reasoning_content: null,
            tool_calls_json: null,
            created_at: "2026-12-17T08:01:00Z",
          },
          {
            id: "m-a1-new",
            session_id: "s-edit",
            role: "assistant",
            content: "Regenerated after edit.",
            reasoning_content: null,
            tool_calls_json: null,
            created_at: "2026-12-17T08:01:01Z",
          },
        ];
        const resp: ChatResponse = {
          session_id: "s-edit",
          status: "completed",
          assistant_message: messages[1],
          tool_events: [],
          pending_approvals: [],
        };
        return jsonResponse(resp);
      }
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse(pendingApprovals);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await user.click(await screen.findByText("Edit Flow"));
    await screen.findByText("Initial prompt text");
    expect(screen.getByText("git commit -m test")).toBeInTheDocument();

    // User Copy button copies raw text and resets after 1.5s
    const userCards = document.querySelectorAll(".msg-card.msg-user");
    expect(userCards.length).toBe(2);
    const firstUserActions = within(userCards[0] as HTMLElement);
    await user.click(firstUserActions.getByRole("button", { name: "Copy" }));
    expect(writeTextMock).toHaveBeenCalledWith("Initial prompt text");
    expect(firstUserActions.getByRole("button", { name: "Copied" })).toBeInTheDocument();

    await waitFor(
      () => {
        expect(firstUserActions.getByRole("button", { name: "Copy" })).toBeInTheDocument();
      },
      { timeout: 2200 },
    );

    // Click Edit on first user message -> textarea with unique id/name + impact fetch
    await user.click(firstUserActions.getByRole("button", { name: "Edit" }));
    const editBox = screen.getByLabelText("Edit message") as HTMLTextAreaElement;
    expect(editBox.id).toBe("edit-message-m-u1");
    expect(editBox.name).toBe("edit_message_m-u1");
    expect(editBox.value).toBe("Initial prompt text");

    // Edit text and click Save & Resend -> inline 2-step confirmation
    await user.clear(editBox);
    await user.type(editBox, "Updated prompt text");
    await user.click(screen.getByRole("button", { name: "Save & Resend" }));

    const confirmRegion = await screen.findByRole("region", {
      name: "Confirm message edit impact",
    });
    expect(confirmRegion).toHaveTextContent(
      /This will delete 2 later messages and 1 pending approval and regenerate from here\./i,
    );

    // Click Back -> returns to edit box without sending, then Cancel closes
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByLabelText("Edit message")).toHaveValue("Updated prompt text");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByLabelText("Edit message")).not.toBeInTheDocument();
    expect(editCalls).toHaveLength(0);

    // Re-open Edit, modify, Save & Resend -> Confirm & Resend
    await user.click(
      within(document.querySelectorAll(".msg-card.msg-user")[0] as HTMLElement).getByRole(
        "button",
        { name: "Edit" },
      ),
    );
    const editBoxAgain = screen.getByLabelText("Edit message");
    await user.clear(editBoxAgain);
    await user.type(editBoxAgain, "Confirmed prompt text");
    await user.click(screen.getByRole("button", { name: "Save & Resend" }));
    await user.click(await screen.findByRole("button", { name: "Confirm & Resend" }));

    expect(await screen.findByText("Regenerated after edit.")).toBeInTheDocument();
    expect(screen.getByText("Confirmed prompt text")).toBeInTheDocument();
    expect(screen.queryByText("Follow-up prompt")).not.toBeInTheDocument();
    expect(screen.queryByText("git commit -m test")).not.toBeInTheDocument();
    expect(editCalls).toHaveLength(1);
    expect(editCalls[0]?.body.content).toBe("Confirmed prompt text");
  });

  it("supports zero-impact immediate Edit, Assistant Copy (raw Markdown), Regenerate (instant on latest vs 2-step on earlier), Branch, and Stopped badge", async () => {
    const user = userEvent.setup();
    const writeTextMock = installClipboardSpy();
    let sessions: SessionResponse[] = [
      {
        id: "s-main",
        title: "Main Thread",
        model_profile: "primary",
        created_at: "2026-12-17T08:00:00Z",
        updated_at: "2026-12-17T08:00:00Z",
      },
    ];
    let messagesBySession: Record<string, MessageResponse[]> = {
      "s-main": [
        {
          id: "m-u1",
          session_id: "s-main",
          role: "user",
          content: "First question",
          reasoning_content: null,
          tool_calls_json: null,
          created_at: "2026-12-17T08:00:01Z",
        },
        {
          id: "m-a1",
          session_id: "s-main",
          role: "assistant",
          content: "Answer with **raw** `markdown`",
          reasoning_content: null,
          tool_calls_json: null,
          stopped: true,
          created_at: "2026-12-17T08:00:02Z",
        },
        {
          id: "m-u2",
          session_id: "s-main",
          role: "user",
          content: "Second question",
          reasoning_content: null,
          tool_calls_json: null,
          created_at: "2026-12-17T08:00:03Z",
        },
        {
          id: "m-a2",
          session_id: "s-main",
          role: "assistant",
          content: "Latest reply",
          reasoning_content: null,
          tool_calls_json: null,
          created_at: "2026-12-17T08:00:04Z",
        },
      ],
    };

    const regenerateCalls: string[] = [];
    const branchCalls: string[] = [];
    const editCalls: string[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/runs/active")) return jsonResponse([]);
      if (url.endsWith("/run")) {
        return jsonResponse({
          active: false,
          run_id: null,
          session_id: "s-main",
          resource_pool: null,
          status: "idle",
          started_at: null,
          finished_at: null,
          partial_content: "",
          partial_reasoning: "",
          tool_trace: [],
          events: [],
        });
      }
      if (url.endsWith("/sessions/s-main/messages")) {
        return jsonResponse(messagesBySession["s-main"]);
      }
      if (url.endsWith("/sessions/s-branch-1/messages")) {
        return jsonResponse(messagesBySession["s-branch-1"] ?? []);
      }
      if (url.endsWith("/sessions/s-main/messages/m-u2/edit-impact")) {
        return jsonResponse({
          session_id: "s-main",
          message_id: "m-u2",
          deleted_messages_count: 1,
          later_messages_count: 0,
          pending_approvals_count: 0,
        });
      }
      if (url.endsWith("/sessions/s-main/messages/m-u2/edit") && method === "POST") {
        editCalls.push("m-u2");
        return jsonResponse({
          session_id: "s-main",
          status: "completed",
          assistant_message: null,
          tool_events: [],
          pending_approvals: [],
        });
      }
      if (url.endsWith("/sessions/s-main/messages/m-a2/regenerate") && method === "POST") {
        regenerateCalls.push("m-a2");
        messagesBySession["s-main"] = messagesBySession["s-main"].map((m) =>
          m.id === "m-a2" ? { ...m, content: "Latest reply v2" } : m,
        );
        return jsonResponse({
          session_id: "s-main",
          status: "completed",
          assistant_message: messagesBySession["s-main"][3],
          tool_events: [],
          pending_approvals: [],
        });
      }
      if (url.endsWith("/sessions/s-main/messages/m-a1/regenerate") && method === "POST") {
        regenerateCalls.push("m-a1");
        messagesBySession["s-main"] = [
          messagesBySession["s-main"][0],
          {
            ...messagesBySession["s-main"][1],
            content: "Regenerated earlier turn",
            stopped: false,
          },
        ];
        return jsonResponse({
          session_id: "s-main",
          status: "completed",
          assistant_message: messagesBySession["s-main"][1],
          tool_events: [],
          pending_approvals: [],
        });
      }
      if (url.endsWith("/sessions/s-main/messages/m-a1/branch") && method === "POST") {
        branchCalls.push("m-a1");
        const branched: SessionResponse = {
          id: "s-branch-1",
          title: "Branch: Main Thread",
          model_profile: "primary",
          created_at: "2026-12-17T08:05:00Z",
          updated_at: "2026-12-17T08:05:00Z",
        };
        sessions = [branched, ...sessions];
        messagesBySession["s-branch-1"] = messagesBySession["s-main"].slice(0, 2);
        return jsonResponse(branched, 201);
      }
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await user.click(await screen.findByText("Main Thread"));
    await screen.findByText("Latest reply");

    // Stopped badge rendered on m-a1
    expect(screen.getByText("Stopped")).toBeInTheDocument();

    // Assistant Copy copies raw Markdown
    const assistantCards = document.querySelectorAll(".msg-card.msg-assistant");
    expect(assistantCards).toHaveLength(2);
    const firstAssistant = within(assistantCards[0] as HTMLElement);
    await user.click(firstAssistant.getByRole("button", { name: "Copy" }));
    expect(writeTextMock).toHaveBeenCalledWith("Answer with **raw** `markdown`");
    expect(firstAssistant.getByRole("button", { name: "Copied" })).toBeInTheDocument();

    // Latest assistant turn Regenerate runs immediately without inline confirmation
    const latestAssistant = within(assistantCards[1] as HTMLElement);
    await user.click(latestAssistant.getByRole("button", { name: "Regenerate" }));
    expect(await screen.findByText("Latest reply v2")).toBeInTheDocument();
    expect(regenerateCalls).toEqual(["m-a2"]);

    // Earlier assistant turn Regenerate shows 2-step inline confirm
    const updatedAssistantCards = document.querySelectorAll(".msg-card.msg-assistant");
    const earlierAssistant = within(updatedAssistantCards[0] as HTMLElement);
    await user.click(earlierAssistant.getByRole("button", { name: "Regenerate" }));
    expect(
      earlierAssistant.getByRole("button", {
        name: "Confirm Regenerate — deletes later turns",
      }),
    ).toBeInTheDocument();
    await user.click(earlierAssistant.getByRole("button", { name: "Cancel" }));
    expect(regenerateCalls).toEqual(["m-a2"]);

    // Branch from first assistant message inserts & switches to "Branch: Main Thread"
    await user.click(earlierAssistant.getByRole("button", { name: "Branch" }));
    const rail = screen.getByLabelText("Primary navigation");
    expect(await within(rail).findByText("Branch: Main Thread")).toBeInTheDocument();
    expect(branchCalls).toEqual(["m-a1"]);
    // In branched session, only the 2 messages up to m-a1 are present
    await waitFor(() => {
      expect(screen.queryByText("Second question")).not.toBeInTheDocument();
    });
    expect(screen.getByText("First question")).toBeInTheDocument();

    // Switch back to Main Thread and verify 0-impact Edit submits immediately
    await user.click(screen.getByText("Main Thread"));
    await screen.findByText("Second question");
    const userCards = document.querySelectorAll(".msg-card.msg-user");
    await user.click(
      within(userCards[1] as HTMLElement).getByRole("button", { name: "Edit" }),
    );
    const editBox = screen.getByLabelText("Edit message");
    fireEvent.change(editBox, { target: { value: "Immediate edit" } });
    await user.click(screen.getByRole("button", { name: "Save & Resend" }));
    await waitFor(() => {
      expect(editCalls).toEqual(["m-u2"]);
    });
  });
});
