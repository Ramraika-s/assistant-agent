import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { ChatWorkspace } from "../src/components/chat/ChatWorkspace";
import { DaemonApiClient } from "../src/lib/api";
import type { SessionResponse, SessionWsEvent } from "../src/types";

describe("Task 19C — Web UI live global session sync & missing-workspace banner", () => {
  it("updates session sidebar live on global session_created and session_deleted events", async () => {
    const initialSession: SessionResponse = {
      id: "sess-keep",
      title: "Existing Chat",
      model_profile: "primary",
      last_model_id: "primary",
      last_model_available: true,
      mode: "solo",
      coding_mode: "ask",
      client_source: "web",
      created_at: "2026-12-23T00:00:00Z",
      updated_at: "2026-12-23T00:00:00Z",
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787");
    let globalOnEvent: ((ev: SessionWsEvent) => void) | null = null;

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
    vi.spyOn(client, "listSessions").mockResolvedValue([initialSession]);
    vi.spyOn(client, "listApprovals").mockResolvedValue([]);
    vi.spyOn(client, "getActiveRuns").mockResolvedValue([]);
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
    vi.spyOn(client, "connectGlobalEventsWebSocket").mockImplementation((handlers) => {
      globalOnEvent = handlers.onEvent;
      return { close: vi.fn() } as unknown as WebSocket;
    });

    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    expect(await screen.findByText("Existing Chat")).toBeInTheDocument();
    await waitFor(() => expect(globalOnEvent).not.toBeNull());

    act(() => {
      globalOnEvent!({
        type: "session_created",
        session: {
          ...initialSession,
          id: "sess-from-ide",
          title: "Fresh IDE Chat",
          client_source: "ide",
        },
      });
    });
    expect(await screen.findByText("Fresh IDE Chat")).toBeInTheDocument();

    act(() => {
      globalOnEvent!({ type: "session_deleted", session_id: "sess-from-ide" });
    });
    await waitFor(() => {
      expect(screen.queryByText("Fresh IDE Chat")).not.toBeInTheDocument();
    });
  });

  it("renders missing-workspace banner with Detach Workspace and Pick Folder while keeping history readable", () => {
    const onClear = vi.fn();
    const onAttach = vi.fn();
    render(
      <ChatWorkspace
        activeSessionId="sess-old"
        activeSessionTitle="Legacy Calculator Chat"
        workspacePath="/home/user/Desktop/deleted-calculator"
        workspaceExists={false}
        activeWorkspace="/home/user/Desktop/deleted-calculator"
        onClearWorkspaceFolder={onClear}
        onAttachFolder={onAttach}
        messages={[
          {
            id: "m1",
            session_id: "sess-old",
            role: "user",
            content: "Historic prompt stays visible",
            reasoning_content: null,
            tool_calls_json: null,
            created_at: "2026-12-20T00:00:00Z",
          },
        ]}
        toolEvents={[]}
        pendingApprovals={[]}
        models={[]}
        selectedProfile="primary"
        onSelectProfile={vi.fn()}
        reasoningEffort="medium"
        onChangeReasoningEffort={vi.fn()}
        sending={false}
        liveReasoning={null}
        liveToolTrace={[]}
        diagnosticError={null}
        onSendMessage={vi.fn()}
        onResolveApproval={vi.fn()}
        onInspectVision={vi.fn()}
        onUploadImage={vi.fn()}
        onFetchAttachmentPreview={vi.fn()}
      />,
    );

    expect(screen.getByText("Historic prompt stays visible")).toBeInTheDocument();
    expect(screen.getByText("deleted-calculator (missing)")).toBeInTheDocument();
    const banner = screen.getByRole("region", { name: "Missing workspace folder" });
    expect(banner).toHaveTextContent("/home/user/Desktop/deleted-calculator");
    expect(screen.getByRole("button", { name: "Detach Workspace" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Pick Folder" })).toBeInTheDocument();
  });
});
