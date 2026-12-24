import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import type {
  ActiveRunResponse,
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
  {
    name: "cloud_mock",
    model: "cloud_mock",
    temperature: 0.7,
    top_p: 0.9,
    top_k: 0,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 0.0,
    reasoning_effort: null,
    enable_thinking: null,
    display_name: "Cloud API",
    parameter_size: "remote",
    short_label: "Cloud API",
    supports_reasoning_effort: false,
    reasoning_efforts: [],
    default_reasoning_effort: null,
    thinking_mode: "none",
    thinking_options: [],
    default_thinking: null,
    context_window: 128000,
    supports_vision: false,
    supports_tools: true,
    resource_pool: "cloud_api",
    hidden_in_selector: false,
  },
];

describe("RunLifecycleUi — Background Reattach, Stop, Sidebar Pulse & Local GPU Busy Banner", () => {
  beforeEach(() => {
    vi.stubGlobal("WebSocket", undefined);
  });

  it("reattaches on initial load via GET /runs/active, shows sidebar Generating dot, swaps Send->Stop, and handles Stop + Stopped badge", async () => {
    const user = userEvent.setup();
    const sessions: SessionResponse[] = [
      {
        id: "s-run",
        title: "Running Chat",
        model_profile: "primary",
        created_at: "2026-12-17T09:00:00Z",
        updated_at: "2026-12-17T09:00:00Z",
      },
      {
        id: "s-other",
        title: "Idle Chat",
        model_profile: "primary",
        created_at: "2026-12-17T08:50:00Z",
        updated_at: "2026-12-17T08:50:00Z",
      },
    ];

    let isRunning = true;
    let messagesBySession: Record<string, MessageResponse[]> = {
      "s-run": [
        {
          id: "m-u1",
          session_id: "s-run",
          role: "user",
          content: "Long analysis prompt",
          reasoning_content: null,
          tool_calls_json: null,
          created_at: "2026-12-17T09:00:01Z",
        },
      ],
      "s-other": [],
    };
    const stopCalls: string[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/runs/active")) {
        const active: ActiveRunResponse[] = isRunning
          ? [
            {
              run_id: "run-live-1",
              session_id: "s-run",
              resource_pool: "local_gpu",
              status: "running",
              started_at: "2026-12-17T09:00:02Z",
              partial_content: "Buffered partial answer so far.",
              partial_reasoning: "Buffered thinking trace.",
              tool_trace: [
                {
                  call_id: "c-live",
                  tool_name: "fedora_sys.system_info",
                  arguments: {},
                  output: '{"ok": true}',
                  tier: "tier_0_read_only",
                  decision: "auto_allow",
                  duration_ms: 9,
                  status: "completed",
                },
              ],
            },
          ]
          : [];
        return jsonResponse(active);
      }
      if (url.endsWith("/sessions/s-run/run")) {
        return jsonResponse({
          active: isRunning,
          run_id: "run-live-1",
          session_id: "s-run",
          resource_pool: "local_gpu",
          status: isRunning ? "running" : "stopped",
          started_at: "2026-12-17T09:00:02Z",
          finished_at: isRunning ? null : "2026-12-17T09:00:10Z",
          partial_content: isRunning ? "Buffered partial answer so far." : "",
          partial_reasoning: isRunning ? "Buffered thinking trace." : "",
          tool_trace: isRunning
            ? [
              {
                call_id: "c-live",
                tool_name: "fedora_sys.system_info",
                arguments: {},
                output: '{"ok": true}',
                tier: "tier_0_read_only",
                decision: "auto_allow",
                duration_ms: 9,
                status: "completed",
              },
            ]
            : [],
          events: [],
        });
      }
      if (url.endsWith("/sessions/s-other/run")) {
        return jsonResponse({
          active: false,
          run_id: null,
          session_id: "s-other",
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
      if (url.endsWith("/sessions/s-run/stop") && method === "POST") {
        stopCalls.push("s-run");
        isRunning = false;
        const stoppedMsg: MessageResponse = {
          id: "m-stopped-1",
          session_id: "s-run",
          role: "assistant",
          content: "Buffered partial answer so far.",
          reasoning_content: "Buffered thinking trace.",
          tool_calls_json: null,
          stopped: true,
          created_at: "2026-12-17T09:00:10Z",
        };
        messagesBySession["s-run"] = [...messagesBySession["s-run"], stoppedMsg];
        return jsonResponse({
          ok: true,
          session_id: "s-run",
          stopped: true,
          status: "stopped",
          run_id: "run-live-1",
          assistant_message: stoppedMsg,
        });
      }
      if (url.endsWith("/sessions/s-run/messages")) {
        return jsonResponse(messagesBySession["s-run"]);
      }
      if (url.endsWith("/sessions/s-other/messages")) {
        return jsonResponse(messagesBySession["s-other"]);
      }
      if (url.includes("/sessions/") && (init?.method ?? "GET").toUpperCase() === "PATCH") {
        const sid = url.split("/sessions/")[1]?.split("?")[0] ?? "";
        const found = sessions.find((s) => s.id === sid) ?? sessions[0];
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return jsonResponse({ ...found, ...body });
      }
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter initialEntries={["/chat/s-run"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    // Reattached automatically when opening /chat/s-run directly
    expect(await screen.findByText("Buffered partial answer so far.")).toBeInTheDocument();
    expect(await screen.findByText("Long analysis prompt")).toBeInTheDocument();
    expect(screen.getByLabelText("Generating")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Tool Calls \(1\)/i })).toBeInTheDocument();

    // Composer shows Stop button instead of Send
    const stopBtn = screen.getByRole("button", { name: "Stop generation" });
    expect(stopBtn).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send message" })).not.toBeInTheDocument();

    // Switch to Idle Chat -> Option A non-destructive local busy banner appears (no hard lock, no Stop button)
    await user.click(screen.getByText("Idle Chat"));
    expect(await screen.findByText(/A local model run is already active in/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Stop Active Run" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open running chat" })).toBeInTheDocument();

    // Switching to non-local resource pool hides local busy banner and allows Send
    await user.click(screen.getByRole("button", { name: "Active model selector" }));
    const listboxCloud = await screen.findByRole("listbox", { name: "Available models" });
    await user.click(listboxCloud.querySelector('[data-model-name="cloud_mock"]') as HTMLElement);
    await user.type(screen.getByLabelText("Message"), "Cloud prompt");
    expect(screen.getByRole("button", { name: "Send message" })).not.toBeDisabled();
    expect(screen.queryByRole("button", { name: "Open running chat" })).not.toBeInTheDocument();

    // Switch back to local_gpu model -> busy banner returns
    await user.click(screen.getByRole("button", { name: "Active model selector" }));
    const listboxLocal = await screen.findByRole("listbox", { name: "Available models" });
    await user.click(listboxLocal.querySelector('[data-model-name="primary"]') as HTMLElement);
    expect(await screen.findByRole("button", { name: "Open running chat" })).toBeInTheDocument();

    // Open running chat -> returns to s-run and reattaches
    await user.click(screen.getByRole("button", { name: "Open running chat" }));
    expect(await screen.findByRole("button", { name: "Stop generation" })).toBeInTheDocument();
    expect(screen.getByText("Buffered partial answer so far.")).toBeInTheDocument();

    // Stopping directly inside s-run stops s-run and clears the running dot
    await user.click(screen.getByRole("button", { name: "Stop generation" }));

    await waitFor(() => {
      expect(stopCalls).toEqual(["s-run"]);
      expect(screen.queryByLabelText("Generating")).not.toBeInTheDocument();
    });
    expect(await screen.findByText("Stopped")).toBeInTheDocument();
    expect(screen.getByText("Buffered partial answer so far.")).toBeInTheDocument();

    // Switch back to Idle Chat -> busy banner is gone and Send is ready once typed
    await user.click(screen.getByText("Idle Chat"));
    expect(screen.queryByRole("button", { name: "Open running chat" })).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("Message"), "Ready again");
    expect(screen.getByRole("button", { name: "Send message" })).not.toBeDisabled();
  });

  it("shows non-destructive local_lane_busy banner and preserves composer draft on HTTP 409", async () => {
    const user = userEvent.setup();
    const sessions: SessionResponse[] = [
      {
        id: "s-busy-owner",
        title: "Owner Chat",
        model_profile: "primary",
        created_at: "2026-12-17T09:00:00Z",
        updated_at: "2026-12-17T09:00:00Z",
      },
      {
        id: "s-second",
        title: "Second Chat",
        model_profile: "primary",
        created_at: "2026-12-17T09:01:00Z",
        updated_at: "2026-12-17T09:01:00Z",
      },
    ];
    let ownerRunning = false;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/runs/active")) {
        return jsonResponse(
          ownerRunning
            ? [
              {
                run_id: "r-owner",
                session_id: "s-busy-owner",
                session_title: "Owner Chat",
                resource_pool: "local_gpu",
                lane: "local",
                status: "running",
                started_at: "2026-12-17T09:05:00Z",
                partial_content: "",
                partial_reasoning: "",
                tool_trace: [],
              },
            ]
            : [],
        );
      }
      if (url.endsWith("/sessions/s-second/chat") && method === "POST") {
        ownerRunning = true;
        return jsonResponse(
          {
            detail: {
              code: "local_lane_busy",
              active_session_id: "s-busy-owner",
              active_session_title: "Owner Chat",
              active_run_id: "r-owner",
              resource_pool: "local_gpu",
              lane: "local",
              message:
                "A local model run is already active in 'Owner Chat'. Please wait for it to finish before starting another local run, or switch this chat to a cloud model.",
            },
          },
          409,
        );
      }
      if (url.includes("/messages")) return jsonResponse([]);
      if (url.includes("/sessions/") && (init?.method ?? "GET").toUpperCase() === "PATCH") {
        const sid = url.split("/sessions/")[1]?.split("?")[0] ?? "";
        const found = sessions.find((s) => s.id === sid) ?? sessions[0];
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return jsonResponse({ ...found, ...body });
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

    await user.click(await screen.findByText("Second Chat"));
    const input = screen.getByLabelText("Message");
    await user.type(input, "Trigger 409{Enter}");

    expect(await screen.findByRole("button", { name: "Open running chat" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Stop Active Run" })).not.toBeInTheDocument();
    const banner = within(document.querySelector(".agent-local-busy-banner") as HTMLElement);
    expect(banner.getByText(/Owner Chat/i)).toBeInTheDocument();
    expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe("Trigger 409");
  });

  it("handles WebSocket run_snapshot, live content_chunk, and direct composer Stop button", async () => {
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
        id: "s-ws",
        title: "WS Live Run",
        model_profile: "primary",
        created_at: "2026-12-17T09:00:00Z",
        updated_at: "2026-12-17T09:00:00Z",
      },
    ];
    let messages: MessageResponse[] = [
      {
        id: "m-1",
        session_id: "s-ws",
        role: "user",
        content: "Stream test",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T09:00:01Z",
      },
    ];
    let stopCalled = false;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/runs/active")) return jsonResponse([]);
      if (url.endsWith("/sessions/s-ws/run")) {
        return jsonResponse({
          active: false,
          run_id: null,
          session_id: "s-ws",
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
      if (url.endsWith("/sessions/s-ws/stop") && method === "POST") {
        stopCalled = true;
        messages = [
          ...messages,
          {
            id: "m-2",
            session_id: "s-ws",
            role: "assistant",
            content: "Hello world!",
            reasoning_content: "Initial thought",
            tool_calls_json: null,
            stopped: true,
            created_at: "2026-12-17T09:00:05Z",
          },
        ];
        return jsonResponse({
          ok: true,
          session_id: "s-ws",
          stopped: true,
          status: "stopped",
          run_id: "r-ws",
          assistant_message: messages[1],
        });
      }
      if (url.endsWith("/sessions/s-ws/messages")) return jsonResponse(messages);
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

    await user.click(await screen.findByText("WS Live Run"));
    await waitFor(() => expect(sockets).toHaveLength(1));

    const ws = sockets[0];
    ws.onopen?.();
    ws.onmessage?.(
      new MessageEvent("message", {
        data: JSON.stringify({
          type: "run_snapshot",
          run_id: "r-ws",
          session_id: "s-ws",
          resource_pool: "local_gpu",
          status: "running",
          started_at: "2026-12-17T09:00:02Z",
          finished_at: null,
          partial_content: "Hello ",
          partial_reasoning: "Initial thought",
          tool_trace: [],
        }),
      }),
    );

    expect(await screen.findByText("Hello")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop generation" })).toBeInTheDocument();

    ws.onmessage?.(
      new MessageEvent("message", {
        data: JSON.stringify({
          type: "content_chunk",
          session_id: "s-ws",
          text: "world!",
        }),
      }),
    );

    expect(await screen.findByText("Hello world!")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Stop generation" }));
    await waitFor(() => expect(stopCalled).toBe(true));
    expect(await screen.findByText("Stopped")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send message" })).toBeInTheDocument();
  });

  it("allows concurrent cloud:* chat execution without local_gpu busy banner while another session holds local_gpu", async () => {
    const user = userEvent.setup();
    const modelsWithCloud: ModelProfileSummary[] = [
      ...SAMPLE_MODELS,
      {
        name: "cloud:nvidia_nim:llama-3.3",
        model: "meta/llama-3.3-70b-instruct",
        temperature: 1.0,
        top_p: 1.0,
        top_k: 0,
        min_p: 0.0,
        repeat_penalty: 1.0,
        presence_penalty: 0.0,
        reasoning_effort: null,
        enable_thinking: null,
        display_name: "Llama 3.3 70B",
        parameter_size: "FREE",
        short_label: "Llama 3.3 70B",
        supports_reasoning_effort: false,
        reasoning_efforts: [],
        default_reasoning_effort: null,
        thinking_mode: "none",
        thinking_options: [],
        default_thinking: null,
        context_window: 128000,
        supports_vision: false,
        supports_tools: true,
        resource_pool: "cloud:nvidia_nim",
        hidden_in_selector: false,
        is_cloud: true,
        provider_id: "nvidia_nim",
        pool: "free",
        health_status: "healthy",
      },
    ];

    const sessions: SessionResponse[] = [
      {
        id: "s-local-run",
        title: "Local GPU Run",
        model_profile: "primary",
        created_at: "2026-12-17T10:00:00Z",
        updated_at: "2026-12-17T10:00:00Z",
      },
      {
        id: "s-cloud-chat",
        title: "Cloud Parallel Chat",
        model_profile: "cloud:nvidia_nim:llama-3.3",
        created_at: "2026-12-17T10:01:00Z",
        updated_at: "2026-12-17T10:01:00Z",
      },
    ];

    let cloudMessages: MessageResponse[] = [];
    const cloudChatRequests: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(modelsWithCloud);
      if (url.endsWith("/runs/active")) {
        return jsonResponse([
          {
            run_id: "run-local-1",
            session_id: "s-local-run",
            resource_pool: "local_gpu",
            status: "running",
            started_at: "2026-12-17T10:00:01Z",
            partial_content: "Local GPU still streaming...",
            partial_reasoning: "",
            tool_trace: [],
          },
        ]);
      }
      if (url.endsWith("/sessions/s-local-run/run")) {
        return jsonResponse({
          active: true,
          run_id: "run-local-1",
          session_id: "s-local-run",
          resource_pool: "local_gpu",
          status: "running",
          started_at: "2026-12-17T10:00:01Z",
          finished_at: null,
          partial_content: "Local GPU still streaming...",
          partial_reasoning: "",
          tool_trace: [],
          events: [],
        });
      }
      if (url.endsWith("/sessions/s-cloud-chat/run")) {
        return jsonResponse({
          active: false,
          run_id: null,
          session_id: "s-cloud-chat",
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
      if (url.endsWith("/sessions/s-cloud-chat/chat") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        cloudChatRequests.push(body);
        const reply: MessageResponse = {
          id: "m-cloud-a1",
          session_id: "s-cloud-chat",
          role: "assistant",
          content: "Concurrent cloud response!",
          reasoning_content: null,
          tool_calls_json: null,
          created_at: "2026-12-17T10:02:00Z",
        };
        cloudMessages = [
          {
            id: "m-cloud-u1",
            session_id: "s-cloud-chat",
            role: "user",
            content: String(body.content),
            reasoning_content: null,
            tool_calls_json: null,
            created_at: "2026-12-17T10:01:59Z",
          },
          reply,
        ];
        return jsonResponse({
          session_id: "s-cloud-chat",
          status: "completed",
          assistant_message: reply,
          tool_events: [],
          pending_approvals: [],
        });
      }
      if (url.endsWith("/sessions/s-local-run/messages")) return jsonResponse([]);
      if (url.endsWith("/sessions/s-cloud-chat/messages")) return jsonResponse(cloudMessages);
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter initialEntries={["/chat/s-local-run"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    // Initially attached to Local GPU Run via direct route
    expect(await screen.findByText("Local GPU still streaming...")).toBeInTheDocument();

    // Switch to Cloud Parallel Chat -> auto-selects cloud:* model, hides local_gpu busy banner, keeps Send enabled
    await user.click(screen.getByText("Cloud Parallel Chat"));
    await waitFor(() =>
      expect(
        screen
          .getByRole("button", { name: "Active model selector" })
          .querySelector(".model-picker-trigger-name"),
      ).toHaveAttribute("title", expect.stringContaining("Cloud · Free")),
    );
    expect(screen.queryByText(/is currently using the local model/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Thinking level")).not.toBeInTheDocument();

    const input = screen.getByLabelText("Message");
    await user.type(input, "Run cloud query concurrently");
    expect(screen.getByRole("button", { name: "Send message" })).not.toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Send message" }));

    expect(await screen.findByText("Concurrent cloud response!")).toBeInTheDocument();
    expect(cloudChatRequests).toHaveLength(1);
    expect(cloudChatRequests[0]?.model_profile).toBe("cloud:nvidia_nim:llama-3.3");
    // Local GPU session remains active in sidebar while cloud chat ran
    expect(screen.getByLabelText("Generating")).toBeInTheDocument();
  });

  it("reattaches buffered subagent_batches from WebSocket run_snapshot and disables mode toggle while running", async () => {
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
        id: "s-snap-sub",
        title: "Snapshot Subagents",
        model_profile: "primary",
        mode: "orchestrator",
        created_at: "2026-12-17T10:00:00Z",
        updated_at: "2026-12-17T10:00:00Z",
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/runs/active")) return jsonResponse([]);
      if (url.endsWith("/sessions/s-snap-sub/run")) {
        return jsonResponse({
          active: false,
          run_id: null,
          session_id: "s-snap-sub",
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
      if (url.endsWith("/sessions/s-snap-sub/subagents")) {
        return jsonResponse({ session_id: "s-snap-sub", batches: [] });
      }
      if (url.endsWith("/sessions/s-snap-sub/messages")) return jsonResponse([]);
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

    await user.click(await screen.findByText("Snapshot Subagents"));
    await waitFor(() => expect(sockets).toHaveLength(1));

    const ws = sockets[0];
    act(() => {
      ws.onopen?.();
      ws.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "run_snapshot",
            run_id: "r-snap-sub",
            session_id: "s-snap-sub",
            resource_pool: "local_gpu",
            status: "running",
            started_at: "2026-12-17T10:00:01Z",
            finished_at: null,
            partial_content: "Coordinating...",
            partial_reasoning: "",
            tool_trace: [],
            subagent_batches: [
              {
                batch_id: "b-snap-1",
                status: "running",
                runs: [
                  {
                    subagent_id: "sub-snap-1",
                    slot_index: 0,
                    role: "Calendar Subagent",
                    status: "running",
                    model: "primary",
                  },
                  {
                    subagent_id: "sub-snap-2",
                    slot_index: 1,
                    role: "Repo Subagent",
                    status: "completed",
                    model: "cloud:nvidia_nim:llama-3.3",
                    key_label: "Key A",
                    duration_ms: 900,
                  },
                ],
              },
            ],
          }),
        }),
      );
    });

    expect(
      await screen.findByRole("button", {
        name: /Subagents \(2\) · Running 1\/2 · 1 Completed/i,
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("Calendar Subagent")).toBeInTheDocument();
    expect(screen.getByText("Repo Subagent")).toBeInTheDocument();
    expect(screen.getByText("llama-3.3 · Key A")).toBeInTheDocument();

    // Model selector (with Orchestrator flyout) is disabled while streaming
    expect(screen.getByRole("button", { name: "Active model selector" })).toBeDisabled();
  });

  it("preserves optimistic Operator message above Thinking when delayed getMessages returns empty or stale turns", async () => {
    const user = userEvent.setup();
    const sessions: SessionResponse[] = [
      {
        id: "s-opt-existing",
        title: "Existing Chat",
        model_profile: "primary",
        created_at: "2026-12-17T09:00:00Z",
        updated_at: "2026-12-17T09:00:00Z",
      },
    ];
    const priorMessages: MessageResponse[] = [
      {
        id: "m-prior-u1",
        session_id: "s-opt-existing",
        role: "user",
        content: "Earlier prompt",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T09:00:01Z",
      },
      {
        id: "m-prior-a1",
        session_id: "s-opt-existing",
        role: "assistant",
        content: "Earlier reply",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T09:00:02Z",
      },
    ];

    let resolveDelayedMessages!: (res: Response) => void;
    let resolveChat!: (res: Response) => void;
    let newSessionMessagesCalls = 0;
    let newSessionChatFinished = false;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/runs/active")) return jsonResponse([]);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse([]);
      if (url.includes("/connectors")) return jsonResponse({ connectors: [], commands: [] });
      if (url.endsWith("/skills")) return jsonResponse({ skills: [] });
      if (url.includes("/sessions") && !url.includes("/sessions/") && method === "GET") {
        return jsonResponse(sessions);
      }
      if (url.endsWith("/sessions") && method === "POST") {
        const created: SessionResponse = {
          id: "s-opt-new",
          title: "@web_llm what is 2 x 6 ?",
          model_profile: "primary",
          mode: "solo",
          created_at: "2026-12-17T10:00:00Z",
          updated_at: "2026-12-17T10:00:00Z",
        };
        sessions.unshift(created);
        return jsonResponse(created, 201);
      }
      if (url.endsWith("/sessions/s-opt-new/messages")) {
        newSessionMessagesCalls += 1;
        if (newSessionMessagesCalls === 1) {
          // Simulate delayed getMessages() returning [] while /chat is still streaming!
          return new Promise<Response>((resolve) => {
            resolveDelayedMessages = resolve;
          });
        }
        if (newSessionChatFinished) {
          return jsonResponse([
            {
              id: "m-new-u1",
              session_id: "s-opt-new",
              role: "user",
              content: "@web_llm what is 2 x 6 ?",
              reasoning_content: null,
              tool_calls_json: null,
              created_at: "2026-12-17T10:00:01Z",
            },
            {
              id: "m-new-a1",
              session_id: "s-opt-new",
              role: "assistant",
              content: "12",
              reasoning_content: null,
              tool_calls_json: null,
              created_at: "2026-12-17T10:00:02Z",
            },
          ]);
        }
        return jsonResponse([]);
      }
      if (url.endsWith("/sessions/s-opt-new/chat") && method === "POST") {
        return new Promise<Response>((resolve) => {
          resolveChat = resolve;
        });
      }
      if (url.endsWith("/sessions/s-opt-existing/messages")) {
        return jsonResponse(priorMessages);
      }
      if (url.endsWith("/sessions/s-opt-existing/chat") && method === "POST") {
        return new Promise<Response>(() => { });
      }
      if (url.includes("/run")) {
        return jsonResponse({
          active: false,
          run_id: null,
          session_id: "s-opt-new",
          resource_pool: null,
          status: "idle",
          started_at: null,
          finished_at: null,
          partial_content: "",
          partial_reasoning: "",
          tool_trace: [],
        });
      }
      if (url.includes("/context")) {
        return jsonResponse({
          context_usage: {
            session_id: "s-opt-new",
            prompt_tokens: 0,
            context_window: 32768,
            utilization: 0,
            compaction_count: 0,
          },
          compactions: [],
        });
      }
      if (url.includes("/subagents")) return jsonResponse({ batches: [] });
      if (url.includes("/workspace")) return jsonResponse({ attachments: [], repos: [] });
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    // Wait for initial session list to load, then start a new session turn
    expect(await screen.findByText("Existing Chat")).toBeInTheDocument();
    const input = await screen.findByLabelText("Message");
    await user.type(input, "@web_llm what is 2 x 6 ?{Enter}");

    const timeline = screen.getByLabelText("Conversation timeline");
    // Immediately after sending on a new session, Operator message AND Generating appear;
    // BUG-17: no phantom Thinking... flashes before any reasoning_chunk arrives.
    expect(await within(timeline).findByText(/what is 2 x 6 \?/i)).toBeInTheDocument();
    expect(within(timeline).getByText(/Thinking…?\s*·\s*\d+m \d{2}s/)).toBeInTheDocument();
    expect(within(timeline).queryByText("Thinking...")).not.toBeInTheDocument();

    // Delayed getMessages() resolves with [] while stream is still active — Operator message MUST NOT disappear!
    await waitFor(() => expect(resolveDelayedMessages).toBeTypeOf("function"));
    await act(async () => {
      resolveDelayedMessages(jsonResponse([]));
    });

    expect(within(timeline).getByText(/what is 2 x 6 \?/i)).toBeInTheDocument();
    expect(within(timeline).getByText(/Thinking…?\s*·\s*\d+m \d{2}s/)).toBeInTheDocument();
    expect(within(timeline).queryByText("Thinking...")).not.toBeInTheDocument();

    // Now /chat completes and server returns persisted messages -> reconciled cleanly with no duplicate
    newSessionChatFinished = true;
    await act(async () => {
      resolveChat(
        jsonResponse({
          session_id: "s-opt-new",
          status: "completed",
          assistant_message: {
            id: "m-new-a1",
            session_id: "s-opt-new",
            role: "assistant",
            content: "12",
            reasoning_content: null,
            tool_calls_json: null,
            created_at: "2026-12-17T10:00:02Z",
          },
          tool_events: [],
          pending_approvals: [],
          tool_trace: [],
        }),
      );
    });

    expect(await within(timeline).findByText("12")).toBeInTheDocument();
    expect(within(timeline).getAllByText(/what is 2 x 6 \?/i)).toHaveLength(1);

    // Also verify existing session: stale getMessages() returning priorMessages preserves new optimistic Operator turn
    await user.click(screen.getByText("Existing Chat"));
    expect(await within(timeline).findByText("Earlier prompt")).toBeInTheDocument();
    const existingInput = screen.getByLabelText("Message");
    await user.type(existingInput, "Follow-up prompt{Enter}");
    expect(await within(timeline).findByText("Follow-up prompt")).toBeInTheDocument();
    expect(within(timeline).getByText(/Thinking…?\s*·\s*\d+m \d{2}s/)).toBeInTheDocument();
  });
});
