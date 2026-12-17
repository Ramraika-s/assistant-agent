import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { McpsView } from "../src/components/McpsView";
import { DaemonApiClient } from "../src/lib/api";
import type {
  GitHubAccountItem,
  GoogleAccountItem,
  HealthResponse,
  SystemToolsResponse,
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

const SAMPLE_HEALTH: HealthResponse = {
  status: "ok",
  daemon_host: "127.0.0.1",
  daemon_port: 8787,
  db_path: "runtime/assistant_agent.db",
  llm_base_url: "http://127.0.0.1:8080/v1",
  llm_reachable: true,
  mcp_servers: {
    fedora_sys: 9,
    dev_ops: 8,
    web_search: 2,
    files_rag: 5,
    browser: 12,
    kde_wayland: 6,
  },
};

describe("McpsView (Task 10.1C)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders Core 6 MCPs, manages multi-account @google & @github flows, refreshes tools, enforces form hygiene, and renders 3 runbooks", async () => {
    const user = userEvent.setup();
    const openMock = vi.fn(() => null);
    vi.stubGlobal("open", openMock);
    const writeTextMock = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: writeTextMock },
      configurable: true,
    });

    let clientSecretConfigured = false;
    let clientIdHint: string | null = null;
    let googleAccounts: GoogleAccountItem[] = [
      {
        id: "college",
        name: "College Gmail",
        email: "shivam@college.edu",
        is_default: true,
        enabled: true,
        allow_writes: false,
        services: { gmail: true, calendar: true, drive: false },
        granted_scopes: ["https://www.googleapis.com/auth/gmail.readonly"],
        missing_services: ["drive"],
        needs_reauth: true,
        health: "needs_reauth",
        last_error: "Missing Drive scope",
        last_checked_at: "2026-12-17T01:00:00Z",
        created_at: "2026-12-17T01:00:00Z",
        updated_at: "2026-12-17T01:00:00Z",
      },
    ];

    let oauthPollCount = 0;

    let githubAccounts: GitHubAccountItem[] = [
      {
        id: "work",
        name: "Work GitHub",
        username: "shivam-work",
        display_name: "Shivam Work",
        token_type: "pat_classic",
        scopes: ["repo", "read:org"],
        is_default: true,
        enabled: true,
        allow_writes: false,
        health: "active",
        last_error: null,
        last_checked_at: "2026-12-17T01:00:00Z",
        created_at: "2026-12-17T01:00:00Z",
        updated_at: "2026-12-17T01:00:00Z",
      },
    ];

    let toolsCatalog: SystemToolsResponse = {
      total_tools: 2,
      tier_counts: { tier_0_read_only: 1, tier_3_external_send: 1 },
      servers: [
        {
          server: "fedora_sys",
          tool_count: 1,
          tools: [
            {
              canonical_name: "fedora_sys.disk_usage",
              short_name: "disk_usage",
              server: "fedora_sys",
              description: "Check mounted filesystem disk usage.",
              tier: "tier_0_read_only",
              decision: "auto_allow",
              requires_dry_run: false,
              category: "Read-Only",
              parameters_summary: "none",
            },
          ],
        },
        {
          server: "google",
          tool_count: 1,
          tools: [
            {
              canonical_name: "google.gmail_send",
              short_name: "gmail_send",
              server: "google",
              description: "Send an email via Gmail.",
              tier: "tier_3_external_send",
              decision: "require_approval",
              requires_dry_run: true,
              category: "External Send",
              parameters_summary: "to*: string, subject*: string, body*: string",
            },
          ],
        },
      ],
    };

    const deletedGoogleCalls: Array<{ id: string; revoke: string }> = [];
    const patSubmissions: string[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.endsWith("/system/tools") && method === "GET") {
        return jsonResponse(toolsCatalog);
      }
      if (url.endsWith("/mcps/custom") && method === "GET") {
        return jsonResponse({ servers: [], builtin_external: [] });
      }

      // Google endpoints
      if (url.endsWith("/mcps/google") && method === "GET") {
        return jsonResponse({
          client_secret_configured: clientSecretConfigured,
          client_id_hint: clientIdHint,
          connected: googleAccounts.some((a) => a.enabled),
          tool_count: 9,
          accounts: googleAccounts,
        });
      }
      if (url.endsWith("/mcps/google/client-secret") && method === "POST") {
        clientSecretConfigured = true;
        clientIdHint = "123456...apps.googleusercontent.com";
        return jsonResponse({
          client_secret_configured: true,
          client_id_hint: clientIdHint,
          connected: true,
          tool_count: 9,
          accounts: googleAccounts,
        });
      }
      if (url.endsWith("/mcps/google/client-secret") && method === "DELETE") {
        clientSecretConfigured = false;
        clientIdHint = null;
        return jsonResponse({
          deleted: true,
          client_secret_configured: false,
          client_id_hint: null,
        });
      }
      if (url.endsWith("/mcps/google/oauth/start") && method === "POST") {
        oauthPollCount = 0;
        return jsonResponse({
          session_id: "oauth-sess-1",
          auth_url: "https://accounts.google.com/o/oauth2/v2/auth?state=xyz",
          expires_at: "2026-12-17T03:00:00Z",
          redirect_uri: "http://127.0.0.1:44444/callback",
        });
      }
      if (url.endsWith("/mcps/google/oauth/status/oauth-sess-1") && method === "GET") {
        oauthPollCount += 1;
        if (oauthPollCount === 1) {
          return jsonResponse({
            session_id: "oauth-sess-1",
            status: "pending",
            account_id: null,
            account: null,
            error: null,
            expires_at: "2026-12-17T03:00:00Z",
          });
        }
        const added: GoogleAccountItem = {
          id: "personal",
          name: "Personal Gmail",
          email: "shivam@gmail.com",
          is_default: false,
          enabled: true,
          allow_writes: false,
          services: { gmail: true, calendar: true, drive: true },
          granted_scopes: [],
          missing_services: [],
          needs_reauth: false,
          health: "active",
          last_error: null,
          last_checked_at: "2026-12-17T02:00:00Z",
          created_at: "2026-12-17T02:00:00Z",
          updated_at: "2026-12-17T02:00:00Z",
        };
        if (!googleAccounts.some((a) => a.id === "personal")) {
          googleAccounts = [...googleAccounts, added];
        }
        toolsCatalog = {
          ...toolsCatalog,
          total_tools: 3,
        };
        return jsonResponse({
          session_id: "oauth-sess-1",
          status: "completed",
          account_id: "personal",
          account: added,
          error: null,
          expires_at: "2026-12-17T03:00:00Z",
        });
      }
      if (url.includes("/mcps/google/accounts/") && url.endsWith("/test") && method === "POST") {
        const id = url.split("/mcps/google/accounts/")[1]?.split("/test")[0] ?? "";
        const acct = googleAccounts.find((a) => a.id === id) ?? googleAccounts[0]!;
        return jsonResponse({ ok: true, message: "Gmail/Calendar/Drive reachable", account: acct });
      }
      if (url.includes("/mcps/google/accounts/") && method === "PATCH") {
        const id = url.split("/mcps/google/accounts/")[1] ?? "";
        const patch = JSON.parse(String(init?.body)) as Record<string, unknown>;
        googleAccounts = googleAccounts.map((a) => {
          if (a.id !== id) {
            return patch.is_default ? { ...a, is_default: false } : a;
          }
          return {
            ...a,
            ...(typeof patch.name === "string" ? { name: patch.name } : {}),
            ...(typeof patch.enabled === "boolean" ? { enabled: patch.enabled } : {}),
            ...(typeof patch.allow_writes === "boolean" ? { allow_writes: patch.allow_writes } : {}),
            ...(typeof patch.is_default === "boolean" ? { is_default: patch.is_default } : {}),
            ...(patch.services && typeof patch.services === "object"
              ? { services: { ...a.services, ...(patch.services as GoogleAccountItem["services"]) } }
              : {}),
          };
        });
        return jsonResponse(googleAccounts.find((a) => a.id === id));
      }
      if (url.includes("/mcps/google/accounts/") && method === "DELETE") {
        const parsed = new URL(url);
        const id = parsed.pathname.split("/mcps/google/accounts/")[1] ?? "";
        const revoke = parsed.searchParams.get("revoke") ?? "true";
        deletedGoogleCalls.push({ id, revoke });
        googleAccounts = googleAccounts.filter((a) => a.id !== id);
        return jsonResponse({ deleted: true, account_id: id, revoked: revoke === "true", connected: true });
      }

      // GitHub endpoints
      if (url.endsWith("/mcps/github") && method === "GET") {
        return jsonResponse({
          connected: githubAccounts.some((a) => a.enabled),
          tool_count: 6,
          gh_cli_available: true,
          accounts: githubAccounts,
        });
      }
      if (url.endsWith("/mcps/github/accounts") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as { id?: string; name?: string; token: string };
        patSubmissions.push(body.token);
        const created: GitHubAccountItem = {
          id: body.id || "personal",
          name: body.name || "Personal GitHub",
          username: "shivam-personal",
          display_name: "Shivam",
          token_type: "pat_fine_grained",
          scopes: [],
          is_default: false,
          enabled: true,
          allow_writes: false,
          health: "active",
          last_error: null,
          last_checked_at: "2026-12-17T02:00:00Z",
          created_at: "2026-12-17T02:00:00Z",
          updated_at: "2026-12-17T02:00:00Z",
        };
        githubAccounts = [...githubAccounts, created];
        return jsonResponse(created, 201);
      }
      if (url.endsWith("/mcps/github/accounts/import-gh") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as { id?: string; name?: string };
        const imported: GitHubAccountItem = {
          id: body.id || "oss",
          name: body.name || "OSS GitHub",
          username: "shivam-oss",
          display_name: null,
          token_type: "gh_cli",
          scopes: ["repo"],
          is_default: false,
          enabled: true,
          allow_writes: false,
          health: "active",
          last_error: null,
          last_checked_at: "2026-12-17T02:00:00Z",
          created_at: "2026-12-17T02:00:00Z",
          updated_at: "2026-12-17T02:00:00Z",
        };
        githubAccounts = [...githubAccounts, imported];
        return jsonResponse(imported, 201);
      }
      if (url.includes("/mcps/github/accounts/") && url.endsWith("/token") && method === "POST") {
        const id = url.split("/mcps/github/accounts/")[1]?.split("/token")[0] ?? "";
        githubAccounts = githubAccounts.map((a) =>
          a.id === id ? { ...a, token_type: "pat_fine_grained", health: "active" } : a,
        );
        return jsonResponse(githubAccounts.find((a) => a.id === id));
      }
      if (url.includes("/mcps/github/accounts/") && url.endsWith("/test") && method === "POST") {
        const id = url.split("/mcps/github/accounts/")[1]?.split("/test")[0] ?? "";
        return jsonResponse({
          ok: true,
          message: "GitHub API verified",
          account: githubAccounts.find((a) => a.id === id),
        });
      }
      if (url.includes("/mcps/github/accounts/") && method === "PATCH") {
        const id = url.split("/mcps/github/accounts/")[1] ?? "";
        const patch = JSON.parse(String(init?.body)) as Record<string, unknown>;
        githubAccounts = githubAccounts.map((a) => {
          if (a.id !== id) {
            return patch.is_default ? { ...a, is_default: false } : a;
          }
          return {
            ...a,
            ...(typeof patch.name === "string" ? { name: patch.name } : {}),
            ...(typeof patch.enabled === "boolean" ? { enabled: patch.enabled } : {}),
            ...(typeof patch.allow_writes === "boolean" ? { allow_writes: patch.allow_writes } : {}),
            ...(typeof patch.is_default === "boolean" ? { is_default: patch.is_default } : {}),
          };
        });
        return jsonResponse(githubAccounts.find((a) => a.id === id));
      }
      if (url.includes("/mcps/github/accounts/") && method === "DELETE") {
        const id = url.split("/mcps/github/accounts/")[1] ?? "";
        githubAccounts = githubAccounts.filter((a) => a.id !== id);
        return jsonResponse({ deleted: true, account_id: id, connected: githubAccounts.length > 0 });
      }

      return jsonResponse({}, 404);
    });

    const onMcpsChanged = vi.fn();
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "mcps-tok");
    const { container } = render(
      <McpsView client={client} health={SAMPLE_HEALTH} onMcpsChanged={onMcpsChanged} />,
    );

    // 1. Core Built-In MCPs (6) strip
    expect(await screen.findByText("Core Built-In MCPs (6)")).toBeInTheDocument();
    expect(screen.getByText("@fedora_sys")).toBeInTheDocument();
    expect(screen.getByText("@dev_ops")).toBeInTheDocument();
    expect(screen.getByText("@web_search")).toBeInTheDocument();
    expect(screen.getByText("@files_rag")).toBeInTheDocument();
    expect(screen.getByText("@browser")).toBeInTheDocument();
    expect(screen.getByText("@kde_wayland")).toBeInTheDocument();
    expect(screen.getByText("12 tools")).toBeInTheDocument();

    // 2. Google Client Secret upload via Paste Raw JSON (clears textarea immediately) & File upload
    const googleSection = screen.getByRole("region", { name: "Google Workspace Multi-Account" });
    expect(within(googleSection).getByText("Not Configured")).toBeInTheDocument();
    expect(within(googleSection).getByRole("button", { name: "+ Add Google Account" })).toBeDisabled();

    await user.click(within(googleSection).getByRole("button", { name: "Paste Raw JSON" }));
    const secretBox = within(googleSection).getByLabelText("Paste google_client_secret.json") as HTMLTextAreaElement;
    fireEvent.change(secretBox, {
      target: { value: '{"installed":{"client_id":"cid","client_secret":"super-csec"}}' },
    });
    await user.click(within(googleSection).getByRole("button", { name: "Save Client Secret" }));

    expect(
      await within(googleSection).findByText(/Desktop OAuth Configured · 123456\.\.\.apps\.googleusercontent\.com/i),
    ).toBeInTheDocument();
    expect(within(googleSection).getByRole("button", { name: "+ Add Google Account" })).toBeEnabled();

    // 3. Google OAuth start + 1.5s polling completion -> refreshes accounts + Registered Tools
    await user.click(within(googleSection).getByRole("button", { name: "+ Add Google Account" }));
    await user.type(within(googleSection).getByLabelText("Account Slug ID (optional)"), "personal");
    await user.type(within(googleSection).getByLabelText("Display Name"), "Personal Gmail");
    await user.click(within(googleSection).getByRole("button", { name: "Connect with Google" }));

    expect(openMock).toHaveBeenCalledWith(
      "https://accounts.google.com/o/oauth2/v2/auth?state=xyz",
      "_blank",
      "noopener,noreferrer",
    );
    expect(await within(googleSection).findByText("Waiting for Google consent…")).toBeInTheDocument();

    // Wait for 1.5s poll ticks to complete (real timers with ~3.2s wait)
    expect(
      await within(googleSection).findByText("Connected Google account shivam@gmail.com.", {}, { timeout: 5000 }),
    ).toBeInTheDocument();
    expect(await screen.findByText("Total Tools: 3")).toBeInTheDocument();

    // Both college (with Needs Re-auth + Re-authorize) and personal are rendered simultaneously
    expect(within(googleSection).getByText("shivam@college.edu")).toBeInTheDocument();
    expect(within(googleSection).getByText("Needs Re-auth")).toBeInTheDocument();
    expect(within(googleSection).getByRole("button", { name: "Re-authorize Google college" })).toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    // Inline rename, Pause, Allow Writes, Service checkbox toggle, Test, 2-step Remove with revoke
    await user.click(within(googleSection).getByRole("button", { name: "Edit name for Google personal" }));
    const gRenameInput = within(googleSection).getByLabelText("Rename Google account personal");
    await user.clear(gRenameInput);
    await user.type(gRenameInput, "Main Gmail");
    await user.click(within(googleSection).getByRole("button", { name: "Save" }));
    expect(await within(googleSection).findByText("Main Gmail")).toBeInTheDocument();

    await user.click(within(googleSection).getByRole("button", { name: "Pause Google personal" }));
    expect(await within(googleSection).findByText("Paused")).toBeInTheDocument();

    await user.click(within(googleSection).getByRole("button", { name: "Toggle writes for Google personal" }));
    expect(
      await within(googleSection).findByText(/global Tier 3 External Sends kill-switch/i),
    ).toBeInTheDocument();

    await user.click(within(googleSection).getByRole("button", { name: "Test Connection Google personal" }));
    expect(await within(googleSection).findByText("@personal: Gmail/Calendar/Drive reachable")).toBeInTheDocument();

    // Toggle per-service checkbox (Drive OFF on personal)
    const driveCheckbox = within(googleSection).getByLabelText("Drive", {
      selector: "#google-acct-personal-svc-drive",
    }) as HTMLInputElement;
    expect(driveCheckbox.checked).toBe(true);
    await user.click(driveCheckbox);
    expect(await within(googleSection).findByText("Updated Drive access for personal.")).toBeInTheDocument();

    // 2-step Remove personal with Revoke checkbox checked
    await user.click(within(googleSection).getByRole("button", { name: "Remove Google personal" }));
    assertUniqueFormIdsAndNames(container);
    await user.click(within(googleSection).getByRole("button", { name: "Confirm remove Google personal" }));
    await waitFor(() => {
      expect(within(googleSection).queryByText("shivam@gmail.com")).not.toBeInTheDocument();
    });
    expect(deletedGoogleCalls).toEqual([{ id: "personal", revoke: "true" }]);

    // 2-step Remove Client Secret
    await user.click(within(googleSection).getByRole("button", { name: "Remove Secret" }));
    await user.click(within(googleSection).getByRole("button", { name: "Confirm Remove" }));
    expect(await within(googleSection).findByText("Not Configured")).toBeInTheDocument();

    // 4. GitHub Multi-Account: PAT connect (clears token immediately), gh CLI import, rename, swap, pause, writes, remove
    const githubSection = screen.getByRole("region", { name: "GitHub Multi-Account" });
    await user.click(within(githubSection).getByRole("button", { name: "+ Add GitHub Account" }));
    const patInput = within(githubSection).getByLabelText(
      "GitHub Personal Access Token (Write-Only)",
    ) as HTMLInputElement;
    expect(patInput.type).toBe("password");
    expect(patInput.getAttribute("autocomplete")).toBe("off");

    await user.type(within(githubSection).getByLabelText("Account Slug ID (optional)"), "personal");
    await user.type(within(githubSection).getByLabelText("Display Name"), "Personal GitHub");
    await user.type(patInput, "github_pat_secret_abc");
    await user.click(within(githubSection).getByRole("button", { name: "Connect GitHub PAT" }));

    expect(patSubmissions).toEqual(["github_pat_secret_abc"]);
    expect(
      await within(githubSection).findByText("Connected GitHub account @shivam-personal (personal)."),
    ).toBeInTheDocument();
    expect(container.textContent).not.toContain("github_pat_secret_abc");

    // Import from gh CLI
    await user.click(within(githubSection).getByRole("button", { name: "+ Add GitHub Account" }));
    await user.click(within(githubSection).getByRole("tab", { name: "Import from gh CLI" }));
    await user.type(within(githubSection).getByLabelText("Account Slug ID (optional)"), "oss");
    await user.click(within(githubSection).getByRole("button", { name: "Import from gh CLI" }));
    expect(
      await within(githubSection).findByText("Imported GitHub account @shivam-oss (oss) from gh CLI."),
    ).toBeInTheDocument();

    // Multiple GitHub accounts rendered simultaneously: check unique id/name hygiene
    assertUniqueFormIdsAndNames(container);

    // Swap token inline
    await user.click(within(githubSection).getByRole("button", { name: "Swap Token GitHub work" }));
    const swapInput = within(githubSection).getByLabelText("New PAT for @shivam-work") as HTMLInputElement;
    expect(swapInput.type).toBe("password");
    await user.type(swapInput, "github_pat_rotated_xyz");
    await user.click(within(githubSection).getByRole("button", { name: "Rotate PAT" }));
    expect(
      await within(githubSection).findByText("Rotated token for GitHub account work (@shivam-work)."),
    ).toBeInTheDocument();
    expect(container.textContent).not.toContain("github_pat_rotated_xyz");

    // Inline rename, Pause/Resume, Test Connection on GitHub work
    await user.click(within(githubSection).getByRole("button", { name: "Edit name for GitHub work" }));
    const ghRenameInput = within(githubSection).getByLabelText("Rename GitHub account work");
    await user.clear(ghRenameInput);
    await user.type(ghRenameInput, "Work Org GitHub");
    await user.click(within(githubSection).getByRole("button", { name: "Save" }));
    expect(await within(githubSection).findByText("Work Org GitHub")).toBeInTheDocument();

    await user.click(within(githubSection).getByRole("button", { name: "Pause GitHub work" }));
    expect(await within(githubSection).findByText("Paused")).toBeInTheDocument();
    await user.click(within(githubSection).getByRole("button", { name: "Resume GitHub work" }));
    await waitFor(() => {
      expect(within(githubSection).queryByText("Paused")).not.toBeInTheDocument();
    });

    await user.click(within(githubSection).getByRole("button", { name: "Test Connection GitHub work" }));
    expect(await within(githubSection).findByText("@work: GitHub API verified")).toBeInTheDocument();

    // Toggle Allow Writes & 2-step Remove oss
    await user.click(within(githubSection).getByRole("button", { name: "Toggle writes for GitHub work" }));
    expect(
      await within(githubSection).findByText(/Step-Up Send PIN still apply before any comment\/PR write executes/i),
    ).toBeInTheDocument();

    await user.click(within(githubSection).getByRole("button", { name: "Remove GitHub oss" }));
    await user.click(within(githubSection).getByRole("button", { name: "Confirm remove GitHub oss" }));
    await waitFor(() => {
      expect(within(githubSection).queryByText(/@shivam-oss/i)).not.toBeInTheDocument();
    });

    // 5. 3 Collapsible Runbook Dropdowns + Copy CLI fallback
    const runbooks = screen.getByRole("region", { name: "Setup and Troubleshooting Runbooks" });
    const detailsEls = runbooks.querySelectorAll("details");
    expect(detailsEls).toHaveLength(3);
    expect(
      within(runbooks).getByText("Google Workspace Setup, Multi-Account & Avoiding 7-Day Token Expiry"),
    ).toBeInTheDocument();
    expect(
      within(runbooks).getByText("GitHub Fine-Grained PAT Scopes, Multi-Account & Swapping Tokens"),
    ).toBeInTheDocument();
    expect(within(runbooks).getByText("Troubleshooting, Security & Common Fixes")).toBeInTheDocument();

    await user.click(within(runbooks).getByRole("button", { name: "Copy Google CLI setup command" }));
    expect(writeTextMock).toHaveBeenCalledWith("daemon/.venv/bin/python scripts/setup_google_oauth.py");

    expect(onMcpsChanged).toHaveBeenCalled();
  });
});
