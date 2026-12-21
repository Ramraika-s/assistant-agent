import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ChatWorkspace } from "../src/components/chat/ChatWorkspace";
import { SettingsView } from "../src/components/SettingsView";
import { DaemonApiClient, DaemonApiError } from "../src/lib/api";
import type {
  ApprovalResponse,
  ExternalSendSecurityStatus,
  ModelProfileSummary,
  PromptSettingsResponse,
  UserProfileResponse,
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

const SAMPLE_MODELS: ModelProfileSummary[] = [
  {
    name: "primary",
    model: "primary",
    temperature: 1.0,
    top_p: 1.0,
    top_k: 0,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 0.0,
    reasoning_effort: "medium",
    enable_thinking: null,
    display_name: "GPT-OSS",
    parameter_size: "20B",
    short_label: "GPT-OSS (20B)",
    supports_reasoning_effort: true,
    reasoning_efforts: ["low", "medium", "high"],
    default_reasoning_effort: "medium",
    thinking_mode: "effort",
    thinking_options: ["low", "medium", "high"],
    default_thinking: "medium",
    context_window: 32768,
    supports_vision: false,
    supports_tools: true,
    hidden_in_selector: false,
  },
];

const SAMPLE_PROFILE: UserProfileResponse = {
  display_name: "Shivam",
  preferred_model: "primary",
  default_reasoning_effort: "medium",
  auto_episodic_summary: true,
  memory_enabled: true,
};

const EMPTY_PROMPTS: PromptSettingsResponse = {
  sections: [],
  composed_preview: "",
};

describe("SettingsView External Send & Write Security Card (Task 9.1B)", () => {
  it("renders default disabled/unset state, toggles kill-switch, validates and sets/changes PIN, runs 2-step Polkit reset, and enforces unique form id/name", async () => {
    const user = userEvent.setup();
    let security: ExternalSendSecurityStatus = {
      external_send_enabled: false,
      pin_configured: false,
      pin_updated_at: null,
      failed_pin_attempts: 0,
      is_locked: false,
      locked_until: null,
      retry_after_seconds: 0,
      polkit_available: true,
    };

    const requests: Array<{ url: string; method: string; body: unknown }> = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : null;
      requests.push({ url, method, body });

      if (url.endsWith("/settings/prompts")) {
        return jsonResponse(EMPTY_PROMPTS);
      }
      if (url.endsWith("/security/external-send") && method === "GET") {
        return jsonResponse(security);
      }
      if (url.endsWith("/security/external-send/toggle") && method === "PUT") {
        const enabled = Boolean((body as { enabled: boolean }).enabled);
        security = { ...security, external_send_enabled: enabled };
        return jsonResponse(security);
      }
      if (url.endsWith("/security/send-pin") && method === "POST") {
        const payload = body as { new_pin: string; current_pin?: string };
        if (security.pin_configured && payload.current_pin !== "secret1") {
          return jsonResponse(
            {
              detail: "Invalid current Send PIN (4 attempt(s) remaining).",
              code: "invalid_send_pin",
              remaining_attempts: 4,
            },
            403,
          );
        }
        security = {
          ...security,
          pin_configured: true,
          pin_updated_at: "2026-12-17T01:30:00Z",
          failed_pin_attempts: 0,
        };
        return jsonResponse(security);
      }
      if (url.endsWith("/security/send-pin/reset-polkit") && method === "POST") {
        const payload = body as { new_pin?: string };
        security = {
          ...security,
          pin_configured: Boolean(payload?.new_pin),
          pin_updated_at: payload?.new_pin ? "2026-12-17T01:35:00Z" : null,
          failed_pin_attempts: 0,
          is_locked: false,
          locked_until: null,
          retry_after_seconds: 0,
        };
        return jsonResponse(security);
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "sec-tok");
    const { container } = render(
      <SettingsView
        client={client}
        models={SAMPLE_MODELS}
        userProfile={SAMPLE_PROFILE}
        onProfileUpdated={vi.fn()}
      />,
    );

    expect(await screen.findByText("PIN Not Set")).toBeInTheDocument();
    // Tall raw PIN and Polkit forms are NOT permanently expanded in the default view
    expect(screen.queryByLabelText("New Send PIN (6+ chars)")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Optional Replacement PIN")).not.toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    // Toggle kill-switch ON
    const toggle = screen.getByLabelText(/Enable Tier 3 External Sends/i) as HTMLInputElement;
    expect(toggle.checked).toBe(false);
    await user.click(toggle);
    expect(await screen.findByText(/External sends enabled/i)).toBeInTheDocument();

    // Open Set PIN modal
    await user.click(screen.getByRole("button", { name: "Set PIN" }));
    const pinModal = await screen.findByRole("dialog", { name: "Set Send PIN" });

    // Client-side validation: < 6 chars
    await user.type(screen.getByLabelText("New Send PIN (6+ chars)"), "12345");
    await user.type(screen.getByLabelText("Confirm New Send PIN"), "12345");
    await user.click(screen.getByRole("button", { name: "Set Send PIN" }));
    expect(
      await screen.findByText(/at least 6 non-whitespace characters/i),
    ).toBeInTheDocument();
    expect(requests.filter((r) => r.url.endsWith("/security/send-pin"))).toHaveLength(0);

    // Client-side validation: mismatch
    await user.clear(screen.getByLabelText("New Send PIN (6+ chars)"));
    await user.clear(screen.getByLabelText("Confirm New Send PIN"));
    await user.type(screen.getByLabelText("New Send PIN (6+ chars)"), "secret1");
    await user.type(screen.getByLabelText("Confirm New Send PIN"), "secret2");
    await user.click(screen.getByRole("button", { name: "Set Send PIN" }));
    expect(await screen.findByText(/do not match/i)).toBeInTheDocument();
    expect(requests.filter((r) => r.url.endsWith("/security/send-pin"))).toHaveLength(0);

    // Valid new PIN set
    await user.clear(screen.getByLabelText("Confirm New Send PIN"));
    await user.type(screen.getByLabelText("Confirm New Send PIN"), "secret1");
    await user.click(screen.getByRole("button", { name: "Set Send PIN" }));
    expect(await screen.findByText("Send PIN configured.")).toBeInTheDocument();
    expect(await screen.findByLabelText("Current Send PIN")).toBeInTheDocument();
    // Password fields are cleared immediately after submit
    expect((screen.getByLabelText("New Send PIN (6+ chars)") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Confirm New Send PIN") as HTMLInputElement).value).toBe("");
    assertUniqueFormIdsAndNames(pinModal);

    // Change existing PIN requiring current_pin
    await user.type(screen.getByLabelText("Current Send PIN"), "secret1");
    await user.type(screen.getByLabelText("New Send PIN (6+ chars)"), "secret99");
    await user.type(screen.getByLabelText("Confirm New Send PIN"), "secret99");
    await user.click(screen.getByRole("button", { name: "Update Send PIN" }));
    expect(await screen.findByText("Send PIN updated.")).toBeInTheDocument();
    const pinCalls = requests.filter((r) => r.url.endsWith("/security/send-pin"));
    expect(pinCalls).toHaveLength(2);
    expect(pinCalls[1]?.body).toEqual({
      new_pin: "secret99",
      current_pin: "secret1",
    });

    // Close Change PIN modal and open Reset via Polkit modal
    await user.click(pinModal.querySelectorAll('button')[0] as HTMLElement);
    await user.click(screen.getByRole("button", { name: "Reset via Polkit" }));
    const polkitModal = await screen.findByRole("dialog", { name: "Reset Send PIN via OS Polkit" });

    // 2-step OS Polkit reset (with replacement PIN)
    await user.type(screen.getByLabelText("Optional Replacement PIN"), "polkit99");
    await user.type(screen.getByLabelText("Confirm Replacement PIN"), "polkit99");
    await user.click(screen.getByRole("button", { name: /Reset PIN via OS Password/i }));
    await user.click(await screen.findByRole("button", { name: "Confirm Polkit Reset" }));
    expect(await screen.findByText(/Send PIN reset via OS Polkit authorization/i)).toBeInTheDocument();
    const polkitCalls = requests.filter((r) => r.url.endsWith("/security/send-pin/reset-polkit"));
    expect(polkitCalls).toHaveLength(1);
    expect(polkitCalls[0]?.body).toEqual({ new_pin: "polkit99" });
    expect((screen.getByLabelText("Optional Replacement PIN") as HTMLInputElement).value).toBe("");
    await user.click(polkitModal.querySelectorAll('button')[0] as HTMLElement);
  });

  it("renders lockout warning banner when is_locked is true and disables Polkit button when unavailable", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/settings/prompts")) return jsonResponse(EMPTY_PROMPTS);
      if (url.endsWith("/security/external-send")) {
        return jsonResponse({
          external_send_enabled: true,
          pin_configured: true,
          pin_updated_at: "2026-12-17T01:00:00Z",
          failed_pin_attempts: 5,
          is_locked: true,
          locked_until: "2026-12-17T01:05:00Z",
          retry_after_seconds: 245,
          polkit_available: false,
        } satisfies ExternalSendSecurityStatus);
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "lock-tok");
    render(
      <SettingsView
        client={client}
        models={SAMPLE_MODELS}
        userProfile={SAMPLE_PROFILE}
        onProfileUpdated={vi.fn()}
      />,
    );

    expect(await screen.findByText(/Send PIN Locked:/i)).toBeInTheDocument();
    expect(screen.getByText(/Retry in 245s/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reset via Polkit" })).toBeDisabled();
  });
});

describe("ChatWorkspace Tier 3 Multi-Layer Approval Card (Task 9.1B)", () => {
  const tier3Approval: ApprovalResponse = {
    id: "ap-t3-1",
    audit_id: "aud-t3-1",
    session_id: "s-1",
    tool_name: "google.gmail_send",
    arguments_json: '{"to":"alice@example.com","subject":"Status Report","body":"All green."}',
    policy_tier: "tier_3_external_send",
    dry_run_preview: '{"dry_run": true, "to": "alice@example.com"}',
    status: "pending",
    created_at: "2026-12-17T01:00:00Z",
    resolved_at: null,
    payload_sha256: "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    payload_preview: {
      tool_name: "google.gmail_send",
      summary_fields: {
        to: "alice@example.com",
        subject: "Status Report",
        body_preview: "All green.",
      },
      payload_sha256: "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      short_fingerprint: "e3b0c44298fc",
    },
    requires_send_pin: true,
    consumed_at: null,
  };

  const tier1Approval: ApprovalResponse = {
    id: "ap-t1-1",
    audit_id: "aud-t1-1",
    session_id: "s-1",
    tool_name: "dev_ops.git_commit",
    arguments_json: '{"message":"feat: test"}',
    policy_tier: "tier_1_local_write",
    dry_run_preview: "git commit -m 'feat: test'",
    status: "pending",
    created_at: "2026-12-17T01:00:00Z",
    resolved_at: null,
  };

  const baseConsoleProps = {
    activeSessionId: "s-1",
    messages: [],
    toolEvents: [],
    models: SAMPLE_MODELS,
    selectedProfile: "primary",
    onSelectProfile: vi.fn(),
    reasoningEffort: "medium" as const,
    onChangeReasoningEffort: vi.fn(),
    sending: false,
    liveReasoning: null,
    liveToolTrace: [],
    diagnosticError: null,
    onSendMessage: vi.fn().mockResolvedValue(undefined),
    onInspectVision: vi.fn(),
    onUploadImage: vi.fn(),
    onFetchAttachmentPreview: vi.fn(),
  };

  it("renders Tier 3 badge, payload preview fields, SHA-256 fingerprint, gates Approve & Send behind 6+ char PIN, and submits send_pin + payload_sha256", async () => {
    const user = userEvent.setup();
    const onResolve = vi.fn().mockResolvedValue(undefined);

    const { container } = render(
      <ChatWorkspace
        {...baseConsoleProps}
        pendingApprovals={[tier3Approval, tier1Approval]}
        onResolveApproval={onResolve}
      />,
    );

    // Tier 3 card metadata + outbound preview + fingerprint
    expect(screen.getByText("Tier 3 · External Send / Write")).toBeInTheDocument();
    expect(screen.getByText("e3b0c44298fc")).toBeInTheDocument();
    expect(screen.getByText("alice@example.com")).toBeInTheDocument();
    expect(screen.getByText("Status Report")).toBeInTheDocument();
    expect(screen.getByText("All green.")).toBeInTheDocument();

    // Full SHA-256 inspect toggle
    await user.click(screen.getByRole("button", { name: "Inspect Full SHA-256" }));
    expect(
      screen.getByText("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
    ).toBeInTheDocument();

    // Switch to Card #2 in ApprovalDeck -> Tier 1 card remains unaffected
    await user.click(screen.getByRole("tab", { name: /2 · dev_ops · git_commit/i }));
    expect(screen.getByText("Tier 1 Local Write")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve & Execute" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Deny" })).toBeEnabled();

    // Switch back to Card #1 -> Tier 3 state and controls remain intact
    await user.click(screen.getByRole("tab", { name: /1 · google · gmail_send/i }));

    // Unique form ids/names including Tier 3 PIN input
    assertUniqueFormIdsAndNames(container);

    // Approve & Send is disabled until 6+ chars entered, while Reject stays enabled
    const approveSendBtn = screen.getByRole("button", { name: "Approve & Send" });
    const rejectBtn = screen.getByRole("button", { name: "Reject" });
    expect(approveSendBtn).toBeDisabled();
    expect(rejectBtn).toBeEnabled();

    const pinInput = screen.getByLabelText("Step-Up Send PIN") as HTMLInputElement;
    await user.type(pinInput, "12345");
    expect(approveSendBtn).toBeDisabled();

    await user.type(pinInput, "6");
    expect(approveSendBtn).toBeEnabled();

    await user.click(approveSendBtn);
    await waitFor(() => {
      expect(onResolve).toHaveBeenCalledWith("ap-t3-1", "approved", {
        send_pin: "123456",
        payload_sha256: "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      });
    });
    expect(pinInput.value).toBe("");
  });

  it("keeps Tier 3 card open and shows inline errors on 403 invalid_send_pin and 429 send_pin_locked", async () => {
    const user = userEvent.setup();
    const onResolve = vi
      .fn()
      .mockRejectedValueOnce(
        new DaemonApiError(403, "Invalid Send PIN (4 attempt(s) remaining).", "invalid_send_pin", {
          remaining_attempts: 4,
        }),
      )
      .mockRejectedValueOnce(
        new DaemonApiError(429, "Send PIN verification is locked for 300s.", "send_pin_locked", {
          retry_after_seconds: 300,
        }),
      );

    render(
      <ChatWorkspace
        {...baseConsoleProps}
        pendingApprovals={[tier3Approval]}
        onResolveApproval={onResolve}
      />,
    );

    const pinInput = screen.getByLabelText("Step-Up Send PIN");
    await user.type(pinInput, "wrong1");
    await user.click(screen.getByRole("button", { name: "Approve & Send" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Invalid Send PIN \(4 attempt\(s\) remaining\)\./i,
    );
    expect(screen.getByText("Tier 3 · External Send / Write")).toBeInTheDocument();

    await user.type(pinInput, "wrong2");
    await user.click(screen.getByRole("button", { name: "Approve & Send" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Send PIN verification is locked for 300s\./i,
    );
    expect(screen.getByRole("button", { name: "Reject" })).toBeEnabled();
  });
});
