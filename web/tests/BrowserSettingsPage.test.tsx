import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { DaemonApiClient } from "../src/lib/api";
import { BrowserSettingsPage } from "../src/pages/settings/BrowserSettingsPage";
import type {
  BrowserPolicyResponse,
  BrowserStatusResponse,
  WebLlmStatusResponse,
} from "../src/types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function assertUniqueFormIdsAndNames(container: HTMLElement) {
  const controls = Array.from(container.querySelectorAll("input, select, textarea"));
  const ids = controls.map((el) => el.getAttribute("id"));
  expect(controls.length).toBeGreaterThan(0);
  for (const el of controls) {
    expect(el.getAttribute("id")).toBeTruthy();
    expect(el.getAttribute("name")).toBeTruthy();
  }
  expect(new Set(ids).size).toBe(ids.length);
}

function makeBrowserStatus(overrides?: Partial<BrowserStatusResponse>): BrowserStatusResponse {
  return {
    ready: true,
    error: null,
    binary_available: true,
    binary_path: "/home/test/runtime/tools/agent-browser",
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
    policy_summary: {
      allowlist_count: 4,
      blocklist_count: 1,
      history_count: 2,
    },
    ...overrides,
  };
}

function makeBrowserPolicy(overrides?: Partial<BrowserPolicyResponse>): BrowserPolicyResponse {
  return {
    ok: true,
    allowlist: ["localhost", "127.0.0.1", "chatgpt.com", "gemini.google.com"],
    blocklist: ["spam.example"],
    history: [
      {
        domain: "docs.python.org",
        first_visited_at: "2026-12-18T10:00:00Z",
        last_visited_at: "2026-12-18T10:05:00Z",
        visit_count: 3,
        last_url: "https://docs.python.org/3/library/asyncio.html",
        last_mode: "isolated",
        last_decision: "allow_once",
      },
      {
        domain: "tracker.example",
        first_visited_at: "2026-12-18T09:00:00Z",
        last_visited_at: "2026-12-18T09:10:00Z",
        visit_count: 1,
        last_url: "https://tracker.example/",
        last_mode: "isolated",
        last_decision: "denied",
      },
    ],
    action_guardrails: {
      confirm_uploads: true,
      confirm_downloads: true,
      confirm_auth_or_checkout_submits: true,
    },
    ...overrides,
  };
}

function makeWebLlmStatus(overrides?: Partial<WebLlmStatusResponse>): WebLlmStatusResponse {
  return {
    enabled: true,
    default_provider: "gemini",
    idle_close_seconds: 300,
    max_concurrent_tabs: 2,
    redact_pii: true,
    engine: "agent-browser",
    chrome_installed: true,
    chrome_path: "/usr/bin/google-chrome-stable",
    chrome_initialized: true,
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
    ...overrides,
  };
}

describe("BrowserSettingsPage (Task 15B.4)", () => {
  it("renders single h1 with no nested main, manages engine/doctor, allow/block/history, loop & guardrails, and Web-LLM section", async () => {
    const user = userEvent.setup({ delay: null });
    let status = makeBrowserStatus();
    let policy = makeBrowserPolicy();
    const recordedPatches: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.endsWith("/browser/status") && method === "GET") return jsonResponse(status);
      if (url.endsWith("/browser/policy") && method === "GET") return jsonResponse(policy);
      if (url.endsWith("/web-llm/status") && method === "GET") return jsonResponse(makeWebLlmStatus());
      if (url.endsWith("/browser/settings") && method === "PATCH") {
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        recordedPatches.push(body);
        status = {
          ...status,
          ...body,
          action_guardrails: {
            ...status.action_guardrails,
            ...((body.action_guardrails as Record<string, boolean> | undefined) ?? {}),
          },
        };
        return jsonResponse(status);
      }
      if (url.endsWith("/browser/doctor") && method === "POST") {
        return jsonResponse({
          ok: true,
          binary_check: { ok: true, version: "agent-browser 0.2", error: null },
          chrome_check: { ok: true, version: "Chrome 138", error: null },
          live_snapshot_check: { ok: true, refs_count: 14, closed: true, stray_pids: [], error: null },
          status,
        });
      }
      if (url.endsWith("/browser/policy/allowlist") && method === "POST") {
        const { domain } = JSON.parse(String(init?.body)) as { domain: string };
        policy = { ...policy, allowlist: [...policy.allowlist, domain] };
        return jsonResponse(policy);
      }
      if (url.includes("/browser/policy/allowlist/") && method === "DELETE") {
        const domain = decodeURIComponent(url.split("/browser/policy/allowlist/")[1] ?? "");
        policy = { ...policy, allowlist: policy.allowlist.filter((d) => d !== domain) };
        return jsonResponse(policy);
      }
      if (url.endsWith("/browser/policy/blocklist") && method === "POST") {
        const { domain } = JSON.parse(String(init?.body)) as { domain: string };
        policy = { ...policy, blocklist: [...policy.blocklist, domain] };
        return jsonResponse(policy);
      }
      if (url.includes("/browser/policy/blocklist/") && method === "DELETE") {
        const domain = decodeURIComponent(url.split("/browser/policy/blocklist/")[1] ?? "");
        policy = { ...policy, blocklist: policy.blocklist.filter((d) => d !== domain) };
        return jsonResponse(policy);
      }
      if (url.includes("/browser/history/") && method === "DELETE") {
        const domain = decodeURIComponent(url.split("/browser/history/")[1] ?? "");
        policy = { ...policy, history: policy.history.filter((h) => h.domain !== domain) };
        return jsonResponse({ deleted: true });
      }
      if (url.endsWith("/browser/history") && method === "DELETE") {
        const deleted_count = policy.history.length;
        policy = { ...policy, history: [] };
        return jsonResponse({ deleted_count });
      }
      return jsonResponse({}, 404);
    });

    const onOpenModels = vi.fn();
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { container } = render(
      <MemoryRouter>
        <BrowserSettingsPage client={client} onOpenModels={onOpenModels} />
      </MemoryRouter>,
    );

    expect(await screen.findByRole("heading", { name: "Browser Governance" })).toBeInTheDocument();
    expect(container.querySelectorAll("h1")).toHaveLength(1);
    expect(container.querySelectorAll("main")).toHaveLength(0);
    expect(await screen.findByText("agent-browser Ready")).toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    // Run Browser Doctor
    await user.click(screen.getByRole("button", { name: "Run Browser Doctor" }));
    expect(await screen.findByText("All Checks Passed")).toBeInTheDocument();
    expect(screen.getByText("0 stray PIDs")).toBeInTheDocument();

    // Headless & Profile mode
    await user.click(screen.getByLabelText("Headless Mode"));
    expect(recordedPatches.some((p) => p.headless === true)).toBe(true);
    await user.selectOptions(screen.getByLabelText("Profile Mode"), "attach");
    expect(await screen.findByText(/chrome:\/\/inspect\/#remote-debugging/i)).toBeInTheDocument();

    // Allowlist & Blocklist add/remove
    const allowSection = screen.getByRole("region", { name: "Domain Allowlist" });
    await user.type(within(allowSection).getByLabelText("Add domain to allowlist"), "docs.rs");
    await user.click(within(allowSection).getByRole("button", { name: "Add" }));
    expect(await within(allowSection).findByText("docs.rs")).toBeInTheDocument();

    await user.click(within(allowSection).getByRole("button", { name: "Remove docs.rs from allowlist" }));
    expect(await screen.findByText("Removed docs.rs from browser allowlist.")).toBeInTheDocument();

    // History Allow & Clear
    await user.click(screen.getByRole("button", { name: "Allow docs.python.org" }));
    expect(await screen.findByText("Allowed docs.python.org.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear History" }));
    expect(await screen.findByText(/Cleared 2 domain history entry/)).toBeInTheDocument();

    // Loop settings & guardrail toggle
    const stepInput = screen.getByLabelText("Step Checkpoint");
    await user.clear(stepInput);
    await user.type(stepInput, "40");
    await user.click(screen.getByRole("button", { name: "Save Loop Settings" }));
    expect(await screen.findByText("Saved agent loop & idle settings.")).toBeInTheDocument();
    await user.click(screen.getByLabelText("Confirm File Uploads"));
    expect(recordedPatches.some((p) => (p.action_guardrails as Record<string, boolean> | undefined)?.confirm_uploads === false)).toBe(true);

    // WebLlmSection mounted + Models cross-link
    expect(screen.getByRole("region", { name: "Web-LLM Browser Fallback (Tier 3)" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Models & @web_llm" }));
    expect(onOpenModels).toHaveBeenCalledTimes(1);
  });

  it("loads only once even when parent passes inline onWebLlmChanged callback and re-renders", async () => {
    const statusCalls: number[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/browser/status")) {
        statusCalls.push(1);
        return jsonResponse(makeBrowserStatus());
      }
      if (url.endsWith("/browser/policy")) return jsonResponse(makeBrowserPolicy());
      if (url.endsWith("/web-llm/status")) return jsonResponse(makeWebLlmStatus());
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { rerender } = render(
      <MemoryRouter>
        <BrowserSettingsPage client={client} onWebLlmChanged={() => {}} />
      </MemoryRouter>,
    );
    expect(await screen.findByText("agent-browser Ready")).toBeInTheDocument();
    rerender(
      <MemoryRouter>
        <BrowserSettingsPage client={client} onWebLlmChanged={() => {}} />
      </MemoryRouter>,
    );
    await new Promise((r) => setTimeout(r, 40));
    expect(statusCalls).toHaveLength(1);
  });
});
