import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { DaemonApiClient } from "../src/lib/api";
import { TelegramSettingsPage } from "../src/pages/settings/TelegramSettingsPage";
import type { ModelProfileSummary, TelegramStatusResponse } from "../src/types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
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
    display_name: "GPT-OSS 20B",
    short_label: "GPT-OSS (20B)",
    context_window: 32768,
    supports_vision: false,
    supports_tools: true,
    hidden_in_selector: false,
    is_cloud: false,
  },
  {
    name: "cloud:openrouter:free-model",
    model: "free-model",
    temperature: 1.0,
    top_p: 1.0,
    top_k: 0,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 0.0,
    reasoning_effort: null,
    enable_thinking: null,
    display_name: "OpenRouter Free",
    short_label: "OR Free",
    context_window: 32768,
    supports_vision: false,
    supports_tools: true,
    hidden_in_selector: false,
    is_cloud: true,
    pool: "free",
  },
];

const UNCONFIGURED_STATUS: TelegramStatusResponse = {
  configured: false,
  has_token: false,
  token_hint: null,
  enabled: false,
  running: false,
  state: "unconfigured",
  bot_username: null,
  allowed_user_ids: [],
  default_model_id: null,
  default_coding_mode: "ask",
  last_error: null,
  active_chat_count: 0,
};

const RUNNING_STATUS: TelegramStatusResponse = {
  configured: true,
  has_token: true,
  token_hint: "...ab12",
  enabled: true,
  running: true,
  state: "running",
  bot_username: "my_local_assistant_bot",
  allowed_user_ids: [111222333],
  default_model_id: "primary",
  default_coding_mode: "code",
  last_error: null,
  active_chat_count: 2,
};

describe("TelegramSettingsPage", () => {
  it("renders unconfigured state with Start and Test Ping disabled and validates numeric IDs", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn<typeof fetch>(async (input) => {
      const parsed = new URL(String(input));
      if (parsed.pathname === "/telegram/status") return jsonResponse(UNCONFIGURED_STATUS);
      return jsonResponse({}, 404);
    });
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/settings/telegram"]}>
        <TelegramSettingsPage client={client} models={SAMPLE_MODELS} />
      </MemoryRouter>,
    );

    expect(await screen.findByRole("heading", { name: "Telegram Remote", level: 1 })).toBeInTheDocument();
    expect(screen.getByTestId("telegram-status-badge")).toHaveTextContent("Unconfigured");
    expect(screen.getByRole("button", { name: "Start" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Send Test Ping" })).toBeDisabled();

    // Reject non-numeric and <= 0 IDs.
    const idInput = screen.getByLabelText("Numeric User ID");
    await user.type(idInput, "notanumber");
    await user.click(screen.getByRole("button", { name: "Add ID" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("digits only");

    await user.clear(idInput);
    await user.type(idInput, "0");
    await user.click(screen.getByRole("button", { name: "Add ID" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("greater than 0");

    // Valid positive integer adds chip cleanly.
    await user.clear(idInput);
    await user.type(idInput, "123456789");
    await user.click(screen.getByRole("button", { name: "Add ID" }));
    expect(screen.getByText("123456789")).toBeInTheDocument();
  });

  it("saves configuration preserving existing token when input is blank", async () => {
    const user = userEvent.setup();
    const putBodies: Array<Record<string, unknown>> = [];
    const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
      const parsed = new URL(String(input));
      if (parsed.pathname === "/telegram/status") {
        return jsonResponse({ ...RUNNING_STATUS, running: false, state: "disabled" });
      }
      if (parsed.pathname === "/telegram/config" && init?.method === "PUT") {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        putBodies.push(body);
        return jsonResponse({
          ...RUNNING_STATUS,
          running: false,
          state: "disabled",
          default_coding_mode: body.default_coding_mode ?? "ask",
          default_model_id: body.default_model_id ?? null,
          allowed_user_ids: body.allowed_user_ids ?? [111222333],
        });
      }
      return jsonResponse({}, 404);
    });
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/settings/telegram"]}>
        <TelegramSettingsPage client={client} models={SAMPLE_MODELS} />
      </MemoryRouter>,
    );

    expect(await screen.findByText("Saved (...ab12)")).toBeInTheDocument();

    // Change model & mode without touching the blank token input.
    await user.selectOptions(
      screen.getByLabelText("Default Model"),
      "cloud:openrouter:free-model",
    );
    await user.click(screen.getByRole("button", { name: "Plan" }));
    await user.click(screen.getByRole("button", { name: "Save Configuration" }));

    await waitFor(() => {
      expect(putBodies).toHaveLength(1);
    });
    expect("bot_token" in putBodies[0]).toBe(false);
    expect(putBodies[0]).toMatchObject({
      enabled: true,
      allowed_user_ids: [111222333],
      default_model_id: "cloud:openrouter:free-model",
      default_coding_mode: "plan",
    });
    expect(await screen.findByText("Telegram configuration saved.")).toBeInTheDocument();
  });

  it("handles two-step token removal via DELETE /telegram/token", async () => {
    const user = userEvent.setup();
    let deleteCalls = 0;
    const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
      const parsed = new URL(String(input));
      if (parsed.pathname === "/telegram/status") return jsonResponse(RUNNING_STATUS);
      if (parsed.pathname === "/telegram/token" && init?.method === "DELETE") {
        deleteCalls += 1;
        return jsonResponse({
          ...UNCONFIGURED_STATUS,
          allowed_user_ids: [111222333],
        });
      }
      return jsonResponse({}, 404);
    });
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/settings/telegram"]}>
        <TelegramSettingsPage client={client} models={SAMPLE_MODELS} />
      </MemoryRouter>,
    );

    const removeBtn = await screen.findByRole("button", { name: "Remove Token" });
    await user.click(removeBtn);
    expect(deleteCalls).toBe(0);

    const confirmBtn = screen.getByRole("button", { name: "Confirm Remove Token" });
    await user.click(confirmBtn);
    await waitFor(() => {
      expect(deleteCalls).toBe(1);
    });
    expect(await screen.findByText(/Bot token removed/)).toBeInTheDocument();
    expect(screen.getByTestId("telegram-status-badge")).toHaveTextContent("Unconfigured");
  });

  it("shows @botname, Stop, and Send Test Ping in running state", async () => {
    const user = userEvent.setup();
    let stopCalls = 0;
    let pingCalls = 0;
    const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
      const parsed = new URL(String(input));
      if (parsed.pathname === "/telegram/status") return jsonResponse(RUNNING_STATUS);
      if (parsed.pathname === "/telegram/test-ping" && init?.method === "POST") {
        pingCalls += 1;
        return jsonResponse({ ok: true, sent_to: [111222333], error: null });
      }
      if (parsed.pathname === "/telegram/stop" && init?.method === "POST") {
        stopCalls += 1;
        return jsonResponse({ ...RUNNING_STATUS, running: false, enabled: false, state: "disabled", bot_username: null });
      }
      return jsonResponse({}, 404);
    });
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);

    render(
      <MemoryRouter initialEntries={["/settings/telegram"]}>
        <TelegramSettingsPage client={client} models={SAMPLE_MODELS} />
      </MemoryRouter>,
    );

    expect(await screen.findByText("@my_local_assistant_bot")).toBeInTheDocument();
    expect(screen.getByTestId("telegram-status-badge")).toHaveTextContent("Running");

    await user.click(screen.getByRole("button", { name: "Send Test Ping" }));
    await waitFor(() => {
      expect(pingCalls).toBe(1);
    });
    expect(await screen.findByText("Test ping sent to: 111222333.")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => {
      expect(stopCalls).toBe(1);
    });
    expect(screen.getByTestId("telegram-status-badge")).toHaveTextContent("Stopped");
  });
});
