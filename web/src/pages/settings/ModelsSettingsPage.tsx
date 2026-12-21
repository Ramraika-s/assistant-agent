import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { CloudProviderCard } from "../../components/CloudProviderCard";
import { SettingsBanner } from "../../components/settings/SettingsBanner";
import { SettingsGroup } from "../../components/settings/SettingsGroup";
import { SettingsLayout, type SettingsTabItem } from "../../components/settings/SettingsLayout";
import { SettingsRow } from "../../components/settings/SettingsRow";
import { WebLlmSection } from "../../components/WebLlmSection";
import { DaemonApiClient } from "../../lib/api";
import type {
  CloudAdapterKind,
  CloudAutoSyncIntervalHours,
  CloudOverviewResponse,
  CloudPoolKind,
  CloudProviderPresetResponse,
  CloudUsageResponse,
  ExecutionMode,
  HealthResponse,
  ModelProfileSummary,
  OrchestratorSettingsResponse,
  UserProfileResponse,
  WebLlmStatusResponse,
} from "../../types";

export type ModelsSettingsTab = "cloud" | "local" | "web_llm" | "orchestrator";

export interface ModelsSettingsPageProps {
  client: DaemonApiClient;
  models: ModelProfileSummary[];
  health?: HealthResponse | null;
  userProfile?: UserProfileResponse | null;
  webLlmStatus?: WebLlmStatusResponse | null;
  initialTab?: ModelsSettingsTab;
  onCloudChanged?: () => void;
  onOpenBrowser?: () => void;
  onRefreshHealth?: () => void;
  onWebLlmChanged?: (next: WebLlmStatusResponse) => void;
  onProfileUpdated?: (updated: UserProfileResponse) => void;
  onOrchestratorSettingsChanged?: (next: OrchestratorSettingsResponse) => void;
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

function formatModelLabel(model: ModelProfileSummary): string {
  return model.short_label || model.display_name || model.name;
}

export function ModelsSettingsPage({
  client,
  models,
  health = null,
  userProfile = null,
  webLlmStatus = null,
  initialTab = "cloud",
  onCloudChanged,
  onOpenBrowser,
  onRefreshHealth,
  onWebLlmChanged,
  onProfileUpdated,
  onOrchestratorSettingsChanged,
}: ModelsSettingsPageProps) {
  const [activeTab, setActiveTab] = useState<ModelsSettingsTab>(initialTab);

  // Cloud state
  const [presets, setPresets] = useState<CloudProviderPresetResponse[]>([]);
  const [overview, setOverview] = useState<CloudOverviewResponse | null>(null);
  const [usage, setUsage] = useState<CloudUsageResponse | null>(null);
  const [usageDays, setUsageDays] = useState(7);

  const [loadingCloud, setLoadingCloud] = useState(false);
  const [syncingAll, setSyncingAll] = useState(false);
  const [savingSyncSettings, setSavingSyncSettings] = useState(false);
  const [pruningDeprecated, setPruningDeprecated] = useState(false);
  const [confirmPrune, setConfirmPrune] = useState(false);
  const [cloudNotice, setCloudNotice] = useState<string | null>(null);
  const [cloudError, setCloudError] = useState<string | null>(null);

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

  // Local preferred model state
  const [localNotice, setLocalNotice] = useState<string | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);
  const [savingPreferred, setSavingPreferred] = useState<string | null>(null);
  const [preferredDraft, setPreferredDraft] = useState<string | null>(
    userProfile?.preferred_model ?? null,
  );

  // Web-LLM fallback local state when parent doesn't supply one
  const [localWebLlm, setLocalWebLlm] = useState<WebLlmStatusResponse | null>(webLlmStatus);
  const [loadingWebLlm, setLoadingWebLlm] = useState(false);

  // Orchestrator state
  const [orchestratorSettings, setOrchestratorSettings] =
    useState<OrchestratorSettingsResponse | null>(null);
  const [loadingOrch, setLoadingOrch] = useState(false);
  const [busyOrchAction, setBusyOrchAction] = useState<string | null>(null);
  const [orchNotice, setOrchNotice] = useState<string | null>(null);
  const [orchError, setOrchError] = useState<string | null>(null);

  const onOrchestratorSettingsChangedRef = useRef(onOrchestratorSettingsChanged);
  onOrchestratorSettingsChangedRef.current = onOrchestratorSettingsChanged;

  useEffect(() => {
    setPreferredDraft(userProfile?.preferred_model ?? null);
  }, [userProfile?.preferred_model]);

  useEffect(() => {
    if (webLlmStatus) {
      setLocalWebLlm(webLlmStatus);
    }
  }, [webLlmStatus]);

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

  const loadCloud = useCallback(
    async (days = usageDays) => {
      setLoadingCloud(true);
      setCloudError(null);
      try {
        const [presetsRes, overviewRes, usageRes] = await Promise.all([
          client.getCloudPresets(),
          client.getCloudOverview(),
          client.getCloudUsage(days),
        ]);
        setPresets(presetsRes.presets);
        setOverview(overviewRes);
        setUsage(usageRes);
        setDailyUsdDraft(overviewRes.budgets.daily_usd_cap.toFixed(2));
        setDailyTokenDraft(String(overviewRes.budgets.daily_token_cap));
        setAutoSpilloverDraft(overviewRes.budgets.auto_spillover_to_paid);
      } catch (err) {
        setCloudError(err instanceof Error ? err.message : String(err));
      } finally {
        setLoadingCloud(false);
      }
    },
    [client, usageDays],
  );

  useEffect(() => {
    void loadCloud(usageDays);
  }, [loadCloud, usageDays]);

  const loadWebLlm = useCallback(async () => {
    setLoadingWebLlm(true);
    try {
      const next = await client.getWebLlmStatus();
      setLocalWebLlm(next);
      onWebLlmChanged?.(next);
    } catch {
      /* ignore when /web-llm/status is unavailable in minimal mocks */
    } finally {
      setLoadingWebLlm(false);
    }
  }, [client, onWebLlmChanged]);

  useEffect(() => {
    if (activeTab === "web_llm" && !localWebLlm) {
      void loadWebLlm();
    }
  }, [activeTab, loadWebLlm, localWebLlm]);

  const loadOrchestrator = useCallback(async () => {
    setLoadingOrch(true);
    setOrchError(null);
    try {
      const next = await client.getOrchestratorSettings();
      setOrchestratorSettings(next);
      onOrchestratorSettingsChangedRef.current?.(next);
    } catch (err) {
      setOrchError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoadingOrch(false);
    }
  }, [client]);

  useEffect(() => {
    if (activeTab === "orchestrator" && !orchestratorSettings) {
      void loadOrchestrator();
    }
  }, [activeTab, loadOrchestrator, orchestratorSettings]);

  const handleCloudMutation = useCallback(async () => {
    await loadCloud(usageDays);
    onCloudChanged?.();
  }, [loadCloud, onCloudChanged, usageDays]);

  const handleAutoSyncIntervalChange = async (nextHours: CloudAutoSyncIntervalHours) => {
    setSavingSyncSettings(true);
    setCloudNotice(null);
    setCloudError(null);
    try {
      const updated = await client.updateCloudSyncSettings({
        auto_sync_interval_hours: nextHours,
      });
      setOverview((prev) => (prev ? { ...prev, sync_settings: updated } : prev));
      setCloudNotice(
        updated.auto_sync_interval_hours === 0
          ? "Auto-sync disabled."
          : `Auto-sync interval updated to every ${updated.auto_sync_interval_hours} hour(s).`,
      );
      await loadCloud(usageDays);
    } catch (err) {
      setCloudError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingSyncSettings(false);
    }
  };

  const handleSyncAllNow = async () => {
    setSyncingAll(true);
    setCloudNotice(null);
    setCloudError(null);
    try {
      const res = await client.syncAllCloudProviders();
      const failedProviders = res.results
        .filter((r) => Boolean(r.error))
        .map((r) => `${r.provider_id}: ${r.error}`);
      setCloudNotice(
        `Sync complete: +${res.total_added} added, ${res.total_updated} updated, ${res.total_deprecated} deprecated.`,
      );
      if (failedProviders.length > 0) {
        setCloudError(`Partial sync errors: ${failedProviders.join(" | ")}`);
      }
      await handleCloudMutation();
    } catch (err) {
      setCloudError(err instanceof Error ? err.message : String(err));
    } finally {
      setSyncingAll(false);
    }
  };

  const handlePruneDeprecated = async () => {
    setPruningDeprecated(true);
    setCloudNotice(null);
    setCloudError(null);
    try {
      const res = await client.pruneDeprecatedCloudModels();
      setConfirmPrune(false);
      setCloudNotice(`Pruned ${res.pruned_count} deprecated cloud model(s).`);
      await handleCloudMutation();
    } catch (err) {
      setCloudError(err instanceof Error ? err.message : String(err));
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
    setCloudNotice(null);
    setCloudError(null);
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
    setCloudNotice(null);
    setCloudError(null);
    const parsedUsd = Number.parseFloat(dailyUsdDraft);
    const parsedTokens = Number.parseInt(dailyTokenDraft, 10);
    if (!Number.isFinite(parsedUsd) || parsedUsd < 0) {
      setCloudError("Daily USD cap must be 0 or greater.");
      return;
    }
    if (!Number.isFinite(parsedTokens) || parsedTokens < 0) {
      setCloudError("Daily token cap must be 0 or greater.");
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
      setCloudNotice("Saved Paid Pool budget & spillover settings.");
      await loadCloud(usageDays);
      onCloudChanged?.();
    } catch (err) {
      setCloudError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingBudgets(false);
    }
  };

  const handleCreateProvider = async (event: FormEvent) => {
    event.preventDefault();
    const submittedKey = apiKeyDraft.trim();
    setApiKeyDraft("");
    setCloudNotice(null);
    setCloudError(null);

    if (!submittedKey) {
      setCloudError("API key is required.");
      return;
    }
    const parsedRpm = Number.parseInt(rpmLimitDraft, 10);
    if (rpmEnabledDraft && (!Number.isFinite(parsedRpm) || parsedRpm < 1)) {
      setCloudError("RPM limit must be at least 1.");
      return;
    }
    let parsedRpd: number | undefined;
    if (rpdEnabledDraft) {
      const val = Number.parseInt(rpdLimitDraft, 10);
      if (!Number.isFinite(val) || val < 1) {
        setCloudError("RPD limit must be at least 1 when RPD limiting is enabled.");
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
      setCloudNotice(`Connected cloud provider ${created.name} (${created.id}).`);
      await handleCloudMutation();
    } catch (err) {
      setCloudError(err instanceof Error ? err.message : String(err));
    } finally {
      setCreatingProvider(false);
    }
  };

  const handleSetPreferredModel = async (modelName: string) => {
    setSavingPreferred(modelName);
    setLocalNotice(null);
    setLocalError(null);
    try {
      const updated = await client.updateProfile({ preferred_model: modelName });
      setPreferredDraft(updated.preferred_model);
      onProfileUpdated?.(updated);
      setLocalNotice(`Default preferred model updated to ${modelName}.`);
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingPreferred(null);
    }
  };

  const handleWebLlmStatusChange = (next: WebLlmStatusResponse) => {
    setLocalWebLlm(next);
    onWebLlmChanged?.(next);
  };

  const runOrchAction = async (key: string, fn: () => Promise<void>) => {
    setBusyOrchAction(key);
    setOrchNotice(null);
    setOrchError(null);
    try {
      await fn();
    } catch (err) {
      setOrchError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyOrchAction(null);
    }
  };

  const handleExecutionModeChange = (mode: ExecutionMode) =>
    runOrchAction("execution_mode", async () => {
      const next = await client.updateOrchestratorSettings({ default_execution_mode: mode });
      setOrchestratorSettings(next);
      onOrchestratorSettingsChangedRef.current?.(next);
      setOrchNotice(`Default execution mode set to ${mode}.`);
    });

  const handleToggleCustomSubagentModels = (enabled: boolean) =>
    runOrchAction("custom_subagent_toggle", async () => {
      const next = await client.updateOrchestratorSettings({
        custom_subagent_models_enabled: enabled,
      });
      setOrchestratorSettings(next);
      onOrchestratorSettingsChangedRef.current?.(next);
      setOrchNotice(
        enabled
          ? "Custom sub-agent model pool enabled."
          : "Switched sub-agent selection to Smart Auto.",
      );
    });

  const handleToggleSubagentPoolModel = (modelId: string) => {
    if (!orchestratorSettings) {
      return;
    }
    const exists = orchestratorSettings.subagent_model_pool.includes(modelId);
    const nextPool = exists
      ? orchestratorSettings.subagent_model_pool.filter((m) => m !== modelId)
      : [...orchestratorSettings.subagent_model_pool, modelId];
    void runOrchAction(`pool:${modelId}`, async () => {
      const next = await client.updateOrchestratorSettings({
        subagent_model_pool: nextPool,
      });
      setOrchestratorSettings(next);
      onOrchestratorSettingsChangedRef.current?.(next);
    });
  };

  const localModels = useMemo(() => models.filter((m) => !m.is_cloud), [models]);

  const subagentModelOptions = useMemo(() => {
    const options: Array<{ id: string; label: string; group: string }> = [];
    for (const m of models) {
      if (m.hidden_in_selector || m.deprecated) {
        continue;
      }
      options.push({
        id: m.name,
        label: formatModelLabel(m),
        group: m.is_cloud ? (m.pool === "paid" ? "Cloud Paid" : "Cloud Free") : "Local",
      });
    }
    options.push({ id: "@web_llm", label: "@web_llm (Browser Fallback)", group: "Web-LLM" });
    return options;
  }, [models]);

  const providers = overview?.providers ?? [];
  const cloudModels = overview?.models ?? [];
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

  const enabledModelsCount = cloudModels.filter((m) => m.enabled).length;
  const healthyCount = cloudModels.filter((m) => m.health_status === "healthy").length;
  const unusableCount = cloudModels.filter((m) => m.health_status === "unusable").length;
  const degradedCount = cloudModels.filter(
    (m) => m.health_status === "rate_limited" || m.health_status === "cooling_down",
  ).length;
  const deprecatedCount = cloudModels.filter((m) => Boolean(m.deprecated)).length;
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

  const tabs: Array<SettingsTabItem<ModelsSettingsTab>> = [
    { id: "cloud", label: "Cloud APIs", count: providers.length > 0 ? providers.length : undefined },
    { id: "local", label: "Local Models", count: localModels.length > 0 ? localModels.length : undefined },
    { id: "web_llm", label: "@web_llm" },
    { id: "orchestrator", label: "Orchestrator" },
  ];

  const headerActions =
    activeTab === "cloud" ? (
      <>
        <button
          type="button"
          className="btn-ghost"
          onClick={() => void loadCloud(usageDays)}
          disabled={loadingCloud}
        >
          {loadingCloud ? "Refreshing..." : "Refresh"}
        </button>
        <button type="button" className="btn-primary" onClick={handleOpenAddForm}>
          {addFormOpen ? "Close Form" : "+ Add Cloud Provider"}
        </button>
      </>
    ) : activeTab === "local" ? (
      <button
        type="button"
        className="btn-ghost"
        onClick={() => onRefreshHealth?.()}
      >
        Refresh Local
      </button>
    ) : activeTab === "orchestrator" ? (
      <button
        type="button"
        className="btn-ghost"
        onClick={() => void loadOrchestrator()}
        disabled={loadingOrch}
      >
        {loadingOrch ? "Refreshing..." : "Refresh"}
      </button>
    ) : undefined;

  return (
    <SettingsLayout
      title="Models & Providers"
      subtitle="Manage local llama-swap profiles, cloud API keys, @web_llm fallback, and sub-agent models."
      actions={headerActions}
      tabs={tabs}
      activeTab={activeTab}
      onTabChange={setActiveTab}
      tabsAriaLabel="Models sections"
    >
      {/* ===================== CLOUD APIs TAB ===================== */}
      {activeTab === "cloud" && (
        <>
          {cloudNotice && <SettingsBanner tone="ok">{cloudNotice}</SettingsBanner>}
          {cloudError && <SettingsBanner tone="err">{cloudError}</SettingsBanner>}

          <SettingsGroup
            title="Cloud Overview & Paid Pool Budgets"
            description="Free Pool models run first; Paid Pool calls enforce hard daily USD and token caps."
            ariaLabel="Cloud Overview and Paid Pool Budgets"
            actions={
              overview && !overview.paid_within_budget ? (
                <span className="pill pill-err">Paid Budget Cap Reached</span>
              ) : undefined
            }
          >
            <div className="overview-strip">
              <span className="pill pill-mcp">Providers: {providers.length}</span>
              <span className="pill pill-neutral">
                Enabled Models: {enabledModelsCount} / {cloudModels.length}
              </span>
              <span className="pill pill-ok">Healthy: {healthyCount}</span>
              <span className={`pill ${unusableCount > 0 ? "pill-err" : "pill-neutral"}`}>
                Unusable: {unusableCount}
              </span>
              {degradedCount > 0 && (
                <span className="pill pill-amber">Cooling/Limited: {degradedCount}</span>
              )}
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
                  disabled={savingSyncSettings || loadingCloud}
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

            <div className="settings-metrics-grid">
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

            <details className="settings-disclosure">
              <summary className="settings-disclosure-summary">
                <span>Paid Pool Budget Caps &amp; Spillover</span>
                <span className="settings-row-desc">
                  Cap: {formatUsd(budgets.daily_usd_cap)}/day ·{" "}
                  {budgets.daily_token_cap.toLocaleString()} tok/day
                  {autoSpilloverDraft ? " · Auto-spillover ON" : " · Free Pool first"}
                </span>
              </summary>
              <div className="settings-disclosure-body">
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
                          Automatically spill over to Paid Pool when all Free Pool models are
                          rate-limited or unusable
                        </span>
                      </span>
                    </label>

                    <button type="submit" className="btn-primary" disabled={savingBudgets}>
                      {savingBudgets ? "Saving..." : "Save Budgets"}
                    </button>
                  </div>
                </form>
              </div>
            </details>
          </SettingsGroup>

          {addFormOpen && (
            <SettingsGroup title="Connect Cloud Provider" ariaLabel="Add Cloud Provider">
              <form
                className="custom-mcp-form"
                aria-label="Add Cloud Provider Form"
                onSubmit={(e) => void handleCreateProvider(e)}
              >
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
            </SettingsGroup>
          )}

          <section className="settings-stack" aria-label="Connected Cloud Providers">
            {loadingCloud && !overview ? (
              <SettingsGroup title="Connected Providers">
                <p className="settings-empty-note">Loading cloud providers...</p>
              </SettingsGroup>
            ) : providers.length === 0 ? (
              <SettingsGroup title="Connected Providers">
                <p className="settings-empty-note">
                  No cloud providers connected yet. Click <strong>+ Add Cloud Provider</strong> above
                  to configure NVIDIA NIM, OpenRouter, Google Gemini, OpenAI, Groq, DeepSeek, or
                  Anthropic.
                </p>
              </SettingsGroup>
            ) : (
              providers.map((provider) => (
                <CloudProviderCard
                  key={provider.id}
                  client={client}
                  provider={provider}
                  models={cloudModels.filter((m) => m.provider_id === provider.id)}
                  defaultPool={presetPoolMap.get(provider.preset) ?? "free"}
                  onChanged={handleCloudMutation}
                />
              ))
            )}
          </section>

          <SettingsGroup
            title="Web-LLM Browser Fallback"
            description="Web-LLM Browser Fallback & domain controls have moved to Browser."
            ariaLabel="Web-LLM Browser Fallback Moved"
            actions={
              onOpenBrowser ? (
                <button type="button" className="btn-ghost btn-xs" onClick={onOpenBrowser}>
                  Open Browser Settings
                </button>
              ) : undefined
            }
          >
            <div className="settings-row">
              <div className="settings-row-info">
                <span className="settings-row-desc">
                  Manage provider toggles, sign-in windows, and idle auto-close in the{" "}
                  <strong>@web_llm</strong> tab above, or configure domain governance in{" "}
                  <strong>Browser</strong>.
                </span>
              </div>
              <div className="settings-row-control">
                <button
                  type="button"
                  className="btn-primary btn-xs"
                  onClick={() => setActiveTab("web_llm")}
                >
                  Open @web_llm Tab
                </button>
              </div>
            </div>
          </SettingsGroup>

          <details className="settings-disclosure">
            <summary className="settings-disclosure-summary">
              <span>Recent Cloud Usage &amp; Cost Log</span>
              <span className="settings-row-desc">
                {entries.length} request(s) in last {usageDays} day(s)
              </span>
            </summary>
            <div className="settings-disclosure-body">
              <div className="settings-group-header">
                <span className="settings-group-desc">
                  Audited outbound requests across direct chat, <code>cloud.consult</code>, and
                  probes.
                </span>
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
                          <td className="mono-cell">
                            {formatCostDetailed(entry.estimated_cost_usd)}
                          </td>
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
            </div>
          </details>
        </>
      )}

      {/* ===================== LOCAL MODELS TAB ===================== */}
      {activeTab === "local" && (
        <>
          {localNotice && <SettingsBanner tone="ok">{localNotice}</SettingsBanner>}
          {localError && <SettingsBanner tone="err">{localError}</SettingsBanner>}

          <SettingsGroup
            title="Local Inference Router (llama-swap)"
            description="Loopback-only inference endpoint with zero silent cloud fallback."
            actions={
              <span className={`pill ${health?.llm_reachable ? "pill-ok" : "pill-warn"}`}>
                {health?.llm_reachable ? "Router Online" : "Router Unreachable"}
              </span>
            }
          >
            <div className="settings-kv-grid">
              <div className="settings-kv-card">
                <span className="muted-note">Router URL</span>
                <code className="tool-name">
                  {health?.llm_base_url ?? "http://127.0.0.1:8080/v1"}
                </code>
              </div>
              <div className="settings-kv-card">
                <span className="muted-note">Memory Budget</span>
                <span>~10–12 GiB active · on-demand unload</span>
              </div>
            </div>
          </SettingsGroup>

          <SettingsGroup
            title="Configured Local Profiles"
            description="Select your preferred default model for new conversations."
          >
            {localModels.length === 0 ? (
              <p className="settings-empty-note">No local model profiles reported by daemon.</p>
            ) : (
              <div className="settings-local-model-list">
                {localModels.map((model) => {
                  const isPreferred = preferredDraft === model.name;
                  const canSetDefault = Boolean(!model.hidden_in_selector && !isPreferred);
                  return (
                    <div
                      key={model.name}
                      className={`settings-local-model-row ${isPreferred ? "is-preferred" : ""}`}
                    >
                      <div className="settings-local-model-main">
                        <div className="settings-local-model-title">
                          <span>{formatModelLabel(model)}</span>
                          <code className="tool-name">{model.name}</code>
                          {isPreferred && <span className="pill pill-mcp">Default</span>}
                          {model.hidden_in_selector && (
                            <span className="pill pill-neutral">Alias</span>
                          )}
                        </div>
                        <div className="settings-chip-row">
                          {model.parameter_size && (
                            <span className="pill pill-neutral">{model.parameter_size}</span>
                          )}
                          {model.context_window && (
                            <span className="pill pill-neutral">
                              {Math.round(model.context_window / 1024)}K ctx
                            </span>
                          )}
                          {model.supports_tools && <span className="pill pill-ok">Tools</span>}
                          {(model.thinking_mode === "effort" ||
                            model.supports_reasoning_effort) && (
                            <span className="pill pill-mcp">Thinking (Low / Med / High)</span>
                          )}
                          {model.thinking_mode === "toggle" && (
                            <span className="pill pill-mcp">Thinking (Off / On)</span>
                          )}
                          {model.supports_vision && <span className="pill pill-amber">Vision</span>}
                        </div>
                      </div>
                      <div>
                        {isPreferred ? (
                          <span className="settings-badge accent">Active Default</span>
                        ) : canSetDefault ? (
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            disabled={savingPreferred !== null}
                            onClick={() => void handleSetPreferredModel(model.name)}
                          >
                            {savingPreferred === model.name ? "Saving..." : "Set Default"}
                          </button>
                        ) : null}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </SettingsGroup>
        </>
      )}

      {/* ===================== @WEB_LLM TAB ===================== */}
      {activeTab === "web_llm" && (
        <>
          <WebLlmSection
            client={client}
            status={localWebLlm}
            loading={loadingWebLlm}
            onStatusChange={handleWebLlmStatusChange}
          />
          {onOpenBrowser && (
            <SettingsGroup
              title="Browser Profiles & Domain Governance"
              description="Configure domain allow/blocklists, isolated profiles, and sensitive-action guardrails."
              actions={
                <button type="button" className="btn-ghost btn-xs" onClick={onOpenBrowser}>
                  Open Browser Settings
                </button>
              }
            >
              <p className="settings-empty-note">
                Domain governance applies across both navigation and redirects for{" "}
                <code>@web_llm</code> and the browser sub-agent.
              </p>
            </SettingsGroup>
          )}
        </>
      )}

      {/* ===================== ORCHESTRATOR TAB ===================== */}
      {activeTab === "orchestrator" && (
        <>
          {orchNotice && <SettingsBanner tone="ok">{orchNotice}</SettingsBanner>}
          {orchError && <SettingsBanner tone="err">{orchError}</SettingsBanner>}

          <SettingsGroup
            title="Orchestrator & Sub-Agent Models"
            description={
              <>
                Shared defaults for the Web UI and connected local clients (backed by{" "}
                <code>/orchestrator/settings</code>).
              </>
            }
          >
            <div className="settings-rows-list">
              <SettingsRow
                label="Default Execution Mode"
                htmlFor="models-default-execution-mode"
                description="Choose whether new chats start in Individual mode or multi-step Orchestrator mode."
              >
                <select
                  id="models-default-execution-mode"
                  name="models_default_execution_mode"
                  className="select-input"
                  value={orchestratorSettings?.default_execution_mode ?? "individual"}
                  disabled={Boolean(busyOrchAction) || !orchestratorSettings}
                  onChange={(e) => void handleExecutionModeChange(e.target.value as ExecutionMode)}
                >
                  <option value="individual">Individual</option>
                  <option value="orchestrator">Orchestrator</option>
                </select>
              </SettingsRow>

              <SettingsRow
                label="Custom Sub-Agent Models"
                htmlFor="models-custom-subagent-models"
                description="Turn off to let Smart Auto pick the best available model per sub-task."
              >
                <input
                  id="models-custom-subagent-models"
                  name="models_custom_subagent_models"
                  type="checkbox"
                  className="settings-switch-input"
                  checked={orchestratorSettings?.custom_subagent_models_enabled ?? false}
                  disabled={Boolean(busyOrchAction) || !orchestratorSettings}
                  onChange={(e) => void handleToggleCustomSubagentModels(e.target.checked)}
                />
              </SettingsRow>
            </div>

            {!orchestratorSettings?.custom_subagent_models_enabled ? (
              <SettingsBanner tone="ok">
                <strong>Smart Auto</strong> — the orchestrator automatically selects the best
                available model per sub-task.
              </SettingsBanner>
            ) : (
              <div
                className="settings-model-pool-grid"
                role="group"
                aria-label="Sub-agent model pool"
              >
                {subagentModelOptions.map((opt) => {
                  const checked = orchestratorSettings.subagent_model_pool.includes(opt.id);
                  const safeId = opt.id.replace(/[^a-zA-Z0-9_-]/g, "_");
                  return (
                    <label
                      key={opt.id}
                      htmlFor={`models-subagent-model-${safeId}`}
                      className={`settings-model-pool-item ${checked ? "selected" : ""}`}
                    >
                      <span className="settings-model-pool-left">
                        <input
                          id={`models-subagent-model-${safeId}`}
                          name={`models_subagent_model_${safeId}`}
                          type="checkbox"
                          className="settings-switch-input"
                          checked={checked}
                          disabled={Boolean(busyOrchAction)}
                          onChange={() => handleToggleSubagentPoolModel(opt.id)}
                        />
                        <span>{opt.label}</span>
                      </span>
                      <span className="pill pill-neutral">{opt.group}</span>
                    </label>
                  );
                })}
              </div>
            )}
          </SettingsGroup>
        </>
      )}
    </SettingsLayout>
  );
}
