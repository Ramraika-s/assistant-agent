import { describe, expect, it, vi } from "vitest";

import {
  DaemonApiClient,
  DaemonApiError,
  LocalModelBusyError,
  deriveWsUrl,
  getDefaultDaemonToken,
  validateLoopbackBaseUrl,
} from "../src/lib/api";

describe("DaemonApiClient loopback invariants", () => {
  it("accepts 127.0.0.1 and localhost URLs and derives ws:// URLs", () => {
    expect(validateLoopbackBaseUrl("http://127.0.0.1:8787/")).toBe("http://127.0.0.1:8787");
    expect(validateLoopbackBaseUrl("http://localhost:8787")).toBe("http://localhost:8787");
    expect(deriveWsUrl("http://127.0.0.1:8787", "sess-1")).toBe(
      "ws://127.0.0.1:8787/ws/sessions/sess-1",
    );
  });

  it("rejects non-loopback, 0.0.0.0, cloud, and credentialed URLs", () => {
    const badUrls = [
      "http://0.0.0.0:8787",
      "https://api.openai.com/v1",
      "http://192.168.1.50:8787",
      "http://127.0.0.1@evil.example.com:8787",
      "ftp://127.0.0.1:8787",
    ];
    for (const bad of badUrls) {
      expect(() => validateLoopbackBaseUrl(bad)).toThrow();
      expect(() => new DaemonApiClient(bad)).toThrow();
    }
  });
});

describe("DaemonApiClient fetch receiver binding", () => {
  it("invokes custom fetchImpl without DaemonApiClient as this", async () => {
    let calls = 0;
    const payload = {
      status: "ok",
      daemon_host: "127.0.0.1",
      daemon_port: 8787,
      db_path: "runtime/assistant_agent.db",
      llm_base_url: "http://127.0.0.1:8080",
      llm_reachable: true,
      mcp_servers: {},
    };

    let client!: DaemonApiClient;
    function strictFetch(
      this: unknown,
      _input: RequestInfo | URL,
      _init?: RequestInit,
    ): Promise<Response> {
      calls += 1;
      if (this === client) {
        throw new TypeError("Failed to execute 'fetch' on 'Window': Illegal invocation");
      }
      expect(this).not.toBe(client);
      return Promise.resolve(
        new Response(JSON.stringify(payload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }

    client = new DaemonApiClient("http://127.0.0.1:8787", strictFetch);
    const health = await client.getHealth();
    expect(health.status).toBe("ok");
    expect(calls).toBe(1);
  });

  it("binds default globalThis.fetch to globalThis", async () => {
    const origFetch = globalThis.fetch;
    const payload = {
      status: "ok",
      daemon_host: "127.0.0.1",
      daemon_port: 8787,
      db_path: "runtime/assistant_agent.db",
      llm_base_url: "http://127.0.0.1:8080",
      llm_reachable: true,
      mcp_servers: {},
    };

    globalThis.fetch = function (
      this: unknown,
      _input: RequestInfo | URL,
      _init?: RequestInit,
    ): Promise<Response> {
      if (this !== globalThis) {
        throw new TypeError("Failed to execute 'fetch' on 'Window': Illegal invocation");
      }
      return Promise.resolve(
        new Response(JSON.stringify(payload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    } as typeof fetch;

    try {
      const client = new DaemonApiClient("http://127.0.0.1:8787");
      const health = await client.getHealth();
      expect(health.status).toBe("ok");
    } finally {
      globalThis.fetch = origFetch;
    }
  });
});

describe("DaemonApiClient bearer token and WebSocket auth", () => {
  it("attaches Authorization Bearer header to REST requests when token is provided", async () => {
    const calls: Array<{ url: string; headers: Record<string, string> }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      calls.push({
        url: String(input),
        headers: (init?.headers as Record<string, string>) ?? {},
      });
      return Promise.resolve(
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "secret-tok-123");
    await client.listSessions();
    expect(calls).toHaveLength(1);
    expect(calls[0]?.headers.Authorization).toBe("Bearer secret-tok-123");
  });

  it("reads token from meta[name='assistant-token'] when constructor token is omitted", async () => {
    const meta = document.createElement("meta");
    meta.setAttribute("name", "assistant-token");
    meta.setAttribute("content", "meta-injected-token");
    document.head.appendChild(meta);

    try {
      expect(getDefaultDaemonToken()).toBe("meta-injected-token");

      const calls: Array<Record<string, string>> = [];
      const fetchMock: typeof fetch = (_input, init) => {
        calls.push((init?.headers as Record<string, string>) ?? {});
        return Promise.resolve(
          new Response(JSON.stringify([]), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      };

      const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
      await client.listSessions();
      expect(calls[0]?.Authorization).toBe("Bearer meta-injected-token");
    } finally {
      meta.remove();
    }
  });

  it("appends encoded ?token= to WebSocket URLs and omits when no token is set", () => {
    expect(deriveWsUrl("http://127.0.0.1:8787", "sess-1", "a+b/c=1")).toBe(
      "ws://127.0.0.1:8787/ws/sessions/sess-1?token=a%2Bb%2Fc%3D1",
    );
    expect(deriveWsUrl("http://127.0.0.1:8787", "sess-1", null)).toBe(
      "ws://127.0.0.1:8787/ws/sessions/sess-1",
    );

    const wsUrls: string[] = [];
    class FakeWebSocket {
      onopen: (() => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onmessage: ((ev: MessageEvent) => void) | null = null;
      constructor(url: string) {
        wsUrls.push(url);
      }
    }
    vi.stubGlobal("WebSocket", FakeWebSocket);
    try {
      const client = new DaemonApiClient(
        "http://127.0.0.1:8787",
        undefined,
        "ws-token+1/2=",
      );
      client.connectSessionWebSocket("sess 42", { onEvent: () => {} });
      expect(wsUrls).toEqual([
        "ws://127.0.0.1:8787/ws/sessions/sess%2042?token=ws-token%2B1%2F2%3D",
      ]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("supports renameSession, deleteSession, and inspectVision with Bearer auth", async () => {
    const requests: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const headers = (init?.headers as Record<string, string>) ?? {};
      requests.push({
        url: String(input),
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });
      if (String(input).endsWith("/vision/inspect")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              ok: true,
              status: "completed",
              policy_tier: "tier_0_read_only",
              decision: "auto_allow",
              path: "runtime/screenshots/shot.png",
              mime_type: "image/png",
              size_bytes: 128,
              model_profile: "vision",
              analysis: "Solid blue image.",
              usage: {},
              message: null,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            id: "s-1",
            title: "Renamed",
            model_profile: "fast",
            created_at: "2026-12-16T00:00:00Z",
            updated_at: "2026-12-16T00:01:00Z",
            deleted: true,
            session_id: "s-1",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "api-tok");
    const renamed = await client.renameSession("s-1", "Renamed");
    expect(renamed.title).toBe("Renamed");

    const deleted = await client.deleteSession("s-1");
    expect(deleted.deleted).toBe(true);

    const vision = await client.inspectVision("runtime/screenshots/shot.png", "What color?");
    expect(vision.analysis).toBe("Solid blue image.");

    expect(requests).toEqual([
      {
        url: "http://127.0.0.1:8787/sessions/s-1",
        method: "PATCH",
        auth: "Bearer api-tok",
        body: JSON.stringify({ title: "Renamed" }),
      },
      {
        url: "http://127.0.0.1:8787/sessions/s-1",
        method: "DELETE",
        auth: "Bearer api-tok",
        body: "",
      },
      {
        url: "http://127.0.0.1:8787/vision/inspect",
        method: "POST",
        auth: "Bearer api-tok",
        body: JSON.stringify({ path: "runtime/screenshots/shot.png", prompt: "What color?" }),
      },
    ]);
  });

  it("supports uploadImage with Bearer auth", async () => {
    const fetchMock: typeof fetch = (_input, _init) =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            filename: "00000000-0000-0000-0000-000000000001.png",
            path: "runtime/uploads/00000000-0000-0000-0000-000000000001.png",
            mime_type: "image/png",
            size_bytes: 16,
            url: "/uploads/image/00000000-0000-0000-0000-000000000001.png",
          }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        ),
      );

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "up-tok");
    const res = await client.uploadImage({
      filename: "test.png",
      mime_type: "image/png",
      data_base64: "iVBORw0KGgo=",
    });
    expect(res.path).toBe("runtime/uploads/00000000-0000-0000-0000-000000000001.png");
  });

  it("supports getProfile, updateProfile, prompts, memories, summarizeSession, and getSystemTools", async () => {
    const calls: Array<{ url: string; method: string; body: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      calls.push({
        url: String(input),
        method: init?.method ?? "GET",
        body: String(init?.body ?? ""),
      });
      return Promise.resolve(
        new Response(
          JSON.stringify({
            display_name: "Shivam",
            preferred_model: "primary",
            default_reasoning_effort: "medium",
            auto_episodic_summary: true,
            memory_enabled: true,
            sections: [],
            composed_preview: "prompt",
            memories: [],
            counts_by_type: {},
            total: 0,
            servers: [],
            total_tools: 0,
            tier_counts: {},
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "p6-tok");
    await client.getProfile();
    await client.updateProfile({ display_name: "Shivam", memory_enabled: false });
    await client.getPromptSettings();
    await client.updatePromptSettings({ custom_instructions: "Use tables." });
    await client.resetPromptSettings("custom_instructions");
    await client.listMemories({ memory_type: "semantic", q: "fedora" });
    await client.createMemory({
      memory_type: "semantic",
      content: "Fedora 45 workstation",
      tags: ["fedora"],
      importance: 4,
    });
    await client.updateMemory("m1", { importance: 5 });
    await client.deleteMemory("m1");
    await client.summarizeSession("s1");
    await client.getSystemTools();

    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}${new URL(c.url).search}`)).toEqual([
      "GET /profile",
      "PUT /profile",
      "GET /settings/prompts",
      "PUT /settings/prompts",
      "POST /settings/prompts/reset",
      "GET /memories?memory_type=semantic&q=fedora",
      "POST /memories",
      "PATCH /memories/m1",
      "DELETE /memories/m1",
      "POST /sessions/s1/summarize",
      "GET /system/tools",
    ]);
  });

  it("supports all 12 /ops/* endpoints with Bearer auth", async () => {
    const calls: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url: String(input),
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });
      return Promise.resolve(
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "ops-tok");
    await client.getOpsStatus();
    await client.runDoctor();
    await client.listBackups();
    await client.createBackup(5);
    await client.verifyBackup("backup_20261216_103548Z");
    await client.deleteBackup("backup_20261216_103548Z");
    await client.previewCleanup(14);
    await client.applyCleanup(14);
    await client.checkpointSqlite();
    await client.getServiceLogs("llm", 100);
    await client.runFullStackAudit();
    await client.getFullStackAuditStatus();

    expect(calls.every((c) => c.auth === "Bearer ops-tok")).toBe(true);
    expect(
      calls.map((c) => `${c.method} ${new URL(c.url).pathname}${new URL(c.url).search}`),
    ).toEqual([
      "GET /ops/status",
      "POST /ops/doctor",
      "GET /ops/backups",
      "POST /ops/backups",
      "POST /ops/backups/backup_20261216_103548Z/verify",
      "DELETE /ops/backups/backup_20261216_103548Z",
      "GET /ops/cleanup/preview?days=14",
      "POST /ops/cleanup/apply",
      "POST /ops/sqlite/checkpoint",
      "GET /ops/logs/llm?lines=100",
      "POST /ops/audit/run",
      "GET /ops/audit/status",
    ]);
    expect(calls[3]?.body).toBe(JSON.stringify({ keep: 5 }));
    expect(calls[7]?.body).toBe(JSON.stringify({ days: 14 }));
  });

  it("supports all 7 /skills* endpoints with Bearer auth", async () => {
    const calls: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url: String(input),
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });
      return Promise.resolve(
        new Response(JSON.stringify({ ok: true, skills: [], deleted: true, slug: "fedora-ops" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "skills-tok");
    await client.listSkills();
    await client.getSkill("fedora-ops");
    await client.createSkill({
      slug: "supabase-ops",
      description: "Supabase workflow",
      body: "# Supabase",
      tags: ["postgres"],
      enabled: true,
    });
    await client.updateSkill("supabase-ops", { description: "Updated", body: "# New" });
    await client.toggleSkill("supabase-ops", false);
    await client.reloadSkills();
    await client.deleteSkill("supabase-ops");

    expect(calls.every((c) => c.auth === "Bearer skills-tok")).toBe(true);
    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}`)).toEqual([
      "GET /skills",
      "GET /skills/fedora-ops",
      "POST /skills",
      "PUT /skills/supabase-ops",
      "PATCH /skills/supabase-ops/toggle",
      "POST /skills/reload",
      "DELETE /skills/supabase-ops",
    ]);
    expect(calls[4]?.body).toBe(JSON.stringify({ enabled: false }));
  });

  it("supports getSessionContext and compactSession with Bearer auth", async () => {
    const calls: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url: String(input),
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });
      return Promise.resolve(
        new Response(
          JSON.stringify({
            session_id: "s-1",
            compacted: true,
            reason: "Compacted",
            compaction: null,
            context_usage: {
              prompt_tokens: 3400,
              context_window: 32768,
              fill_ratio: 0.1038,
              auto_compact_threshold: 0.8,
              compaction_count: 1,
              last_compacted_at: "2026-12-16T23:00:00Z",
            },
            compactions: [],
            tokens_before: 18400,
            tokens_after: 3100,
            messages_compacted: 6,
            tool_outputs_pruned: 1,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "ctx-tok");
    await client.getSessionContext("s-1", { modelProfile: "fast", reasoningEffort: "off" });
    await client.compactSession("s-1", { focus: "postgres", keep_recent_turns: 4 });

    expect(calls.every((c) => c.auth === "Bearer ctx-tok")).toBe(true);
    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}${new URL(c.url).search}`)).toEqual([
      "GET /sessions/s-1/context?model_profile=fast&reasoning_effort=off",
      "POST /sessions/s-1/compact",
    ]);
    expect(calls[1]?.body).toBe(JSON.stringify({ focus: "postgres", keep_recent_turns: 4 }));
  });

  it("supports data/* vault, session workspace, and workspace repos/attachments APIs with Bearer auth and error codes", async () => {
    const calls: Array<{ url: string; method: string; auth: string; isFormData: boolean }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url: String(input),
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        isFormData: init?.body instanceof FormData,
      });
      if (String(input).endsWith("/workspace/repos/clone")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              detail: "Private repo requires explicit auth.",
              code: "private_repo_auth_required",
            }),
            { status: 403, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "ws-tok");
    const sampleFile = new File(["hello"], "notes.md", { type: "text/markdown" });

    await client.listDataFiles({ category: "docs", q: "fedora" });
    await client.searchDataVault("budget", { category: "pdfs", limit: 5 });
    await client.reindexDataVault();
    await client.uploadDataFile(sampleFile, "docs");
    await client.deleteDataFile("docs/my notes.md");

    await client.getSessionWorkspace("s-1");
    await client.uploadSessionFile("s-1", sampleFile);
    await client.deleteSessionAttachment("s-1", "att-1");
    await client.listWorkspaceAttachments();
    await client.deleteWorkspaceAttachment("att-1");
    await client.listWorkspaceRepos();
    await client.unshallowWorkspaceRepo("repo-1");
    await client.detachSessionRepo("s-1", "repo-1");
    await client.deleteWorkspaceRepo("repo-1");

    await expect(
      client.cloneWorkspaceRepo({ repo_url: "https://github.com/octocat/private", session_id: "s-1" }),
    ).rejects.toMatchObject({
      name: "DaemonApiError",
      status: 403,
      code: "private_repo_auth_required",
    } satisfies Partial<DaemonApiError>);

    expect(calls.every((c) => c.auth === "Bearer ws-tok")).toBe(true);
    expect(calls[3]?.isFormData).toBe(true);
    expect(calls[6]?.isFormData).toBe(true);
    expect(
      calls.map((c) => `${c.method} ${new URL(c.url).pathname}${new URL(c.url).search}`),
    ).toEqual([
      "GET /data/files?category=docs&q=fedora",
      "GET /data/search?q=budget&category=pdfs&limit=5",
      "POST /data/reindex",
      "POST /data/upload",
      "DELETE /data/files/docs/my%20notes.md",
      "GET /sessions/s-1/workspace",
      "POST /sessions/s-1/attachments/file",
      "DELETE /sessions/s-1/attachments/att-1",
      "GET /workspace/attachments",
      "DELETE /workspace/attachments/att-1",
      "GET /workspace/repos",
      "POST /workspace/repos/repo-1/unshallow",
      "DELETE /sessions/s-1/repos/repo-1",
      "DELETE /workspace/repos/repo-1",
      "POST /workspace/repos/clone",
    ]);
  });

  it("supports getConnectors, updateSessionPinnedSkills, and chat with active_skills and connectors", async () => {
    const calls: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url: String(input),
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });
      return Promise.resolve(
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "conn-tok");
    await client.getConnectors();
    await client.updateSessionPinnedSkills("s-1", ["fedora-ops"]);
    await client.chat("s-1", {
      content: "Check status",
      model_profile: "fast",
      active_skills: ["fedora-ops"],
      connectors: ["git", "file:README.md"],
    });

    expect(calls.every((c) => c.auth === "Bearer conn-tok")).toBe(true);
    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}`)).toEqual([
      "GET /connectors",
      "PATCH /sessions/s-1/skills",
      "POST /sessions/s-1/chat",
    ]);
    expect(calls[1]?.body).toBe(JSON.stringify({ pinned_skills: ["fedora-ops"] }));
    expect(JSON.parse(calls[2]?.body ?? "{}")).toMatchObject({
      active_skills: ["fedora-ops"],
      connectors: ["git", "file:README.md"],
    });
  });

  it("supports getActivity, exportActivity (JSON & CSV), deleteActivityEntry, deleteActivityRange, and deleteActivityOlderThan", async () => {
    const calls: Array<{ url: string; method: string; auth: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const url = String(input);
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url,
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
      });
      if (url.includes("/activity/export") && url.includes("format=csv")) {
        return Promise.resolve(
          new Response("id,tool_name\na1,fedora_sys.disk_usage\n", {
            status: 200,
            headers: {
              "Content-Type": "text/csv; charset=utf-8",
              "Content-Disposition": 'attachment; filename="assistant-activity.csv"',
            },
          }),
        );
      }
      if (url.includes("/activity/export") && url.includes("format=json")) {
        return Promise.resolve(
          new Response(JSON.stringify({ count: 1, items: [] }), {
            status: 200,
            headers: {
              "Content-Type": "application/json",
              "Content-Disposition": 'attachment; filename="assistant-activity.json"',
            },
          }),
        );
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            items: [],
            total: 0,
            limit: 50,
            offset: 0,
            scope: "agent_chat",
            counts_by_action: {},
            counts_by_scope: { agent_chat: 0, system_ops: 0 },
            sessions: [],
            deleted: true,
            id: "a1",
            deleted_count: 2,
            mode: "range",
            from_date: "2026-12-01",
            to_date: "2026-12-16",
            older_than_days: null,
            cutoff_iso: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "act-tok");
    await client.getActivity({
      scope: "agent_chat",
      action_type: "read",
      session_id: "s-1",
      q: "disk",
      from_date: "2026-12-01",
      to_date: "2026-12-16",
      sort_by: "duration_ms",
      sort_dir: "desc",
      limit: 50,
      offset: 0,
    });
    const expJson = await client.exportActivity("json", { scope: "all", q: "disk" });
    expect(expJson.filename).toBe("assistant-activity.json");
    expect(expJson.blob.size).toBeGreaterThan(0);
    expect(expJson.blob.type).toContain("application/json");

    const expCsv = await client.exportActivity("csv", { scope: "agent_chat" });
    expect(expCsv.filename).toBe("assistant-activity.csv");
    expect(expCsv.blob.size).toBeGreaterThan(0);
    expect(expCsv.blob.type).toContain("text/csv");

    const delSingle = await client.deleteActivityEntry("a1");
    expect(delSingle.deleted).toBe(true);

    const delRange = await client.deleteActivityRange({
      from_date: "2026-12-01",
      to_date: "2026-12-16",
      scope: "system_ops",
    });
    expect(delRange.deleted_count).toBe(2);

    await client.deleteActivityOlderThan({ older_than_days: 30, scope: "all" });

    expect(calls.every((c) => c.auth === "Bearer act-tok")).toBe(true);
    expect(
      calls.map((c) => `${c.method} ${new URL(c.url).pathname}${new URL(c.url).search}`),
    ).toEqual([
      "GET /activity?scope=agent_chat&action_type=read&session_id=s-1&q=disk&from_date=2026-12-01&to_date=2026-12-16&sort_by=duration_ms&sort_dir=desc&limit=50&offset=0",
      "GET /activity/export?scope=all&q=disk&format=json",
      "GET /activity/export?scope=agent_chat&format=csv",
      "DELETE /activity/a1",
      "DELETE /activity?from_date=2026-12-01&to_date=2026-12-16&scope=system_ops",
      "DELETE /activity?older_than_days=30&scope=all",
    ]);
  });

  it("supports external send security APIs, resolveApproval with send_pin/payload_sha256, and structured DaemonApiError fields", async () => {
    const calls: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const url = String(input);
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url,
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });

      if (url.endsWith("/approvals/ap-err/resolve")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              detail: "Invalid Send PIN (4 attempt(s) remaining).",
              code: "invalid_send_pin",
              remaining_attempts: 4,
            }),
            { status: 403, headers: { "Content-Type": "application/json" } },
          ),
        );
      }

      if (url.endsWith("/approvals/ap-lock/resolve")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              detail: "Send PIN verification is locked for 300s.",
              code: "send_pin_locked",
              retry_after_seconds: 300,
            }),
            { status: 429, headers: { "Content-Type": "application/json" } },
          ),
        );
      }

      if (url.endsWith("/approvals/ap-tier3/resolve")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              approval: {
                id: "ap-tier3",
                audit_id: "aud-3",
                session_id: "s-1",
                tool_name: "google.gmail_send",
                arguments_json: "{}",
                policy_tier: "tier_3_external_send",
                dry_run_preview: null,
                status: "approved",
                created_at: "2026-12-17T00:00:00Z",
                resolved_at: "2026-12-17T00:01:00Z",
              },
              assistant_message: null,
              result_summary: "Sent",
              error_text: null,
              duration_ms: 120,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }

      return Promise.resolve(
        new Response(
          JSON.stringify({
            external_send_enabled: false,
            pin_configured: true,
            pin_updated_at: "2026-12-17T00:00:00Z",
            failed_pin_attempts: 0,
            is_locked: false,
            locked_until: null,
            retry_after_seconds: 0,
            polkit_available: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "t3-tok");
    const status = await client.getExternalSendSecurity();
    expect(status.polkit_available).toBe(true);

    await client.toggleExternalSend(true);
    await client.updateSendPin({ new_pin: "alpha99", current_pin: "oldpin1" });
    await client.resetSendPinPolkit({ new_pin: "reset77" });
    await client.resetSendPinPolkit();
    await client.resolveApproval("ap-tier3", {
      decision: "approved",
      approved_by: "web-ui",
      send_pin: "alpha99",
      payload_sha256: "abc123def456",
    });

    await expect(
      client.resolveApproval("ap-err", {
        decision: "approved",
        approved_by: "web-ui",
        send_pin: "wrong1",
      }),
    ).rejects.toMatchObject({
      name: "DaemonApiError",
      status: 403,
      code: "invalid_send_pin",
      remaining_attempts: 4,
    } satisfies Partial<DaemonApiError>);

    await expect(
      client.resolveApproval("ap-lock", {
        decision: "approved",
        approved_by: "web-ui",
        send_pin: "wrong2",
      }),
    ).rejects.toMatchObject({
      name: "DaemonApiError",
      status: 429,
      code: "send_pin_locked",
      retry_after_seconds: 300,
    } satisfies Partial<DaemonApiError>);

    expect(calls.every((c) => c.auth === "Bearer t3-tok")).toBe(true);
    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}`)).toEqual([
      "GET /security/external-send",
      "PUT /security/external-send/toggle",
      "POST /security/send-pin",
      "POST /security/send-pin/reset-polkit",
      "POST /security/send-pin/reset-polkit",
      "POST /approvals/ap-tier3/resolve",
      "POST /approvals/ap-err/resolve",
      "POST /approvals/ap-lock/resolve",
    ]);
    expect(JSON.parse(calls[1]?.body ?? "{}")).toEqual({ enabled: true });
    expect(JSON.parse(calls[2]?.body ?? "{}")).toEqual({
      new_pin: "alpha99",
      current_pin: "oldpin1",
    });
    expect(JSON.parse(calls[3]?.body ?? "{}")).toEqual({ new_pin: "reset77" });
    expect(JSON.parse(calls[4]?.body ?? "{}")).toEqual({});
    expect(JSON.parse(calls[5]?.body ?? "{}")).toEqual({
      decision: "approved",
      approved_by: "web-ui",
      send_pin: "alpha99",
      payload_sha256: "abc123def456",
    });
  });

  it("supports listCustomMcps, createCustomMcp, updateCustomMcp, reloadCustomMcp, and deleteCustomMcp with Bearer auth", async () => {
    const calls: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const url = String(input);
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url,
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });
      if (url.endsWith("/mcps/custom") && (init?.method ?? "GET") === "GET") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              servers: [],
              builtin_external: [
                {
                  id: "google",
                  label: "Google Workspace",
                  configured: false,
                  connected: false,
                  tool_count: 0,
                  credentials_path: "runtime/credentials/google_token.json",
                  setup_command: "daemon/.venv/bin/python scripts/setup_google_oauth.py",
                },
              ],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if ((init?.method ?? "GET") === "DELETE") {
        return Promise.resolve(
          new Response(JSON.stringify({ deleted: true, id: "blender" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            id: "blender",
            label: "Blender MCP",
            description: "3D scene tools",
            command: "uvx",
            args: ["blender-mcp"],
            cwd: null,
            env_keys: ["BLENDER_TOKEN"],
            default_tier: "tier_1_workspace_write",
            untrusted_output: true,
            enabled: true,
            connected: true,
            tool_count: 4,
            tools: ["get_scene_info"],
            last_error: null,
            updated_at: "2026-12-17T01:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "mcp-tok");
    const listRes = await client.listCustomMcps();
    expect(listRes.builtin_external[0]?.id).toBe("google");

    await client.createCustomMcp({
      id: "blender",
      label: "Blender MCP",
      description: "3D scene tools",
      command: "uvx",
      args: ["blender-mcp"],
      env: { BLENDER_TOKEN: "secret-1" },
      default_tier: "tier_1_workspace_write",
      untrusted_output: true,
      enabled: true,
    });
    await client.updateCustomMcp("blender", {
      enabled: false,
      clear_env_keys: ["OLD_TOKEN"],
    });
    await client.reloadCustomMcp("blender");
    const delRes = await client.deleteCustomMcp("blender");
    expect(delRes.deleted).toBe(true);

    expect(calls.every((c) => c.auth === "Bearer mcp-tok")).toBe(true);
    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}`)).toEqual([
      "GET /mcps/custom",
      "POST /mcps/custom",
      "PUT /mcps/custom/blender",
      "POST /mcps/custom/blender/reload",
      "DELETE /mcps/custom/blender",
    ]);
    expect(JSON.parse(calls[1]?.body ?? "{}")).toMatchObject({
      id: "blender",
      command: "uvx",
      args: ["blender-mcp"],
      env: { BLENDER_TOKEN: "secret-1" },
      default_tier: "tier_1_workspace_write",
    });
    expect(JSON.parse(calls[2]?.body ?? "{}")).toEqual({
      enabled: false,
      clear_env_keys: ["OLD_TOKEN"],
    });
  });

  it("supports all 8 Google Workspace and 7 GitHub multi-account MCP endpoints with Bearer auth", async () => {
    const calls: Array<{
      url: string;
      method: string;
      auth: string;
      body: string;
      isFormData: boolean;
    }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url: String(input),
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: init?.body instanceof FormData ? "" : String(init?.body ?? ""),
        isFormData: init?.body instanceof FormData,
      });
      return Promise.resolve(
        new Response(JSON.stringify({ ok: true, deleted: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "ext-tok");
    const secretFile = new File(['{"installed":{"client_id":"cid","client_secret":"csec"}}'], "google_client_secret.json", {
      type: "application/json",
    });

    await client.getGoogleMcpStatus();
    await client.uploadGoogleClientSecret(secretFile);
    await client.uploadGoogleClientSecret({ raw_json: '{"installed":{}}' });
    await client.deleteGoogleClientSecret();
    await client.startGoogleOAuth({
      account_id: "personal",
      name: "Personal Gmail",
      services: { gmail: true, calendar: true, drive: false },
    });
    await client.getGoogleOAuthStatus("sess-123");
    await client.updateGoogleAccount("personal", {
      name: "Primary Gmail",
      is_default: true,
      enabled: true,
      allow_writes: true,
      services: { drive: true },
    });
    await client.testGoogleAccount("personal");
    await client.deleteGoogleAccount("personal", false);

    await client.getGitHubMcpStatus();
    await client.connectGitHubPat({
      id: "work",
      name: "Work GitHub",
      token: "github_pat_secret_123",
    });
    await client.importGitHubFromGh({ id: "oss", name: "OSS GitHub" });
    await client.updateGitHubAccount("work", {
      name: "Work Org",
      is_default: true,
      enabled: false,
      allow_writes: true,
    });
    await client.swapGitHubToken("work", { token: "github_pat_rotated_456" });
    await client.testGitHubAccount("work");
    await client.deleteGitHubAccount("work");

    expect(calls.every((c) => c.auth === "Bearer ext-tok")).toBe(true);
    expect(calls[1]?.isFormData).toBe(true);
    expect(calls[2]?.isFormData).toBe(false);
    expect(
      calls.map((c) => `${c.method} ${new URL(c.url).pathname}${new URL(c.url).search}`),
    ).toEqual([
      "GET /mcps/google",
      "POST /mcps/google/client-secret",
      "POST /mcps/google/client-secret",
      "DELETE /mcps/google/client-secret",
      "POST /mcps/google/oauth/start",
      "GET /mcps/google/oauth/status/sess-123",
      "PATCH /mcps/google/accounts/personal",
      "POST /mcps/google/accounts/personal/test",
      "DELETE /mcps/google/accounts/personal?revoke=false",
      "GET /mcps/github",
      "POST /mcps/github/accounts",
      "POST /mcps/github/accounts/import-gh",
      "PATCH /mcps/github/accounts/work",
      "POST /mcps/github/accounts/work/token",
      "POST /mcps/github/accounts/work/test",
      "DELETE /mcps/github/accounts/work",
    ]);
    expect(JSON.parse(calls[4]?.body ?? "{}")).toEqual({
      account_id: "personal",
      name: "Personal Gmail",
      services: { gmail: true, calendar: true, drive: false },
    });
    expect(JSON.parse(calls[10]?.body ?? "{}")).toEqual({
      id: "work",
      name: "Work GitHub",
      token: "github_pat_secret_123",
    });
    expect(JSON.parse(calls[13]?.body ?? "{}")).toEqual({
      token: "github_pat_rotated_456",
    });
  });

  it("supports run lifecycle, edit-impact, edit, regenerate, branch endpoints and 409 local_model_busy parsing", async () => {
    const calls: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const url = String(input);
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url,
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });

      if (url.endsWith("/sessions/s-busy/chat")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              detail: {
                code: "local_model_busy",
                active_session_id: "s-active",
                active_run_id: "run-99",
                resource_pool: "local_gpu",
                message: "Local model is currently busy in session s-active (run run-99).",
              },
            }),
            { status: 409, headers: { "Content-Type": "application/json" } },
          ),
        );
      }

      if (url.endsWith("/runs/active")) {
        return Promise.resolve(
          new Response(
            JSON.stringify([
              {
                run_id: "run-1",
                session_id: "s-1",
                resource_pool: "local_gpu",
                status: "running",
                started_at: "2026-12-17T10:00:00Z",
                partial_content: "Hi",
                partial_reasoning: "Thinking",
                tool_trace: [],
              },
            ]),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }

      return Promise.resolve(
        new Response(
          JSON.stringify({
            ok: true,
            active: true,
            run_id: "run-1",
            session_id: "s-1",
            message_id: "m-1",
            deleted_messages_count: 3,
            later_messages_count: 2,
            pending_approvals_count: 1,
            stopped: true,
            status: "completed",
            id: "s-branch",
            title: "Branch: Session 1",
            model_profile: "primary",
            created_at: "2026-12-17T10:00:00Z",
            updated_at: "2026-12-17T10:00:00Z",
            assistant_message: null,
            tool_events: [],
            pending_approvals: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "run-tok");
    const activeRuns = await client.getActiveRuns();
    expect(activeRuns).toHaveLength(1);
    expect(activeRuns[0]?.run_id).toBe("run-1");

    const sessionRun = await client.getSessionRun("s-1");
    expect(sessionRun.active).toBe(true);

    const stopRes = await client.stopSessionRun("s-1");
    expect(stopRes.stopped).toBe(true);

    const impact = await client.getMessageEditImpact("s-1", "m-1");
    expect(impact.later_messages_count).toBe(2);
    expect(impact.pending_approvals_count).toBe(1);

    await client.editMessage("s-1", "m-1", {
      content: "Edited prompt",
      model_profile: "fast",
      reasoning_effort: "off",
    });

    await client.regenerateMessage("s-1", "m-2", {
      model_profile: "primary",
      reasoning_effort: "medium",
    });

    const branched = await client.branchFromMessage("s-1", "m-2");
    expect(branched.title).toBe("Branch: Session 1");

    await expect(
      client.chat("s-busy", { content: "Hello" }),
    ).rejects.toSatisfy((err: unknown) => {
      return (
        err instanceof LocalModelBusyError &&
        err instanceof DaemonApiError &&
        err.status === 409 &&
        err.code === "local_model_busy" &&
        err.isLocalModelBusy &&
        err.active_session_id === "s-active" &&
        err.active_run_id === "run-99" &&
        err.resource_pool === "local_gpu"
      );
    });

    expect(calls.every((c) => c.auth === "Bearer run-tok")).toBe(true);
    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}`)).toEqual([
      "GET /runs/active",
      "GET /sessions/s-1/run",
      "POST /sessions/s-1/stop",
      "GET /sessions/s-1/messages/m-1/edit-impact",
      "POST /sessions/s-1/messages/m-1/edit",
      "POST /sessions/s-1/messages/m-2/regenerate",
      "POST /sessions/s-1/messages/m-2/branch",
      "POST /sessions/s-busy/chat",
    ]);
    expect(JSON.parse(calls[4]?.body ?? "{}")).toEqual({
      content: "Edited prompt",
      model_profile: "fast",
      reasoning_effort: "off",
    });
    expect(JSON.parse(calls[5]?.body ?? "{}")).toEqual({
      model_profile: "primary",
      reasoning_effort: "medium",
    });
  });

  it("supports all 12 /cloud/* API endpoints with Bearer auth", async () => {
    const calls: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url: String(input),
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });
      return Promise.resolve(
        new Response(
          JSON.stringify({
            ok: true,
            deleted: true,
            presets: [],
            providers: [],
            models: [],
            budgets: {
              daily_usd_cap: 2.0,
              daily_token_cap: 200000,
              auto_spillover_to_paid: false,
            },
            paid_within_budget: true,
            today_usage: {
              utc_date: "2026-12-17",
              free: {
                utc_date: "2026-12-17",
                prompt_tokens: 0,
                completion_tokens: 0,
                total_tokens: 0,
                total_cost_usd: 0,
                request_count: 0,
                success_count: 0,
                error_count: 0,
              },
              paid: {
                utc_date: "2026-12-17",
                prompt_tokens: 0,
                completion_tokens: 0,
                total_tokens: 0,
                total_cost_usd: 0,
                request_count: 0,
                success_count: 0,
                error_count: 0,
              },
              remaining_paid_usd: 2.0,
              remaining_paid_tokens: 200000,
            },
            days: 14,
            daily_breakdown: [],
            entries: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "cloud-tok");

    await client.getCloudPresets();
    await client.getCloudOverview();
    await client.createCloudProvider({
      preset: "nvidia_nim",
      name: "NVIDIA NIM",
      api_key: "nvapi-secret-key",
      rpm_limit_enabled: true,
      rpm_limit: 40,
      redact_pii: true,
    });
    await client.updateCloudProvider("nvidia_nim", {
      enabled: true,
      rpm_limit: 30,
      redact_pii: false,
    });
    await client.deleteCloudProvider("nvidia_nim");
    await client.createCloudModel({
      provider_id: "nvidia_nim",
      model_id: "meta/llama-3.3-70b-instruct",
      display_name: "Llama 3.3 70B",
      pool: "free",
      priority: 10,
    });
    await client.updateCloudModel("cloud:nvidia_nim:llama-3.3-70b-instruct", {
      model_id: "meta/llama-3.3-70b-instruct-v2",
      allow_in_chat: true,
    });
    await client.deleteCloudModel("cloud:nvidia_nim:llama-3.3-70b-instruct");
    await client.testCloudModel("cloud:nvidia_nim:llama-3.3-70b-instruct");
    await client.resetCloudModel("cloud:nvidia_nim:llama-3.3-70b-instruct");
    await client.updateCloudBudgets({
      daily_usd_cap: 5.5,
      daily_token_cap: 500000,
      auto_spillover_to_paid: true,
    });
    await client.getCloudUsage(14);

    expect(calls.every((c) => c.auth === "Bearer cloud-tok")).toBe(true);
    expect(
      calls.map((c) => `${c.method} ${new URL(c.url).pathname}${new URL(c.url).search}`),
    ).toEqual([
      "GET /cloud/presets",
      "GET /cloud/overview",
      "POST /cloud/providers",
      "PATCH /cloud/providers/nvidia_nim",
      "DELETE /cloud/providers/nvidia_nim",
      "POST /cloud/models",
      "PATCH /cloud/models/cloud%3Anvidia_nim%3Allama-3.3-70b-instruct",
      "DELETE /cloud/models/cloud%3Anvidia_nim%3Allama-3.3-70b-instruct",
      "POST /cloud/models/cloud%3Anvidia_nim%3Allama-3.3-70b-instruct/test",
      "POST /cloud/models/cloud%3Anvidia_nim%3Allama-3.3-70b-instruct/reset",
      "PATCH /cloud/budgets",
      "GET /cloud/usage?days=14",
    ]);
    expect(JSON.parse(calls[2]?.body ?? "{}")).toMatchObject({
      preset: "nvidia_nim",
      api_key: "nvapi-secret-key",
      rpm_limit: 40,
      redact_pii: true,
    });
    expect(JSON.parse(calls[6]?.body ?? "{}")).toEqual({
      model_id: "meta/llama-3.3-70b-instruct-v2",
      allow_in_chat: true,
    });
    expect(JSON.parse(calls[10]?.body ?? "{}")).toEqual({
      daily_usd_cap: 5.5,
      daily_token_cap: 500000,
      auto_spillover_to_paid: true,
    });
  });

  it("supports all 8 Task 11.2B multi-key pool, sync, and prune /cloud/* endpoints with Bearer auth", async () => {
    const calls: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url: String(input),
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });
      return Promise.resolve(
        new Response(
          JSON.stringify({
            ok: true,
            deleted: true,
            provider_id: "openrouter",
            key_id: "key-2",
            id: "key-2",
            label: "Backup Key",
            api_key_set: true,
            api_key_masked: "sk-or-...9999",
            enabled: true,
            rpm_limit_enabled: true,
            rpm_limit: 20,
            rpd_limit_enabled: false,
            rpd_limit: null,
            daily_quota_remaining: 48,
            quota_checked_at: null,
            health_status: "healthy",
            last_error: null,
            last_status_code: null,
            last_error_at: null,
            retry_after_seconds: null,
            consecutive_failures: 0,
            rpm_current: 0,
            rpm_limit_effective: 20,
            added: 2,
            updated: 1,
            deprecated: 1,
            quota_checked: true,
            error: null,
            results: [],
            total_added: 2,
            total_updated: 1,
            total_deprecated: 1,
            last_sync_at: "2026-12-17T10:00:00Z",
            auto_sync_interval_hours: 12,
            pruned_count: 1,
            pruned_slugs: ["cloud:openrouter:old-free"],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "key-tok");

    await client.addCloudProviderKey("openrouter", {
      label: "Backup Key",
      api_key: "sk-or-secret-2",
      rpm_limit_enabled: true,
      rpm_limit: 20,
    });
    await client.updateCloudProviderKey("openrouter", "key-2", {
      label: "Backup Key v2",
      enabled: false,
    });
    await client.resetCloudProviderKey("openrouter", "key-2");
    await client.deleteCloudProviderKey("openrouter", "key-2");
    await client.syncCloudProvider("openrouter");
    await client.syncAllCloudProviders();
    await client.updateCloudSyncSettings({ auto_sync_interval_hours: 12 });
    await client.pruneDeprecatedCloudModels();

    expect(calls.every((c) => c.auth === "Bearer key-tok")).toBe(true);
    expect(
      calls.map((c) => `${c.method} ${new URL(c.url).pathname}`),
    ).toEqual([
      "POST /cloud/providers/openrouter/keys",
      "PATCH /cloud/providers/openrouter/keys/key-2",
      "POST /cloud/providers/openrouter/keys/key-2/reset",
      "DELETE /cloud/providers/openrouter/keys/key-2",
      "POST /cloud/providers/openrouter/sync",
      "POST /cloud/sync",
      "PATCH /cloud/sync-settings",
      "POST /cloud/models/prune-deprecated",
    ]);
    expect(JSON.parse(calls[0]?.body ?? "{}")).toEqual({
      label: "Backup Key",
      api_key: "sk-or-secret-2",
      rpm_limit_enabled: true,
      rpm_limit: 20,
    });
    expect(JSON.parse(calls[1]?.body ?? "{}")).toEqual({
      label: "Backup Key v2",
      enabled: false,
    });
    expect(JSON.parse(calls[6]?.body ?? "{}")).toEqual({
      auto_sync_interval_hours: 12,
    });
  });

  it("supports updateSession, getSessionSubagents, mode payloads, and resolveApproval request_changes + feedback", async () => {
    const calls: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const fetchMock: typeof fetch = (input, init) => {
      const headers = (init?.headers as Record<string, string>) ?? {};
      calls.push({
        url: String(input),
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });
      const url = String(input);
      if (url.endsWith("/sessions/s-orch/subagents")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              session_id: "s-orch",
              batches: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/approvals/ap-sub-1/resolve")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              approval: {
                id: "ap-sub-1",
                audit_id: "aud-1",
                session_id: "s-orch",
                tool_name: "google.gmail_send",
                arguments_json: "{}",
                policy_tier: "tier_3_external_send",
                dry_run_preview: null,
                status: "denied",
                created_at: "2026-12-17T10:00:00Z",
                resolved_at: "2026-12-17T10:01:00Z",
                batch_id: "batch-1",
                subagent_id: "sub-1",
              },
              assistant_message: null,
              result_summary: null,
              error_text: null,
              duration_ms: null,
              status: "awaiting_approval",
              pending_approvals: [],
              batch_id: "batch-1",
              batch_status: "awaiting_approval",
              batch_remaining_approvals: 1,
              subagent_batches: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/sessions/s-orch/chat")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              session_id: "s-orch",
              status: "completed",
              assistant_message: null,
              tool_events: [],
              pending_approvals: [],
              subagent_batches: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            id: "s-orch",
            title: "Orch Session",
            model_profile: "primary",
            mode: "orchestrator",
            created_at: "2026-12-17T10:00:00Z",
            updated_at: "2026-12-17T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "orch-tok");

    const created = await client.createSession({
      title: "Orch Session",
      model_profile: "primary",
      mode: "orchestrator",
    });
    expect(created.mode).toBe("orchestrator");

    const updated = await client.updateSession("s-orch", { mode: "orchestrator" });
    expect(updated.mode).toBe("orchestrator");

    const subagents = await client.getSessionSubagents("s-orch");
    expect(subagents.session_id).toBe("s-orch");
    expect(subagents.batches).toEqual([]);

    await client.chat("s-orch", { content: "Run parallel", mode: "orchestrator" });
    const resolved = await client.resolveApproval("ap-sub-1", {
      decision: "request_changes",
      approved_by: "web-ui",
      feedback: "Use friendlier subject line",
      payload_sha256: "f".repeat(64),
    });
    expect(resolved.batch_remaining_approvals).toBe(1);

    expect(calls.every((c) => c.auth === "Bearer orch-tok")).toBe(true);
    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}`)).toEqual([
      "POST /sessions",
      "PATCH /sessions/s-orch",
      "GET /sessions/s-orch/subagents",
      "POST /sessions/s-orch/chat",
      "POST /approvals/ap-sub-1/resolve",
    ]);
    expect(JSON.parse(calls[0]?.body ?? "{}")).toEqual({
      title: "Orch Session",
      model_profile: "primary",
      mode: "orchestrator",
    });
    expect(JSON.parse(calls[1]?.body ?? "{}")).toEqual({ mode: "orchestrator" });
    expect(JSON.parse(calls[3]?.body ?? "{}")).toEqual({
      content: "Run parallel",
      mode: "orchestrator",
    });
    expect(JSON.parse(calls[4]?.body ?? "{}")).toEqual({
      decision: "request_changes",
      approved_by: "web-ui",
      payload_sha256: "f".repeat(64),
      feedback: "Use friendlier subject line",
    });
  });

  it("supports all 10 Task 12B /web-llm/* and /profile/browser-profiles* endpoints with Bearer auth", async () => {
    const calls: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const sampleStatus = {
      enabled: true,
      default_provider: "gemini",
      idle_close_seconds: 300,
      max_concurrent_tabs: 2,
      redact_pii: true,
      chrome_installed: true,
      chrome_path: "/usr/bin/google-chrome-stable",
      chrome_initialized: true,
      needs_chrome_init: false,
      downloaded_by_daemon: false,
      browser_open: false,
      active_tabs: 0,
      profile_path: "runtime/browser-profiles/web_llm",
      providers: {
        gemini: {
          id: "gemini",
          label: "Google Gemini",
          url: "https://gemini.google.com/app",
          enabled: true,
          status: "healthy",
          last_error: null,
          last_error_at: null,
          retry_after_seconds: null,
        },
        chatgpt: {
          id: "chatgpt",
          label: "ChatGPT",
          url: "https://chatgpt.com",
          enabled: true,
          status: "healthy",
          last_error: null,
          last_error_at: null,
          retry_after_seconds: null,
        },
      },
    };

    const fetchMock: typeof fetch = (input, init) => {
      const headers = (init?.headers as Record<string, string>) ?? {};
      const url = String(input);
      calls.push({
        url,
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });

      if (url.endsWith("/web-llm/status") || url.endsWith("/web-llm/settings")) {
        return Promise.resolve(
          new Response(JSON.stringify(sampleStatus), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.includes("/web-llm/chrome/")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              ok: true,
              message: "Chrome action ok",
              chrome_path: "/usr/bin/google-chrome-stable",
              status: sampleStatus,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/web-llm/focus")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              ok: true,
              focused: true,
              status: sampleStatus,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/web-llm/providers/gemini/resume")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              ok: true,
              provider: sampleStatus.providers.gemini,
              status: sampleStatus,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/profile/browser-profiles")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              profiles: [
                {
                  id: "web_llm",
                  label: "Web-LLM Chrome Profile",
                  path: "/tmp/runtime/browser-profiles/web_llm",
                  exists: true,
                  total_bytes: 1024,
                  cache_bytes: 512,
                  is_active: false,
                },
              ],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/clear-cache")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              ok: true,
              profile_id: "web_llm",
              cleared_bytes: 512,
              remaining_bytes: 512,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            ok: true,
            profile_id: "browser_mcp",
            cleared_bytes: 2048,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "webllm-tok");

    const status = await client.getWebLlmStatus();
    expect(status.default_provider).toBe("gemini");

    await client.updateWebLlmSettings({
      enabled: true,
      default_provider: "chatgpt",
      idle_close_seconds: 600,
      redact_pii: false,
      providers: { gemini: { enabled: true } },
    });
    await client.installWebLlmChrome();
    await client.openWebLlmChromeInit();
    await client.completeWebLlmChromeInit();
    const focusRes = await client.focusWebLlmBrowser();
    expect(focusRes.focused).toBe(true);
    const resumeRes = await client.resumeWebLlmProvider("gemini");
    expect(resumeRes.provider.id).toBe("gemini");

    const profiles = await client.getBrowserProfiles();
    expect(profiles.profiles).toHaveLength(1);
    const clearRes = await client.clearBrowserProfileCache("web_llm");
    expect(clearRes.cleared_bytes).toBe(512);
    const resetRes = await client.resetBrowserProfileData("browser_mcp");
    expect(resetRes.cleared_bytes).toBe(2048);

    expect(calls.every((c) => c.auth === "Bearer webllm-tok")).toBe(true);
    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}`)).toEqual([
      "GET /web-llm/status",
      "PATCH /web-llm/settings",
      "POST /web-llm/chrome/install",
      "POST /web-llm/chrome/open-init",
      "POST /web-llm/chrome/complete-init",
      "POST /web-llm/focus",
      "POST /web-llm/providers/gemini/resume",
      "GET /profile/browser-profiles",
      "POST /profile/browser-profiles/web_llm/clear-cache",
      "POST /profile/browser-profiles/browser_mcp/reset-data",
    ]);
    expect(JSON.parse(calls[1]?.body ?? "{}")).toEqual({
      enabled: true,
      default_provider: "chatgpt",
      idle_close_seconds: 600,
      redact_pii: false,
      providers: { gemini: { enabled: true } },
    });
  });

  it("supports Phase 13B/13C /browser/* endpoints, /web-llm/test, and 3-choice resolveApproval decisions", async () => {
    const calls: Array<{ url: string; method: string; auth: string; body: string }> = [];
    const sampleBrowserStatus = {
      ready: true,
      error: null,
      binary_available: true,
      binary_path: "/tmp/agent-browser",
      chrome_installed: true,
      chrome_path: "/usr/bin/google-chrome-stable",
      profile_mode: "isolated",
      headless: false,
      idle_close_seconds: 300,
      step_checkpoint: 25,
      max_identical_failures: 4,
      action_guardrails: {
        confirm_uploads: true,
        confirm_downloads: true,
        confirm_auth_or_checkout_submits: true,
      },
      browser_open: false,
      session_name: "browser_agent",
      profile_path: "runtime/browser-profiles/browser_agent",
      active_tabs: [],
      active_run: null,
      policy_summary: { allowlist_count: 4, blocklist_count: 0, history_count: 0 },
    };
    const samplePolicy = {
      ok: true,
      allowlist: ["localhost", "127.0.0.1", "chatgpt.com", "gemini.google.com"],
      blocklist: [],
      history: [],
      action_guardrails: sampleBrowserStatus.action_guardrails,
    };

    const fetchMock: typeof fetch = (input, init) => {
      const headers = (init?.headers as Record<string, string>) ?? {};
      const url = String(input);
      calls.push({
        url,
        method: init?.method ?? "GET",
        auth: headers.Authorization ?? "",
        body: String(init?.body ?? ""),
      });

      if (url.endsWith("/browser/status") || url.endsWith("/browser/settings")) {
        return Promise.resolve(
          new Response(JSON.stringify(sampleBrowserStatus), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.includes("/browser/policy")) {
        return Promise.resolve(
          new Response(JSON.stringify(samplePolicy), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.includes("/browser/history")) {
        return Promise.resolve(
          new Response(JSON.stringify({ ok: true, deleted_count: 1, deleted: true }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.endsWith("/browser/close")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({ ok: true, closed: true, status: sampleBrowserStatus }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/browser/doctor")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              ok: true,
              binary_check: { ok: true, version: "0.45.1" },
              chrome_check: { ok: true, version: "157.0" },
              live_snapshot_check: { ok: true, refs_count: 2, closed: true, stray_pids: [] },
              status: sampleBrowserStatus,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.includes("/browser/runs/")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              ok: true,
              run_id: "brun-1",
              status: url.endsWith("/takeover") ? "takeover_requested" : "completed",
              steps_completed: 25,
              step_limit: 40,
              current_url: "https://docs.python.org",
              summary: "done",
              error: null,
              repeated_failure: null,
              run_allowed_domains: ["docs.python.org"],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/web-llm/test")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              ok: true,
              site: "gemini",
              latency_ms: 150,
              snippet: "4",
              failover_attempts: [],
              error: null,
              status: { enabled: true },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            approval: { id: "ap-1", status: "approved" },
            assistant_message: null,
            result_summary: null,
            error_text: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    };

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "br-tok");

    await client.getBrowserStatus();
    await client.updateBrowserSettings({ headless: true, profile_mode: "attach" });
    await client.getBrowserPolicy();
    await client.addBrowserAllowlist("docs.python.org");
    await client.removeBrowserAllowlist("docs.python.org");
    await client.addBrowserBlocklist("spam.example");
    await client.removeBrowserBlocklist("spam.example");
    await client.clearBrowserHistory();
    await client.deleteBrowserHistoryEntry("example.com");
    await client.closeBrowser();
    await client.runBrowserDoctor({ run_live_check: true });
    await client.continueBrowserRun("brun-1", { extra_steps: 15 });
    await client.takeoverBrowserRun("brun-1");
    const testRes = await client.testWebLlm();
    expect(testRes.snippet).toBe("4");
    await client.resolveApproval("ap-1", { decision: "allow_once" });

    expect(calls.every((c) => c.auth === "Bearer br-tok")).toBe(true);
    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}`)).toEqual([
      "GET /browser/status",
      "PATCH /browser/settings",
      "GET /browser/policy",
      "POST /browser/policy/allowlist",
      "DELETE /browser/policy/allowlist/docs.python.org",
      "POST /browser/policy/blocklist",
      "DELETE /browser/policy/blocklist/spam.example",
      "DELETE /browser/history",
      "DELETE /browser/history/example.com",
      "POST /browser/close",
      "POST /browser/doctor",
      "POST /browser/runs/brun-1/continue",
      "POST /browser/runs/brun-1/takeover",
      "POST /web-llm/test",
      "POST /approvals/ap-1/resolve",
    ]);
  });
});
