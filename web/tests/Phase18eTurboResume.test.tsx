import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  readyState = 1;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  sent: string[] = [];

  constructor(public url: string) {
    MockWebSocket.instances.push(this);
    queueMicrotask(() => this.onopen?.(new Event("open")));
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.readyState = 3;
    this.onclose?.(new CloseEvent("close"));
  }

  emitJson(payload: Record<string, unknown>) {
    this.onmessage?.(new MessageEvent("message", { data: JSON.stringify(payload) }));
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Task 18E: turbo session creation & approval auto-resume streaming", () => {
  beforeEach(() => {
    MockWebSocket.instances = [];
    vi.stubGlobal("WebSocket", MockWebSocket);
  });

  it("handles approval_resolved -> turn_started -> chained approval_required -> assistant_message", async () => {
    const user = userEvent.setup();
    const session = {
      id: "sess-18e",
      title: "Turbo Build",
      model_profile: "primary",
      last_model_id: "primary",
      last_model_available: true,
      mode: "solo",
      coding_mode: "code",
      permission_mode: "turbo",
      auto_apply_edits: false,
      workspace_path: "/home/alice/Projects/next-calc",
      created_at: "2026-12-23T00:00:00Z",
      updated_at: "2026-12-23T00:00:00Z",
    };
    const pending1 = {
      id: "ap-net-1",
      audit_id: "aud-1",
      session_id: "sess-18e",
      tool_name: "coding.code_run",
      arguments_json: '{"command":"npm install -y","allow_network":true}',
      policy_tier: "tier_1_network",
      dry_run_preview: '{"command":"npm install -y"}',
      status: "pending",
      created_at: "2026-12-23T00:00:01Z",
      resolved_at: null,
      payload_preview: {
        kind: "coding_network",
        command: "npm install -y",
        choices: ["allow_once", "deny_once"],
      },
    };
    let serverPending: Array<Record<string, unknown>> = [pending1];
    let resolveCalled = false;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/health")) {
        return jsonResponse({
          status: "ok",
          daemon_host: "127.0.0.1",
          daemon_port: 8787,
          db_path: "runtime/assistant_agent.db",
          llm_base_url: "http://127.0.0.1:8080/v1",
          llm_reachable: true,
          mcp_servers: {},
        });
      }
      if (url.endsWith("/models")) {
        return jsonResponse([
          {
            name: "primary",
            model: "primary",
            display_name: "Primary",
            parameter_size: "20B",
            short_label: "Primary",
            context_window: 32768,
            supports_tools: true,
            resource_pool: "local_gpu",
          },
        ]);
      }
      if (url.endsWith("/sessions") || url.includes("/sessions?limit=")) {
        return jsonResponse([session]);
      }
      if (url.includes("/approvals?status=pending")) {
        return jsonResponse(serverPending);
      }
      if (url.includes("/approvals/ap-net-1/resolve") && init?.method === "POST") {
        resolveCalled = true;
        serverPending = [];
        return jsonResponse({
          approval: { ...pending1, status: "approved" },
          assistant_message: null,
          status: "awaiting_approval",
          pending_approvals: [],
          tool_trace: [],
        });
      }
      if (url.endsWith("/runs/active")) return jsonResponse([]);
      if (url.endsWith("/coding/policy")) {
        return jsonResponse({
          allowed_directories: [],
          protected_directories: [],
          block_git_hooks_write: true,
          allowed_commands: [],
          blocked_commands: [],
          sandbox_enabled: true,
          sandbox_network_enabled: false,
          default_coding_mode: "ask",
          default_permission_mode: "request_review",
          default_auto_apply_edits: false,
        });
      }
      if (url.endsWith("/coding/changes")) return jsonResponse({ changes: [] });
      if (url.includes("/messages")) return jsonResponse([]);
      if (url.includes("/subagents")) return jsonResponse({ batches: [] });
      if (url.includes("/workspace")) return jsonResponse({ attachments: [], repos: [] });
      if (url.includes("/checkpoints")) return jsonResponse({ checkpoints: [] });
      if (url.includes("/run")) return jsonResponse({ active: false, session_id: "sess-18e", status: "idle" });
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <MemoryRouter initialEntries={["/chat/sess-18e"]}>
        <App client={client} />
      </MemoryRouter>,
    );

    expect(await screen.findByText(/npm install -y/i)).toBeInTheDocument();
    await waitFor(() => expect(MockWebSocket.instances.length).toBeGreaterThan(0));
    const ws = MockWebSocket.instances[MockWebSocket.instances.length - 1];

    await user.click(screen.getByRole("button", { name: "Allow Once" }));
    await waitFor(() => expect(resolveCalled).toBe(true));

    // Simulate daemon auto-resuming turn after ap-net-1 and pausing on chained ap-net-2.
    serverPending = [
      {
        id: "ap-net-2",
        audit_id: "aud-2",
        session_id: "sess-18e",
        tool_name: "coding.code_run",
        arguments_json: '{"command":"npm run build","allow_network":true}',
        policy_tier: "tier_1_network",
        dry_run_preview: '{"command":"npm run build"}',
        status: "pending",
        created_at: "2026-12-23T00:00:02Z",
        resolved_at: null,
        payload_preview: {
          kind: "coding_network",
          command: "npm run build",
          choices: ["allow_once", "deny_once"],
        },
      },
    ];
    act(() => {
      ws.emitJson({
        type: "approval_resolved",
        approval_id: "ap-net-1",
        session_id: "sess-18e",
        status: "approved",
        decision: "allow_once",
      });
      ws.emitJson({
        type: "turn_started",
        session_id: "sess-18e",
        model_profile: "primary",
        mode: "solo",
      });
      ws.emitJson({
        type: "approval_required",
        approval_id: "ap-net-2",
        audit_id: "aud-2",
        session_id: "sess-18e",
        tool_name: "coding.code_run",
        policy_tier: "tier_1_network",
        dry_run_preview: '{"command":"npm run build"}',
        payload_sha256: "",
        payload_preview: {
          kind: "coding_network",
          command: "npm run build",
          choices: ["allow_once", "deny_once"],
        },
        requires_send_pin: false,
      });
    });

    expect(await screen.findByText(/npm run build/i)).toBeInTheDocument();
    expect(screen.getByRole("textbox")).not.toBeDisabled();
  });
});
