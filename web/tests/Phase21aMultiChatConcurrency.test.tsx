import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import type {
  ActiveRunResponse,
  HealthResponse,
  ModelProfileSummary,
  SessionResponse,
} from "../src/types";

const HEALTH: HealthResponse = {
  status: "ok",
  daemon_host: "127.0.0.1",
  daemon_port: 8787,
  db_path: "runtime/test.db",
  llm_base_url: "http://127.0.0.1:8080/v1",
  llm_reachable: true,
  mcp_servers: {},
};

const MODELS: ModelProfileSummary[] = [
  {
    name: "primary",
    model: "primary",
    display_name: "GPT-OSS",
    short_label: "GPT-OSS (20B)",
    temperature: 1,
    top_p: 1,
    top_k: 0,
    min_p: 0.01,
    repeat_penalty: 1,
    presence_penalty: 0,
    reasoning_effort: "medium",
    enable_thinking: null,
    resource_pool: "local_gpu",
    is_cloud: false,
  },
  {
    name: "cloud:nim:test",
    model: "cloud:nim:test",
    display_name: "Cloud Test",
    short_label: "Cloud Test",
    temperature: 0.7,
    top_p: 1,
    top_k: 0,
    min_p: 0,
    repeat_penalty: 1,
    presence_penalty: 0,
    reasoning_effort: null,
    enable_thinking: null,
    resource_pool: "cloud:nim",
    is_cloud: true,
  },
];

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Phase 21A — Web Multi-Chat Concurrency", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("keeps active cloud run alive on + New Chat/switch, warns on same workspace, preserves draft on 409, and auto-dismisses on run_finished", async () => {
    const user = userEvent.setup();
    const globalSockets: Array<{
      onmessage: ((ev: MessageEvent) => void) | null;
      onopen: (() => void) | null;
      onclose: (() => void) | null;
      close: () => void;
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
        if (url.includes("/ws/events")) {
          globalSockets.push(this);
        }
        queueMicrotask(() => this.onopen?.());
      }
    }
    vi.stubGlobal("WebSocket", MockWebSocket);

    const stopCalls: string[] = [];
    const sessions: SessionResponse[] = [
      {
        id: "s-cloud-a",
        title: "Cloud Chat A",
        model_profile: "cloud:nim:test",
        workspace_path: "/tmp/shared-ws",
        created_at: "2026-12-24T09:00:00Z",
        updated_at: "2026-12-24T09:00:00Z",
      },
      {
        id: "s-cloud-b",
        title: "Cloud Chat B",
        model_profile: "cloud:nim:test",
        workspace_path: "/tmp/shared-ws",
        created_at: "2026-12-24T09:01:00Z",
        updated_at: "2026-12-24T09:01:00Z",
      },
      {
        id: "s-local-b",
        title: "Local Chat B",
        model_profile: "primary",
        workspace_path: "/tmp/other-ws",
        created_at: "2026-12-24T09:02:00Z",
        updated_at: "2026-12-24T09:02:00Z",
      },
    ];
    let activeRuns: ActiveRunResponse[] = [
      {
        run_id: "r-cloud-a",
        session_id: "s-cloud-a",
        session_title: "Cloud Chat A",
        resource_pool: "cloud:nim",
        lane: "cloud",
        workspace_path: "/tmp/shared-ws",
        status: "running",
        started_at: "2026-12-24T09:05:00Z",
        partial_content: "",
        partial_reasoning: "",
        tool_trace: [],
      },
    ];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.endsWith("/health")) return jsonResponse(HEALTH);
      if (url.endsWith("/models")) return jsonResponse(MODELS);
      if (url.endsWith("/runs/active")) return jsonResponse(activeRuns);
      if (url.includes("/stop") && method === "POST") {
        stopCalls.push(url);
        return jsonResponse({ ok: true, stopped: true, status: "stopped" });
      }
      if (url.endsWith("/sessions/s-local-b/chat") && method === "POST") {
        return jsonResponse(
          {
            detail: {
              code: "local_lane_busy",
              active_session_id: "s-local-owner",
              active_session_title: "Local Owner",
              active_run_id: "r-local-owner",
              resource_pool: "local_gpu",
              lane: "local",
              message:
                "A local model run is already active in 'Local Owner'. Please wait for it to finish before starting another local run, or switch this chat to a cloud model.",
            },
          },
          409,
        );
      }
      if (url.includes("/sessions/") && url.endsWith("/run")) {
        const sid = url.split("/sessions/")[1]?.split("/run")[0] ?? "";
        const found = activeRuns.find((r) => r.session_id === sid);
        return jsonResponse(
          found
            ? { ...found, active: true, finished_at: null, events: [] }
            : { active: false, session_id: sid, status: "idle", partial_content: "", partial_reasoning: "", tool_trace: [], events: [] },
        );
      }
      if (url.includes("/messages")) return jsonResponse([]);
      if (url.includes("/sessions/") && method === "PATCH") {
        const sid = url.split("/sessions/")[1]?.split("?")[0] ?? "";
        const found = sessions.find((s) => s.id === sid) ?? sessions[0];
        return jsonResponse({ ...found, ...JSON.parse(String(init?.body ?? "{}")) });
      }
      if (url.includes("/sessions")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter initialEntries={["/chat/s-cloud-a"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    // Sidebar pulse dot is visible for running Cloud Chat A
    expect(await screen.findByLabelText("Generating")).toBeInTheDocument();

    // Clicking + New Chat must NOT cancel the active run
    await user.click(screen.getByRole("button", { name: "New Chat" }));
    expect(stopCalls).toEqual([]);

    // Switching to Cloud Chat B (same workspace_path) shows non-blocking warning without disabling Send
    await user.click(screen.getByText("Cloud Chat B"));
    expect(
      await screen.findByText(/Another chat \(‘Cloud Chat A’\) is actively working in this workspace/i),
    ).toBeInTheDocument();
    await user.type(screen.getByLabelText("Message"), "Parallel cloud message");
    expect(screen.getByRole("button", { name: "Send message" })).not.toBeDisabled();
    expect(stopCalls).toEqual([]);

    // Switching to Local Chat B and hitting HTTP 409 local_lane_busy preserves exact typed composer text
    await user.click(screen.getByText("Local Chat B"));
    const input = screen.getByLabelText("Message") as HTMLTextAreaElement;
    await user.clear(input);
    await user.type(input, "Preserve this exact draft{Enter}");

    expect(
      await screen.findByText(/A local model run is already active in ‘Local Owner’/i),
    ).toBeInTheDocument();
    expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe(
      "Preserve this exact draft",
    );

    // Deliver run_finished over /ws/events -> busy banner auto-dismisses
    activeRuns = [];
    await act(async () => {
      for (const sock of globalSockets) {
        sock.onmessage?.({
          data: JSON.stringify({
            type: "run_finished",
            session_id: "s-local-owner",
            run_id: "r-local-owner",
            lane: "local",
            status: "completed",
          }),
        } as MessageEvent);
      }
    });
    await waitFor(() => {
      expect(
        screen.queryByText(/A local model run is already active in ‘Local Owner’/i),
      ).not.toBeInTheDocument();
    });
  });
});
