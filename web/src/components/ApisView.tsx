import { useCallback, useEffect, useState, type FormEvent } from "react";

import { DaemonApiClient } from "../lib/api";
import type {
  CloudAdapterKind,
  CloudAutoSyncIntervalHours,
  CloudOverviewResponse,
  CloudPoolKind,
  CloudProviderPresetResponse,
  CloudUsageResponse,
  WebLlmStatusResponse,
} from "../types";
import { CloudProviderCard } from "./CloudProviderCard";
import { WebLlmSection } from "./WebLlmSection";

interface ApisViewProps {
  client: DaemonApiClient;
  onCloudChanged?: () => void;
  webLlmStatus?: WebLlmStatusResponse | null;
  onWebLlmChanged?: (next: WebLlmStatusResponse) => void;
}

function formatUsd(val: number): string {
  return `$${val.toFixed(2)}`;
}

function formatCostDetailed(val: number): string {
  return `$${val.toFixed(4)}`;
}

function clampPercent(used: number, cap: number): number {
  if (!Number.isFinite(cap) || cap <= 0) {
    return used > 0 ? 100 : 0;
  }
  return Math.min(100, Math.max(0, Math.round((used / cap) * 100)));
}

export function ApisView({
  client,
  onCloudChanged,
  webLlmStatus: externalWebLlmStatus,
  onWebLlmChanged,
}: ApisViewProps) {
  const [presets, setPresets] = useState<CloudProviderPresetResponse[]>([]);
  const [overview, setOverview] = useState<CloudOverviewResponse | null>(null);
  const [usage, setUsage] = useState<CloudUsageResponse | null>(null);
  const [localWebLlmStatus, setLocalWebLlmStatus] = useState<WebLlmStatusResponse | null>(
    externalWebLlmStatus ?? null,
  );
  const [usageDays, setUsageDays] = useState(7);

  const [loading, setLoading] = useState(false);
  const [syncingAll, setSyncingAll] = useState(false);
  const [savingSyncSettings, setSavingSyncSettings] = useState(false);
  const [pruningDeprecated, setPruningDeprecated] = useState(false);
  const [confirmPrune, setConfirmPrune] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Budget form state
  const [dailyUsdDraft, setDailyUsdDraft] = useState("2.00");
  const [dailyTokenDraft, setDailyTokenDraft] = useState("200000");
  const [autoSpilloverDraft, setAutoSpilloverDraft] = useState(false);
  const [savingBudgets, setSavingBudgets] = useState(false);

  // Add Provider collapsible form state
  const [addFormOpen, setAddFormOpen] = useState(false);
  const [selectedPresetId, setSelectedPresetId] = useState("nvidia_nim");
  const [providerIdDraft, setProviderIdDraft] = useState("");
  const [providerNameDraft, setProviderNameDraft] = useState("NVIDIA NIM");
  const [adapterDraft, setAdapterDraft] = useState<CloudAdapterKind>("openai_compatible");
  const [baseUrlDraft, setBaseUrlDraft] = useState("https://integrate.api.nvidia.com/v1");
  const [anthropicVersionDraft, setAnthropicVersionDraft] = useState("2023-06-01");
  const [apiKeyDraft, setApiKeyDraft] = useState("");
  const [rpmEnabledDraft, setRpmEnabledDraft] = useState(true);
  const [rpmLimitDraft, setRpmLimitDraft] = useState("40");
  const [rpdEnabledDraft, setRpdEnabledDraft] = useState(false);
  const [rpdLimitDraft, setRpdLimitDraft] = useState("");
  const [redactPiiDraft, setRedactPiiDraft] = useState(true);
  const [creatingProvider, setCreatingProvider] = useState(false);

  const applyPresetDefaults = useCallback((preset: CloudProviderPresetResponse) => {
    setSelectedPresetId(preset.id);
    setProviderNameDraft(preset.name);
    setAdapterDraft(preset.adapter);
    setBaseUrlDraft(preset.base_url);
    setRpmEnabledDraft(preset.default_rpm_limit_enabled);
    setRpmLimitDraft(String(preset.default_rpm_limit));
    setRedactPiiDraft(preset.default_redact_pii);
    setAnthropicVersionDraft(preset.default_anthropic_version || "2023-06-01");
  }, []);

  useEffect(() => {
    if (externalWebLlmStatus !== undefined) {
      setLocalWebLlmStatus(externalWebLlmStatus);
    }
  }, [externalWebLlmStatus]);

  const loadAll = useCallback(
    async (days = usageDays) => {
      setLoading(true);
      setErrorMsg(null);
      try {
        const [presetsRes, overviewRes, usageRes, webLlmRes] = await Promise.all([
          client.getCloudPresets(),
          client.getCloudOverview(),
          client.getCloudUsage(days),
          client.getWebLlmStatus().catch(() => null),
        ]);
        setPresets(presetsRes.presets);
        setOverview(overviewRes);
        setUsage(usageRes);
        if (webLlmRes !== null) {
          setLocalWebLlmStatus(webLlmRes);
          onWebLlmChanged?.(webLlmRes);
        }
        setDailyUsdDraft(overviewRes.budgets.daily_usd_cap.toFixed(2));
        setDailyTokenDraft(String(overviewRes.budgets.daily_token_cap));
        setAutoSpilloverDraft(overviewRes.budgets.auto_spillover_to_paid);
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      } finally {
        setLoading(false);
      }
    },
    [client, onWebLlmChanged, usageDays],
  );

  useEffect(() => {
    void loadAll(usageDays);
  }, [loadAll, usageDays]);

  const handleCloudMutation = useCallback(async () => {
    await loadAll(usageDays);
    onCloudChanged?.();
  }, [loadAll, onCloudChanged, usageDays]);

  const handleAutoSyncIntervalChange = async (nextHours: CloudAutoSyncIntervalHours) => {
    setSavingSyncSettings(true);
    setNotice(null);
    setErrorMsg(null);
    try {
      const updated = await client.updateCloudSyncSettings({
        auto_sync_interval_hours: nextHours,
      });
      setOverview((prev) => (prev ? { ...prev, sync_settings: updated } : prev));
      setNotice(
        updated.auto_sync_interval_hours === 0
          ? "Auto-sync disabled."
          : `Auto-sync interval updated to every ${updated.auto_sync_interval_hours} hour(s).`,
      );
      await loadAll(usageDays);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingSyncSettings(false);
    }
  };

  const handleSyncAllNow = async () => {
    setSyncingAll(true);
    setNotice(null);
    setErrorMsg(null);
    try {
      const res = await client.syncAllCloudProviders();
      const failedProviders = res.results
        .filter((r) => Boolean(r.error))
        .map((r) => `${r.provider_id}: ${r.error}`);
      setNotice(
        `Sync complete: +${res.total_added} added, ${res.total_updated} updated, ${res.total_deprecated} deprecated.`,
      );
      if (failedProviders.length > 0) {
        setErrorMsg(`Partial sync errors: ${failedProviders.join(" | ")}`);
      }
      await handleCloudMutation();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSyncingAll(false);
    }
  };

  const handlePruneDeprecated = async () => {
    setPruningDeprecated(true);
    setNotice(null);
    setErrorMsg(null);
    try {
      const res = await client.pruneDeprecatedCloudModels();
      setConfirmPrune(false);
      setNotice(`Pruned ${res.pruned_count} deprecated cloud model(s).`);
      await handleCloudMutation();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setPruningDeprecated(false);
    }
  };

  const handlePresetChange = (presetId: string) => {
    setSelectedPresetId(presetId);
    const match = presets.find((p) => p.id === presetId);
    if (match) {
      applyPresetDefaults(match);
    }
  };

  const handleOpenAddForm = () => {
    setNotice(null);
    setErrorMsg(null);
    setApiKeyDraft("");
    const nextOpen = !addFormOpen;
    setAddFormOpen(nextOpen);
    if (nextOpen && presets.length > 0) {
      const current = presets.find((p) => p.id === selectedPresetId) ?? presets[0];
      if (current) {
        applyPresetDefaults(current);
      }
    }
  };

  const handleSaveBudgets = async (event: FormEvent) => {
    event.preventDefault();
    setNotice(null);
    setErrorMsg(null);
    const parsedUsd = Number.parseFloat(dailyUsdDraft);
    const parsedTokens = Number.parseInt(dailyTokenDraft, 10);
    if (!Number.isFinite(parsedUsd) || parsedUsd < 0) {
      setErrorMsg("Daily USD cap must be 0 or greater.");
      return;
    }
    if (!Number.isFinite(parsedTokens) || parsedTokens < 0) {
      setErrorMsg("Daily token cap must be 0 or greater.");
      return;
    }
    setSavingBudgets(true);
    try {
      const updated = await client.updateCloudBudgets({
        daily_usd_cap: parsedUsd,
        daily_token_cap: parsedTokens,
        auto_spillover_to_paid: autoSpilloverDraft,
      });
      setDailyUsdDraft(updated.daily_usd_cap.toFixed(2));
      setDailyTokenDraft(String(updated.daily_token_cap));
      setAutoSpilloverDraft(updated.auto_spillover_to_paid);
      setNotice("Saved Paid Pool budget & spillover settings.");
      await loadAll(usageDays);
      onCloudChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingBudgets(false);
    }
  };

  const handleCreateProvider = async (event: FormEvent) => {
    event.preventDefault();
    const submittedKey = apiKeyDraft.trim();
    setApiKeyDraft("");
    setNotice(null);
    setErrorMsg(null);

    if (!submittedKey) {
      setErrorMsg("API key is required.");
      return;
    }
    const parsedRpm = Number.parseInt(rpmLimitDraft, 10);
    if (rpmEnabledDraft && (!Number.isFinite(parsedRpm) || parsedRpm < 1)) {
      setErrorMsg("RPM limit must be at least 1.");
      return;
    }
    let parsedRpd: number | undefined;
    if (rpdEnabledDraft) {
      const val = Number.parseInt(rpdLimitDraft, 10);
      if (!Number.isFinite(val) || val < 1) {
        setErrorMsg("RPD limit must be at least 1 when RPD limiting is enabled.");
        return;
      }
      parsedRpd = val;
    }

    setCreatingProvider(true);
    try {
      const created = await client.createCloudProvider({
        preset: selectedPresetId,
        ...(providerIdDraft.trim() ? { id: providerIdDraft.trim() } : {}),
        ...(providerNameDraft.trim() ? { name: providerNameDraft.trim() } : {}),
        adapter: adapterDraft,
        base_url: baseUrlDraft.trim(),
        api_key: submittedKey,
        rpm_limit_enabled: rpmEnabledDraft,
        rpm_limit: Number.isFinite(parsedRpm) && parsedRpm >= 1 ? parsedRpm : 40,
        rpd_limit_enabled: rpdEnabledDraft,
        ...(parsedRpd !== undefined ? { rpd_limit: parsedRpd } : {}),
        redact_pii: redactPiiDraft,
        anthropic_version: anthropicVersionDraft.trim() || "2023-06-01",
      });
      setAddFormOpen(false);
      setProviderIdDraft("");
      setRpdEnabledDraft(false);
      setRpdLimitDraft("");
      setNotice(`Connected cloud provider ${created.name} (${created.id}).`);
      await handleCloudMutation();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setCreatingProvider(false);
    }
  };

  const providers = overview?.providers ?? [];
  const models = overview?.models ?? [];
  const budgets = overview?.budgets ?? {
    daily_usd_cap: 2.0,
    daily_token_cap: 200000,
    auto_spillover_to_paid: false,
  };
  const today = overview?.today_usage;
  const freeTotals = today?.free ?? {
    utc_date: "",
    prompt_tokens: 0,
    completion_tokens: 0,
    total_tokens: 0,
    total_cost_usd: 0,
    request_count: 0,
    success_count: 0,
    error_count: 0,
  };
  const paidTotals = today?.paid ?? {
    utc_date: "",
    prompt_tokens: 0,
    completion_tokens: 0,
    total_tokens: 0,
    total_cost_usd: 0,
    request_count: 0,
    success_count: 0,
    error_count: 0,
  };

  const enabledModelsCount = models.filter((m) => m.enabled).length;
  const healthyCount = models.filter((m) => m.health_status === "healthy").length;
  const unusableCount = models.filter((m) => m.health_status === "unusable").length;
  const degradedCount = models.filter(
    (m) => m.health_status === "rate_limited" || m.health_status === "cooling_down",
  ).length;
  const deprecatedCount = models.filter((m) => Boolean(m.deprecated)).length;
  const syncSettings = overview?.sync_settings ?? {
    auto_sync_interval_hours: 6,
    last_sync_at: null,
  };
  const modelsDevCache = overview?.models_dev_cache;

  const usdPct = clampPercent(paidTotals.total_cost_usd, budgets.daily_usd_cap);
  const tokenPct = clampPercent(paidTotals.total_tokens, budgets.daily_token_cap);

  const presetPoolMap = new Map<string, CloudPoolKind>(
    presets.map((p) => [p.id, p.default_pool]),
  );

  const entries = usage?.entries ?? [];

  return (
    <main className="page-view">
      <div className="page-header">
        <div>
          <h1 className="page-title">Cloud APIs &amp; Model Control Plane</h1>
          <p className="page-subtitle">
            Manage explicit cloud LLM providers, RPM/RPD rate limits, inline model IDs, 3-state
            circuit breakers, PII redaction, and Paid Pool daily caps. Local inference remains
            independent with zero silent fallback.
          </p>
        </div>
        <div className="page-header-actions">
          <button
            type="button"
            className="btn-ghost"
            onClick={() => void loadAll(usageDays)}
            disabled={loading}
          >
            {loading ? "Refreshing..." : "Refresh"}
          </button>
          <button type="button" className="btn-primary" onClick={handleOpenAddForm}>
            {addFormOpen ? "Close Form" : "+ Add Cloud Provider"}
          </button>
        </div>
      </div>

      {notice && (
        <div className="status-banner status-ok" role="status">
          {notice}
        </div>
      )}
      {errorMsg && (
        <div className="status-banner status-err" role="alert">
          {errorMsg}
        </div>
      )}

      {/* 1. Cloud Overview & Paid Pool Budget Card */}
      <section className="panel-card" aria-label="Cloud Overview and Paid Pool Budgets">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Cloud Overview &amp; Paid Pool Budgets</h2>
            <p className="page-subtitle">
              Free Pool models run first; Paid Pool calls enforce hard daily USD and token caps.
            </p>
          </div>
          {overview && !overview.paid_within_budget && (
            <span className="pill pill-err">Paid Budget Cap Reached</span>
          )}
        </div>

        <div className="overview-strip">
          <span className="pill pill-mcp">Providers: {providers.length}</span>
          <span className="pill pill-neutral">
            Enabled Models: {enabledModelsCount} / {models.length}
          </span>
          <span className="pill pill-ok">Healthy: {healthyCount}</span>
          <span className={`pill ${unusableCount > 0 ? "pill-err" : "pill-neutral"}`}>
            Unusable: {unusableCount}
          </span>
          {degradedCount > 0 && <span className="pill pill-amber">Cooling/Limited: {degradedCount}</span>}
          {deprecatedCount > 0 && (
            <span className="pill pill-amber">Deprecated: {deprecatedCount}</span>
          )}
          <span className="pill pill-ok">
            Free Today: {freeTotals.request_count} req · {freeTotals.total_tokens.toLocaleString()}{" "}
            tok
          </span>
        </div>

        <div className="cloud-sync-bar" aria-label="Cloud Discovery and Sync Controls">
          <div className="cloud-sync-controls">
            <label className="field-label" htmlFor="cloud-auto-sync-interval">
              Auto-Sync Interval
            </label>
            <select
              id="cloud-auto-sync-interval"
              name="cloud_auto_sync_interval"
              className="select-input select-compact"
              value={String(syncSettings.auto_sync_interval_hours)}
              disabled={savingSyncSettings || loading}
              onChange={(e) => {
                const parsed = Number.parseInt(e.target.value, 10) as CloudAutoSyncIntervalHours;
                void handleAutoSyncIntervalChange(parsed);
              }}
            >
              <option value="0">Off (0)</option>
              <option value="1">Every 1 hour</option>
              <option value="6">Every 6 hours</option>
              <option value="12">Every 12 hours</option>
              <option value="24">Every 24 hours</option>
            </select>
            <span className="muted-note">
              Last synced:{" "}
              <code className="tool-name">{syncSettings.last_sync_at || "Never"}</code>
            </span>
            <span
              className="pill pill-neutral"
              title={
                modelsDevCache?.available
                  ? `ETag-cached models.dev catalog (${modelsDevCache.provider_count} providers, ${modelsDevCache.model_count} models)`
                  : "ETag-cached models.dev catalog will populate on next provider sync"
              }
            >
              {modelsDevCache?.available
                ? `Specs cache: models.dev (synced ${modelsDevCache.fetched_at || "cached"} · ${modelsDevCache.model_count.toLocaleString()} models)`
                : "Specs cache: models.dev (ready on next sync)"}
            </span>
          </div>

          <div className="cloud-sync-actions">
            <button
              type="button"
              className="btn-ghost btn-xs"
              disabled={syncingAll || providers.length === 0}
              onClick={() => void handleSyncAllNow()}
            >
              {syncingAll ? "Syncing..." : "Sync All Now"}
            </button>

            {confirmPrune ? (
              <span className="session-confirm-row">
                <button
                  type="button"
                  className="btn-deny btn-xs"
                  aria-label="Confirm prune deprecated models"
                  disabled={pruningDeprecated}
                  onClick={() => void handlePruneDeprecated()}
                >
                  {pruningDeprecated ? "Pruning..." : "Confirm Prune"}
                </button>
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  aria-label="Cancel prune deprecated models"
                  disabled={pruningDeprecated}
                  onClick={() => setConfirmPrune(false)}
                >
                  Cancel
                </button>
              </span>
            ) : (
              <button
                type="button"
                className={deprecatedCount > 0 ? "btn-deny btn-xs" : "btn-ghost btn-xs"}
                disabled={deprecatedCount === 0 || pruningDeprecated}
                onClick={() => setConfirmPrune(true)}
              >
                Prune Deprecated ({deprecatedCount})
              </button>
            )}
          </div>
        </div>

        <div className="cloud-budget-meters">
          <div className="cloud-meter-card">
            <div className="cloud-meter-header">
              <span>Today&apos;s Paid Spend</span>
              <strong>
                {formatUsd(paidTotals.total_cost_usd)} / {formatUsd(budgets.daily_usd_cap)}
              </strong>
            </div>
            <div
              className="cloud-progress-track"
              role="progressbar"
              aria-label="Paid pool daily USD spend"
              aria-valuemin={0}
              aria-valuemax={budgets.daily_usd_cap}
              aria-valuenow={paidTotals.total_cost_usd}
            >
              <div
                className={`cloud-progress-fill ${usdPct >= 90 ? "danger" : usdPct >= 70 ? "warn" : ""}`}
                style={{ width: `${usdPct}%` }}
              />
            </div>
          </div>

          <div className="cloud-meter-card">
            <div className="cloud-meter-header">
              <span>Today&apos;s Paid Tokens</span>
              <strong>
                {paidTotals.total_tokens.toLocaleString()} /{" "}
                {budgets.daily_token_cap.toLocaleString()}
              </strong>
            </div>
            <div
              className="cloud-progress-track"
              role="progressbar"
              aria-label="Paid pool daily token usage"
              aria-valuemin={0}
              aria-valuemax={budgets.daily_token_cap}
              aria-valuenow={paidTotals.total_tokens}
            >
              <div
                className={`cloud-progress-fill ${tokenPct >= 90 ? "danger" : tokenPct >= 70 ? "warn" : ""}`}
                style={{ width: `${tokenPct}%` }}
              />
            </div>
          </div>
        </div>

        <form
          className="cloud-budget-form"
          aria-label="Paid Pool Budget Settings"
          onSubmit={(e) => void handleSaveBudgets(e)}
        >
          <div className="form-grid-2">
            <div className="form-field">
              <label className="field-label" htmlFor="cloud-budget-daily-usd">
                Daily Paid USD Cap ($)
              </label>
              <input
                id="cloud-budget-daily-usd"
                name="cloud_budget_daily_usd"
                type="number"
                step="0.01"
                min={0}
                className="text-input"
                value={dailyUsdDraft}
                onChange={(e) => setDailyUsdDraft(e.target.value)}
                disabled={savingBudgets}
              />
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="cloud-budget-daily-tokens">
                Daily Paid Token Cap
              </label>
              <input
                id="cloud-budget-daily-tokens"
                name="cloud_budget_daily_tokens"
                type="number"
                step="1000"
                min={0}
                className="text-input"
                value={dailyTokenDraft}
                onChange={(e) => setDailyTokenDraft(e.target.value)}
                disabled={savingBudgets}
              />
            </div>
          </div>

          <div className="cloud-budget-footer">
            <label className="cloud-checkbox-help" htmlFor="cloud-budget-auto-spillover">
              <input
                id="cloud-budget-auto-spillover"
                name="cloud_budget_auto_spillover"
                type="checkbox"
                checked={autoSpilloverDraft}
                onChange={(e) => setAutoSpilloverDraft(e.target.checked)}
                disabled={savingBudgets}
              />
              <span>
                <strong>Auto-spillover to Paid Pool</strong> —{" "}
                <span className="muted-note">
                  Automatically spill over to Paid Pool when all Free Pool models are rate-limited
                  or unusable
                </span>
              </span>
            </label>

            <button type="submit" className="btn-primary" disabled={savingBudgets}>
              {savingBudgets ? "Saving..." : "Save Budgets"}
            </button>
          </div>
        </form>
      </section>

      {/* 2. Collapsible + Add Cloud Provider Form */}
      {addFormOpen && (
        <section className="panel-card" aria-label="Add Cloud Provider">
          <form
            className="custom-mcp-form"
            aria-label="Add Cloud Provider Form"
            onSubmit={(e) => void handleCreateProvider(e)}
          >
            <div className="panel-header-row">
              <h2 className="panel-title">Connect Cloud Provider</h2>
            </div>

            <div className="form-grid-2">
              <div className="form-field">
                <label className="field-label" htmlFor="cloud-add-preset">
                  Provider Preset
                </label>
                <select
                  id="cloud-add-preset"
                  name="cloud_add_preset"
                  className="select-input"
                  value={selectedPresetId}
                  onChange={(e) => handlePresetChange(e.target.value)}
                  disabled={creatingProvider}
                >
                  {presets.length === 0 ? (
                    <option value="nvidia_nim">NVIDIA NIM</option>
                  ) : (
                    presets.map((preset) => (
                      <option key={preset.id} value={preset.id}>
                        {preset.name}
                      </option>
                    ))
                  )}
                </select>
              </div>

              <div className="form-field">
                <label className="field-label" htmlFor="cloud-add-provider-id">
                  Provider Slug ID (optional)
                </label>
                <input
                  id="cloud-add-provider-id"
                  name="cloud_add_provider_id"
                  type="text"
                  className="text-input"
                  placeholder="auto-generated from preset"
                  value={providerIdDraft}
                  onChange={(e) => setProviderIdDraft(e.target.value)}
                  disabled={creatingProvider}
                />
              </div>
            </div>

            <div className="form-grid-2">
              <div className="form-field">
                <label className="field-label" htmlFor="cloud-add-provider-name">
                  Provider Name
                </label>
                <input
                  id="cloud-add-provider-name"
                  name="cloud_add_provider_name"
                  type="text"
                  className="text-input"
                  value={providerNameDraft}
                  onChange={(e) => setProviderNameDraft(e.target.value)}
                  disabled={creatingProvider}
                  required
                />
              </div>

              <div className="form-field">
                <label className="field-label" htmlFor="cloud-add-provider-adapter">
                  Protocol Adapter
                </label>
                <select
                  id="cloud-add-provider-adapter"
                  name="cloud_add_provider_adapter"
                  className="select-input"
                  value={adapterDraft}
                  onChange={(e) => setAdapterDraft(e.target.value as CloudAdapterKind)}
                  disabled={creatingProvider}
                >
                  <option value="openai_compatible">OpenAI-Compatible</option>
                  <option value="anthropic">Anthropic Messages</option>
                </select>
              </div>
            </div>

            <div className="form-grid-2">
              <div className="form-field">
                <label className="field-label" htmlFor="cloud-add-provider-base-url">
                  Base URL
                </label>
                <input
                  id="cloud-add-provider-base-url"
                  name="cloud_add_provider_base_url"
                  type="url"
                  className="text-input"
                  placeholder="https://integrate.api.nvidia.com/v1"
                  value={baseUrlDraft}
                  onChange={(e) => setBaseUrlDraft(e.target.value)}
                  disabled={creatingProvider}
                  required
                />
              </div>

              <div className="form-field">
                <label className="field-label" htmlFor="cloud-add-provider-api-key">
                  API Key (Write-Only)
                </label>
                <input
                  id="cloud-add-provider-api-key"
                  name="cloud_add_provider_api_key"
                  type="password"
                  autoComplete="off"
                  className="text-input"
                  placeholder="Paste API key (stored in 0600 vault)"
                  value={apiKeyDraft}
                  onChange={(e) => setApiKeyDraft(e.target.value)}
                  disabled={creatingProvider}
                />
              </div>
            </div>

            {adapterDraft === "anthropic" && (
              <div className="form-field">
                <label className="field-label" htmlFor="cloud-add-provider-anthropic-version">
                  Anthropic Version Header
                </label>
                <input
                  id="cloud-add-provider-anthropic-version"
                  name="cloud_add_provider_anthropic_version"
                  type="text"
                  className="text-input"
                  value={anthropicVersionDraft}
                  onChange={(e) => setAnthropicVersionDraft(e.target.value)}
                  disabled={creatingProvider}
                />
              </div>
            )}

            <div className="cloud-provider-settings-bar">
              <div className="cloud-limit-group">
                <label className="cloud-inline-toggle" htmlFor="cloud-add-rpm-enabled">
                  <input
                    id="cloud-add-rpm-enabled"
                    name="cloud_add_rpm_enabled"
                    type="checkbox"
                    checked={rpmEnabledDraft}
                    onChange={(e) => setRpmEnabledDraft(e.target.checked)}
                    disabled={creatingProvider}
                  />
                  <span>RPM Limit</span>
                </label>
                <label className="sr-only" htmlFor="cloud-add-rpm-limit">
                  New Provider RPM Limit
                </label>
                <input
                  id="cloud-add-rpm-limit"
                  name="cloud_add_rpm_limit"
                  type="number"
                  min={1}
                  max={100000}
                  className="text-input cloud-num-input"
                  value={rpmLimitDraft}
                  onChange={(e) => setRpmLimitDraft(e.target.value)}
                  disabled={creatingProvider}
                />
              </div>

              <div className="cloud-limit-group">
                <label className="cloud-inline-toggle" htmlFor="cloud-add-rpd-enabled">
                  <input
                    id="cloud-add-rpd-enabled"
                    name="cloud_add_rpd_enabled"
                    type="checkbox"
                    checked={rpdEnabledDraft}
                    onChange={(e) => setRpdEnabledDraft(e.target.checked)}
                    disabled={creatingProvider}
                  />
                  <span>RPD Limit</span>
                </label>
                <label className="sr-only" htmlFor="cloud-add-rpd-limit">
                  New Provider RPD Limit
                </label>
                <input
                  id="cloud-add-rpd-limit"
                  name="cloud_add_rpd_limit"
                  type="number"
                  min={1}
                  max={10000000}
                  placeholder="Optional daily cap"
                  className="text-input cloud-num-input"
                  value={rpdLimitDraft}
                  onChange={(e) => setRpdLimitDraft(e.target.value)}
                  disabled={creatingProvider}
                />
              </div>

              <label className="cloud-checkbox-help" htmlFor="cloud-add-redact-pii">
                <input
                  id="cloud-add-redact-pii"
                  name="cloud_add_redact_pii"
                  type="checkbox"
                  checked={redactPiiDraft}
                  onChange={(e) => setRedactPiiDraft(e.target.checked)}
                  disabled={creatingProvider}
                />
                <span>
                  PII Redaction{" "}
                  <span className="muted-note">
                    (Redact personal emails &amp; <code>/home/...</code> paths before sending)
                  </span>
                </span>
              </label>
            </div>

            <div className="form-actions">
              <button type="submit" className="btn-primary" disabled={creatingProvider}>
                {creatingProvider ? "Connecting..." : "Add Provider"}
              </button>
              <button
                type="button"
                className="btn-ghost"
                disabled={creatingProvider}
                onClick={() => {
                  setApiKeyDraft("");
                  setAddFormOpen(false);
                }}
              >
                Cancel
              </button>
            </div>
          </form>
        </section>
      )}

      {/* 3. Connected Providers & Models List */}
      <section className="cloud-providers-section" aria-label="Connected Cloud Providers">
        {loading && !overview ? (
          <p className="muted-note">Loading cloud providers...</p>
        ) : providers.length === 0 ? (
          <div className="panel-card">
            <div className="custom-mcp-empty">
              <p className="muted-note">
                No cloud providers connected yet. Click <strong>+ Add Cloud Provider</strong> above
                to configure NVIDIA NIM, OpenRouter, Google Gemini, OpenAI, Groq, DeepSeek, or
                Anthropic.
              </p>
            </div>
          </div>
        ) : (
          providers.map((provider) => (
            <CloudProviderCard
              key={provider.id}
              client={client}
              provider={provider}
              models={models.filter((m) => m.provider_id === provider.id)}
              defaultPool={presetPoolMap.get(provider.preset) ?? "free"}
              onChanged={handleCloudMutation}
            />
          ))
        )}
      </section>

      {/* 4. Web-LLM Browser Fallback (Tier 3) */}
      <WebLlmSection
        client={client}
        status={localWebLlmStatus}
        loading={loading}
        onStatusChange={(next) => {
          setLocalWebLlmStatus(next);
          onWebLlmChanged?.(next);
        }}
      />

      {/* 5. Recent Cloud Usage & Cost Log */}
      <section className="panel-card" aria-label="Recent Cloud Usage and Cost Log">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Recent Cloud Usage &amp; Cost Log</h2>
            <p className="page-subtitle">
              Audited outbound requests across direct chat, <code>cloud.consult</code>, and probes.
            </p>
          </div>
          <div className="form-field">
            <label className="sr-only" htmlFor="cloud-usage-days-select">
              Usage window
            </label>
            <select
              id="cloud-usage-days-select"
              name="cloud_usage_days"
              className="select-input"
              value={String(usageDays)}
              onChange={(e) => setUsageDays(Number.parseInt(e.target.value, 10) || 7)}
            >
              <option value="1">Last 24 hours</option>
              <option value="7">Last 7 days</option>
              <option value="30">Last 30 days</option>
            </select>
          </div>
        </div>

        <div className="audit-table-wrap cloud-usage-table-wrap">
          <table className="audit-table">
            <thead>
              <tr>
                <th>Timestamp</th>
                <th>Caller</th>
                <th>Key</th>
                <th>Model</th>
                <th>Pool</th>
                <th>Tokens (In / Out)</th>
                <th>Est. Cost</th>
                <th>Latency</th>
                <th>Privacy</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {entries.length === 0 ? (
                <tr>
                  <td colSpan={10} className="empty-cell">
                    No cloud API requests logged in the last {usageDays} day(s).
                  </td>
                </tr>
              ) : (
                entries.map((entry) => (
                  <tr key={entry.id}>
                    <td className="mono-cell">{entry.created_at}</td>
                    <td>
                      <code className="tool-name">{entry.caller}</code>
                    </td>
                    <td>
                      <span className="pill pill-neutral">
                        {entry.key_label || entry.key_id || "—"}
                      </span>
                    </td>
                    <td>
                      <div className="cloud-usage-model-cell">
                        <code className="tool-name">{entry.model_slug}</code>
                        <span className="muted-note">{entry.upstream_model_id}</span>
                      </div>
                    </td>
                    <td>
                      <span
                        className={`pill ${entry.pool === "paid" ? "pill-mcp" : "pill-ok"}`}
                      >
                        {entry.pool === "paid" ? "Paid" : "Free"}
                      </span>
                    </td>
                    <td className="mono-cell">
                      {entry.prompt_tokens.toLocaleString()} /{" "}
                      {entry.completion_tokens.toLocaleString()}
                    </td>
                    <td className="mono-cell">{formatCostDetailed(entry.estimated_cost_usd)}</td>
                    <td className="mono-cell">
                      {entry.latency_ms !== null ? `${entry.latency_ms} ms` : "—"}
                    </td>
                    <td>
                      {entry.pii_redacted ? (
                        <span className="pill pill-ok">PII Redacted</span>
                      ) : (
                        <span className="pill pill-neutral">Standard</span>
                      )}
                    </td>
                    <td>
                      <div className="cloud-usage-status-cell">
                        <span
                          className={`pill ${
                            entry.status === "ok" || entry.status === "success"
                              ? "pill-ok"
                              : "pill-err"
                          }`}
                        >
                          {entry.status}
                        </span>
                        {entry.error_summary && (
                          <span className="tool-error-text">{entry.error_summary}</span>
                        )}
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
    </main>
  );
}
