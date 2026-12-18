import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { BrowserView } from "../src/components/BrowserView";
import { DaemonApiClient } from "../src/lib/api";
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
      blocklist_count: 0,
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
    ...overrides,
  };
}

describe("BrowserView — Dedicated Browser Agent & Domain Policy Control Plane", () => {
  it("renders engine readiness, toggles headless & profile mode, runs Browser Doctor, and closes open Chrome", async () => {
    const user = userEvent.setup();
    let status = makeBrowserStatus({ browser_open: true });
    const policy = makeBrowserPolicy();
    const webLlmStatus = makeWebLlmStatus();
    const settingsPatches: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input));
      const method = init?.method ?? "GET";

      if (url.pathname === "/browser/status" && method === "GET") {
        return jsonResponse(status);
      }
      if (url.pathname === "/browser/policy" && method === "GET") {
        return jsonResponse(policy);
      }
      if (url.pathname === "/web-llm/status" && method === "GET") {
        return jsonResponse(webLlmStatus);
      }
      if (url.pathname === "/browser/settings" && method === "PATCH") {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        settingsPatches.push(body);
        status = {
          ...status,
          ...(typeof body.headless === "boolean" ? { headless: body.headless } : {}),
          ...(typeof body.profile_mode === "string"
            ? { profile_mode: body.profile_mode as "isolated" | "attach" }
            : {}),
        };
        return jsonResponse(status);
      }
      if (url.pathname === "/browser/doctor" && method === "POST") {
        return jsonResponse({
          ok: true,
          binary_check: {
            ok: true,
            path: "/home/test/runtime/tools/agent-browser",
            version: "agent-browser 0.45.1",
            error: null,
          },
          chrome_check: {
            ok: true,
            path: "/usr/bin/google-chrome-stable",
            version: "Google Chrome 157.0.0.1",
            error: null,
          },
          live_snapshot_check: {
            ok: true,
            skipped: false,
            url: "http://127.0.0.1:41234/",
            refs_count: 2,
            closed: true,
            stray_pids: [],
            error: null,
          },
          status,
        });
      }
      if (url.pathname === "/browser/close" && method === "POST") {
        status = { ...status, browser_open: false };
        return jsonResponse({ ok: true, closed: true, status });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { container } = render(<BrowserView client={client} />);

    expect(await screen.findByText("agent-browser Ready")).toBeInTheDocument();
    expect(screen.getByText("System Chrome Ready")).toBeInTheDocument();
    expect(screen.getByText("Browser Open")).toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    // Toggle Headless Mode
    await user.click(screen.getByLabelText(/Headless Mode/i));
    expect(settingsPatches[0]).toEqual({ headless: true });

    // Switch Profile Mode -> attach shows chrome://inspect/#remote-debugging note
    await user.selectOptions(screen.getByLabelText("Profile Mode"), "attach");
    expect(settingsPatches[1]).toEqual({ profile_mode: "attach" });
    expect(
      await screen.findByText(/chrome:\/\/inspect\/#remote-debugging/i),
    ).toBeInTheDocument();

    // Run Browser Doctor -> 3-check card + 0 stray PIDs
    await user.click(screen.getByRole("button", { name: "Run Browser Doctor" }));
    const doctorCard = await screen.findByRole("region", { name: "Browser Doctor Results" });
    expect(within(doctorCard).getByText("Binary")).toBeInTheDocument();
    expect(within(doctorCard).getByText("System Chrome")).toBeInTheDocument();
    expect(within(doctorCard).getByText("Live Snapshot")).toBeInTheDocument();
    expect(within(doctorCard).getByText("0 stray PIDs")).toBeInTheDocument();
    expect(within(doctorCard).getByText("agent-browser 0.45.1")).toBeInTheDocument();

    // Close Chrome button visible when browser_open === true, disappears after closing
    const engineSection = screen.getByRole("region", { name: "Engine and Session Control" });
    await user.click(within(engineSection).getByRole("button", { name: "Close Chrome" }));
    expect(await screen.findByText("Closed active browser session.")).toBeInTheDocument();
    expect(
      within(engineSection).queryByRole("button", { name: "Close Chrome" }),
    ).not.toBeInTheDocument();
  });

  it("manages allowlist/blocklist CRUD, history promote/block/remove/clear, guardrails, and moved Web-LLM Test", async () => {
    const user = userEvent.setup();
    let status = makeBrowserStatus();
    let policy = makeBrowserPolicy();
    let webLlmStatus = makeWebLlmStatus();
    const guardrailPatches: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input));
      const method = init?.method ?? "GET";

      if (url.pathname === "/browser/status" && method === "GET") {
        return jsonResponse(status);
      }
      if (url.pathname === "/browser/policy" && method === "GET") {
        return jsonResponse(policy);
      }
      if (url.pathname === "/web-llm/status" && method === "GET") {
        return jsonResponse(webLlmStatus);
      }
      if (url.pathname === "/browser/policy/allowlist" && method === "POST") {
        const { domain } = JSON.parse(String(init?.body)) as { domain: string };
        policy = {
          ...policy,
          allowlist: policy.allowlist.includes(domain)
            ? policy.allowlist
            : [...policy.allowlist, domain],
        };
        return jsonResponse(policy);
      }
      if (url.pathname.startsWith("/browser/policy/allowlist/") && method === "DELETE") {
        const domain = decodeURIComponent(url.pathname.split("/").pop() ?? "");
        policy = { ...policy, allowlist: policy.allowlist.filter((d) => d !== domain) };
        return jsonResponse(policy);
      }
      if (url.pathname === "/browser/policy/blocklist" && method === "POST") {
        const { domain } = JSON.parse(String(init?.body)) as { domain: string };
        policy = {
          ...policy,
          blocklist: policy.blocklist.includes(domain)
            ? policy.blocklist
            : [...policy.blocklist, domain],
        };
        return jsonResponse(policy);
      }
      if (url.pathname.startsWith("/browser/policy/blocklist/") && method === "DELETE") {
        const domain = decodeURIComponent(url.pathname.split("/").pop() ?? "");
        policy = { ...policy, blocklist: policy.blocklist.filter((d) => d !== domain) };
        return jsonResponse(policy);
      }
      if (url.pathname === "/browser/history" && method === "DELETE") {
        const count = policy.history.length;
        policy = { ...policy, history: [] };
        return jsonResponse({ ok: true, deleted_count: count });
      }
      if (url.pathname.startsWith("/browser/history/") && method === "DELETE") {
        const domain = decodeURIComponent(url.pathname.split("/").pop() ?? "");
        policy = { ...policy, history: policy.history.filter((h) => h.domain !== domain) };
        return jsonResponse({ ok: true, deleted: true, domain });
      }
      if (url.pathname === "/browser/settings" && method === "PATCH") {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        guardrailPatches.push(body);
        status = {
          ...status,
          ...(typeof body.step_checkpoint === "number"
            ? { step_checkpoint: body.step_checkpoint }
            : {}),
          ...(typeof body.max_identical_failures === "number"
            ? { max_identical_failures: body.max_identical_failures }
            : {}),
          ...(typeof body.idle_close_seconds === "number"
            ? { idle_close_seconds: body.idle_close_seconds }
            : {}),
          action_guardrails: body.action_guardrails
            ? {
                ...status.action_guardrails,
                ...(body.action_guardrails as Record<string, boolean>),
              }
            : status.action_guardrails,
        };
        return jsonResponse(status);
      }
      if (url.pathname === "/web-llm/test" && method === "POST") {
        return jsonResponse({
          ok: true,
          site: "gemini",
          latency_ms: 210,
          snippet: "4",
          failover_attempts: [],
          error: null,
          status: webLlmStatus,
        });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(
      <BrowserView
        client={client}
        webLlmStatus={webLlmStatus}
        onWebLlmChanged={(next) => {
          webLlmStatus = next;
        }}
      />,
    );

    const allowRegion = await screen.findByRole("region", { name: "Domain Allowlist" });
    const blockRegion = screen.getByRole("region", { name: "Domain Blocklist" });
    const historyRegion = screen.getByRole("region", { name: "Visited Domain History" });

    // Pre-seeded domains displayed
    expect(within(allowRegion).getByText("localhost")).toBeInTheDocument();
    expect(within(allowRegion).getByText("127.0.0.1")).toBeInTheDocument();
    expect(within(allowRegion).getByText("chatgpt.com")).toBeInTheDocument();
    expect(within(allowRegion).getByText("gemini.google.com")).toBeInTheDocument();

    // Add & remove allowlist
    await user.type(within(allowRegion).getByLabelText("Add domain to allowlist"), "fastapi.tiangolo.com");
    await user.click(within(allowRegion).getByRole("button", { name: "Add" }));
    expect(await within(allowRegion).findByText("fastapi.tiangolo.com")).toBeInTheDocument();
    await user.click(within(allowRegion).getByRole("button", { name: "Remove fastapi.tiangolo.com from allowlist" }));
    expect(within(allowRegion).queryByText("fastapi.tiangolo.com")).not.toBeInTheDocument();

    // Add & remove blocklist
    await user.type(within(blockRegion).getByLabelText("Add domain to blocklist"), "ads.example");
    await user.click(within(blockRegion).getByRole("button", { name: "Add" }));
    expect(await within(blockRegion).findByText("ads.example")).toBeInTheDocument();
    await user.click(within(blockRegion).getByRole("button", { name: "Remove ads.example from blocklist" }));
    expect(within(blockRegion).queryByText("ads.example")).not.toBeInTheDocument();

    // History promote, block, remove, and clear
    await user.click(within(historyRegion).getByRole("button", { name: "Allow docs.python.org" }));
    expect(await within(allowRegion).findByText("docs.python.org")).toBeInTheDocument();

    await user.click(within(historyRegion).getByRole("button", { name: "Block tracker.example" }));
    expect(await within(blockRegion).findByText("tracker.example")).toBeInTheDocument();

    await user.click(within(historyRegion).getByRole("button", { name: "Remove tracker.example from history" }));
    expect(within(historyRegion).queryByText("tracker.example")).not.toBeInTheDocument();

    await user.click(within(historyRegion).getByRole("button", { name: "Clear History" }));
    expect(await within(historyRegion).findByText("No visited domains recorded yet.")).toBeInTheDocument();

    // Guardrail toggles + loop save
    await user.click(screen.getByLabelText("Confirm File Uploads"));
    const stepInput = screen.getByLabelText("Step Checkpoint");
    await user.clear(stepInput);
    await user.type(stepInput, "30");
    await user.click(screen.getByRole("button", { name: "Save Loop Settings" }));
    expect(guardrailPatches).toEqual([
      { action_guardrails: { confirm_uploads: false } },
      { step_checkpoint: 30, max_identical_failures: 4, idle_close_seconds: 300 },
    ]);

    // Moved WebLlmSection + 1-click Test Web-LLM
    await user.click(screen.getByRole("button", { name: "Test Web-LLM" }));
    const testCard = await screen.findByRole("region", { name: "Web-LLM Test Result" });
    expect(within(testCard).getByText("Pass")).toBeInTheDocument();
    expect(within(testCard).getByText("gemini")).toBeInTheDocument();
    expect(within(testCard).getByText("4")).toBeInTheDocument();
  });
});
