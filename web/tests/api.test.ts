import { describe, expect, it, vi } from "vitest";

import {
  DaemonApiClient,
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
});
