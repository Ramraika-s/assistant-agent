import * as fs from "node:fs";
import * as http from "node:http";
import * as os from "node:os";
import * as path from "node:path";
import { WebSocketServer } from "ws";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DaemonIpcClient, DaemonIpcError } from "../src/ipcClient";
import { reverseApplyUnifiedDiff } from "../src/diffUtils";

interface RecordedRequest {
  method: string;
  url: string;
  authorization: string | undefined;
  body: unknown;
}

async function createTempUdsServer() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "assistant-ipc-test-"));
  const sockPath = path.join(dir, "assistant-agent.sock");
  const requests: RecordedRequest[] = [];
  let wsDropCount = 0;

  const server = http.createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (c: Buffer) => chunks.push(c));
    req.on("end", () => {
      const raw = Buffer.concat(chunks).toString("utf8");
      const parsedBody = raw ? JSON.parse(raw) : undefined;
      requests.push({
        method: req.method ?? "GET",
        url: req.url ?? "/",
        authorization: req.headers.authorization,
        body: parsedBody,
      });

      const send = (status: number, data: unknown) => {
        res.writeHead(status, { "Content-Type": "application/json" });
        res.end(JSON.stringify(data));
      };

      if (req.method === "GET" && req.url === "/health") {
        return send(200, {
          status: "ok",
          daemon_host: "127.0.0.1",
          daemon_port: 8787,
          db_path: "runtime/test.db",
          llm_base_url: "http://127.0.0.1:8080/v1",
          llm_reachable: true,
          mcp_servers: { coding: 10 },
        });
      }
      if (req.method === "GET" && req.url === "/models") {
        return send(200, [
          {
            name: "primary",
            model: "primary",
            display_name: "GPT-OSS",
            short_label: "GPT-OSS (20B)",
          },
        ]);
      }
      if (req.method === "GET" && req.url?.startsWith("/sessions?limit=")) {
        return send(200, [
          {
            id: "sess-1",
            title: "IDE Session",
            model_profile: "primary",
            last_model_id: "primary",
            last_model_available: true,
            client_source: "ide",
            created_at: "2026-12-20T00:00:00Z",
            updated_at: "2026-12-20T00:00:00Z",
          },
        ]);
      }
      if (req.method === "POST" && req.url === "/sessions") {
        return send(201, {
          id: "sess-created",
          title: (parsedBody as Record<string, unknown>).title,
          model_profile: "primary",
          last_model_id: (parsedBody as Record<string, unknown>).last_model_id ?? "primary",
          last_model_available: true,
          client_source: (parsedBody as Record<string, unknown>).client_source,
          created_at: "2026-12-20T00:00:00Z",
          updated_at: "2026-12-20T00:00:00Z",
        });
      }
      if (req.method === "PATCH" && req.url === "/sessions/sess-1") {
        return send(200, {
          id: "sess-1",
          title: "Renamed",
          model_profile: "primary",
          last_model_id: (parsedBody as Record<string, unknown>).last_model_id ?? "primary",
          last_model_available: true,
          client_source: "ide",
          created_at: "2026-12-20T00:00:00Z",
          updated_at: "2026-12-20T00:00:00Z",
        });
      }
      if (req.method === "DELETE" && req.url === "/sessions/sess-1") {
        return send(200, { deleted: true, session_id: "sess-1" });
      }
      if (req.method === "GET" && req.url === "/coding/policy") {
        return send(200, {
          allowed_directories: ["/tmp/ws"],
          protected_directories: [],
          block_git_hooks_write: true,
          allowed_commands: [],
          blocked_commands: [],
          sandbox_enabled: true,
          sandbox_network_enabled: false,
          default_coding_mode: "plan",
        });
      }
      if (req.method === "PATCH" && req.url === "/coding/policy") {
        return send(200, {
          allowed_directories: (parsedBody as Record<string, unknown>).allowed_directories ?? [],
          protected_directories: [],
          block_git_hooks_write: true,
          allowed_commands: [],
          blocked_commands: [],
          sandbox_enabled: true,
          sandbox_network_enabled: false,
          default_coding_mode: "plan",
        });
      }
      if (req.method === "GET" && req.url === "/sessions/sess-1/run") {
        return send(200, {
          active: true,
          run_id: "run-99",
          session_id: "sess-1",
          status: "running",
        });
      }
      if (req.method === "GET" && req.url === "/connectors") {
        return send(200, {
          connectors: [
            {
              id: "github",
              mention: "@github",
              label: "GitHub",
              kind: "mcp",
              description: "GitHub connector",
              requires_argument: false,
              argument_hint: "",
              tool_count: 5,
              available: true,
            },
          ],
          commands: [
            {
              name: "plan",
              command: "/plan",
              argument_hint: "",
              description: "Switch to Plan mode",
            },
          ],
        });
      }
      if (req.method === "GET" && req.url === "/skills") {
        return send(200, {
          skills: [
            {
              slug: "review",
              name: "review",
              description: "Code review checklist",
              tags: [],
              enabled: true,
              path: "/tmp/review/SKILL.md",
              references: [],
              updated_at: "2026-12-20T00:00:00Z",
              line_count: 10,
              char_count: 120,
              argument_hint: "",
              license: "",
              compatibility: "",
              parse_error: null,
              revision: 1,
            },
          ],
        });
      }
      if (req.method === "GET" && req.url === "/web-llm/status") {
        return send(200, {
          enabled: false,
          providers: [],
        });
      }
      if (req.method === "POST" && req.url === "/sessions/sess-422/chat") {
        return send(422, {
          detail: [
            {
              type: "extra_forbidden",
              loc: ["body", "coding_mode"],
              msg: "Extra inputs are not permitted",
            },
          ],
        });
      }
      if (req.method === "GET" && req.url === "/coding/changes") {
        return send(200, { changes: [] });
      }
      if (req.method === "POST" && req.url === "/coding/changes/chg-1/accept") {
        return send(200, { ok: true, change_id: "chg-1", decision: "accepted" });
      }
      if (req.method === "POST" && req.url === "/coding/changes/chg-1/revert") {
        return send(409, { ok: false, conflict: true, reason: "External edit detected" });
      }
      if (req.method === "POST" && req.url === "/approvals/ap-1/resolve") {
        return send(200, {
          approval: { id: "ap-1", status: "approved" },
          pending_approvals: [],
          tool_trace: [],
          status: "completed",
        });
      }
      if (req.method === "POST" && req.url === "/sessions/sess-1/chat") {
        return send(200, {
          session_id: "sess-1",
          status: "completed",
          assistant_message: { id: "m1", role: "assistant", content: "Hello over UDS" },
          tool_events: [],
          pending_approvals: [],
          tool_trace: [],
        });
      }
      if (req.method === "POST" && req.url === "/sessions/sess-1/stop") {
        return send(200, { ok: true, session_id: "sess-1", stopped: true });
      }
      if (req.method === "GET" && req.url === "/sessions/missing") {
        return send(404, { detail: "Session not found" });
      }
      return send(404, { detail: `Unmocked route: ${req.method} ${req.url}` });
    });
  });

  const wss = new WebSocketServer({ server });
  wss.on("connection", (ws, req) => {
    requests.push({
      method: "WS",
      url: req.url ?? "/",
      authorization: req.headers.authorization,
      body: undefined,
    });
    if (req.url === "/ws/sessions/sess-flaky" && wsDropCount === 0) {
      wsDropCount += 1;
      ws.send(JSON.stringify({ type: "content_chunk", text: "part-1" }));
      setTimeout(() => ws.close(1011, "transient"), 25);
      return;
    }
    ws.send(JSON.stringify({ type: "content_chunk", text: "stream-ok" }));
    ws.on("message", (data) => {
      const msg = JSON.parse(data.toString("utf8")) as { type?: string };
      ws.send(JSON.stringify({ type: "echo", received: msg.type }));
    });
  });

  await new Promise<void>((resolve) => server.listen(sockPath, resolve));

  return {
    sockPath,
    requests,
    close: async () => {
      for (const client of wss.clients) {
        client.terminate();
      }
      await new Promise<void>((resolve) => wss.close(() => resolve()));
      await new Promise<void>((resolve) => server.close(() => resolve()));
      fs.rmSync(dir, { recursive: true, force: true });
    },
  };
}

describe("DaemonIpcClient (SO_PEERCRED UDS transport)", () => {
  const cleanups: Array<() => Promise<void>> = [];

  afterEach(async () => {
    vi.restoreAllMocks();
    while (cleanups.length > 0) {
      const fn = cleanups.pop()!;
      await fn();
    }
  });

  it("executes typed HTTP GET/POST/PATCH/DELETE strictly over socketPath without bearer tokens or credentials reads", async () => {
    const ipcSource = fs.readFileSync(path.resolve(__dirname, "../src/ipcClient.ts"), "utf8");
    const ipcCodeOnly = ipcSource.replace(/\/\*[\s\S]*?\*\/|\/\/.*/g, "");
    expect(ipcCodeOnly).not.toMatch(/node:fs|from\s+["']fs["']|credentials|daemon\.token|daemon_token|Authorization/);

    const mock = await createTempUdsServer();
    cleanups.push(mock.close);

    const client = new DaemonIpcClient(mock.sockPath);
    cleanups.push(async () => client.dispose());

    const health = await client.getHealth();
    expect(health.status).toBe("ok");
    expect(health.mcp_servers.coding).toBe(10);

    const models = await client.listModels();
    expect(models).toHaveLength(1);
    expect(models[0].name).toBe("primary");

    const sessions = await client.listSessions();
    expect(sessions[0].client_source).toBe("ide");

    const created = await client.createSession({
      title: "New IDE Chat",
      last_model_id: "primary",
      cwd: "/tmp/project",
    });
    expect(created.client_source).toBe("ide");

    const patched = await client.patchSession("sess-1", { last_model_id: "fast" });
    expect(patched.last_model_id).toBe("fast");

    const policy = await client.getCodingPolicy();
    expect(policy.allowed_directories).toEqual(["/tmp/ws"]);

    const updatedPolicy = await client.patchCodingPolicy({ allowed_directories: ["/tmp/next"] });
    expect(updatedPolicy.allowed_directories).toEqual(["/tmp/next"]);

    const run = await client.getSessionRun("sess-1");
    expect(run.active).toBe(true);
    expect(run.run_id).toBe("run-99");

    const connRes = await client.getConnectors();
    expect(connRes.connectors[0].mention).toBe("@github");
    expect(connRes.commands[0].command).toBe("/plan");

    const skillsRes = await client.listSkills();
    expect(skillsRes.skills[0].name).toBe("review");

    const webLlm = await client.getWebLlmStatus();
    expect(webLlm.enabled).toBe(false);

    const accepted = await client.acceptStagedChange("chg-1");
    expect(accepted.ok).toBe(true);

    await expect(client.revertStagedChange("chg-1")).rejects.toThrow(/External edit detected/);

    const resolved = await client.resolveApproval("ap-1", {
      decision: "allow_once",
      approved_by: "ide_user",
    });
    expect(resolved.status).toBe("completed");

    const chatRes = await client.sendMessage("sess-1", { content: "hi" });
    expect(chatRes.assistant_message?.content).toBe("Hello over UDS");

    const stopRes = await client.cancelRun("sess-1");
    expect(stopRes.stopped).toBe(true);

    const delRes = await client.deleteSession("sess-1");
    expect(delRes.deleted).toBe(true);

    // Zero bearer tokens attached to any UDS request.
    expect(mock.requests.length).toBeGreaterThan(10);
    for (const req of mock.requests) {
      expect(req.authorization).toBeUndefined();
    }

    // Non-2xx returns structured DaemonIpcError.
    await expect(client.getSession("missing")).rejects.toBeInstanceOf(DaemonIpcError);

    // BUG-06: FastAPI 422 validation detail arrays format cleanly as loc: msg.
    await expect(client.sendMessage("sess-422", { content: "bad" })).rejects.toThrow(
      /body\.coding_mode: Extra inputs are not permitted/,
    );
  });

  it("streams WebSocket events over UDS, reconnects on transient drop, and disposes cleanly", async () => {
    const mock = await createTempUdsServer();
    cleanups.push(mock.close);

    const client = new DaemonIpcClient(mock.sockPath);
    cleanups.push(async () => client.dispose());

    const events: Array<Record<string, unknown>> = [];
    const statuses: string[] = [];

    const handle = client.connectSessionWs(
      "sess-flaky",
      (ev) => {
        events.push(ev as Record<string, unknown>);
      },
      {
        baseDelayMs: 30,
        maxRetries: 3,
        onStatus: (state) => statuses.push(state),
      },
    );

    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("Timed out waiting for reconnect")), 2500);
      const check = setInterval(() => {
        if (
          events.some((e) => e.text === "part-1") &&
          events.some((e) => e.text === "stream-ok")
        ) {
          clearTimeout(timer);
          clearInterval(check);
          resolve();
        }
      }, 20);
    });

    expect(statuses).toContain("connected");
    expect(statuses).toContain("reconnecting");

    handle.send({ type: "ping" });
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("Timed out waiting for echo")), 1500);
      const check = setInterval(() => {
        if (events.some((e) => e.type === "echo" && e.received === "ping")) {
          clearTimeout(timer);
          clearInterval(check);
          resolve();
        }
      }, 20);
    });

    handle.close();
    expect(statuses[statuses.length - 1]).toBe("disconnected");
  });
});

describe("reverseApplyUnifiedDiff", () => {
  it("reconstructs original text from a valid unified diff", () => {
    const current = "line1\nline2-updated\nline3\n";
    const diff = [
      "--- a/sample.txt",
      "+++ b/sample.txt",
      "@@ -1,3 +1,3 @@",
      " line1",
      "-line2",
      "+line2-updated",
      " line3",
    ].join("\n");

    expect(reverseApplyUnifiedDiff(current, diff)).toBe("line1\nline2\nline3\n");
  });

  it("returns null when file content drifted externally", () => {
    const drifted = "line1\ncompletely-different\nline3\n";
    const diff = [
      "@@ -1,3 +1,3 @@",
      " line1",
      "-line2",
      "+line2-updated",
      " line3",
    ].join("\n");

    expect(reverseApplyUnifiedDiff(drifted, diff)).toBeNull();
  });
});
