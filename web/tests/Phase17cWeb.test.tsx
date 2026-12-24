import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import { TelegramSettingsPage } from "../src/pages/settings/TelegramSettingsPage";
import type { ModelProfileSummary, TelegramStatusResponse } from "../src/types";

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });

const SAMPLE_MODELS: ModelProfileSummary[] = [
  {
    name: "fast",
    model: "qwen3.5-4b",
    temperature: 0.7,
    top_p: 0.8,
    top_k: 20,
    min_p: 0,
    repeat_penalty: 1,
    presence_penalty: 1.5,
    reasoning_effort: null,
    enable_thinking: true,
    display_name: "Qwen 3.5 (4B)",
    short_label: "Qwen 3.5 (4B)",
    parameter_size: "4B",
    supports_reasoning_effort: false,
    reasoning_efforts: [],
    default_reasoning_effort: null,
    thinking_mode: "toggle",
    thinking_options: ["off", "on"],
    default_thinking: "on",
    context_window: 32768,
    supports_vision: true,
    supports_tools: true,
  },
  {
    name: "cloud:nvidia_nim:nemotron-3-nano",
    model: "nemotron-3-nano",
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
    health_status: "healthy",
  },
];

const SAMPLE_HEALTH = {
  status: "ok",
  daemon_host: "127.0.0.1",
  daemon_port: 8787,
  db_path: "runtime/test.db",
  llm_base_url: "http://127.0.0.1:8080/v1",
  llm_reachable: true,
  mcp_servers: { fedora_sys: 9 },
};

class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: (() => void) | null = null;
  readyState = 1;
  sent: string[] = [];

  constructor(public url: string) {
    FakeWebSocket.instances.push(this);
    queueMicrotask(() => this.onopen?.());
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.readyState = 3;
    this.onclose?.();
  }

  emit(payload: unknown) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }
}

describe("Task 17C — Web UI streaming, workspace, session sync & Telegram UX", () => {
  afterEach(() => {
    FakeWebSocket.instances = [];
    vi.unstubAllGlobals();
  });

  it("BUG-15 & BUG-09: bare /chat does not auto-hijack an active run or leak legacy active_workspace", async () => {
    vi.stubGlobal("WebSocket", undefined);
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/coding/policy")) {
        return jsonResponse({
          allowed_directories: ["/home/shivam/Desktop"],
          protected_directories: [],
          block_git_hooks_write: true,
          allowed_commands: [],
          blocked_commands: [],
          sandbox_enabled: true,
          sandbox_network_enabled: true,
          default_coding_mode: "ask",
          active_workspace: "/home/shivam/Desktop/calculator",
        });
      }
      if (url.endsWith("/profile")) {
        return jsonResponse({
          preferred_model: "fast",
          default_reasoning_effort: "on",
          memory_enabled: true,
          auto_episodic_summary: true,
        });
      }
      if (url.endsWith("/runs/active")) {
        return jsonResponse([
          {
            run_id: "r-other",
            session_id: "s-other",
            resource_pool: "cloud_api",
            status: "running",
            started_at: "2026-12-21T00:00:00Z",
            partial_content: "Unrelated background output",
            partial_reasoning: "",
            tool_trace: [],
          },
        ]);
      }
      if (url.includes("/sessions")) {
        return jsonResponse([
          {
            id: "s-other",
            title: "Background Run",
            model_profile: "cloud:nvidia_nim:nemotron-3-nano",
            last_model_id: "cloud:nvidia_nim:nemotron-3-nano",
            last_model_available: true,
            workspace_path: null,
            created_at: "2026-12-21T00:00:00Z",
            updated_at: "2026-12-21T00:00:00Z",
          },
        ]);
      }
      if (url.includes("/approvals")) return jsonResponse([]);
      return jsonResponse({}, 200);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    expect(await screen.findByText("Background Run")).toBeInTheDocument();
    // Stays on fresh /chat — does NOT jump into Background Run's partial output
    expect(screen.queryByText("Unrelated background output")).not.toBeInTheDocument();
    // Legacy global active_workspace ("calculator") MUST NOT leak onto /chat
    expect(screen.queryByText("calculator")).not.toBeInTheDocument();
    expect(screen.getByText("No workspace")).toBeInTheDocument();
  });

  it("BUG-02, BUG-12 & BUG-18: smooth incremental reasoning_chunk, session_updated last_model_id precedence, and neutral error label", async () => {
    vi.stubGlobal("WebSocket", FakeWebSocket);
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.endsWith("/profile")) {
        return jsonResponse({
          preferred_model: "fast",
          default_reasoning_effort: "on",
          memory_enabled: true,
          auto_episodic_summary: true,
        });
      }
      if (url.endsWith("/runs/active")) return jsonResponse([]);
      if (url.endsWith("/sessions/s1/messages")) return jsonResponse([]);
      if (url.endsWith("/sessions/s1/subagents")) return jsonResponse([]);
      if (url.endsWith("/sessions/s1/context")) return jsonResponse(null);
      if (url.endsWith("/sessions/s1/workspace")) {
        return jsonResponse({ attachments: [], repos: [] });
      }
      if (url.endsWith("/sessions/s1/checkpoints")) return jsonResponse([]);
      if (url.includes("/sessions")) {
        return jsonResponse([
          {
            id: "s1",
            title: "Stream Chat",
            model_profile: "fast",
            last_model_id: "cloud:nvidia_nim:nemotron-3-nano",
            last_model_available: true,
            workspace_path: null,
            created_at: "2026-12-21T00:00:00Z",
            updated_at: "2026-12-21T00:00:00Z",
          },
        ]);
      }
      if (url.includes("/approvals")) return jsonResponse([]);
      return jsonResponse({}, 200);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter initialEntries={["/chat/s1"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    await waitFor(() => expect(FakeWebSocket.instances.length).toBeGreaterThan(0));
    const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1];

    // Smooth incremental reasoning_chunk concatenation within step 1 (no \n\n per token)
    await act(async () => {
      ws.emit({ type: "turn_started", session_id: "s1", model_profile: "fast" });
      ws.emit({ type: "reasoning_chunk", session_id: "s1", step: 1, text: "Hello " });
      ws.emit({ type: "reasoning_chunk", session_id: "s1", step: 1, text: "world." });
    });

    const timeline = screen.getByLabelText("Conversation timeline");
    expect(await within(timeline).findByText("Hello world.")).toBeInTheDocument();
    await user.click(within(timeline).getByRole("button", { name: /Thinking\.\.\./i }));
    expect(within(timeline).queryByText("Hello world.")).not.toBeInTheDocument();

    // BUG-12: session_updated prefers last_model_id over model_profile
    await act(async () => {
      ws.emit({
        type: "session_updated",
        session: {
          id: "s1",
          title: "Stream Chat",
          model_profile: "fast",
          last_model_id: "cloud:nvidia_nim:nemotron-3-nano",
          last_model_available: true,
          created_at: "2026-12-21T00:00:00Z",
          updated_at: "2026-12-21T00:00:01Z",
        },
      });
    });
    expect(
      screen.getByRole("button", { name: "Active model selector" }),
    ).toHaveTextContent(/Nemotron 3 Nano/i);

    // BUG-18: Neutral error banner label
    await act(async () => {
      ws.emit({ type: "error", session_id: "s1", detail: "Upstream 503" });
    });
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Inference / Daemon Error:");
    expect(alert).not.toHaveTextContent("Local Inference / Daemon Diagnostic:");
  });

  it("BUG-13: TelegramSettingsPage highlights unsaved whitelist changes and saves allowed_user_ids + enabled together", async () => {
    const user = userEvent.setup();
    let savedStatus: TelegramStatusResponse = {
      configured: false,
      has_token: true,
      token_hint: "...jdvw",
      enabled: false,
      running: false,
      state: "unconfigured",
      bot_username: null,
      allowed_user_ids: [],
      default_model_id: null,
      default_coding_mode: "ask",
      last_error: null,
      active_chat_count: 0,
    };
    const recordedPatches: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.endsWith("/telegram/status") && method === "GET") {
        return jsonResponse(savedStatus);
      }
      if (url.endsWith("/telegram/config") && (method === "PUT" || method === "PATCH")) {
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        recordedPatches.push(body);
        savedStatus = {
          ...savedStatus,
          configured: true,
          enabled: Boolean(body.enabled),
          allowed_user_ids: (body.allowed_user_ids as number[]) ?? [],
          state: body.enabled ? "running" : "disabled",
        };
        return jsonResponse(savedStatus);
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(<TelegramSettingsPage client={client} models={SAMPLE_MODELS} />);

    expect(await screen.findByText(/Saved \(\.\.\.jdvw\)/)).toBeInTheDocument();
    expect(screen.queryByTestId("telegram-unsaved-banner")).not.toBeInTheDocument();

    await user.type(screen.getByLabelText("Numeric User ID"), "123456789");
    await user.click(screen.getByRole("button", { name: "Add ID" }));
    await user.click(screen.getByLabelText("Enable Telegram Bot"));

    // Unsaved banner immediately warns the user with a Save Configuration button
    const banner = screen.getByTestId("telegram-unsaved-banner");
    expect(banner).toHaveTextContent("allowed user IDs");
    expect(banner).toHaveTextContent("enable toggle");

    await user.click(within(banner).getByRole("button", { name: "Save Now" }));
    await waitFor(() => expect(recordedPatches).toHaveLength(1));
    expect(recordedPatches[0]).toMatchObject({
      enabled: true,
      allowed_user_ids: [123456789],
    });
    expect(await screen.findByText("Telegram configuration saved.")).toBeInTheDocument();
    expect(screen.queryByTestId("telegram-unsaved-banner")).not.toBeInTheDocument();
  });
});
