import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ApisView } from "../src/components/ApisView";
import { DaemonApiClient } from "../src/lib/api";
import type {
  CloudApiKeySummary,
  CloudBudgetResponse,
  CloudModelResponse,
  CloudProviderPresetResponse,
  CloudProviderResponse,
  CloudSyncSettings,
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

  it("manages multi-key pool, OpenRouter quota, auto-sync, provider/all sync, capability tabs, trust badges, usage key column, and deprecated prune", async () => {
    const user = userEvent.setup();

    let syncSettings: CloudSyncSettings = {
      auto_sync_interval_hours: 6,
      last_sync_at: "2026-12-17T08:00:00Z",
    };

    let openRouterKeys: CloudApiKeySummary[] = [
      {
        id: "key-1",
        label: "Primary OR",
        api_key_set: true,
        api_key_masked: "sk-or-...1111",
        enabled: true,
        rpm_limit_enabled: true,
        rpm_limit: 20,
        rpd_limit_enabled: true,
        rpd_limit: 50,
        daily_quota_remaining: 42,
        quota_checked_at: "2026-12-17T08:00:00Z",
        health_status: "rate_limited",
        last_error: "HTTP 429 rate limited",
        last_status_code: 429,
        last_error_at: "2026-12-17T08:30:00Z",
        retry_after_seconds: 15,
        consecutive_failures: 1,
        rpm_current: 20,
        rpm_limit_effective: 20,
      },
    ];

    let providers: CloudProviderResponse[] = [
      {
        id: "openrouter",
        name: "OpenRouter",
        preset: "openrouter",
        adapter: "openai_compatible",
        base_url: "https://openrouter.ai/api/v1",
        api_key_set: true,
        api_key_masked: "sk-or-...1111",
        api_keys: openRouterKeys,
        enabled: true,
        rpm_limit_enabled: true,
        rpm_limit: 20,
        rpd_limit_enabled: true,
        rpd_limit: 50,
        redact_pii: true,
        anthropic_version: "2023-06-01",
        extra_headers: {},
        rpm_current: 20,
        rpm_limit_effective: 20,
        created_at: "2026-12-17T00:00:00Z",
        updated_at: "2026-12-17T00:00:00Z",
      },
    ];

    let models: CloudModelResponse[] = [
      {
        id: "cloud:openrouter:llama-free",
        provider_id: "openrouter",
        display_name: "Llama 3.3 70B Free",
        model_id: "meta-llama/llama-3.3-70b-instruct:free",
        pool: "free",
        priority: 10,
        enabled: true,
        context_window: 131072,
        max_output_tokens: 4096,
        input_cost_per_1m_usd: 0,
        output_cost_per_1m_usd: 0,
        supports_tools: true,
        supports_vision: false,
        allow_in_chat: true,
        allow_in_consult: true,
        capability: "text",
        quality_score: 88,
        is_meta_router: false,
        provider_may_log: true,
        deprecated: false,
        source: "discovered",
        health_status: "healthy",
        last_error: null,
        last_status_code: null,
        last_error_at: null,
        retry_after_seconds: null,
        consecutive_failures: 0,
        rpm_current: 2,
        rpm_limit: 20,
        created_at: "2026-12-17T00:00:00Z",
        updated_at: "2026-12-17T00:00:00Z",
      },
      {
        id: "cloud:openrouter:qwen-vl-free",
        provider_id: "openrouter",
        display_name: "Qwen 2.5 VL Free",
        model_id: "qwen/qwen2.5-vl-32b-instruct:free",
        pool: "free",
        priority: 20,
        enabled: true,
        context_window: 32768,
        max_output_tokens: 4096,
        input_cost_per_1m_usd: 0,
        output_cost_per_1m_usd: 0,
        supports_tools: true,
        supports_vision: true,
        allow_in_chat: true,
        allow_in_consult: true,
        capability: "text+vision",
        quality_score: 82,
        is_meta_router: false,
        provider_may_log: true,
        deprecated: false,
        source: "discovered",
        health_status: "healthy",
        last_error: null,
        last_status_code: null,
        last_error_at: null,
        retry_after_seconds: null,
        consecutive_failures: 0,
        rpm_current: 0,
        rpm_limit: 20,
        created_at: "2026-12-17T00:00:00Z",
        updated_at: "2026-12-17T00:00:00Z",
      },
      {
        id: "cloud:openrouter:legacy-free",
        provider_id: "openrouter",
        display_name: "Legacy Free Model",
        model_id: "legacy/free-model:free",
        pool: "free",
        priority: 90,
        enabled: false,
        context_window: 8192,
        max_output_tokens: 2048,
        input_cost_per_1m_usd: 0,
        output_cost_per_1m_usd: 0,
        supports_tools: false,
        supports_vision: false,
        allow_in_chat: true,
        allow_in_consult: false,
        capability: "text",
        quality_score: 40,
        is_meta_router: true,
        provider_may_log: false,
        deprecated: true,
        deprecated_at: "2026-12-17T08:00:00Z",
        source: "discovered",
        health_status: "healthy",
        last_error: null,
        last_status_code: null,
        last_error_at: null,
        retry_after_seconds: null,
        consecutive_failures: 0,
        rpm_current: 0,
        rpm_limit: 20,
        created_at: "2026-12-17T00:00:00Z",
        updated_at: "2026-12-17T08:00:00Z",
      },
    ];

    const usageEntries: CloudUsageEntryResponse[] = [
      {
        id: "u-keyed",
        created_at: "2026-12-17T09:10:00Z",
        caller: "chat",
        session_id: "s-1",
        provider_id: "openrouter",
        model_slug: "cloud:openrouter:llama-free",
        upstream_model_id: "meta-llama/llama-3.3-70b-instruct:free",
        pool: "free",
        prompt_tokens: 300,
        completion_tokens: 120,
        estimated_cost_usd: 0,
        status: "ok",
        latency_ms: 410,
        pii_redacted: true,
        error_summary: null,
        key_id: "key-1",
        key_label: "Primary OR",
      },
    ];

    const refreshProviders = () => {
      providers = providers.map((p) =>
        p.id === "openrouter" ? { ...p, api_keys: openRouterKeys } : p,
      );
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.endsWith("/cloud/presets")) {
        return jsonResponse({ presets: SAMPLE_PRESETS });
      }
      if (url.endsWith("/cloud/overview")) {
        refreshProviders();
        return jsonResponse({
          providers,
          models,
          budgets: {
            daily_usd_cap: 2.0,
            daily_token_cap: 200000,
            auto_spillover_to_paid: false,
          },
          sync_settings: syncSettings,
          paid_within_budget: true,
          today_usage: {
            utc_date: "2026-12-17",
            free: {
              utc_date: "2026-12-17",
              prompt_tokens: 300,
              completion_tokens: 120,
              total_tokens: 420,
              total_cost_usd: 0,
              request_count: 1,
              success_count: 1,
              error_count: 0,
            },
            paid: {
              utc_date: "2026-12-17",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            remaining_paid_usd: 2.0,
            remaining_paid_tokens: 200000,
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
              prompt_tokens: 300,
              completion_tokens: 120,
              total_tokens: 420,
              total_cost_usd: 0,
              request_count: 1,
              success_count: 1,
              error_count: 0,
            },
            paid: {
              utc_date: "2026-12-17",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            remaining_paid_usd: 2.0,
            remaining_paid_tokens: 200000,
          },
          daily_breakdown: [],
          entries: usageEntries,
        });
      }
      if (url.endsWith("/cloud/sync-settings") && method === "PATCH") {
        const body = JSON.parse(String(init?.body)) as { auto_sync_interval_hours: number };
        syncSettings = { ...syncSettings, auto_sync_interval_hours: body.auto_sync_interval_hours };
        return jsonResponse(syncSettings);
      }
      if (url.endsWith("/cloud/sync") && method === "POST") {
        syncSettings = { ...syncSettings, last_sync_at: "2026-12-17T10:00:00Z" };
        return jsonResponse({
          results: [
            {
              provider_id: "openrouter",
              added: 1,
              updated: 2,
              deprecated: 0,
              quota_checked: true,
              error: null,
            },
          ],
          total_added: 1,
          total_updated: 2,
          total_deprecated: 0,
          last_sync_at: "2026-12-17T10:00:00Z",
        });
      }
      if (url.endsWith("/cloud/providers/openrouter/sync") && method === "POST") {
        return jsonResponse({
          provider_id: "openrouter",
          added: 0,
          updated: 1,
          deprecated: 0,
          quota_checked: true,
          error: null,
        });
      }
      if (url.endsWith("/cloud/models/prune-deprecated") && method === "POST") {
        models = models.filter((m) => !m.deprecated);
        return jsonResponse({
          pruned_count: 1,
          pruned_slugs: ["cloud:openrouter:legacy-free"],
        });
      }
      if (url.endsWith("/cloud/providers/openrouter/keys") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as { label?: string; api_key: string; rpm_limit?: number };
        const added: CloudApiKeySummary = {
          id: "key-2",
          label: body.label || "Secondary OR",
          api_key_set: true,
          api_key_masked: "sk-or-...2222",
          enabled: true,
          rpm_limit_enabled: true,
          rpm_limit: body.rpm_limit ?? 20,
          rpd_limit_enabled: false,
          rpd_limit: null,
          daily_quota_remaining: 50,
          quota_checked_at: null,
          health_status: "healthy",
          last_error: null,
          last_status_code: null,
          last_error_at: null,
          retry_after_seconds: null,
          consecutive_failures: 0,
          rpm_current: 0,
          rpm_limit_effective: body.rpm_limit ?? 20,
        };
        openRouterKeys = [...openRouterKeys, added];
        return jsonResponse(added, 201);
      }
      if (url.endsWith("/cloud/providers/openrouter/keys/key-1/reset") && method === "POST") {
        openRouterKeys = openRouterKeys.map((k) =>
          k.id === "key-1"
            ? { ...k, health_status: "healthy", last_error: null, last_status_code: null }
            : k,
        );
        return jsonResponse({ ok: true, key: openRouterKeys.find((k) => k.id === "key-1") });
      }
      if (url.endsWith("/cloud/providers/openrouter/keys/key-2") && method === "PATCH") {
        const body = JSON.parse(String(init?.body)) as Partial<CloudApiKeySummary>;
        openRouterKeys = openRouterKeys.map((k) =>
          k.id === "key-2" ? { ...k, ...body } : k,
        );
        return jsonResponse(openRouterKeys.find((k) => k.id === "key-2"));
      }
      if (url.endsWith("/cloud/providers/openrouter/keys/key-2") && method === "DELETE") {
        openRouterKeys = openRouterKeys.filter((k) => k.id !== "key-2");
        return jsonResponse({ deleted: true, provider_id: "openrouter", key_id: "key-2" });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "or-tok");
    const { container } = render(<ApisView client={client} />);

    // Initial render: multi-key pool, quota remaining, capability badges, usage Key column
    expect(await screen.findByText("API Keys Pool (1 key)")).toBeInTheDocument();
    expect(screen.getByText("Quota Left: 42")).toBeInTheDocument();
    expect(screen.getByText("Q88")).toBeInTheDocument();
    expect(screen.getAllByText("Free · Provider May Log").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("Meta-Router")).toBeInTheDocument();
    const table = within(screen.getByRole("table"));
    expect(table.getByText("Primary OR")).toBeInTheDocument();

    // Auto-Sync interval update
    await user.selectOptions(screen.getByLabelText("Auto-Sync Interval"), "12");
    expect(
      await screen.findByText("Auto-sync interval updated to every 12 hour(s)."),
    ).toBeInTheDocument();

    // Sync All Now & Provider Sync Models
    await user.click(screen.getByRole("button", { name: "Sync All Now" }));
    expect(
      await screen.findByText("Sync complete: +1 added, 2 updated, 0 deprecated."),
    ).toBeInTheDocument();

    const orCard = within(screen.getByRole("article", { name: "Cloud Provider OpenRouter" }));
    await user.click(orCard.getByRole("button", { name: "Sync Models OpenRouter" }));
    expect(
      await orCard.findByText("Synced OpenRouter: +0 added, 1 updated, 0 deprecated."),
    ).toBeInTheDocument();

    // Capability tabs filter
    await user.click(orCard.getByRole("tab", { name: "Text + Vision (1)" }));
    expect(orCard.getByText("Qwen 2.5 VL Free")).toBeInTheDocument();
    expect(orCard.queryByText("Llama 3.3 70B Free")).not.toBeInTheDocument();
    await user.click(orCard.getByRole("tab", { name: "All (3)" }));

    // Add API Key (write-only cleared & zero raw secret in DOM), reset unhealthy key, edit & 2-step delete
    await user.click(orCard.getByRole("button", { name: "+ Add API Key" }));
    const rawKey2 = "sk-or-v1-supersecret-pool-key-2";
    await user.type(orCard.getByLabelText("Key Label (optional)"), "Secondary OR");
    await user.type(orCard.getByLabelText("Pool API Key (Write-Only)"), rawKey2);
    await user.click(orCard.getByRole("button", { name: "Save Pool Key" }));

    expect(await orCard.findByText("API Keys Pool (2 keys)")).toBeInTheDocument();
    expect(container.innerHTML).not.toContain(rawKey2);

    await user.click(orCard.getByRole("button", { name: "Reset key key-1 for openrouter" }));
    expect(await orCard.findByText('Reset key "Primary OR" health to Healthy.')).toBeInTheDocument();

    await user.click(orCard.getByRole("button", { name: "Edit key key-2 for openrouter" }));
    assertUniqueFormIdsAndNames(container);
    const editLabelInput = orCard.getByLabelText("Key Label");
    await user.clear(editLabelInput);
    await user.type(editLabelInput, "Secondary OR Renamed");
    await user.click(orCard.getByRole("button", { name: "Save Key Changes" }));
    expect(await orCard.findByText("Secondary OR Renamed")).toBeInTheDocument();

    await user.click(orCard.getByRole("button", { name: "Delete key key-2 for openrouter" }));
    await user.click(orCard.getByRole("button", { name: "Confirm delete key key-2 for openrouter" }));
    await waitFor(() => {
      expect(orCard.getByText("API Keys Pool (1 key)")).toBeInTheDocument();
    });

    // 2-step Prune Deprecated (1)
    await user.click(screen.getByRole("button", { name: "Prune Deprecated (1)" }));
    await user.click(screen.getByRole("button", { name: "Confirm prune deprecated models" }));
    expect(await screen.findByText("Pruned 1 deprecated cloud model(s).")).toBeInTheDocument();
  });

  it("renders catalog_pipeline, models.dev cache status, spec/source pills, penalized Q badge, inline P/Q editing, and Reset to Auto", async () => {
    const user = userEvent.setup();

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
        catalog_pipeline: "NVIDIA NIM /models + NGC Catalog + models.dev",
        rpm_current: 0,
        rpm_limit_effective: 40,
        created_at: "2026-12-17T00:00:00Z",
        updated_at: "2026-12-17T00:00:00Z",
      },
    ];

    let models: CloudModelResponse[] = [
      {
        id: "cloud:nvidia_nim:nemotron-3.5-super-vl-120b-a12b",
        provider_id: "nvidia_nim",
        display_name: "Nemotron 3.5 Super VL",
        model_id: "nvidia/nemotron-3.5-super-vl-120b-a12b",
        pool: "free",
        priority: 100,
        enabled: true,
        context_window: 258048,
        max_output_tokens: 16384,
        input_cost_per_1m_usd: 0,
        output_cost_per_1m_usd: 0,
        supports_tools: true,
        supports_vision: true,
        supports_reasoning: true,
        allow_in_chat: true,
        allow_in_consult: true,
        capability: "text+vision",
        quality_score: 90,
        effective_quality_score: 84,
        reliability_penalty: 6,
        reliability_sample_count: 10,
        reliability_success_rate: 0.4,
        source: "discovered",
        metadata_source: "models_dev",
        priority_override: false,
        user_overridden_score: false,
        auto_quality_score: 90,
        health_status: "healthy",
        last_error: null,
        last_status_code: null,
        last_error_at: null,
        retry_after_seconds: null,
        consecutive_failures: 0,
        rpm_current: 0,
        rpm_limit: 40,
        created_at: "2026-12-17T00:00:00Z",
        updated_at: "2026-12-17T00:00:00Z",
      },
    ];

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
          budgets: {
            daily_usd_cap: 2.0,
            daily_token_cap: 200000,
            auto_spillover_to_paid: false,
          },
          sync_settings: {
            auto_sync_interval_hours: 6,
            last_sync_at: "2026-12-17T10:00:00Z",
          },
          models_dev_cache: {
            available: true,
            fetched_at: "2026-12-17T10:00:00Z",
            provider_count: 12,
            model_count: 420,
          },
          paid_within_budget: true,
          today_usage: {
            utc_date: "2026-12-17",
            free: {
              utc_date: "2026-12-17",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            paid: {
              utc_date: "2026-12-17",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            remaining_paid_usd: 2.0,
            remaining_paid_tokens: 200000,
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
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            paid: {
              utc_date: "2026-12-17",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            remaining_paid_usd: 2.0,
            remaining_paid_tokens: 200000,
          },
          daily_breakdown: [],
          entries: [],
        });
      }
      if (
        url.endsWith("/cloud/models/cloud%3Anvidia_nim%3Anemotron-3.5-super-vl-120b-a12b") &&
        method === "PATCH"
      ) {
        const body = JSON.parse(String(init?.body)) as {
          priority?: number;
          quality_score?: number;
          reset_score_override?: boolean;
        };
        if (body.reset_score_override) {
          models = models.map((m) => ({
            ...m,
            priority: 100,
            quality_score: m.auto_quality_score ?? 90,
            effective_quality_score: 84,
            user_overridden_score: false,
            priority_override: false,
          }));
        } else {
          models = models.map((m) => ({
            ...m,
            priority: body.priority ?? m.priority,
            quality_score: body.quality_score ?? m.quality_score,
            effective_quality_score: (body.quality_score ?? m.quality_score ?? 90) - 6,
            user_overridden_score: true,
            priority_override: body.priority !== undefined,
          }));
        }
        return jsonResponse(models[0]);
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "nim-tok");
    const { container } = render(<ApisView client={client} />);

    // Provider catalog pipeline & models.dev cache status
    expect(
      await screen.findByText("Catalog: NVIDIA NIM /models + NGC Catalog + models.dev"),
    ).toBeInTheDocument();
    expect(screen.getByText(/Specs cache: models\.dev \(synced/i)).toBeInTheDocument();

    const nimCard = within(screen.getByRole("article", { name: "Cloud Provider NVIDIA NIM" }));
    // Per-model metadata source + real spec pills + penalized Q badge
    expect(nimCard.getByText("models.dev")).toBeInTheDocument();
    expect(nimCard.getByText("252K ctx")).toBeInTheDocument();
    expect(nimCard.getByText("Tools")).toBeInTheDocument();
    expect(nimCard.getByText("Reasoning")).toBeInTheDocument();
    expect(nimCard.getByText("Q84 (base 90, -6)")).toBeInTheDocument();
    expect(nimCard.getByText("P100")).toBeInTheDocument();

    // Open inline P/Q editor & verify unique form ids/names
    await user.click(
      nimCard.getByRole("button", {
        name: "Edit P/Q for cloud:nvidia_nim:nemotron-3.5-super-vl-120b-a12b",
      }),
    );
    assertUniqueFormIdsAndNames(container);

    const priorityInput = nimCard.getByLabelText("Priority (1–999)");
    const qualityInput = nimCard.getByLabelText("Quality (1–100)");
    await user.clear(priorityInput);
    await user.type(priorityInput, "3");
    await user.clear(qualityInput);
    await user.type(qualityInput, "96");
    await user.click(nimCard.getByRole("button", { name: "Save P/Q" }));

    expect(
      await nimCard.findByText(
        "Saved custom P3 / Q96 for cloud:nvidia_nim:nemotron-3.5-super-vl-120b-a12b.",
      ),
    ).toBeInTheDocument();
    expect(nimCard.getByText("P3")).toBeInTheDocument();
    expect(nimCard.getByText("Custom")).toBeInTheDocument();
    expect(nimCard.getByText("Q90 (base 96, -6)")).toBeInTheDocument();

    // Reset to Auto
    await user.click(
      nimCard.getByRole("button", {
        name: "Edit P/Q for cloud:nvidia_nim:nemotron-3.5-super-vl-120b-a12b",
      }),
    );
    await user.click(
      nimCard.getByRole("button", {
        name: "Reset to Auto for cloud:nvidia_nim:nemotron-3.5-super-vl-120b-a12b",
      }),
    );
    expect(
      await nimCard.findByText(
        "Reset cloud:nvidia_nim:nemotron-3.5-super-vl-120b-a12b to Auto (P100 / Q90).",
      ),
    ).toBeInTheDocument();
    expect(nimCard.getByText("P100")).toBeInTheDocument();
    expect(nimCard.queryByText("Custom")).not.toBeInTheDocument();
  });

  it("renders moved Web-LLM callout without mounting WebLlmSection and opens Browser view on click", async () => {
    const user = userEvent.setup();
    const onOpenBrowser = vi.fn();
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/cloud/presets")) {
        return jsonResponse({ presets: SAMPLE_PRESETS });
      }
      if (url.endsWith("/cloud/overview")) {
        return jsonResponse({
          providers: [],
          models: [],
          budgets: {
            daily_usd_cap: 2.0,
            daily_token_cap: 200000,
            auto_spillover_to_paid: false,
          },
          paid_within_budget: true,
          today_usage: {
            utc_date: "2026-12-18",
            free: {
              utc_date: "2026-12-18",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            paid: {
              utc_date: "2026-12-18",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            remaining_paid_usd: 2.0,
            remaining_paid_tokens: 200000,
          },
        });
      }
      if (url.includes("/cloud/usage")) {
        return jsonResponse({
          days: 7,
          today: {
            utc_date: "2026-12-18",
            free: {
              utc_date: "2026-12-18",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            paid: {
              utc_date: "2026-12-18",
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
              total_cost_usd: 0,
              request_count: 0,
              success_count: 0,
              error_count: 0,
            },
            remaining_paid_usd: 2.0,
            remaining_paid_tokens: 200000,
          },
          daily_breakdown: [],
          entries: [],
        });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock);
    render(<ApisView client={client} onOpenBrowser={onOpenBrowser} />);

    expect(
      await screen.findByText(/Web-LLM Browser Fallback & domain controls have moved to/i),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("region", { name: "Web-LLM Browser Fallback (Tier 3)" }),
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Open Browser Settings" }));
    expect(onOpenBrowser).toHaveBeenCalledTimes(1);
  });
});
