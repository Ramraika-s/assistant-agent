import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import type { SessionResponse, SessionWsEvent } from "../src/types";

describe("Task 20C — Web UI reasoning_effort persistence and live thinking parity", () => {
  it("shows · High on model pill, persists Medium via PATCH /sessions/{id}, and streams thinking live before collapsing", async () => {
    const user = userEvent.setup();
    const session: SessionResponse = {
      id: "sess-20c-web",
      title: "Web Effort Test",
      model_profile: "primary",
      last_model_id: "primary",
      last_model_available: true,
      mode: "orchestrator",
      coding_mode: "code",
      client_source: "web",
      reasoning_effort: "high",
      created_at: "2026-12-24T00:00:00Z",
      updated_at: "2026-12-24T00:00:00Z",
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787");
    let wsHandlers: {
      onOpen?: () => void;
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
        temperature: 1,
        top_p: 1,
        top_k: 0,
        min_p: 0.01,
        repeat_penalty: 1,
        presence_penalty: 0,
        reasoning_effort: "medium",
        enable_thinking: null,
        display_name: "GPT-OSS",
        short_label: "GPT-OSS (20B)",
        supports_reasoning_effort: true,
        reasoning_efforts: ["low", "medium", "high"],
        supported_reasoning_efforts: ["low", "medium", "high"],
        default_reasoning_effort: "medium",
        thinking_mode: "effort",
        thinking_options: ["low", "medium", "high"],
        default_thinking: "medium",
      },
    ]);
    vi.spyOn(client, "listSessions").mockResolvedValue([session]);
    const updateSpy = vi
      .spyOn(client, "updateSession")
      .mockResolvedValue({ ...session, reasoning_effort: "medium" });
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
    const trigger = await screen.findByRole("button", { name: "Active model selector" });
    expect(trigger).toHaveTextContent("· High");

    await user.click(trigger);
    const group = screen.getByRole("radiogroup", { name: "Reasoning effort" });
    await user.click(within(group).getByRole("radio", { name: "Med" }));
    expect(updateSpy).toHaveBeenCalledWith(session.id, { reasoning_effort: "medium" });
    expect(trigger).toHaveTextContent("· Medium");

    act(() => {
      wsHandlers?.onOpen?.();
      wsHandlers?.onEvent({
        type: "turn_started",
        session_id: session.id,
        model_profile: "primary",
      });
      wsHandlers?.onEvent({
        type: "reasoning_chunk",
        session_id: session.id,
        text: "Planning wave 1.",
        step: 1,
      });
    });

    expect(screen.getByText("Planning wave 1.")).toBeInTheDocument();

    act(() => {
      wsHandlers?.onEvent({
        type: "assistant_message",
        session_id: session.id,
        message_id: "m-20c",
        content: "All set.",
        reasoning_content: "Planning wave 1.",
        tool_trace: [],
      });
    });

    expect(screen.queryByText("Planning wave 1.")).not.toBeInTheDocument();
  });
});
