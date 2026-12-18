import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { WebLlmSection } from "../src/components/WebLlmSection";
import { DaemonApiClient } from "../src/lib/api";
import type { WebLlmStatusResponse } from "../src/types";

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

function makeStatus(overrides?: Partial<WebLlmStatusResponse>): WebLlmStatusResponse {
  return {
    enabled: false,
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

describe("WebLlmSection — Web-LLM Browser Fallback (Tier 3)", () => {
  it("toggles master Enabled, default provider, PII redaction, idle timeout, and per-site toggles with strict form hygiene", async () => {
    const user = userEvent.setup();
    let current = makeStatus();
    const patches: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/web-llm/settings") && init?.method === "PATCH") {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        patches.push(body);
        current = {
          ...current,
          ...(typeof body.enabled === "boolean" ? { enabled: body.enabled } : {}),
          ...(typeof body.default_provider === "string"
            ? { default_provider: body.default_provider as "gemini" | "chatgpt" }
            : {}),
          ...(typeof body.redact_pii === "boolean" ? { redact_pii: body.redact_pii } : {}),
          ...(typeof body.idle_close_seconds === "number"
            ? { idle_close_seconds: body.idle_close_seconds }
            : {}),
          providers: body.providers
            ? {
                ...current.providers,
                ...(Object.fromEntries(
                  Object.entries(body.providers as Record<string, { enabled?: boolean }>).map(
                    ([site, patch]) => [
                      site,
                      {
                        ...current.providers[site],
                        enabled: patch.enabled ?? current.providers[site].enabled,
                        status:
                          patch.enabled === false
                            ? "disabled"
                            : current.providers[site].status === "disabled"
                              ? "healthy"
                              : current.providers[site].status,
                      },
                    ],
                  ),
                )),
              }
            : current.providers,
        };
        return jsonResponse(current);
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const onStatusChange = vi.fn((next: WebLlmStatusResponse) => {
      current = next;
    });

    const { container, rerender } = render(
      <WebLlmSection client={client} status={current} onStatusChange={onStatusChange} />,
    );

    assertUniqueFormIdsAndNames(container);
    expect(screen.getByText("Chrome Detected")).toBeInTheDocument();
    expect(screen.getByText("Initialized")).toBeInTheDocument();
    expect(screen.getByText("Active Tabs: 0 / 2")).toBeInTheDocument();

    // Toggle master Enabled
    const section = screen.getByRole("region", { name: "Web-LLM Browser Fallback (Tier 3)" });
    const headerToggle = within(section).getAllByLabelText("Enabled")[0];
    await user.click(headerToggle);
    rerender(
      <WebLlmSection client={client} status={current} onStatusChange={onStatusChange} />,
    );
    expect(current.enabled).toBe(true);

    // Switch default provider gemini -> chatgpt
    await user.selectOptions(screen.getByLabelText("Default Provider"), "chatgpt");
    rerender(
      <WebLlmSection client={client} status={current} onStatusChange={onStatusChange} />,
    );
    expect(current.default_provider).toBe("chatgpt");

    // Toggle PII redaction off and update idle timeout
    await user.click(screen.getByLabelText("PII Redaction"));
    rerender(
      <WebLlmSection client={client} status={current} onStatusChange={onStatusChange} />,
    );
    expect(current.redact_pii).toBe(false);

    await user.selectOptions(screen.getByLabelText("Idle Auto-Close"), "600");
    rerender(
      <WebLlmSection client={client} status={current} onStatusChange={onStatusChange} />,
    );
    expect(current.idle_close_seconds).toBe(600);

    // Toggle per-site Enabled on ChatGPT
    const siteEnableBoxes = within(section).getAllByLabelText("Enabled");
    await user.click(siteEnableBoxes[2]);
    rerender(
      <WebLlmSection client={client} status={current} onStatusChange={onStatusChange} />,
    );
    expect(current.providers.chatgpt.enabled).toBe(false);
    expect(patches).toEqual([
      { enabled: true },
      { default_provider: "chatgpt" },
      { redact_pii: false },
      { idle_close_seconds: 600 },
      { providers: { chatgpt: { enabled: false } } },
    ]);
  });

  it("handles missing Chrome install, first-run init handshake, and CAPTCHA/login-wall focus + resume", async () => {
    const user = userEvent.setup();
    let current = makeStatus({
      enabled: true,
      chrome_installed: false,
      chrome_path: null,
      chrome_initialized: false,
      needs_chrome_init: true,
    });
    const calledPaths: string[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const pathname = new URL(String(input)).pathname;
      calledPaths.push(pathname);
      if (pathname === "/web-llm/chrome/install") {
        current = {
          ...current,
          chrome_installed: true,
          chrome_path: "/tmp/bin/chrome/chrome",
          downloaded_by_daemon: true,
        };
        return jsonResponse({
          ok: true,
          message: "Extracted userspace Google Chrome",
          chrome_path: current.chrome_path,
          status: current,
        });
      }
      if (pathname === "/web-llm/chrome/open-init") {
        current = { ...current, browser_open: true };
        return jsonResponse({
          ok: true,
          message: "Opened visible Chrome init window",
          chrome_path: current.chrome_path,
          status: current,
        });
      }
      if (pathname === "/web-llm/chrome/complete-init") {
        current = {
          ...current,
          chrome_initialized: true,
          needs_chrome_init: false,
          providers: {
            ...current.providers,
            gemini: {
              ...current.providers.gemini,
              status: "needs_human_login",
              last_error: "Solve CAPTCHA / sign in required",
            },
          },
        };
        return jsonResponse({
          ok: true,
          message: "Chrome first-run initialization marked complete.",
          chrome_path: current.chrome_path,
          status: current,
        });
      }
      if (pathname === "/web-llm/focus") {
        return jsonResponse({
          ok: true,
          focused: true,
          status: current,
        });
      }
      if (pathname === "/web-llm/providers/gemini/resume") {
        current = {
          ...current,
          providers: {
            ...current.providers,
            gemini: {
              ...current.providers.gemini,
              status: "healthy",
              last_error: null,
            },
          },
        };
        return jsonResponse({
          ok: true,
          provider: current.providers.gemini,
          status: current,
        });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { container, rerender } = render(
      <WebLlmSection
        client={client}
        status={current}
        onStatusChange={(next) => {
          current = next;
        }}
      />,
    );

    expect(screen.getByText("Chrome Missing")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Install Google Chrome" }));
    rerender(
      <WebLlmSection
        client={client}
        status={current}
        onStatusChange={(next) => {
          current = next;
        }}
      />,
    );

    expect(screen.getByText("Chrome Detected")).toBeInTheDocument();
    expect(screen.getByText("Setup Needed")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Open Chrome Setup / Sign In" }));
    rerender(
      <WebLlmSection
        client={client}
        status={current}
        onStatusChange={(next) => {
          current = next;
        }}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Done" }));
    rerender(
      <WebLlmSection
        client={client}
        status={current}
        onStatusChange={(next) => {
          current = next;
        }}
      />,
    );

    // CAPTCHA / human login banner appears
    expect(screen.getByText(/Action Needed: Solve CAPTCHA \/ Sign in/i)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Bring Window to Front" }));
    await user.click(screen.getByRole("button", { name: "Resume / Mark Ready" }));
    rerender(
      <WebLlmSection
        client={client}
        status={current}
        onStatusChange={(next) => {
          current = next;
        }}
      />,
    );

    expect(screen.queryByText(/Action Needed: Solve CAPTCHA \/ Sign in/i)).not.toBeInTheDocument();
    expect(calledPaths).toEqual([
      "/web-llm/chrome/install",
      "/web-llm/chrome/open-init",
      "/web-llm/chrome/complete-init",
      "/web-llm/focus",
      "/web-llm/providers/gemini/resume",
    ]);
    assertUniqueFormIdsAndNames(container);
  });

  it("runs live diagnostics with loading state and renders Pass / Failover / Fail check results", async () => {
    const user = userEvent.setup();
    let current = makeStatus({ enabled: true });

    const pending: { resolve: ((res: Response) => void) | null } = { resolve: null };
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const pathname = new URL(String(input)).pathname;
      if (pathname === "/web-llm/diagnostics" && init?.method === "POST") {
        return new Promise<Response>((resolve) => {
          pending.resolve = resolve;
        });
      }
      return Promise.resolve(jsonResponse({}, 404));
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { rerender } = render(
      <WebLlmSection
        client={client}
        status={current}
        onStatusChange={(next) => {
          current = next;
        }}
      />,
    );

    const runBtn = screen.getByRole("button", { name: "Run Live Diagnostics" });
    expect(runBtn).toBeEnabled();

    await user.click(runBtn);
    expect(
      screen.getByRole("button", { name: "Running live Chrome diagnostics (5 checks)..." }),
    ).toBeDisabled();

    pending.resolve?.(
      jsonResponse({
        ok: false,
        error: null,
        started_at: "2026-12-18T00:00:00Z",
        finished_at: "2026-12-18T00:00:08Z",
        duration_ms: 8400,
        passed: 3,
        failover_passed: 1,
        failed: 1,
        skipped: 0,
        checks: [
          {
            id: "chatgpt_arithmetic",
            label: "ChatGPT Arithmetic",
            target_site: "chatgpt",
            actual_site: "chatgpt",
            status: "pass",
            latency_ms: 1200,
            snippet: "14 x 26 = 364",
            failover_attempts: [],
            error: null,
          },
          {
            id: "gemini_arithmetic",
            label: "Gemini Arithmetic",
            target_site: "gemini",
            actual_site: "chatgpt",
            status: "failover_pass",
            latency_ms: 2100,
            snippet: "364",
            failover_attempts: ["gemini: transient site error"],
            error: null,
          },
          {
            id: "gemini_latex",
            label: "Gemini LaTeX / KaTeX",
            target_site: "gemini",
            actual_site: null,
            status: "fail",
            latency_ms: 3000,
            snippet: "",
            failover_attempts: [],
            error: "gemini: prompt textbox not found",
          },
        ],
        status: { ...current, browser_open: false },
      }),
    );

    const resultsRegion = await screen.findByRole("region", { name: "Live Diagnostics Results" });
    rerender(
      <WebLlmSection
        client={client}
        status={current}
        onStatusChange={(next) => {
          current = next;
        }}
      />,
    );

    expect(within(resultsRegion).getByText("4/3 passed")).toBeInTheDocument();
    expect(within(resultsRegion).getByText("1 failover")).toBeInTheDocument();
    expect(within(resultsRegion).getByText("8.4s")).toBeInTheDocument();
    expect(within(resultsRegion).getByText("Pass")).toBeInTheDocument();
    expect(within(resultsRegion).getByText("Failover")).toBeInTheDocument();
    expect(within(resultsRegion).getByText("Fail")).toBeInTheDocument();
    expect(within(resultsRegion).getByText("14 x 26 = 364")).toBeInTheDocument();
    expect(within(resultsRegion).getByText("gemini: prompt textbox not found")).toBeInTheDocument();
    expect(
      within(resultsRegion).getByText(/Failover: gemini: transient site error/i),
    ).toBeInTheDocument();
  });

  it("shows Close Chrome button only when browser_open is true and refreshes status on click", async () => {
    const user = userEvent.setup();
    let current = makeStatus({ enabled: true, browser_open: false });

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const pathname = new URL(String(input)).pathname;
      if (pathname === "/web-llm/close-browser" && init?.method === "POST") {
        current = { ...current, browser_open: false, active_tabs: 0 };
        return jsonResponse({
          ok: true,
          closed: true,
          status: current,
        });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { rerender } = render(
      <WebLlmSection
        client={client}
        status={current}
        onStatusChange={(next) => {
          current = next;
        }}
      />,
    );

    expect(screen.queryByRole("button", { name: "Close Chrome" })).not.toBeInTheDocument();

    current = makeStatus({ enabled: true, browser_open: true });
    rerender(
      <WebLlmSection
        client={client}
        status={current}
        onStatusChange={(next) => {
          current = next;
        }}
      />,
    );

    const closeBtn = screen.getByRole("button", { name: "Close Chrome" });
    await user.click(closeBtn);
    rerender(
      <WebLlmSection
        client={client}
        status={current}
        onStatusChange={(next) => {
          current = next;
        }}
      />,
    );

    expect(current.browser_open).toBe(false);
    expect(screen.getByText("Closed Web-LLM Chrome window.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Close Chrome" })).not.toBeInTheDocument();
  });
});
