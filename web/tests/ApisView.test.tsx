import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ApisView } from "../src/components/ApisView";
import { DaemonApiClient } from "../src/lib/api";
import type {
  CloudBudgetResponse,
  CloudModelResponse,
  CloudProviderPresetResponse,
  CloudProviderResponse,
  CloudUsageEntryResponse,
} from "../src/types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const SAMPLE_PRESETS: CloudProviderPresetResponse[] = [
  {
    id: "nvidia_nim",
    name: "NVIDIA NIM",
    adapter: "openai_compatible",
    base_url: "https://integrate.api.nvidia.com/v1",
    default_rpm_limit_enabled: true,
    default_rpm_limit: 40,
    default_pool: "free",
    default_redact_pii: true,
    default_anthropic_version: "2023-06-01",
    optional_headers: [],
    description: "NVIDIA NIM hosted open-weight models",
  },
  {
    id: "anthropic",
    name: "Anthropic",
    adapter: "anthropic",
    base_url: "https://api.anthropic.com/v1/messages",
    default_rpm_limit_enabled: false,
    default_rpm_limit: 50,
    default_pool: "paid",
    default_redact_pii: false,
    default_anthropic_version: "2023-06-01",
    optional_headers: [],
    description: "Native Anthropic Messages API",
  },
];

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

describe("ApisView — Cloud APIs & Model Control Plane", () => {
  it("manages budgets, preset auto-fill, write-only API key, RPM/PII toggles, inline model_id patching, circuit breaker reset, test, 2-step delete, usage log, and unique form ids", async () => {
    const user = userEvent.setup();

    let budgets: CloudBudgetResponse = {
      daily_usd_cap: 2.0,
      daily_token_cap: 200000,
      auto_spillover_to_paid: false,
    };

    let providers: CloudProviderResponse[] = [
      {
        id: "nvidia_nim",
        name: "NVIDIA NIM",
        preset: "nvidia_nim",
        adapter: "openai_compatible",
        base_url: "https://integrate.api.nvidia.com/v1",
        api_key_set: true,
        api_key_masked: "nvapi-...99ab",
        enabled: true,
        rpm_limit_enabled: true,
        rpm_limit: 40,
        rpd_limit_enabled: false,
        rpd_limit: null,
        redact_pii: true,
        anthropic_version: "2023-06-01",
        extra_headers: {},
        rpm_current: 3,
        rpm_limit_effective: 40,
        created_at: "2026-12-17T00:00:00Z",
        updated_at: "2026-12-17T00:00:00Z",
      },
    ];

    let models: CloudModelResponse[] = [
      {
        id: "cloud:nvidia_nim:llama-3.3-70b",
        provider_id: "nvidia_nim",
        display_name: "Llama 3.3 70B",
        model_id: "meta/llama-3.3-70b-old",
        pool: "free",
        priority: 10,
        enabled: true,
        context_window: 128000,
        max_output_tokens: 4096,
        input_cost_per_1m_usd: 0,
        output_cost_per_1m_usd: 0,
        supports_tools: true,
        supports_vision: false,
        allow_in_chat: true,
        allow_in_consult: true,
        health_status: "unusable",
        last_error: "404 model not found: meta/llama-3.3-70b-old",
        last_status_code: 404,
        last_error_at: "2026-12-17T09:00:00Z",
        retry_after_seconds: null,
        consecutive_failures: 1,
        rpm_current: 3,
        rpm_limit: 40,
        created_at: "2026-12-17T00:00:00Z",
        updated_at: "2026-12-17T09:00:00Z",
      },
      {
        id: "cloud:nvidia_nim:qwen-coder",
        provider_id: "nvidia_nim",
        display_name: "Qwen Coder 32B",
        model_id: "qwen/qwen2.5-coder-32b-instruct",
        pool: "free",
        priority: 20,
        enabled: true,
        context_window: 32768,
        max_output_tokens: 4096,
        input_cost_per_1m_usd: 0,
        output_cost_per_1m_usd: 0,
        supports_tools: true,
        supports_vision: false,
        allow_in_chat: true,
        allow_in_consult: true,
        health_status: "rate_limited",
        last_error: "HTTP 429 rate limited",
        last_status_code: 429,
        last_error_at: "2026-12-17T09:05:00Z",
        retry_after_seconds: 25,
        consecutive_failures: 1,
        rpm_current: 3,
        rpm_limit: 40,
        created_at: "2026-12-17T00:00:00Z",
        updated_at: "2026-12-17T09:05:00Z",
      },
    ];

    const usageEntries: CloudUsageEntryResponse[] = [
      {
        id: "u-1",
        created_at: "2026-12-17T09:10:00Z",
        caller: "cloud.consult",
        session_id: "s-1",
        provider_id: "nvidia_nim",
        model_slug: "cloud:nvidia_nim:llama-3.3-70b",
        upstream_model_id: "meta/llama-3.3-70b-old",
        pool: "free",
        prompt_tokens: 1200,
        completion_tokens: 340,
        estimated_cost_usd: 0.0,
        status: "error",
        latency_ms: 210,
        pii_redacted: true,
        error_summary: "HTTP 404 model not found",
      },
    ];

    const onCloudChanged = vi.fn();

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.endsWith("/cloud/presets")) {
        return jsonResponse({ presets: SAMPLE_PRESETS });
      }
      if (url.endsWith("/cloud/overview")) {
        return jsonResponse({
          providers,
          models,
          budgets,
          paid_within_budget: true,
          today_usage: {
            utc_date: "2026-12-17",
            free: {
              utc_date: "2026-12-17",
              prompt_tokens: 1200,
              completion_tokens: 340,
              total_tokens: 1540,
              total_cost_usd: 0,
              request_count: 1,
              success_count: 0,
              error_count: 1,
            },
            paid: {
              utc_date: "2026-12-17",
              prompt_tokens: 500,
              completion_tokens: 250,
              total_tokens: 750,
              total_cost_usd: 0.45,
              request_count: 1,
              success_count: 1,
              error_count: 0,
            },
            remaining_paid_usd: budgets.daily_usd_cap - 0.45,
            remaining_paid_tokens: budgets.daily_token_cap - 750,
          },
        });
      }
      if (url.includes("/cloud/usage")) {
        return jsonResponse({
          days: 7,
          today: {
            utc_date: "2026-12-17",
            free: {
              utc_date: "2026-12-17",
              prompt_tokens: 1200,
              completion_tokens: 340,
              total_tokens: 1540,
              total_cost_usd: 0,
              request_count: 1,
              success_count: 0,
              error_count: 1,
            },
            paid: {
              utc_date: "2026-12-17",
              prompt_tokens: 500,
              completion_tokens: 250,
              total_tokens: 750,
              total_cost_usd: 0.45,
              request_count: 1,
              success_count: 1,
              error_count: 0,
            },
            remaining_paid_usd: budgets.daily_usd_cap - 0.45,
            remaining_paid_tokens: budgets.daily_token_cap - 750,
          },
          daily_breakdown: [],
          entries: usageEntries,
        });
      }
      if (url.endsWith("/cloud/budgets") && method === "PATCH") {
        const body = JSON.parse(String(init?.body)) as Partial<CloudBudgetResponse>;
        budgets = { ...budgets, ...body };
        return jsonResponse(budgets);
      }
      if (url.endsWith("/cloud/providers") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as {
          preset: string;
          name: string;
          adapter: "openai_compatible" | "anthropic";
          base_url: string;
          api_key: string;
          rpm_limit_enabled: boolean;
          rpm_limit: number;
          redact_pii: boolean;
          anthropic_version: string;
        };
        const created: CloudProviderResponse = {
          id: "anthropic",
          name: body.name,
          preset: body.preset,
          adapter: body.adapter,
          base_url: body.base_url,
          api_key_set: true,
          api_key_masked: "sk-ant-...wxyz",
          enabled: true,
          rpm_limit_enabled: body.rpm_limit_enabled,
          rpm_limit: body.rpm_limit,
          rpd_limit_enabled: false,
          rpd_limit: null,
          redact_pii: body.redact_pii,
          anthropic_version: body.anthropic_version,
          extra_headers: {},
          rpm_current: 0,
          rpm_limit_effective: body.rpm_limit_enabled ? body.rpm_limit : null,
          created_at: "2026-12-17T09:15:00Z",
          updated_at: "2026-12-17T09:15:00Z",
        };
        providers = [...providers, created];
        return jsonResponse(created, 201);
      }
      if (url.endsWith("/cloud/providers/nvidia_nim") && method === "PATCH") {
        const patch = JSON.parse(String(init?.body)) as Partial<CloudProviderResponse>;
        providers = providers.map((p) =>
          p.id === "nvidia_nim"
            ? {
                ...p,
                ...patch,
                rpm_limit_effective:
                  (patch.rpm_limit_enabled ?? p.rpm_limit_enabled)
                    ? (patch.rpm_limit ?? p.rpm_limit)
                    : null,
              }
            : p,
        );
        return jsonResponse(providers.find((p) => p.id === "nvidia_nim"));
      }
      if (url.endsWith("/cloud/providers/anthropic") && method === "DELETE") {
        providers = providers.filter((p) => p.id !== "anthropic");
        models = models.filter((m) => m.provider_id !== "anthropic");
        return jsonResponse({ deleted: true, provider_id: "anthropic", removed_models: [] });
      }
      if (url.endsWith("/cloud/models") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as {
          provider_id: string;
          model_id: string;
          display_name?: string;
          pool: "free" | "paid";
          priority: number;
          input_cost_per_1m_usd: number;
          output_cost_per_1m_usd: number;
        };
        const created: CloudModelResponse = {
          id: `cloud:${body.provider_id}:claude-sonnet`,
          provider_id: body.provider_id,
          display_name: body.display_name || body.model_id,
          model_id: body.model_id,
          pool: body.pool,
          priority: body.priority,
          enabled: true,
          context_window: 200000,
          max_output_tokens: 8192,
          input_cost_per_1m_usd: body.input_cost_per_1m_usd,
          output_cost_per_1m_usd: body.output_cost_per_1m_usd,
          supports_tools: true,
          supports_vision: false,
          allow_in_chat: true,
          allow_in_consult: true,
          health_status: "healthy",
          last_error: null,
          last_status_code: null,
          last_error_at: null,
          retry_after_seconds: null,
          consecutive_failures: 0,
          rpm_current: 0,
          rpm_limit: null,
          created_at: "2026-12-17T09:16:00Z",
          updated_at: "2026-12-17T09:16:00Z",
        };
        models = [...models, created];
        return jsonResponse(created, 201);
      }
      if (
        url.endsWith("/cloud/models/cloud%3Anvidia_nim%3Allama-3.3-70b") &&
        method === "PATCH"
      ) {
        const patch = JSON.parse(String(init?.body)) as Partial<CloudModelResponse>;
        models = models.map((m) =>
          m.id === "cloud:nvidia_nim:llama-3.3-70b" ? { ...m, ...patch } : m,
        );
        return jsonResponse(models.find((m) => m.id === "cloud:nvidia_nim:llama-3.3-70b"));
      }
      if (
        url.endsWith("/cloud/models/cloud%3Anvidia_nim%3Allama-3.3-70b/reset") &&
        method === "POST"
      ) {
        models = models.map((m) =>
          m.id === "cloud:nvidia_nim:llama-3.3-70b"
            ? {
                ...m,
                health_status: "healthy",
                last_error: null,
                last_status_code: null,
                consecutive_failures: 0,
              }
            : m,
        );
        return jsonResponse({
          ok: true,
          model: models.find((m) => m.id === "cloud:nvidia_nim:llama-3.3-70b"),
        });
      }
      if (
        url.endsWith("/cloud/models/cloud%3Anvidia_nim%3Allama-3.3-70b/test") &&
        method === "POST"
      ) {
        return jsonResponse({
          ok: true,
          status_code: 200,
          latency_ms: 145,
          error: null,
          model: models.find((m) => m.id === "cloud:nvidia_nim:llama-3.3-70b"),
        });
      }
      if (
        url.endsWith("/cloud/models/cloud%3Anvidia_nim%3Aqwen-coder") &&
        method === "DELETE"
      ) {
        models = models.filter((m) => m.id !== "cloud:nvidia_nim:qwen-coder");
        return jsonResponse({ deleted: true, model_slug: "cloud:nvidia_nim:qwen-coder" });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "api-tok");
    const { container } = render(<ApisView client={client} onCloudChanged={onCloudChanged} />);

    // 1. Overview & Budget card renders with 3-state badges & usage table
    expect(await screen.findByText("NVIDIA NIM")).toBeInTheDocument();
    expect(screen.getByText("$0.45 / $2.00")).toBeInTheDocument();
    expect(screen.getByText("Unusable")).toBeInTheDocument();
    expect(screen.getByText("Rate Limited (25s)")).toBeInTheDocument();
    expect(screen.getByText(/404 model not found: meta\/llama-3\.3-70b-old/i)).toBeInTheDocument();
    const usageTable = within(screen.getByRole("table"));
    expect(usageTable.getByText("cloud.consult")).toBeInTheDocument();
    expect(screen.getAllByText("PII Redacted").length).toBeGreaterThanOrEqual(1);

    // 2. Save Paid Pool budget & auto_spillover_to_paid
    const usdInput = screen.getByLabelText("Daily Paid USD Cap ($)");
    await user.clear(usdInput);
    await user.type(usdInput, "5.00");
    await user.click(screen.getByLabelText(/Auto-spillover to Paid Pool/i));
    await user.click(screen.getByRole("button", { name: "Save Budgets" }));
    expect(await screen.findByText("Saved Paid Pool budget & spillover settings.")).toBeInTheDocument();
    expect(screen.getByText("$0.45 / $5.00")).toBeInTheDocument();

    // 3. Open + Add Cloud Provider, select Anthropic preset -> auto-fills defaults, write-only key clears
    await user.click(screen.getByRole("button", { name: "+ Add Cloud Provider" }));
    await user.selectOptions(screen.getByLabelText("Provider Preset"), "anthropic");
    expect(screen.getByLabelText("Provider Name")).toHaveValue("Anthropic");
    expect(screen.getByLabelText("Base URL")).toHaveValue("https://api.anthropic.com/v1/messages");
    expect(screen.getByLabelText("Protocol Adapter")).toHaveValue("anthropic");
    expect(screen.getByLabelText("Anthropic Version Header")).toHaveValue("2023-06-01");

    const rawSecret = "sk-ant-api03-supersecret-key-999";
    await user.type(screen.getByLabelText("API Key (Write-Only)"), rawSecret);
    await user.click(screen.getByRole("button", { name: "Add Provider" }));

    expect(await screen.findByText("Connected cloud provider Anthropic (anthropic).")).toBeInTheDocument();
    expect(container.innerHTML).not.toContain(rawSecret);
    expect(onCloudChanged).toHaveBeenCalled();

    // 4. Add Model under Anthropic & open inline controls on both providers to verify zero duplicate IDs
    const anthropicCard = within(
      screen.getByRole("article", { name: "Cloud Provider Anthropic" }),
    );
    await user.click(anthropicCard.getByRole("button", { name: "+ Add Model" }));
    await user.type(anthropicCard.getByLabelText("Upstream Model ID"), "claude-sonnet-4-5");
    await user.type(anthropicCard.getByLabelText("Display Name (optional)"), "Claude Sonnet 4.5");
    await user.click(anthropicCard.getByRole("button", { name: "Add Model" }));
    expect(await screen.findByText("Claude Sonnet 4.5")).toBeInTheDocument();

    // 5. Patch broken upstream model_id inline on NVIDIA NIM
    const nimCard = within(screen.getByRole("article", { name: "Cloud Provider NVIDIA NIM" }));
    await user.click(nimCard.getByRole("button", { name: "Edit ID for cloud:nvidia_nim:llama-3.3-70b" }));
    const editIdInput = nimCard.getByLabelText("Upstream model ID for cloud:nvidia_nim:llama-3.3-70b");
    await user.clear(editIdInput);
    await user.type(editIdInput, "meta/llama-3.3-70b-instruct");
    await user.click(nimCard.getByRole("button", { name: "Save" }));
    expect(await nimCard.findByText("meta/llama-3.3-70b-instruct")).toBeInTheDocument();

    // 6. Reset Status on Unusable model -> clears to Healthy, then Test Model -> shows latency toast
    await user.click(
      nimCard.getByRole("button", { name: "Reset Status cloud:nvidia_nim:llama-3.3-70b" }),
    );
    expect(
      await nimCard.findByText("Reset circuit breaker for cloud:nvidia_nim:llama-3.3-70b to Healthy."),
    ).toBeInTheDocument();

    await user.click(
      nimCard.getByRole("button", { name: "Test Model cloud:nvidia_nim:llama-3.3-70b" }),
    );
    expect(
      await nimCard.findByText(/Test passed for cloud:nvidia_nim:llama-3\.3-70b \(HTTP 200\) · 145 ms/i),
    ).toBeInTheDocument();

    // 7. RPM numeric update & PII Redaction toggle on NVIDIA NIM
    const nimRpmInput = nimCard.getByLabelText("RPM Limit Value for NVIDIA NIM");
    await user.clear(nimRpmInput);
    await user.type(nimRpmInput, "25");
    await user.click(nimCard.getByRole("button", { name: "Save Limits" }));
    expect(await nimCard.findByText("Updated rate limits for NVIDIA NIM.")).toBeInTheDocument();

    await user.click(nimCard.getByLabelText("PII Redaction"));
    expect(await nimCard.findByText("PII redaction disabled for NVIDIA NIM.")).toBeInTheDocument();

    // Verify form hygiene across multiple providers + multiple models simultaneously
    assertUniqueFormIdsAndNames(container);

    // 8. 2-step delete model & 2-step remove provider (no window.confirm)
    await user.click(
      nimCard.getByRole("button", { name: "Delete model cloud:nvidia_nim:qwen-coder" }),
    );
    await user.click(
      nimCard.getByRole("button", { name: "Confirm delete model cloud:nvidia_nim:qwen-coder" }),
    );
    await waitFor(() => {
      expect(screen.queryByText("Qwen Coder 32B")).not.toBeInTheDocument();
    });

    await user.click(anthropicCard.getByRole("button", { name: "Remove Provider Anthropic" }));
    await user.click(anthropicCard.getByRole("button", { name: "Confirm remove provider anthropic" }));
    await waitFor(() => {
      expect(screen.queryByRole("article", { name: "Cloud Provider Anthropic" })).not.toBeInTheDocument();
    });
  });
});
