import { describe, expect, it } from "vitest";

import { DaemonApiClient, deriveWsUrl, validateLoopbackBaseUrl } from "../src/lib/api";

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
