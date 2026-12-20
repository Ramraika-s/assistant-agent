import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { DaemonApiClient } from "../src/lib/api";
import { GeneralSettingsPage } from "../src/pages/settings/GeneralSettingsPage";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("GeneralSettingsPage (Task 15B.4)", () => {
  it("renders single h1 and zero nested main across all 5 general tabs", async () => {
    const user = userEvent.setup({ delay: null });
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/settings/prompts")) {
        return jsonResponse({
          sections: [
            {
              key: "persona",
              title: "Persona",
              description: "Assistant voice and tone.",
              content: "Helpful assistant.",
              default_content: "Helpful assistant.",
              warn_on_edit: false,
              is_customized: false,
            },
          ],
          composed_preview: "Helpful assistant.",
        });
      }
      if (url.endsWith("/settings/security/external-sends")) {
        return jsonResponse({
          external_send_enabled: false,
          send_pin_configured: false,
          pin_locked: false,
          failed_attempts: 0,
          lockout_seconds_remaining: 0,
        });
      }
      if (url.includes("/memory")) return jsonResponse({ items: [], total: 0 });
      if (url.endsWith("/browser/profiles")) return jsonResponse({ profiles: [] });
      if (url.endsWith("/skills")) return jsonResponse({ skills: [] });
      if (url.endsWith("/ops/status")) {
        return jsonResponse({
          ok: true,
          runtime_dir: "runtime",
          databases: {},
          directories: {},
          daemon_token: { exists: true, mode: "0600" },
          backups_summary: { count: 0, latest: null, total_bytes: 0 },
          backups: [],
          audit_running: false,
        });
      }
      if (url.endsWith("/ops/backups")) return jsonResponse({ backups: [] });
      if (url.includes("/data/files")) {
        return jsonResponse({
          data_dir: "data",
          total: 0,
          total_bytes: 0,
          counts_by_category: {},
          files: [],
        });
      }
      if (url.endsWith("/workspace/attachments")) return jsonResponse({ attachments: [] });
      if (url.endsWith("/workspace/repos")) return jsonResponse({ repos: [] });
      if (url.endsWith("/health")) {
        return jsonResponse({
          status: "ok",
          daemon_host: "127.0.0.1",
          daemon_port: 8787,
          db_path: "runtime/assistant_agent.db",
          llm_base_url: "http://127.0.0.1:8080/v1",
          llm_reachable: true,
          mcp_servers: {},
        });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    const { container } = render(
      <MemoryRouter>
        <GeneralSettingsPage
          client={client}
          models={[]}
          health={null}
          userProfile={{
            display_name: "Shivam",
            preferred_model: "primary",
            default_reasoning_effort: "medium",
            auto_episodic_summary: false,
            memory_enabled: true,
          }}
          activeSessionId={null}
          onProfileUpdated={vi.fn()}
        />
      </MemoryRouter>,
    );

    const tabs = [
      /Prompts & Defaults/i,
      /Profile & Memory/i,
      /^Skills$/i,
      /Operations & Data/i,
      /System & Tools/i,
    ];

    for (const tabLabel of tabs) {
      await user.click(screen.getByRole("tab", { name: tabLabel }));
      expect(container.querySelectorAll("h1")).toHaveLength(1);
      expect(container.querySelectorAll("main")).toHaveLength(0);
    }
  });
});
