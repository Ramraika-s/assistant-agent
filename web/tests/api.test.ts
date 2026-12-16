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
