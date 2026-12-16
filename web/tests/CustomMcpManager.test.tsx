import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { CustomMcpManagerCard } from "../src/components/CustomMcpManagerCard";
import { DaemonApiClient } from "../src/lib/api";
import type {
  BuiltinExternalMcpStatus,
  CustomMcpCreatePayload,
  CustomMcpServerItem,
  CustomMcpUpdatePayload,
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

describe("CustomMcpManagerCard (Task 9.3B)", () => {
  it("renders opt-in @google/@github cards, enforces safe defaults, manages full CRUD + write-only env secrets, and clears secret state", async () => {
    const user = userEvent.setup();
    const writeTextMock = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: writeTextMock },
      configurable: true,
    });

    const builtinExternal: BuiltinExternalMcpStatus[] = [
      {
        id: "google",
        label: "Google Workspace",
        configured: false,
        connected: false,
        tool_count: 0,
        credentials_path: "runtime/credentials/google_token.json",
        setup_command: "daemon/.venv/bin/python scripts/setup_google_oauth.py",
      },
      {
        id: "github",
        label: "GitHub",
        configured: true,
        connected: true,
        tool_count: 6,
        credentials_path: "runtime/credentials/github_token",
        setup_command: "daemon/.venv/bin/python scripts/setup_github_auth.py",
      },
    ];

    let servers: CustomMcpServerItem[] = [
      {
        id: "broken_srv",
        label: "Broken Local MCP",
        description: "Test spawn failure display",
        command: "/nonexistent/mcp-bin",
        args: ["--stdio"],
        cwd: null,
        env_keys: ["EXISTING_SECRET"],
        default_tier: "tier_1_workspace_write",
        untrusted_output: true,
        enabled: true,
        connected: false,
        tool_count: 0,
        tools: [],
        last_error: "ENOENT: /nonexistent/mcp-bin not found",
        updated_at: "2026-12-17T01:00:00Z",
      },
    ];

    const recordedCreates: CustomMcpCreatePayload[] = [];
    const recordedUpdates: Array<{ id: string; payload: CustomMcpUpdatePayload }> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.endsWith("/mcps/custom") && method === "GET") {
        return jsonResponse({ servers, builtin_external: builtinExternal });
      }

      if (url.endsWith("/mcps/custom") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as CustomMcpCreatePayload;
        recordedCreates.push(body);
        const created: CustomMcpServerItem = {
          id: body.id,
          label: body.label ?? body.id,
          description: body.description ?? "",
          command: body.command,
          args: body.args ?? [],
          cwd: body.cwd ?? null,
          env_keys: Object.keys(body.env ?? {}).sort(),
          default_tier: body.default_tier ?? "tier_1_workspace_write",
          untrusted_output: body.untrusted_output ?? true,
          enabled: body.enabled ?? true,
          connected: true,
          tool_count: 2,
          tools: ["get_scene_info", "execute_blender_code"],
          last_error: null,
          updated_at: "2026-12-17T01:05:00Z",
        };
        servers = [...servers, created];
        return jsonResponse(created, 201);
      }

      if (url.endsWith("/mcps/custom/blender/reload") && method === "POST") {
        servers = servers.map((s) =>
          s.id === "blender"
            ? {
                ...s,
                connected: true,
                tool_count: 3,
                tools: ["get_scene_info", "execute_blender_code", "render_preview"],
              }
            : s,
        );
        return jsonResponse(servers.find((s) => s.id === "blender"));
      }

      if (url.includes("/mcps/custom/") && method === "PUT") {
        const serverId = decodeURIComponent(url.split("/mcps/custom/")[1] ?? "");
        const body = JSON.parse(String(init?.body)) as CustomMcpUpdatePayload;
        recordedUpdates.push({ id: serverId, payload: body });
        servers = servers.map((s) => {
          if (s.id !== serverId) return s;
          let nextKeys = [...s.env_keys];
          if (body.clear_env_keys) {
            nextKeys = nextKeys.filter((k) => !body.clear_env_keys?.includes(k));
          }
          if (body.env) {
            nextKeys = Array.from(new Set([...nextKeys, ...Object.keys(body.env)])).sort();
          }
          const nextEnabled = body.enabled !== undefined && body.enabled !== null ? body.enabled : s.enabled;
          return {
            ...s,
            label: body.label ?? s.label,
            description: body.description ?? s.description,
            command: body.command ?? s.command,
            args: body.args ?? s.args,
            env_keys: nextKeys,
            default_tier: body.default_tier ?? s.default_tier,
            untrusted_output:
              body.untrusted_output !== undefined && body.untrusted_output !== null
                ? body.untrusted_output
                : s.untrusted_output,
            enabled: nextEnabled,
            connected: nextEnabled ? s.connected : false,
          };
        });
        return jsonResponse(servers.find((s) => s.id === serverId));
      }

      if (url.includes("/mcps/custom/") && method === "DELETE") {
        const serverId = decodeURIComponent(url.split("/mcps/custom/")[1] ?? "");
        servers = servers.filter((s) => s.id !== serverId);
        return jsonResponse({ deleted: true, id: serverId });
      }

      return jsonResponse({}, 404);
    });

    const onMcpsChanged = vi.fn();
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "test-tok");
    const { container } = render(
      <CustomMcpManagerCard client={client} onMcpsChanged={onMcpsChanged} />,
    );

    // 1. Built-in opt-in @google & @github status cards + Copy setup command
    expect(await screen.findByText("Google Workspace")).toBeInTheDocument();
    expect(screen.getAllByText("@google").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("Opt-In · Not Configured")).toBeInTheDocument();
    expect(screen.getByText("runtime/credentials/google_token.json")).toBeInTheDocument();
    expect(
      screen.getByText("daemon/.venv/bin/python scripts/setup_google_oauth.py"),
    ).toBeInTheDocument();

    expect(screen.getAllByText("@github").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("GitHub")).toBeInTheDocument();
    expect(screen.getByText("Connected · 6 tools")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Copy Google Workspace setup command" }));
    expect(writeTextMock).toHaveBeenCalledWith(
      "daemon/.venv/bin/python scripts/setup_google_oauth.py",
    );
    expect(screen.getByText("Copied")).toBeInTheDocument();

    // Existing broken_srv shows inline last_error callout & env key name only
    expect(
      screen.getByText(/ENOENT: \/nonexistent\/mcp-bin not found/i),
    ).toBeInTheDocument();
    expect(screen.getByText("EXISTING_SECRET")).toBeInTheDocument();

    // 2. Open + Add Custom MCP form and verify defaults + unique id/name hygiene
    await user.click(screen.getByRole("button", { name: "+ Add Custom MCP" }));
    assertUniqueFormIdsAndNames(container);

    const tierSelect = screen.getByLabelText("Default Policy Tier") as HTMLSelectElement;
    expect(tierSelect.value).toBe("tier_1_workspace_write");

    const untrustedCheckbox = screen.getByLabelText(
      /Wrap outputs in untrusted prompt-injection boundaries/i,
    ) as HTMLInputElement;
    expect(untrustedCheckbox.checked).toBe(true);

    const enabledCheckbox = screen.getByLabelText(/Enabled \(connect & expose tools/i) as HTMLInputElement;
    expect(enabledCheckbox.checked).toBe(true);

    // Fill form with multi-line args and a write-only env secret
    await user.type(screen.getByLabelText("Server ID"), "blender");
    await user.type(screen.getByLabelText("Label"), "Blender MCP");
    await user.type(screen.getByLabelText("Command"), "uvx");
    await user.type(screen.getByLabelText("Description"), "Local Blender 3D modeling bridge");
    await user.type(
      screen.getByLabelText("Arguments (one per line)"),
      "blender-mcp\n--port\n9876",
    );

    const envKeyInput = screen.getByLabelText("Env Key") as HTMLInputElement;
    const envValInput = screen.getByLabelText("Env Value (Write-Only)") as HTMLInputElement;
    expect(envValInput.type).toBe("password");
    expect(envValInput.getAttribute("autocomplete")).toBe("off");

    await user.type(envKeyInput, "BLENDER_API_KEY");
    await user.type(envValInput, "super-secret-value-99");
    await user.click(screen.getByRole("button", { name: "Add Env Var" }));

    // Secret inputs are cleared when staged and secret value is never rendered in DOM
    expect(envKeyInput.value).toBe("");
    expect(envValInput.value).toBe("");
    expect(screen.getByText("BLENDER_API_KEY")).toBeInTheDocument();
    expect(container.textContent).not.toContain("super-secret-value-99");

    await user.click(screen.getByRole("button", { name: "Save Custom MCP" }));

    await waitFor(() => {
      expect(recordedCreates).toHaveLength(1);
    });
    expect(recordedCreates[0]).toEqual({
      id: "blender",
      label: "Blender MCP",
      description: "Local Blender 3D modeling bridge",
      command: "uvx",
      args: ["blender-mcp", "--port", "9876"],
      cwd: null,
      env: { BLENDER_API_KEY: "super-secret-value-99" },
      default_tier: "tier_1_workspace_write",
      untrusted_output: true,
      enabled: true,
    });
    expect(onMcpsChanged).toHaveBeenCalledTimes(1);
    expect(await screen.findByText("@blender")).toBeInTheDocument();
    expect(screen.getByText("Connected · 2 tools")).toBeInTheDocument();
    expect(container.textContent).not.toContain("super-secret-value-99");

    // Re-open Add Custom MCP to verify secret inputs remain cleared
    await user.click(screen.getByRole("button", { name: "+ Add Custom MCP" }));
    expect((screen.getByLabelText("Env Key") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Env Value (Write-Only)") as HTMLInputElement).value).toBe("");
    await user.click(screen.getAllByRole("button", { name: "Cancel" })[0]!);

    // 3. Reload blender
    await user.click(screen.getByRole("button", { name: "Reload blender" }));
    expect(await screen.findByText("Connected · 3 tools")).toBeInTheDocument();
    expect(onMcpsChanged).toHaveBeenCalledTimes(2);

    // 4. Disable then Enable blender
    await user.click(screen.getByRole("button", { name: "Disable blender" }));
    expect(await screen.findByText("Disabled")).toBeInTheDocument();
    expect(onMcpsChanged).toHaveBeenCalledTimes(3);

    await user.click(screen.getByRole("button", { name: "Enable blender" }));
    await waitFor(() => {
      expect(screen.queryByText("Disabled")).not.toBeInTheDocument();
    });
    expect(onMcpsChanged).toHaveBeenCalledTimes(4);

    // 5. Edit broken_srv and clear existing env key via clear_env_keys
    await user.click(screen.getByRole("button", { name: "Edit broken_srv" }));
    assertUniqueFormIdsAndNames(container);
    expect(screen.getByLabelText("Server ID")).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "Remove stored env key EXISTING_SECRET" }));
    expect(screen.getByText(/Clear:/i)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Update Custom MCP" }));

    await waitFor(() => {
      expect(
        recordedUpdates.some(
          (u) =>
            u.id === "broken_srv" &&
            Array.isArray(u.payload.clear_env_keys) &&
            u.payload.clear_env_keys.includes("EXISTING_SECRET"),
        ),
      ).toBe(true);
    });
    expect(onMcpsChanged).toHaveBeenCalledTimes(5);

    // 6. 2-step Delete -> Cancel then Delete -> Confirm (zero window.confirm())
    await user.click(screen.getByRole("button", { name: "Delete broken_srv" }));
    await user.click(screen.getByRole("button", { name: "Cancel delete broken_srv" }));
    expect(screen.getByText("@broken_srv")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Delete broken_srv" }));
    await user.click(screen.getByRole("button", { name: "Confirm delete broken_srv" }));
    await waitFor(() => {
      expect(screen.queryByText("@broken_srv")).not.toBeInTheDocument();
    });
    expect(onMcpsChanged).toHaveBeenCalledTimes(6);
  });
});
