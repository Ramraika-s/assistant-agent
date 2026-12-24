import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import type { SessionResponse, SessionWsEvent } from "../src/types";

describe("Task 20A — Web UI reconnect banner, mid-turn compaction, and Soft Stop composer focus", () => {
  it("shows non-destructive reconnect banner on transient WS drop and focuses empty composer on Soft Stop", async () => {
    const session: SessionResponse = {
      id: "sess-20a",
      title: "Long Orchestrator Build",
      model_profile: "primary",
      last_model_id: "primary",
      last_model_available: true,
      mode: "orchestrator",
      coding_mode: "code",
      client_source: "web",
      created_at: "2026-12-24T00:00:00Z",
      updated_at: "2026-12-24T00:00:00Z",
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787");
    let wsHandlers: {
      onOpen?: () => void;
      onClose?: (event: CloseEvent) => void;
      onError?: () => void;
      onEvent: (event: SessionWsEvent) => void;
    } | null = null;

    vi.spyOn(client, "getHealth").mockResolvedValue({
      status: "ok",
      daemon_host: "127.0.0.1",
      daemon_port: 8787,
      db_path: "runtime/test.db",
      llm_base_url: "http://127.0.0.1:8080/v1",
      llm_reachable: true,
      mcp_servers: {},
    });
    vi.spyOn(client, "getModels").mockResolvedValue([
      {
        name: "primary",
        model: "primary",
        temperature: 0.2,
        top_p: 0.9,
        top_k: 40,
        min_p: 0.05,
        repeat_penalty: 1.0,
        presence_penalty: 0.0,
        reasoning_effort: "medium",
        enable_thinking: null,
        display_name: "Primary",
      },
    ]);
    vi.spyOn(client, "listSessions").mockResolvedValue([session]);
    vi.spyOn(client, "getMessages").mockResolvedValue([]);
    vi.spyOn(client, "listApprovals").mockResolvedValue([]);
    vi.spyOn(client, "getActiveRuns").mockResolvedValue([]);
    vi.spyOn(client, "getSessionRun").mockResolvedValue({
      active: false,
      run_id: null,
      session_id: session.id,
      resource_pool: null,
      status: "idle",
      started_at: null,
      finished_at: null,
      partial_content: "",
      partial_reasoning: "",
      tool_trace: [],
      events: [],
    });
    vi.spyOn(client, "getSessionSubagents").mockResolvedValue({
      session_id: session.id,
      batches: [],
    });
    vi.spyOn(client, "getConnectors").mockResolvedValue({
      connectors: [],
      commands: [],
      total: 0,
      mcp_count: 0,
      builtin_count: 0,
    });
    vi.spyOn(client, "listSkills").mockResolvedValue({
      skills: [],
      skills_dir: "skills",
      revision: 0,
      total: 0,
      enabled_count: 0,
    });
    vi.spyOn(client, "getProfile").mockRejectedValue(new Error("none"));
    vi.spyOn(client, "getWebLlmStatus").mockRejectedValue(new Error("none"));
    vi.spyOn(client, "getCodingPolicy").mockRejectedValue(new Error("none"));
    vi.spyOn(client, "getOrchestratorSettings").mockRejectedValue(new Error("none"));
    vi.spyOn(client, "getCodingChanges").mockRejectedValue(new Error("none"));
    vi.spyOn(client, "connectSessionWebSocket").mockImplementation((_sid, handlers) => {
      wsHandlers = handlers;
      return { close: vi.fn(), readyState: 1, send: vi.fn() } as unknown as WebSocket;
    });

    render(
      <MemoryRouter initialEntries={[`/chat/${session.id}`]}>
        <App client={client} />
      </MemoryRouter>,
    );

    await waitFor(() => expect(wsHandlers).not.toBeNull());
    const textarea = (await screen.findByLabelText("Message")) as HTMLTextAreaElement;

    act(() => {
      wsHandlers?.onOpen?.();
      wsHandlers?.onEvent({
        type: "turn_started",
        session_id: session.id,
        model_profile: "primary",
      });
      wsHandlers?.onEvent({
        type: "run_heartbeat",
        session_id: session.id,
        run_id: "r-1",
        phase: "reading_file",
        detail: "coding.code_read: src/index.ts",
        elapsed_ms: 15_000,
      });
    });

    expect(screen.getAllByText(/Reading file/i).length).toBeGreaterThanOrEqual(1);

    // Mid-turn auto-compaction must NOT unlock or stop the active run!
    act(() => {
      wsHandlers?.onEvent({
        type: "context_compacted",
        session_id: session.id,
        compacted: true,
        reason: "Compacted",
        trigger: "auto",
        mid_turn: true,
        tokens_before: 1800,
        tokens_after: 500,
        messages_compacted: 6,
        tool_outputs_pruned: 2,
        compaction: null,
        context_usage: {
          prompt_tokens: 500,
          context_window: 2048,
          fill_ratio: 0.24,
          auto_compact_threshold: 0.8,
          compaction_count: 1,
          last_compacted_at: "2026-12-24T00:01:00Z",
        },
      });
    });
    expect(textarea).toBeDisabled();

    // Transient WS disconnect must show reconnect banner, NOT [Stopped by user]
    act(() => {
      wsHandlers?.onClose?.({} as CloseEvent);
    });
    expect(screen.getByText(/Connection interrupted — Reconnecting/i)).toBeInTheDocument();
    expect(screen.queryByText(/\[Stopped by user\]/i)).not.toBeInTheDocument();

    // Reconnect clears banner
    act(() => {
      wsHandlers?.onOpen?.();
    });
    expect(screen.queryByText(/Connection interrupted — Reconnecting/i)).not.toBeInTheDocument();

    // Soft Stop clears, unlocks, and focuses empty composer with hint
    act(() => {
      wsHandlers?.onEvent({
        type: "run_paused",
        session_id: session.id,
        reason: "doom_loop",
        message: "Paused on repeated failing tool.",
      });
    });

    expect(
      await screen.findByText(/Paused — send a message to guide the main agent/i),
    ).toBeInTheDocument();
    expect(textarea.value).toBe("");
    expect(textarea).toBeEnabled();
    expect(document.activeElement).toBe(textarea);
  });
});
