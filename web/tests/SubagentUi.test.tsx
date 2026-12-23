import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import type {
  ApprovalResponse,
  HealthResponse,
  MessageResponse,
  ModelProfileSummary,
  SessionResponse,
  SubagentBatchResponse,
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
  mcp_servers: { google: 5, github: 6 },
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

describe("SubagentUi — Mode Toggle, Live & Persisted Subagent Trace Cards & Jump to Approval (Task 11.3B)", () => {
  beforeEach(() => {
    vi.stubGlobal("WebSocket", undefined);
  });

  it("toggles Solo <-> Orchestrator via PATCH /sessions/{id}, shows Orch pill in Sidebar, and preserves mode across session switches", async () => {
    const user = userEvent.setup();
    let sessions: SessionResponse[] = [
      {
        id: "s-solo",
        title: "Solo Chat",
        model_profile: "primary",
        mode: "solo",
        created_at: "2026-12-17T10:00:00Z",
        updated_at: "2026-12-17T10:00:00Z",
      },
      {
        id: "s-orch",
        title: "Orch Chat",
        model_profile: "primary",
        mode: "orchestrator",
        created_at: "2026-12-17T10:01:00Z",
        updated_at: "2026-12-17T10:01:00Z",
      },
    ];
    const patchBodies: Array<{ url: string; body: Record<string, unknown> }> = [];
    const chatBodies: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/runs/active")) return jsonResponse([]);
      if (url.includes("/subagents")) {
        return jsonResponse({ session_id: "s-solo", batches: [] });
      }
      if (url.includes("/messages")) return jsonResponse([]);
      if (url.endsWith("/sessions/s-solo") && method === "PATCH") {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        patchBodies.push({ url, body });
        sessions = sessions.map((s) =>
          s.id === "s-solo"
            ? {
                ...s,
                ...(body.mode !== undefined ? { mode: body.mode as "solo" | "orchestrator" } : {}),
                ...(body.last_model_id !== undefined
                  ? { last_model_id: body.last_model_id as string }
                  : {}),
              }
            : s,
        );
        return jsonResponse(sessions[0]);
      }
      if (url.endsWith("/sessions/s-solo/chat") && method === "POST") {
        chatBodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
        return jsonResponse({
          session_id: "s-solo",
          status: "completed",
          assistant_message: null,
          tool_events: [],
          pending_approvals: [],
          subagent_batches: [],
        });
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

    // Sidebar shows Orch pill on Orch Chat initially
    const orchRow = (await screen.findByText("Orch Chat")).closest("li")!;
    expect(within(orchRow).getByText("Orch")).toBeInTheDocument();

    // Select Solo Chat -> model selector shows no "Orch ·" prefix
    await user.click(screen.getByText("Solo Chat"));
    const modelTrigger = screen.getByRole("button", { name: "Active model selector" });
    expect(modelTrigger).not.toHaveTextContent("Orch ·");

    // Switch Solo -> Orchestrator via ModelPickerPopover Orchestrator flyout -> sends PATCH /sessions/s-solo
    await user.click(modelTrigger);
    await user.hover(screen.getByRole("button", { name: /Orchestrator/i }));
    const flyout = await screen.findByRole("listbox", { name: "Orchestrator lead models" });
    await user.click(within(flyout).getByRole("option", { name: /GPT-OSS|primary/i }));
    await waitFor(() => {
      expect(patchBodies.some((p) => p.url.endsWith("/sessions/s-solo") && p.body.mode === "orchestrator")).toBe(true);
    });
    expect(screen.getByRole("button", { name: "Active model selector" })).toHaveTextContent(
      "Orch ·",
    );

    // Send message -> passes mode="orchestrator"
    await user.type(screen.getByLabelText("Message"), "Coordinate inbox & repo{Enter}");
    await waitFor(() => expect(chatBodies).toHaveLength(1));
    expect(chatBodies[0]?.mode).toBe("orchestrator");

    // Switch to Orch Chat (orchestrator) and back -> remains orchestrator
    await user.click(screen.getByText("Orch Chat"));
    expect(screen.getByRole("button", { name: "Active model selector" })).toHaveTextContent(
      "Orch ·",
    );
    await user.click(screen.getByText("Solo Chat"));
    expect(screen.getByRole("button", { name: "Active model selector" })).toHaveTextContent(
      "Orch ·",
    );
  });

  it("renders live WebSocket subagent batches, expandable per-subagent details, and jumps ApprovalDeck via Review Approval ->", async () => {
    const user = userEvent.setup();
    const sockets: Array<{
      onopen: (() => void) | null;
      onmessage: ((ev: MessageEvent) => void) | null;
      onclose: (() => void) | null;
      onerror: (() => void) | null;
      close: () => void;
      send: (data: string) => void;
    }> = [];

    class MockWebSocket {
      onopen: (() => void) | null = null;
      onmessage: ((ev: MessageEvent) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      readyState = 1;
      close = vi.fn();
      send = vi.fn();
      constructor(url: string) {
        if (url.includes("/ws/sessions/")) {
          sockets.push(this);
        }
      }
    }
    vi.stubGlobal("WebSocket", MockWebSocket);

    const sessions: SessionResponse[] = [
      {
        id: "s-live-sub",
        title: "Parallel Triage",
        model_profile: "primary",
        mode: "orchestrator",
        created_at: "2026-12-17T11:00:00Z",
        updated_at: "2026-12-17T11:00:00Z",
      },
    ];

    const largeToolOutput = Array.from({ length: 35 }, (_, i) => `Line ${i + 1}: log detail`).join(
      "\n",
    );

    const persistedBatches: SubagentBatchResponse[] = [
      {
        id: "batch-live-1",
        session_id: "s-live-sub",
        parent_turn_user_message_id: "m-u1",
        coordinator_tool_call_id: "call-orch-1",
        coordinator_model_profile: "primary",
        status: "awaiting_approval",
        created_at: "2026-12-17T11:00:02Z",
        updated_at: "2026-12-17T11:00:05Z",
        runs: [
          {
            id: "sub-mail",
            batch_id: "batch-live-1",
            session_id: "s-live-sub",
            slot_index: 0,
            role: "Mail Subagent",
            goal: "Summarize unread emails and draft a reply",
            connectors: ["google"],
            model_profile: "cloud:nvidia_nim:kimi-k3.1-pro",
            provider_id: "nvidia_nim",
            key_id: "k1",
            key_label: "NIM Key 1",
            status: "completed",
            pending_approval_id: null,
            tool_trace: [
              {
                call_id: "tc-1",
                tool_name: "google.gmail_list",
                arguments: { max_results: 5 },
                output: largeToolOutput,
                tier: "tier_0_read_only",
                decision: "auto_allow",
                duration_ms: 120,
                status: "completed",
              },
            ],
            summary: "Found 2 priority emails.",
            error: null,
            duration_ms: 1400,
            created_at: "2026-12-17T11:00:02Z",
            updated_at: "2026-12-17T11:00:04Z",
          },
          {
            id: "sub-repo",
            batch_id: "batch-live-1",
            session_id: "s-live-sub",
            slot_index: 1,
            role: "Repo Subagent",
            goal: "Create tracking issue in org/repo",
            connectors: ["github"],
            model_profile: "cloud:nvidia_nim:llama-3.3-70b",
            provider_id: "nvidia_nim",
            key_id: "k2",
            key_label: "NIM Key 2",
            status: "awaiting_approval",
            pending_approval_id: "ap-repo-2",
            tool_trace: [],
            summary: null,
            error: null,
            duration_ms: 850,
            created_at: "2026-12-17T11:00:02Z",
            updated_at: "2026-12-17T11:00:05Z",
          },
        ],
      },
    ];

    const messages: MessageResponse[] = [
      {
        id: "m-u1",
        session_id: "s-live-sub",
        role: "user",
        content: "Triage mail and open a GitHub issue",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T11:00:01Z",
      },
    ];

    const approvals: ApprovalResponse[] = [
      {
        id: "ap-other-1",
        audit_id: "aud-1",
        session_id: "s-live-sub",
        tool_name: "google.gmail_send",
        arguments_json: JSON.stringify({ to: "x@example.com", subject: "Hi", body: "Hello" }),
        policy_tier: "tier_3_external_send",
        dry_run_preview: null,
        status: "pending",
        created_at: "2026-12-17T11:00:04Z",
        resolved_at: null,
        payload_sha256: "b".repeat(64),
        requires_send_pin: true,
        batch_id: "batch-live-1",
        subagent_id: "sub-mail",
        subagent_role: "Mail Subagent",
        subagent_model: "cloud:nvidia_nim:kimi-k3.1-pro",
      },
      {
        id: "ap-repo-2",
        audit_id: "aud-2",
        session_id: "s-live-sub",
        tool_name: "github.create_issue",
        arguments_json: JSON.stringify({
          repo: "org/repo",
          title: "Follow up on email",
          body: "Details inside",
        }),
        policy_tier: "tier_1_local_write",
        dry_run_preview: null,
        status: "pending",
        created_at: "2026-12-17T11:00:05Z",
        resolved_at: null,
        batch_id: "batch-live-1",
        subagent_id: "sub-repo",
        subagent_role: "Repo Subagent",
        subagent_model: "cloud:nvidia_nim:llama-3.3-70b",
      },
    ];

    let subagentCalls = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/runs/active")) return jsonResponse([]);
      if (url.endsWith("/sessions/s-live-sub/run")) {
        return jsonResponse({
          active: false,
          run_id: null,
          session_id: "s-live-sub",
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
      if (url.endsWith("/sessions/s-live-sub/subagents")) {
        subagentCalls += 1;
        return jsonResponse({
          session_id: "s-live-sub",
          batches: subagentCalls > 1 ? persistedBatches : [],
        });
      }
      if (url.endsWith("/sessions/s-live-sub/messages")) return jsonResponse(messages);
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse(approvals);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await user.click(await screen.findByText("Parallel Triage"));
    await waitFor(() => expect(sockets).toHaveLength(1));

    const ws = sockets[0];
    act(() => {
      ws.onopen?.();
    });

    // Emit turn_started + subagent_batch_started
    act(() => {
      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "turn_started",
            session_id: "s-live-sub",
            model_profile: "primary",
          }),
        }),
      );

      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "subagent_batch_started",
            session_id: "s-live-sub",
            batch_id: "batch-live-1",
            tasks: [
              {
                subagent_id: "sub-mail",
                slot_index: 0,
                role: "Mail Subagent",
                goal: "Summarize unread emails and draft a reply",
                connectors: ["google"],
                model: "cloud:nvidia_nim:kimi-k3.1-pro",
                provider_id: "nvidia_nim",
                key_id: "k1",
                key_label: "NIM Key 1",
                status: "queued",
              },
              {
                subagent_id: "sub-repo",
                slot_index: 1,
                role: "Repo Subagent",
                goal: "Create tracking issue in org/repo",
                connectors: ["github"],
                model: "cloud:nvidia_nim:llama-3.3-70b",
                provider_id: "nvidia_nim",
                key_id: "k2",
                key_label: "NIM Key 2",
                status: "queued",
              },
            ],
          }),
        }),
      );
    });

    expect(
      await screen.findByRole("button", { name: /Subagents \(2\) · Running 2\/2/i }),
    ).toBeInTheDocument();

    // Emit subagent_status updates
    act(() => {
      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "subagent_status",
            session_id: "s-live-sub",
            batch_id: "batch-live-1",
            subagent_id: "sub-mail",
            slot_index: 0,
            role: "Mail Subagent",
            status: "completed",
            model: "cloud:nvidia_nim:kimi-k3.1-pro",
            provider_id: "nvidia_nim",
            key_id: "k1",
            key_label: "NIM Key 1",
            summary: "Found 2 priority emails.",
            duration_ms: 1400,
          }),
        }),
      );

      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "subagent_status",
            session_id: "s-live-sub",
            batch_id: "batch-live-1",
            subagent_id: "sub-repo",
            slot_index: 1,
            role: "Repo Subagent",
            status: "awaiting_approval",
            model: "cloud:nvidia_nim:llama-3.3-70b",
            provider_id: "nvidia_nim",
            key_id: "k2",
            key_label: "NIM Key 2",
            pending_approval_id: "ap-repo-2",
            duration_ms: 850,
          }),
        }),
      );

      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "approval_required",
            approval_id: "ap-repo-2",
            audit_id: "aud-2",
            session_id: "s-live-sub",
            tool_name: "github.create_issue",
            policy_tier: "tier_1_local_write",
            dry_run_preview: null,
            batch_id: "batch-live-1",
            subagent_id: "sub-repo",
            subagent_role: "Repo Subagent",
            subagent_model: "cloud:nvidia_nim:llama-3.3-70b",
          }),
        }),
      );
    });

    expect(
      await screen.findByRole("button", {
        name: /Subagents \(2\) · 1 Completed · 1 Awaiting Approval/i,
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("kimi-k3.1-pro · NIM Key 1")).toBeInTheDocument();
    expect(screen.getByText("1.4s")).toBeInTheDocument();
    expect(screen.getByText("llama-3.3-70b · NIM Key 2")).toBeInTheDocument();

    // Expand Mail Subagent card -> displays goal, @google pill, summary, and truncated Tool Calls dropdown
    const mailToggle = screen.getByRole("button", { name: /Mail Subagent/i });
    await user.click(mailToggle);
    expect(screen.getByText("Summarize unread emails and draft a reply")).toBeInTheDocument();
    expect(screen.getByText("@google")).toBeInTheDocument();
    expect(screen.getByText("Found 2 priority emails.")).toBeInTheDocument();

    // Expand subagent's Tool Calls (1) -> truncated large output + Expand Full Output
    await user.click(screen.getByRole("button", { name: /Tool Calls \(1\)/i }));
    await user.click(screen.getByRole("button", { name: /google\.gmail_list/i }));
    await user.click(screen.getByRole("button", { name: /Tool Output/i }));
    expect(screen.getByText(/… \(truncated\)/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Expand Full Output" }));
    expect(screen.getByText(/Line 35: log detail/)).toBeInTheDocument();

    // ApprovalDeck starts at Card #1 (Mail Subagent)
    expect(screen.getByText("Pending Approvals · 1 of 2")).toBeInTheDocument();

    // Click "Review Approval →" on Repo Subagent -> jumps ApprovalDeck directly to Card #2!
    await user.click(screen.getByRole("button", { name: /Review Approval/i }));
    expect(screen.getByText("Pending Approvals · 2 of 2")).toBeInTheDocument();
    expect(screen.getByText("Subagent: Repo Subagent · llama-3.3-70b")).toBeInTheDocument();
  });

  it("renders persisted subagent batches loaded via GET /sessions/{id}/subagents on session load", async () => {
    const user = userEvent.setup();
    const sessions: SessionResponse[] = [
      {
        id: "s-hist",
        title: "Historical Batch",
        model_profile: "primary",
        mode: "orchestrator",
        created_at: "2026-12-17T08:00:00Z",
        updated_at: "2026-12-17T08:05:00Z",
      },
    ];
    const batch: SubagentBatchResponse = {
      id: "batch-hist-1",
      session_id: "s-hist",
      parent_turn_user_message_id: "m-hist-u1",
      coordinator_tool_call_id: "call-hist-1",
      coordinator_model_profile: "primary",
      status: "completed",
      created_at: "2026-12-17T08:01:00Z",
      updated_at: "2026-12-17T08:02:00Z",
      runs: [
        {
          id: "sub-hist-1",
          batch_id: "batch-hist-1",
          session_id: "s-hist",
          slot_index: 0,
          role: "System Subagent",
          goal: "Check systemd units",
          connectors: ["fedora_sys"],
          model_profile: "primary",
          provider_id: null,
          key_id: null,
          key_label: null,
          status: "completed",
          pending_approval_id: null,
          tool_trace: [],
          summary: "All units healthy.",
          error: null,
          duration_ms: 420,
          created_at: "2026-12-17T08:01:00Z",
          updated_at: "2026-12-17T08:02:00Z",
        },
      ],
    };

    const messages: MessageResponse[] = [
      {
        id: "m-hist-u1",
        session_id: "s-hist",
        role: "user",
        content: "Check system health",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T08:01:00Z",
      },
      {
        id: "m-hist-a1",
        session_id: "s-hist",
        role: "assistant",
        content: "Everything is healthy.",
        reasoning_content: null,
        tool_calls_json: null,
        subagent_batches: [batch],
        created_at: "2026-12-17T08:02:00Z",
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/runs/active")) return jsonResponse([]);
      if (url.endsWith("/sessions/s-hist/subagents")) {
        return jsonResponse({ session_id: "s-hist", batches: [batch] });
      }
      if (url.endsWith("/sessions/s-hist/messages")) return jsonResponse(messages);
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

    await user.click(await screen.findByText("Historical Batch"));

    // Historical completed batch renders attached to the assistant turn (collapsed by default)
    const batchToggle = await screen.findByRole("button", {
      name: /Subagents \(1\) · 1 Completed/i,
    });
    expect(batchToggle).toHaveAttribute("aria-expanded", "false");

    await user.click(batchToggle);
    expect(screen.getByText("System Subagent")).toBeInTheDocument();
    expect(screen.getByText("primary · Local")).toBeInTheDocument();
    expect(screen.getByText("420 ms")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /System Subagent/i }));
    expect(screen.getByText("Check systemd units")).toBeInTheDocument();
    expect(screen.getByText("@fedora_sys")).toBeInTheDocument();
    expect(screen.getByText("All units healthy.")).toBeInTheDocument();
  });

  it("renders expanded subagent SUMMARY through MarkdownContent (tables, bold, inline code)", async () => {
    const user = userEvent.setup();
    const sessions: SessionResponse[] = [
      {
        id: "s-md",
        title: "Markdown Summary",
        model_profile: "primary",
        mode: "orchestrator",
        created_at: "2026-12-17T08:00:00Z",
        updated_at: "2026-12-17T08:05:00Z",
      },
    ];
    const markdownSummary = [
      "**Audit Complete** for `systemd`:",
      "",
      "| Unit | State |",
      "| --- | --- |",
      "| daemon.service | active |",
    ].join("\n");

    const batch: SubagentBatchResponse = {
      id: "batch-md-1",
      session_id: "s-md",
      parent_turn_user_message_id: "m-md-u1",
      coordinator_tool_call_id: "call-md-1",
      coordinator_model_profile: "primary",
      status: "completed",
      created_at: "2026-12-17T08:01:00Z",
      updated_at: "2026-12-17T08:02:00Z",
      runs: [
        {
          id: "sub-md-1",
          batch_id: "batch-md-1",
          session_id: "s-md",
          slot_index: 0,
          role: "Markdown Worker",
          goal: "Render structured table summary",
          connectors: [],
          model_profile: "primary",
          provider_id: null,
          key_id: null,
          key_label: null,
          status: "completed",
          pending_approval_id: null,
          tool_trace: [],
          summary: markdownSummary,
          error: null,
          duration_ms: 310,
          created_at: "2026-12-17T08:01:00Z",
          updated_at: "2026-12-17T08:02:00Z",
        },
      ],
    };

    const messages: MessageResponse[] = [
      {
        id: "m-md-u1",
        session_id: "s-md",
        role: "user",
        content: "Summarize units",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T08:01:00Z",
      },
      {
        id: "m-md-a1",
        session_id: "s-md",
        role: "assistant",
        content: "Done.",
        reasoning_content: null,
        tool_calls_json: null,
        subagent_batches: [batch],
        created_at: "2026-12-17T08:02:00Z",
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/runs/active")) return jsonResponse([]);
      if (url.endsWith("/sessions/s-md/subagents")) {
        return jsonResponse({ session_id: "s-md", batches: [batch] });
      }
      if (url.endsWith("/sessions/s-md/messages")) return jsonResponse(messages);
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

    await user.click(await screen.findByText("Markdown Summary"));
    await user.click(await screen.findByRole("button", { name: /Subagents \(1\) · 1 Completed/i }));
    await user.click(screen.getByRole("button", { name: /Markdown Worker/i }));

    const table = screen.getByRole("table");
    expect(within(table).getByRole("columnheader", { name: "Unit" })).toBeInTheDocument();
    expect(within(table).getByRole("cell", { name: "daemon.service" })).toBeInTheDocument();
    expect(screen.queryByText(/\| Unit \| State \|/)).not.toBeInTheDocument();
    expect(screen.getByText("Audit Complete").tagName).toBe("STRONG");
  });
});
