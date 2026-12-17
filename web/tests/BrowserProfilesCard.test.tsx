import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { BrowserProfilesCard } from "../src/components/BrowserProfilesCard";
import { DaemonApiClient } from "../src/lib/api";
import type { BrowserProfileSummary } from "../src/types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("BrowserProfilesCard — Dual Browser Profiles & Cache Controls", () => {
  it("renders formatted sizes, disables empty missing profile, and runs 2-step Clear Cache & Reset All Data without window.confirm", async () => {
    const user = userEvent.setup();
    const confirmSpy = vi.spyOn(window, "confirm").mockImplementation(() => true);

    let profiles: BrowserProfileSummary[] = [
      {
        id: "web_llm",
        label: "Web-LLM Chrome Profile",
        path: "/home/test/assistant-agent/runtime/browser-profiles/web_llm",
        exists: true,
        total_bytes: 47_500_493, // 45.3 MiB
        cache_bytes: 39_111_885, // 37.3 MiB
        is_active: false,
      },
      {
        id: "browser_mcp",
        label: "General Browser MCP Profile",
        path: "/home/test/assistant-agent/runtime/browser-profiles/browser_mcp",
        exists: false,
        total_bytes: 0,
        cache_bytes: 0,
        is_active: false,
      },
    ];

    const calls: string[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const pathname = new URL(url).pathname;
      const method = init?.method ?? "GET";
      calls.push(`${method} ${pathname}`);

      if (pathname === "/profile/browser-profiles" && method === "GET") {
        return jsonResponse({ profiles });
      }
      if (pathname === "/profile/browser-profiles/web_llm/clear-cache" && method === "POST") {
        profiles = profiles.map((p) =>
          p.id === "web_llm"
            ? { ...p, total_bytes: 8_388_608, cache_bytes: 0 }
            : p,
        );
        return jsonResponse({
          ok: true,
          profile_id: "web_llm",
          cleared_bytes: 39_111_885,
          remaining_bytes: 8_388_608,
        });
      }
      if (pathname === "/profile/browser-profiles/web_llm/reset-data" && method === "POST") {
        profiles = profiles.map((p) =>
          p.id === "web_llm"
            ? { ...p, exists: false, total_bytes: 0, cache_bytes: 0 }
            : p,
        );
        return jsonResponse({
          ok: true,
          profile_id: "web_llm",
          cleared_bytes: 8_388_608,
        });
      }
      return jsonResponse({}, 404);
    });

    const onWebLlmReset = vi.fn();
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { container } = render(
      <BrowserProfilesCard client={client} onWebLlmReset={onWebLlmReset} />,
    );

    const webLlmCard = within(
      await screen.findByRole("article", { name: "Web-LLM Chrome Profile" }),
    );
    expect(webLlmCard.getByText("Closed")).toBeInTheDocument();
    expect(webLlmCard.getByText("Total Size: 45.3 MiB")).toBeInTheDocument();
    expect(webLlmCard.getByText("Cache Size: 37.3 MiB")).toBeInTheDocument();

    const mcpCard = within(screen.getByRole("article", { name: "General Browser MCP Profile" }));
    expect(mcpCard.getByText("Not created yet")).toBeInTheDocument();
    expect(mcpCard.getByText("Total Size: 0 B")).toBeInTheDocument();
    expect(mcpCard.getByRole("button", { name: "Clear Cache Only" })).toBeDisabled();
    expect(mcpCard.getByRole("button", { name: "Reset All Data" })).toBeDisabled();

    // 2-step Clear Cache Only (does NOT call reset-data)
    await user.click(webLlmCard.getByRole("button", { name: "Clear Cache Only" }));
    expect(webLlmCard.getByText(/Keep logins & cookies\?/i)).toBeInTheDocument();
    await user.click(webLlmCard.getByRole("button", { name: "Confirm Clear Cache" }));

    expect(
      await screen.findByText(/Cleared 37\.3 MiB cache from Web-LLM Chrome Profile/i),
    ).toBeInTheDocument();
    expect(webLlmCard.getByText("Total Size: 8.0 MiB")).toBeInTheDocument();
    expect(webLlmCard.getByText("Cache Size: 0 B")).toBeInTheDocument();
    expect(onWebLlmReset).not.toHaveBeenCalled();

    // 2-step Reset All Data -> refreshes & invokes onWebLlmReset
    await user.click(webLlmCard.getByRole("button", { name: "Reset All Data" }));
    expect(webLlmCard.getByText(/Wipes logins, cookies & cache!/i)).toBeInTheDocument();
    await user.click(webLlmCard.getByRole("button", { name: "Confirm Reset" }));

    await waitFor(() => {
      expect(onWebLlmReset).toHaveBeenCalledTimes(1);
    });
    expect(
      await screen.findByText(/Reset all data for Web-LLM Chrome Profile/i),
    ).toBeInTheDocument();
    expect(webLlmCard.getByText("Not created yet")).toBeInTheDocument();
    expect(confirmSpy).not.toHaveBeenCalled();

    // Strict form hygiene check if any form controls exist
    const controls = Array.from(container.querySelectorAll("input, select, textarea"));
    const ids = controls.map((el) => el.getAttribute("id"));
    for (const el of controls) {
      expect(el.getAttribute("id")).toBeTruthy();
      expect(el.getAttribute("name")).toBeTruthy();
    }
    expect(new Set(ids).size).toBe(ids.length);

    expect(calls).toEqual([
      "GET /profile/browser-profiles",
      "POST /profile/browser-profiles/web_llm/clear-cache",
      "GET /profile/browser-profiles",
      "POST /profile/browser-profiles/web_llm/reset-data",
      "GET /profile/browser-profiles",
    ]);

    confirmSpy.mockRestore();
  });
});
