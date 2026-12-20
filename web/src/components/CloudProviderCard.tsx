import { useEffect, useState, type FormEvent } from "react";

import { DaemonApiClient } from "../lib/api";
import type {
  CloudApiKeySummary,
  CloudModelResponse,
  CloudPoolKind,
  CloudProviderResponse,
} from "../types";

type ModelCapabilityTab = "all" | "text" | "text+vision" | "deprecated";

interface CloudProviderCardProps {
  client: DaemonApiClient;
  provider: CloudProviderResponse;
  models: CloudModelResponse[];
  defaultPool: CloudPoolKind;
  onChanged: () => Promise<void>;
}

function getHealthBadge(item: {
  health_status: string;
  retry_after_seconds: number | null;
}): { label: string; className: string } {
  switch (item.health_status) {
    case "rate_limited":
      return {
        label:
          item.retry_after_seconds !== null && item.retry_after_seconds > 0
            ? `Rate Limited (${item.retry_after_seconds}s)`
            : "Rate Limited",
        className: "pill pill-amber",
      };
    case "cooling_down":
      return {
        label:
          item.retry_after_seconds !== null && item.retry_after_seconds > 0
            ? `Cooling Down (${item.retry_after_seconds}s)`
            : "Cooling Down",
        className: "pill pill-amber",
      };
    case "unusable":
      return { label: "Unusable", className: "pill pill-err" };
    case "healthy":
    default:
      return { label: "Healthy", className: "pill pill-ok" };
  }
}

function getModelCapability(model: CloudModelResponse): "text" | "text+vision" {
  if (model.capability === "text+vision" || model.supports_vision) {
    return "text+vision";
  }
  return "text";
}

function formatAdapterLabel(adapter: CloudProviderResponse["adapter"]): string {
  return adapter === "anthropic" ? "Anthropic Messages" : "OpenAI-Compatible";
}

function defaultCatalogPipeline(provider: CloudProviderResponse): string {
  if (provider.catalog_pipeline && provider.catalog_pipeline.trim()) {
    return provider.catalog_pipeline;
  }
  switch (provider.preset) {
    case "openrouter":
      return "OpenRouter Native API";
    case "gemini":
      return "Gemini Native API + models.dev";
    case "nvidia_nim":
      return "NVIDIA NIM /models + NGC Catalog + models.dev";
    case "groq":
      return "Groq /models + models.dev";
    case "openai":
    case "deepseek":
    case "anthropic":
      return "Manual Registry";
    default:
      return `${provider.name} /models + models.dev`;
  }
}

function formatMetadataSourceLabel(model: CloudModelResponse): string {
  switch (model.metadata_source) {
    case "openrouter_api":
      return "OpenRouter API";
    case "gemini_api":
      return "Gemini API";
    case "ngc_catalog":
      return "NGC Catalog";
    case "models_dev":
      return "models.dev";
    case "heuristic":
      return "Heuristic";
    case "manual":
      return "Manual";
    default:
      return model.source === "discovered" ? "Heuristic" : "Manual";
  }
}

function formatContextWindow(tokens: number): string {
  if (!Number.isFinite(tokens) || tokens <= 0) {
    return "";
  }
  if (tokens % 1024 === 0) {
    const k = tokens / 1024;
    if (k >= 1024 && k % 1024 === 0) {
      return `${k / 1024}M ctx`;
    }
    return `${k}K ctx`;
  }
  if (tokens >= 1_000_000) {
    return `${(tokens / 1_000_000).toFixed(1)}M ctx`;
  }
  return `${Math.round(tokens / 1000)}K ctx`;
}

export function CloudProviderCard({
  client,
  provider,
  models,
  defaultPool,
  onChanged,
}: CloudProviderCardProps) {
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [busyProvider, setBusyProvider] = useState(false);

  const [rpmEnabledDraft, setRpmEnabledDraft] = useState(provider.rpm_limit_enabled);
  const [rpmLimitDraft, setRpmLimitDraft] = useState(String(provider.rpm_limit));
  const [rpdEnabledDraft, setRpdEnabledDraft] = useState(provider.rpd_limit_enabled);
  const [rpdLimitDraft, setRpdLimitDraft] = useState(
    provider.rpd_limit !== null ? String(provider.rpd_limit) : "",
  );

  const [rotateOpen, setRotateOpen] = useState(false);
  const [rotateKeyDraft, setRotateKeyDraft] = useState("");
  const [confirmRemoveProvider, setConfirmRemoveProvider] = useState(false);
  const [syncingProvider, setSyncingProvider] = useState(false);

  // Multi-Key Pool state
  const [addKeyOpen, setAddKeyOpen] = useState(false);
  const [newKeyLabel, setNewKeyLabel] = useState("");
  const [newKeySecret, setNewKeySecret] = useState("");
  const [newKeyRpmEnabled, setNewKeyRpmEnabled] = useState(provider.rpm_limit_enabled);
  const [newKeyRpmLimit, setNewKeyRpmLimit] = useState(String(provider.rpm_limit));
  const [newKeyRpdEnabled, setNewKeyRpdEnabled] = useState(provider.rpd_limit_enabled);
  const [newKeyRpdLimit, setNewKeyRpdLimit] = useState(
    provider.rpd_limit !== null ? String(provider.rpd_limit) : "",
  );
  const [addingKey, setAddingKey] = useState(false);

  const [busyKeyId, setBusyKeyId] = useState<string | null>(null);
  const [editingKeyId, setEditingKeyId] = useState<string | null>(null);
  const [editKeyLabel, setEditKeyLabel] = useState("");
  const [editKeySecret, setEditKeySecret] = useState("");
  const [editKeyRpmEnabled, setEditKeyRpmEnabled] = useState(true);
  const [editKeyRpmLimit, setEditKeyRpmLimit] = useState("40");
  const [editKeyRpdEnabled, setEditKeyRpdEnabled] = useState(false);
  const [editKeyRpdLimit, setEditKeyRpdLimit] = useState("");
  const [confirmDeleteKeyId, setConfirmDeleteKeyId] = useState<string | null>(null);

  const [capabilityTab, setCapabilityTab] = useState<ModelCapabilityTab>("all");
  const [modelSearch, setModelSearch] = useState("");

  const [addModelOpen, setAddModelOpen] = useState(false);
  const [newModelId, setNewModelId] = useState("");
  const [newDisplayName, setNewDisplayName] = useState("");
  const [newPool, setNewPool] = useState<CloudPoolKind>(defaultPool);
  const [newPriority, setNewPriority] = useState("100");
  const [newContextWindow, setNewContextWindow] = useState("128000");
  const [newInputCost, setNewInputCost] = useState("0");
  const [newOutputCost, setNewOutputCost] = useState("0");
  const [newAllowChat, setNewAllowChat] = useState(true);
  const [newAllowConsult, setNewAllowConsult] = useState(true);
  const [newSupportsTools, setNewSupportsTools] = useState(true);
  const [newSupportsVision, setNewSupportsVision] = useState(false);
  const [addingModel, setAddingModel] = useState(false);

  const [busyModelId, setBusyModelId] = useState<string | null>(null);
  const [editingModelId, setEditingModelId] = useState<string | null>(null);
  const [editModelIdDraft, setEditModelIdDraft] = useState("");
  const [editingScoreModelId, setEditingScoreModelId] = useState<string | null>(null);
  const [editPriorityDraft, setEditPriorityDraft] = useState("100");
  const [editQualityDraft, setEditQualityDraft] = useState("50");
  const [confirmDeleteModelId, setConfirmDeleteModelId] = useState<string | null>(null);
  const [testToast, setTestToast] = useState<{
    ok: boolean;
    message: string;
  } | null>(null);

  useEffect(() => {
    setRpmEnabledDraft(provider.rpm_limit_enabled);
    setRpmLimitDraft(String(provider.rpm_limit));
    setRpdEnabledDraft(provider.rpd_limit_enabled);
    setRpdLimitDraft(provider.rpd_limit !== null ? String(provider.rpd_limit) : "");
  }, [
    provider.rpm_limit_enabled,
    provider.rpm_limit,
    provider.rpd_limit_enabled,
    provider.rpd_limit,
  ]);

  const handleToggleProviderEnabled = async () => {
    setBusyProvider(true);
    setNotice(null);
    setErrorMsg(null);
    try {
      const updated = await client.updateCloudProvider(provider.id, {
        enabled: !provider.enabled,
      });
      setNotice(`${updated.name} ${updated.enabled ? "enabled" : "disabled"}.`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyProvider(false);
    }
  };

  const handleTogglePiiRedaction = async () => {
    setBusyProvider(true);
    setNotice(null);
    setErrorMsg(null);
    try {
      const updated = await client.updateCloudProvider(provider.id, {
        redact_pii: !provider.redact_pii,
      });
      setNotice(
        `PII redaction ${updated.redact_pii ? "enabled" : "disabled"} for ${updated.name}.`,
      );
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyProvider(false);
    }
  };

  const handleToggleRpmEnabled = async (nextChecked: boolean) => {
    setRpmEnabledDraft(nextChecked);
    const parsedRpm = Number.parseInt(rpmLimitDraft, 10);
    if (nextChecked && (!Number.isFinite(parsedRpm) || parsedRpm < 1)) {
      setErrorMsg("Enter a valid RPM limit (>= 1).");
      return;
    }
    setBusyProvider(true);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.updateCloudProvider(provider.id, {
        rpm_limit_enabled: nextChecked,
        ...(Number.isFinite(parsedRpm) && parsedRpm >= 1 ? { rpm_limit: parsedRpm } : {}),
      });
      setNotice(`RPM limit ${nextChecked ? "enabled" : "disabled"} for ${provider.name}.`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyProvider(false);
    }
  };

  const handleToggleRpdEnabled = async (nextChecked: boolean) => {
    setRpdEnabledDraft(nextChecked);
    const fallbackRpd = rpdLimitDraft.trim() || "1000";
    if (nextChecked && !rpdLimitDraft.trim()) {
      setRpdLimitDraft(fallbackRpd);
    }
    const parsedRpd = Number.parseInt(fallbackRpd, 10);
    if (nextChecked && (!Number.isFinite(parsedRpd) || parsedRpd < 1)) {
      setErrorMsg("Enter a valid RPD limit (>= 1).");
      return;
    }
    setBusyProvider(true);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.updateCloudProvider(provider.id, {
        rpd_limit_enabled: nextChecked,
        ...(nextChecked ? { rpd_limit: parsedRpd } : {}),
      });
      setNotice(`RPD limit ${nextChecked ? "enabled" : "disabled"} for ${provider.name}.`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyProvider(false);
    }
  };

  const handleSaveLimits = async (event: FormEvent) => {
    event.preventDefault();
    setNotice(null);
    setErrorMsg(null);

    const parsedRpm = Number.parseInt(rpmLimitDraft, 10);
    if (!Number.isFinite(parsedRpm) || parsedRpm < 1) {
      setErrorMsg("RPM limit must be at least 1.");
      return;
    }

    const trimmedRpd = rpdLimitDraft.trim();
    let parsedRpd: number | undefined;
    if (rpdEnabledDraft || trimmedRpd) {
      const val = Number.parseInt(trimmedRpd, 10);
      if (!Number.isFinite(val) || val < 1) {
        setErrorMsg("RPD limit must be at least 1 when enabled.");
        return;
      }
      parsedRpd = val;
    }

    setBusyProvider(true);
    try {
      await client.updateCloudProvider(provider.id, {
        rpm_limit_enabled: rpmEnabledDraft,
        rpm_limit: parsedRpm,
        rpd_limit_enabled: rpdEnabledDraft,
        ...(parsedRpd !== undefined
          ? { rpd_limit: parsedRpd }
          : { clear_rpd_limit: !rpdEnabledDraft }),
      });
      setNotice(`Updated rate limits for ${provider.name}.`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyProvider(false);
    }
  };

  const handleRotateKey = async (event: FormEvent) => {
    event.preventDefault();
    const submittedKey = rotateKeyDraft.trim();
    setRotateKeyDraft("");
    setNotice(null);
    setErrorMsg(null);
    if (!submittedKey) {
      setErrorMsg("Enter a replacement API key.");
      return;
    }
    setBusyProvider(true);
    try {
      await client.updateCloudProvider(provider.id, { api_key: submittedKey });
      setRotateOpen(false);
      setNotice(`Rotated API key for ${provider.name}.`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyProvider(false);
    }
  };

  const handleDeleteProvider = async () => {
    setBusyProvider(true);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.deleteCloudProvider(provider.id);
      setConfirmRemoveProvider(false);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyProvider(false);
    }
  };

  const handleSyncProviderModels = async () => {
    setSyncingProvider(true);
    setNotice(null);
    setErrorMsg(null);
    try {
      const res = await client.syncCloudProvider(provider.id);
      if (res.error) {
        setErrorMsg(`Sync failed for ${provider.name}: ${res.error}`);
      } else {
        setNotice(
          `Synced ${provider.name}: +${res.added} added, ${res.updated} updated, ${res.deprecated} deprecated.`,
        );
      }
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSyncingProvider(false);
    }
  };

  const handleAddKey = async (event: FormEvent) => {
    event.preventDefault();
    const submittedSecret = newKeySecret.trim();
    setNewKeySecret("");
    setNotice(null);
    setErrorMsg(null);
    if (!submittedSecret) {
      setErrorMsg("API key is required.");
      return;
    }
    const parsedRpm = Number.parseInt(newKeyRpmLimit, 10);
    if (newKeyRpmEnabled && (!Number.isFinite(parsedRpm) || parsedRpm < 1)) {
      setErrorMsg("Key RPM limit must be at least 1.");
      return;
    }
    let parsedRpd: number | undefined;
    if (newKeyRpdEnabled) {
      const val = Number.parseInt(newKeyRpdLimit, 10);
      if (!Number.isFinite(val) || val < 1) {
        setErrorMsg("Key RPD limit must be at least 1 when RPD limiting is enabled.");
        return;
      }
      parsedRpd = val;
    }

    setAddingKey(true);
    try {
      const created = await client.addCloudProviderKey(provider.id, {
        ...(newKeyLabel.trim() ? { label: newKeyLabel.trim() } : {}),
        api_key: submittedSecret,
        rpm_limit_enabled: newKeyRpmEnabled,
        ...(Number.isFinite(parsedRpm) && parsedRpm >= 1 ? { rpm_limit: parsedRpm } : {}),
        rpd_limit_enabled: newKeyRpdEnabled,
        ...(parsedRpd !== undefined ? { rpd_limit: parsedRpd } : {}),
      });
      setAddKeyOpen(false);
      setNewKeyLabel("");
      setNewKeyRpmEnabled(provider.rpm_limit_enabled);
      setNewKeyRpmLimit(String(provider.rpm_limit));
      setNewKeyRpdEnabled(provider.rpd_limit_enabled);
      setNewKeyRpdLimit(provider.rpd_limit !== null ? String(provider.rpd_limit) : "");
      setNotice(`Added API key "${created.label}" to ${provider.name}.`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setAddingKey(false);
    }
  };

  const handleToggleKeyEnabled = async (keyItem: CloudApiKeySummary) => {
    setBusyKeyId(keyItem.id);
    setNotice(null);
    setErrorMsg(null);
    try {
      const updated = await client.updateCloudProviderKey(provider.id, keyItem.id, {
        enabled: !keyItem.enabled,
      });
      setNotice(
        `API key "${updated.label}" ${updated.enabled ? "enabled" : "disabled"}.`,
      );
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKeyId(null);
    }
  };

  const handleOpenEditKey = (keyItem: CloudApiKeySummary) => {
    setEditKeyLabel(keyItem.label);
    setEditKeySecret("");
    setEditKeyRpmEnabled(keyItem.rpm_limit_enabled);
    setEditKeyRpmLimit(String(keyItem.rpm_limit));
    setEditKeyRpdEnabled(keyItem.rpd_limit_enabled);
    setEditKeyRpdLimit(keyItem.rpd_limit !== null ? String(keyItem.rpd_limit) : "");
    setEditingKeyId(keyItem.id);
  };

  const handleSaveEditKey = async (event: FormEvent, keyItem: CloudApiKeySummary) => {
    event.preventDefault();
    const submittedSecret = editKeySecret.trim();
    setEditKeySecret("");
    setNotice(null);
    setErrorMsg(null);

    const trimmedLabel = editKeyLabel.trim();
    if (!trimmedLabel) {
      setErrorMsg("Key label cannot be empty.");
      return;
    }
    const parsedRpm = Number.parseInt(editKeyRpmLimit, 10);
    if (editKeyRpmEnabled && (!Number.isFinite(parsedRpm) || parsedRpm < 1)) {
      setErrorMsg("Key RPM limit must be at least 1.");
      return;
    }
    const trimmedRpd = editKeyRpdLimit.trim();
    let parsedRpd: number | undefined;
    if (editKeyRpdEnabled || trimmedRpd) {
      const val = Number.parseInt(trimmedRpd, 10);
      if (!Number.isFinite(val) || val < 1) {
        setErrorMsg("Key RPD limit must be at least 1 when enabled.");
        return;
      }
      parsedRpd = val;
    }

    setBusyKeyId(keyItem.id);
    try {
      const updated = await client.updateCloudProviderKey(provider.id, keyItem.id, {
        label: trimmedLabel,
        ...(submittedSecret ? { api_key: submittedSecret } : {}),
        rpm_limit_enabled: editKeyRpmEnabled,
        rpm_limit: Number.isFinite(parsedRpm) && parsedRpm >= 1 ? parsedRpm : keyItem.rpm_limit,
        rpd_limit_enabled: editKeyRpdEnabled,
        ...(parsedRpd !== undefined
          ? { rpd_limit: parsedRpd }
          : { clear_rpd_limit: !editKeyRpdEnabled }),
      });
      setEditingKeyId(null);
      setNotice(`Updated API key "${updated.label}".`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKeyId(null);
    }
  };

  const handleResetKey = async (keyItem: CloudApiKeySummary) => {
    setBusyKeyId(keyItem.id);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.resetCloudProviderKey(provider.id, keyItem.id);
      setNotice(`Reset key "${keyItem.label}" health to Healthy.`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKeyId(null);
    }
  };

  const handleDeleteKey = async (keyItem: CloudApiKeySummary) => {
    setBusyKeyId(keyItem.id);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.deleteCloudProviderKey(provider.id, keyItem.id);
      setConfirmDeleteKeyId(null);
      setNotice(`Deleted API key "${keyItem.label}".`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKeyId(null);
    }
  };

  const handleAddModel = async (event: FormEvent) => {
    event.preventDefault();
    const cleanModelId = newModelId.trim();
    if (!cleanModelId) {
      setErrorMsg("Upstream Model ID is required.");
      return;
    }
    const parsedPriority = Number.parseInt(newPriority, 10);
    const parsedContext = Number.parseInt(newContextWindow, 10);
    const parsedInCost = Number.parseFloat(newInputCost);
    const parsedOutCost = Number.parseFloat(newOutputCost);

    setAddingModel(true);
    setNotice(null);
    setErrorMsg(null);
    try {
      const created = await client.createCloudModel({
        provider_id: provider.id,
        model_id: cleanModelId,
        ...(newDisplayName.trim() ? { display_name: newDisplayName.trim() } : {}),
        pool: newPool,
        priority: Number.isFinite(parsedPriority) ? parsedPriority : 100,
        context_window: Number.isFinite(parsedContext) ? parsedContext : 128000,
        input_cost_per_1m_usd: Number.isFinite(parsedInCost) ? parsedInCost : 0,
        output_cost_per_1m_usd: Number.isFinite(parsedOutCost) ? parsedOutCost : 0,
        allow_in_chat: newAllowChat,
        allow_in_consult: newAllowConsult,
        supports_tools: newSupportsTools,
        supports_vision: newSupportsVision,
      });
      setAddModelOpen(false);
      setNewModelId("");
      setNewDisplayName("");
      setNewPool(defaultPool);
      setNewPriority("100");
      setNewContextWindow("128000");
      setNewInputCost("0");
      setNewOutputCost("0");
      setNotice(`Added model ${created.id} (${created.model_id}).`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setAddingModel(false);
    }
  };

  const handlePatchModel = async (
    modelSlug: string,
    patch: Parameters<DaemonApiClient["updateCloudModel"]>[1],
    successMessage: string,
  ) => {
    setBusyModelId(modelSlug);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.updateCloudModel(modelSlug, patch);
      setNotice(successMessage);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyModelId(null);
    }
  };

  const handleSaveModelId = async (event: FormEvent, modelSlug: string) => {
    event.preventDefault();
    const trimmed = editModelIdDraft.trim();
    if (!trimmed) {
      setErrorMsg("Upstream model_id cannot be empty.");
      return;
    }
    setBusyModelId(modelSlug);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.updateCloudModel(modelSlug, { model_id: trimmed });
      setEditingModelId(null);
      setEditModelIdDraft("");
      setNotice(`Updated upstream model ID for ${modelSlug} to ${trimmed}.`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyModelId(null);
    }
  };

  const handleSaveScoreOverride = async (event: FormEvent, model: CloudModelResponse) => {
    event.preventDefault();
    const parsedPriority = Number.parseInt(editPriorityDraft, 10);
    const parsedQuality = Number.parseInt(editQualityDraft, 10);
    if (!Number.isFinite(parsedPriority) || parsedPriority < 1 || parsedPriority > 999) {
      setErrorMsg("Priority must be an integer between 1 and 999.");
      return;
    }
    if (!Number.isFinite(parsedQuality) || parsedQuality < 1 || parsedQuality > 100) {
      setErrorMsg("Quality score must be an integer between 1 and 100.");
      return;
    }
    setBusyModelId(model.id);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.updateCloudModel(model.id, {
        priority: parsedPriority,
        quality_score: parsedQuality,
      });
      setEditingScoreModelId(null);
      setNotice(`Saved custom P${parsedPriority} / Q${parsedQuality} for ${model.id}.`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyModelId(null);
    }
  };

  const handleResetScoreOverride = async (model: CloudModelResponse) => {
    setBusyModelId(model.id);
    setNotice(null);
    setErrorMsg(null);
    try {
      const updated = await client.updateCloudModel(model.id, { reset_score_override: true });
      setEditingScoreModelId(null);
      setNotice(
        `Reset ${model.id} to Auto (P${updated.priority} / Q${updated.quality_score ?? updated.auto_quality_score ?? 50}).`,
      );
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyModelId(null);
    }
  };

  const handleTestModel = async (modelSlug: string) => {
    setBusyModelId(modelSlug);
    setNotice(null);
    setErrorMsg(null);
    setTestToast(null);
    try {
      const res = await client.testCloudModel(modelSlug);
      setTestToast({
        ok: res.ok,
        message: res.ok
          ? `Test passed for ${modelSlug}${res.status_code ? ` (HTTP ${res.status_code})` : ""} · ${res.latency_ms} ms`
          : `Test failed for ${modelSlug}${res.status_code ? ` (HTTP ${res.status_code})` : ""}: ${res.error ?? "Unknown error"} (${res.latency_ms} ms)`,
      });
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyModelId(null);
    }
  };

  const handleResetModel = async (modelSlug: string) => {
    setBusyModelId(modelSlug);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.resetCloudModel(modelSlug);
      setNotice(`Reset circuit breaker for ${modelSlug} to Healthy.`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyModelId(null);
    }
  };

  const handleDeleteModel = async (modelSlug: string) => {
    setBusyModelId(modelSlug);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.deleteCloudModel(modelSlug);
      setConfirmDeleteModelId(null);
      setNotice(`Deleted model ${modelSlug}.`);
      await onChanged();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyModelId(null);
    }
  };

  return (
    <article
      className="panel-card cloud-provider-card"
      aria-label={`Cloud Provider ${provider.name}`}
    >
      <div className="panel-header-row">
        <div className="connector-card-title">
          <div className="connector-title-line">
            <h3 className="panel-title">{provider.name}</h3>
            <code className="tool-name">{provider.id}</code>
            <span className="pill pill-mcp">{formatAdapterLabel(provider.adapter)}</span>
            <span className="pill pill-neutral" title="Active catalog & metadata enrichment pipeline">
              Catalog: {defaultCatalogPipeline(provider)}
            </span>
            <span className="pill pill-neutral" title="Stored write-only key fingerprint">
              {provider.api_key_masked || "Key Set"}
            </span>
            <span className={`pill ${provider.enabled ? "pill-ok" : "pill-neutral"}`}>
              {provider.enabled ? "Enabled" : "Disabled"}
            </span>
          </div>
          <div className="muted-note">
            Endpoint: <code>{provider.base_url}</code>
          </div>
        </div>

        <div className="connector-actions-row">
          <label className="cloud-inline-toggle" htmlFor={`cloud-provider-enabled-${provider.id}`}>
            <input
              id={`cloud-provider-enabled-${provider.id}`}
              name={`cloud_provider_enabled_${provider.id}`}
              type="checkbox"
              checked={provider.enabled}
              disabled={busyProvider}
              onChange={() => void handleToggleProviderEnabled()}
            />
            <span>Enabled</span>
          </label>

          <button
            type="button"
            className="btn-ghost btn-xs"
            aria-label={`Sync Models ${provider.name}`}
            disabled={busyProvider || syncingProvider}
            onClick={() => void handleSyncProviderModels()}
          >
            {syncingProvider ? "Syncing..." : "Sync Models"}
          </button>

          <button
            type="button"
            className="btn-ghost btn-xs"
            disabled={busyProvider}
            onClick={() => {
              setRotateKeyDraft("");
              setRotateOpen((prev) => !prev);
            }}
          >
            Rotate API Key
          </button>

          {confirmRemoveProvider ? (
            <span className="session-confirm-row">
              <button
                type="button"
                className="btn-deny btn-xs"
                aria-label={`Confirm remove provider ${provider.id}`}
                disabled={busyProvider}
                onClick={() => void handleDeleteProvider()}
              >
                Confirm
              </button>
              <button
                type="button"
                className="btn-ghost btn-xs"
                aria-label={`Cancel remove provider ${provider.id}`}
                disabled={busyProvider}
                onClick={() => setConfirmRemoveProvider(false)}
              >
                Cancel
              </button>
            </span>
          ) : (
            <button
              type="button"
              className="btn-deny btn-xs"
              aria-label={`Remove Provider ${provider.name}`}
              disabled={busyProvider}
              onClick={() => setConfirmRemoveProvider(true)}
            >
              Remove Provider
            </button>
          )}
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
      {testToast && (
        <div
          className={`status-banner ${testToast.ok ? "status-ok" : "status-err"}`}
          role="status"
        >
          {testToast.message}
        </div>
      )}

      {rotateOpen && (
        <form
          className="connector-inline-form"
          aria-label={`Rotate API Key Form ${provider.id}`}
          onSubmit={(e) => void handleRotateKey(e)}
        >
          <div className="custom-mcp-env-inputs">
            <div className="form-field grow">
              <label className="field-label" htmlFor={`cloud-provider-rotate-key-${provider.id}`}>
                New API Key (Write-Only)
              </label>
              <input
                id={`cloud-provider-rotate-key-${provider.id}`}
                name={`cloud_provider_rotate_key_${provider.id}`}
                type="password"
                autoComplete="off"
                className="text-input"
                placeholder="Paste replacement API key"
                value={rotateKeyDraft}
                onChange={(e) => setRotateKeyDraft(e.target.value)}
                disabled={busyProvider}
              />
            </div>
            <button type="submit" className="btn-primary btn-xs" disabled={busyProvider}>
              Save Key
            </button>
            <button
              type="button"
              className="btn-ghost btn-xs"
              disabled={busyProvider}
              onClick={() => {
                setRotateKeyDraft("");
                setRotateOpen(false);
              }}
            >
              Cancel
            </button>
          </div>
        </form>
      )}

      <form
        className="cloud-provider-settings-bar"
        aria-label={`Rate Limits & Privacy for ${provider.name}`}
        onSubmit={(e) => void handleSaveLimits(e)}
      >
        <div className="cloud-limit-group">
          <label
            className="cloud-inline-toggle"
            htmlFor={`cloud-provider-rpm-enabled-${provider.id}`}
          >
            <input
              id={`cloud-provider-rpm-enabled-${provider.id}`}
              name={`cloud_provider_rpm_enabled_${provider.id}`}
              type="checkbox"
              checked={rpmEnabledDraft}
              disabled={busyProvider}
              onChange={(e) => void handleToggleRpmEnabled(e.target.checked)}
            />
            <span>RPM Limit</span>
          </label>
          <label className="sr-only" htmlFor={`cloud-provider-rpm-limit-${provider.id}`}>
            RPM Limit Value for {provider.name}
          </label>
          <input
            id={`cloud-provider-rpm-limit-${provider.id}`}
            name={`cloud_provider_rpm_limit_${provider.id}`}
            type="number"
            min={1}
            max={100000}
            className="text-input cloud-num-input"
            value={rpmLimitDraft}
            onChange={(e) => setRpmLimitDraft(e.target.value)}
            disabled={busyProvider}
          />
          <span className="pill pill-neutral" title="Requests in current 60-second window">
            {provider.rpm_current} /{" "}
            {provider.rpm_limit_effective !== null ? provider.rpm_limit_effective : "∞"} RPM
          </span>
        </div>

        <div className="cloud-limit-group">
          <label
            className="cloud-inline-toggle"
            htmlFor={`cloud-provider-rpd-enabled-${provider.id}`}
          >
            <input
              id={`cloud-provider-rpd-enabled-${provider.id}`}
              name={`cloud_provider_rpd_enabled_${provider.id}`}
              type="checkbox"
              checked={rpdEnabledDraft}
              disabled={busyProvider}
              onChange={(e) => void handleToggleRpdEnabled(e.target.checked)}
            />
            <span>RPD Limit</span>
          </label>
          <label className="sr-only" htmlFor={`cloud-provider-rpd-limit-${provider.id}`}>
            RPD Limit Value for {provider.name}
          </label>
          <input
            id={`cloud-provider-rpd-limit-${provider.id}`}
            name={`cloud_provider_rpd_limit_${provider.id}`}
            type="number"
            min={1}
            max={10000000}
            placeholder="Daily max"
            className="text-input cloud-num-input"
            value={rpdLimitDraft}
            onChange={(e) => setRpdLimitDraft(e.target.value)}
            disabled={busyProvider}
          />
        </div>

        <button type="submit" className="btn-ghost btn-xs" disabled={busyProvider}>
          Save Limits
        </button>

        <label className="cloud-inline-toggle" htmlFor={`cloud-provider-pii-${provider.id}`}>
          <input
            id={`cloud-provider-pii-${provider.id}`}
            name={`cloud_provider_pii_${provider.id}`}
            type="checkbox"
            checked={provider.redact_pii}
            disabled={busyProvider}
            onChange={() => void handleTogglePiiRedaction()}
          />
          <span>PII Redaction</span>
        </label>
      </form>

      <div className="cloud-keys-section">
        <div className="panel-header-row">
          <div className="connector-title-line">
            <strong className="cloud-models-heading">
              API Keys Pool ({(provider.api_keys ?? []).length}{" "}
              {(provider.api_keys ?? []).length === 1 ? "key" : "keys"})
            </strong>
          </div>
          <button
            type="button"
            className="btn-ghost btn-xs"
            disabled={busyProvider || addingKey}
            onClick={() => {
              setNewKeySecret("");
              setAddKeyOpen((prev) => !prev);
            }}
          >
            {addKeyOpen ? "Close Add Key" : "+ Add API Key"}
          </button>
        </div>

        {addKeyOpen && (
          <form
            className="custom-mcp-form"
            aria-label={`Add API Key Form ${provider.id}`}
            onSubmit={(e) => void handleAddKey(e)}
          >
            <div className="form-grid-2">
              <div className="form-field">
                <label className="field-label" htmlFor={`cloud-add-key-label-${provider.id}`}>
                  Key Label (optional)
                </label>
                <input
                  id={`cloud-add-key-label-${provider.id}`}
                  name={`cloud_add_key_label_${provider.id}`}
                  type="text"
                  className="text-input"
                  placeholder="Secondary Key"
                  value={newKeyLabel}
                  onChange={(e) => setNewKeyLabel(e.target.value)}
                  disabled={addingKey}
                />
              </div>

              <div className="form-field">
                <label className="field-label" htmlFor={`cloud-add-key-secret-${provider.id}`}>
                  Pool API Key (Write-Only)
                </label>
                <input
                  id={`cloud-add-key-secret-${provider.id}`}
                  name={`cloud_add_key_secret_${provider.id}`}
                  type="password"
                  autoComplete="off"
                  className="text-input"
                  placeholder="Paste API key"
                  value={newKeySecret}
                  onChange={(e) => setNewKeySecret(e.target.value)}
                  disabled={addingKey}
                />
              </div>
            </div>

            <div className="cloud-provider-settings-bar">
              <div className="cloud-limit-group">
                <label
                  className="cloud-inline-toggle"
                  htmlFor={`cloud-add-key-rpm-enabled-${provider.id}`}
                >
                  <input
                    id={`cloud-add-key-rpm-enabled-${provider.id}`}
                    name={`cloud_add_key_rpm_enabled_${provider.id}`}
                    type="checkbox"
                    checked={newKeyRpmEnabled}
                    onChange={(e) => setNewKeyRpmEnabled(e.target.checked)}
                    disabled={addingKey}
                  />
                  <span>RPM Limit</span>
                </label>
                <label className="sr-only" htmlFor={`cloud-add-key-rpm-limit-${provider.id}`}>
                  New Key RPM Limit for {provider.name}
                </label>
                <input
                  id={`cloud-add-key-rpm-limit-${provider.id}`}
                  name={`cloud_add_key_rpm_limit_${provider.id}`}
                  type="number"
                  min={1}
                  max={100000}
                  className="text-input cloud-num-input"
                  value={newKeyRpmLimit}
                  onChange={(e) => setNewKeyRpmLimit(e.target.value)}
                  disabled={addingKey}
                />
              </div>

              <div className="cloud-limit-group">
                <label
                  className="cloud-inline-toggle"
                  htmlFor={`cloud-add-key-rpd-enabled-${provider.id}`}
                >
                  <input
                    id={`cloud-add-key-rpd-enabled-${provider.id}`}
                    name={`cloud_add_key_rpd_enabled_${provider.id}`}
                    type="checkbox"
                    checked={newKeyRpdEnabled}
                    onChange={(e) => setNewKeyRpdEnabled(e.target.checked)}
                    disabled={addingKey}
                  />
                  <span>RPD Limit</span>
                </label>
                <label className="sr-only" htmlFor={`cloud-add-key-rpd-limit-${provider.id}`}>
                  New Key RPD Limit for {provider.name}
                </label>
                <input
                  id={`cloud-add-key-rpd-limit-${provider.id}`}
                  name={`cloud_add_key_rpd_limit_${provider.id}`}
                  type="number"
                  min={1}
                  max={10000000}
                  placeholder="Optional daily cap"
                  className="text-input cloud-num-input"
                  value={newKeyRpdLimit}
                  onChange={(e) => setNewKeyRpdLimit(e.target.value)}
                  disabled={addingKey}
                />
              </div>
            </div>

            <div className="form-actions">
              <button type="submit" className="btn-primary btn-xs" disabled={addingKey}>
                {addingKey ? "Adding Key..." : "Save Pool Key"}
              </button>
              <button
                type="button"
                className="btn-ghost btn-xs"
                disabled={addingKey}
                onClick={() => {
                  setNewKeySecret("");
                  setAddKeyOpen(false);
                }}
              >
                Cancel
              </button>
            </div>
          </form>
        )}

        {(provider.api_keys ?? []).length === 0 ? (
          <p className="muted-note">
            Using primary key ({provider.api_key_masked || "Key Set"}). Add extra keys to load-balance
            RPM/RPD limits across accounts.
          </p>
        ) : (
          <div className="cloud-keys-list">
            {(provider.api_keys ?? []).map((keyItem) => {
              const keyHealth = getHealthBadge(keyItem);
              const isKeyBusy = busyKeyId === keyItem.id;
              const isEditingKey = editingKeyId === keyItem.id;
              const isConfirmingKeyDelete = confirmDeleteKeyId === keyItem.id;
              const keyUnhealthy = keyItem.health_status !== "healthy";
              const keyRpmCap =
                keyItem.rpm_limit_effective !== null
                  ? keyItem.rpm_limit_effective
                  : keyItem.rpm_limit_enabled
                    ? keyItem.rpm_limit
                    : "∞";

              return (
                <div key={keyItem.id} className="cloud-key-row">
                  <div className="cloud-model-top">
                    <div className="connector-title-line">
                      <strong>{keyItem.label}</strong>
                      <span className="pill pill-neutral" title="Write-only masked preview">
                        {keyItem.api_key_masked || "Key Set"}
                      </span>
                      <span className="pill pill-neutral" title="Key requests in current 60s window">
                        {keyItem.rpm_current} / {keyRpmCap} RPM
                      </span>
                      {keyItem.rpd_limit_enabled && keyItem.rpd_limit !== null && (
                        <span className="pill pill-neutral">RPD: {keyItem.rpd_limit}</span>
                      )}
                      {keyItem.daily_quota_remaining !== null &&
                        keyItem.daily_quota_remaining !== undefined && (
                          <span className="pill pill-mcp">
                            Quota Left: {keyItem.daily_quota_remaining.toLocaleString()}
                          </span>
                        )}
                      <span className={keyHealth.className}>{keyHealth.label}</span>
                    </div>

                    <div className="connector-actions-row">
                      <label
                        className="cloud-inline-toggle"
                        htmlFor={`cloud-key-enabled-${provider.id}-${keyItem.id}`}
                      >
                        <input
                          id={`cloud-key-enabled-${provider.id}-${keyItem.id}`}
                          name={`cloud_key_enabled_${provider.id}_${keyItem.id}`}
                          type="checkbox"
                          checked={keyItem.enabled}
                          disabled={isKeyBusy}
                          onChange={() => void handleToggleKeyEnabled(keyItem)}
                        />
                        <span>Enabled</span>
                      </label>

                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        aria-label={`Edit key ${keyItem.id} for ${provider.id}`}
                        disabled={isKeyBusy}
                        onClick={() =>
                          isEditingKey ? setEditingKeyId(null) : handleOpenEditKey(keyItem)
                        }
                      >
                        {isEditingKey ? "Close Edit" : "Edit / Rotate Key"}
                      </button>

                      {keyUnhealthy && (
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          aria-label={`Reset key ${keyItem.id} for ${provider.id}`}
                          disabled={isKeyBusy}
                          onClick={() => void handleResetKey(keyItem)}
                        >
                          Reset
                        </button>
                      )}

                      {isConfirmingKeyDelete ? (
                        <span className="session-confirm-row">
                          <button
                            type="button"
                            className="btn-deny btn-xs"
                            aria-label={`Confirm delete key ${keyItem.id} for ${provider.id}`}
                            disabled={isKeyBusy}
                            onClick={() => void handleDeleteKey(keyItem)}
                          >
                            Confirm
                          </button>
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            aria-label={`Cancel delete key ${keyItem.id} for ${provider.id}`}
                            disabled={isKeyBusy}
                            onClick={() => setConfirmDeleteKeyId(null)}
                          >
                            Cancel
                          </button>
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="btn-deny btn-xs"
                          aria-label={`Delete key ${keyItem.id} for ${provider.id}`}
                          disabled={isKeyBusy}
                          onClick={() => setConfirmDeleteKeyId(keyItem.id)}
                        >
                          Delete
                        </button>
                      )}
                    </div>
                  </div>

                  {(keyUnhealthy || keyItem.last_error) && (
                    <div
                      className={`status-banner ${
                        keyItem.health_status === "unusable" ? "status-err" : "status-warn"
                      }`}
                      role="status"
                    >
                      {keyItem.last_status_code ? <strong>HTTP {keyItem.last_status_code}: </strong> : null}
                      {keyItem.last_error || `Key marked ${keyItem.health_status}.`}
                    </div>
                  )}

                  {isEditingKey && (
                    <form
                      className="custom-mcp-form"
                      aria-label={`Edit API Key Form ${provider.id} ${keyItem.id}`}
                      onSubmit={(e) => void handleSaveEditKey(e, keyItem)}
                    >
                      <div className="form-grid-2">
                        <div className="form-field">
                          <label
                            className="field-label"
                            htmlFor={`cloud-edit-key-label-${provider.id}-${keyItem.id}`}
                          >
                            Key Label
                          </label>
                          <input
                            id={`cloud-edit-key-label-${provider.id}-${keyItem.id}`}
                            name={`cloud_edit_key_label_${provider.id}_${keyItem.id}`}
                            type="text"
                            className="text-input"
                            value={editKeyLabel}
                            onChange={(e) => setEditKeyLabel(e.target.value)}
                            disabled={isKeyBusy}
                            required
                          />
                        </div>

                        <div className="form-field">
                          <label
                            className="field-label"
                            htmlFor={`cloud-edit-key-secret-${provider.id}-${keyItem.id}`}
                          >
                            Replace Secret Key (optional, Write-Only)
                          </label>
                          <input
                            id={`cloud-edit-key-secret-${provider.id}-${keyItem.id}`}
                            name={`cloud_edit_key_secret_${provider.id}_${keyItem.id}`}
                            type="password"
                            autoComplete="off"
                            className="text-input"
                            placeholder="Leave blank to keep existing key"
                            value={editKeySecret}
                            onChange={(e) => setEditKeySecret(e.target.value)}
                            disabled={isKeyBusy}
                          />
                        </div>
                      </div>

                      <div className="cloud-provider-settings-bar">
                        <div className="cloud-limit-group">
                          <label
                            className="cloud-inline-toggle"
                            htmlFor={`cloud-edit-key-rpm-enabled-${provider.id}-${keyItem.id}`}
                          >
                            <input
                              id={`cloud-edit-key-rpm-enabled-${provider.id}-${keyItem.id}`}
                              name={`cloud_edit_key_rpm_enabled_${provider.id}_${keyItem.id}`}
                              type="checkbox"
                              checked={editKeyRpmEnabled}
                              onChange={(e) => setEditKeyRpmEnabled(e.target.checked)}
                              disabled={isKeyBusy}
                            />
                            <span>RPM Limit</span>
                          </label>
                          <label
                            className="sr-only"
                            htmlFor={`cloud-edit-key-rpm-limit-${provider.id}-${keyItem.id}`}
                          >
                            Edit Key RPM Limit for {keyItem.label}
                          </label>
                          <input
                            id={`cloud-edit-key-rpm-limit-${provider.id}-${keyItem.id}`}
                            name={`cloud_edit_key_rpm_limit_${provider.id}_${keyItem.id}`}
                            type="number"
                            min={1}
                            max={100000}
                            className="text-input cloud-num-input"
                            value={editKeyRpmLimit}
                            onChange={(e) => setEditKeyRpmLimit(e.target.value)}
                            disabled={isKeyBusy}
                          />
                        </div>

                        <div className="cloud-limit-group">
                          <label
                            className="cloud-inline-toggle"
                            htmlFor={`cloud-edit-key-rpd-enabled-${provider.id}-${keyItem.id}`}
                          >
                            <input
                              id={`cloud-edit-key-rpd-enabled-${provider.id}-${keyItem.id}`}
                              name={`cloud_edit_key_rpd_enabled_${provider.id}_${keyItem.id}`}
                              type="checkbox"
                              checked={editKeyRpdEnabled}
                              onChange={(e) => setEditKeyRpdEnabled(e.target.checked)}
                              disabled={isKeyBusy}
                            />
                            <span>RPD Limit</span>
                          </label>
                          <label
                            className="sr-only"
                            htmlFor={`cloud-edit-key-rpd-limit-${provider.id}-${keyItem.id}`}
                          >
                            Edit Key RPD Limit for {keyItem.label}
                          </label>
                          <input
                            id={`cloud-edit-key-rpd-limit-${provider.id}-${keyItem.id}`}
                            name={`cloud_edit_key_rpd_limit_${provider.id}_${keyItem.id}`}
                            type="number"
                            min={1}
                            max={10000000}
                            placeholder="Daily max"
                            className="text-input cloud-num-input"
                            value={editKeyRpdLimit}
                            onChange={(e) => setEditKeyRpdLimit(e.target.value)}
                            disabled={isKeyBusy}
                          />
                        </div>
                      </div>

                      <div className="form-actions">
                        <button type="submit" className="btn-primary btn-xs" disabled={isKeyBusy}>
                          Save Key Changes
                        </button>
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          disabled={isKeyBusy}
                          onClick={() => {
                            setEditKeySecret("");
                            setEditingKeyId(null);
                          }}
                        >
                          Cancel
                        </button>
                      </div>
                    </form>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      <div className="cloud-models-section">
        <div className="panel-header-row">
          <div className="connector-title-line">
            <strong className="cloud-models-heading">Models ({models.length})</strong>
            <div className="cloud-capability-tabs" role="tablist" aria-label={`Model capability filter for ${provider.name}`}>
              {(() => {
                const textCount = models.filter(
                  (m) => !m.deprecated && getModelCapability(m) === "text",
                ).length;
                const visionCount = models.filter(
                  (m) => !m.deprecated && getModelCapability(m) === "text+vision",
                ).length;
                const deprecatedCount = models.filter((m) => Boolean(m.deprecated)).length;
                const tabs: Array<{ id: ModelCapabilityTab; label: string }> = [
                  { id: "all", label: `All (${models.length})` },
                  { id: "text", label: `Text (${textCount})` },
                  { id: "text+vision", label: `Text + Vision (${visionCount})` },
                  { id: "deprecated", label: `Deprecated (${deprecatedCount})` },
                ];
                return tabs.map((tab) => (
                  <button
                    key={tab.id}
                    type="button"
                    role="tab"
                    aria-selected={capabilityTab === tab.id}
                    className={`cloud-cap-tab ${capabilityTab === tab.id ? "is-active" : ""}`}
                    onClick={() => setCapabilityTab(tab.id)}
                  >
                    {tab.label}
                  </button>
                ));
              })()}
            </div>
          </div>
          <button
            type="button"
            className="btn-ghost btn-xs"
            disabled={busyProvider || addingModel}
            onClick={() => setAddModelOpen((prev) => !prev)}
          >
            {addModelOpen ? "Close Add Model" : "+ Add Model"}
          </button>
        </div>

        {addModelOpen && (
          <form
            className="custom-mcp-form"
            aria-label={`Add Model Form ${provider.id}`}
            onSubmit={(e) => void handleAddModel(e)}
          >
            <div className="form-grid-2">
              <div className="form-field">
                <label className="field-label" htmlFor={`cloud-add-model-id-${provider.id}`}>
                  Upstream Model ID
                </label>
                <input
                  id={`cloud-add-model-id-${provider.id}`}
                  name={`cloud_add_model_id_${provider.id}`}
                  type="text"
                  className="text-input"
                  placeholder="meta/llama-3.3-70b-instruct"
                  value={newModelId}
                  onChange={(e) => setNewModelId(e.target.value)}
                  disabled={addingModel}
                  required
                />
              </div>

              <div className="form-field">
                <label className="field-label" htmlFor={`cloud-add-model-display-${provider.id}`}>
                  Display Name (optional)
                </label>
                <input
                  id={`cloud-add-model-display-${provider.id}`}
                  name={`cloud_add_model_display_${provider.id}`}
                  type="text"
                  className="text-input"
                  placeholder="Llama 3.3 70B"
                  value={newDisplayName}
                  onChange={(e) => setNewDisplayName(e.target.value)}
                  disabled={addingModel}
                />
              </div>
            </div>

            <div className="cloud-add-model-grid">
              <div className="form-field">
                <label className="field-label" htmlFor={`cloud-add-model-pool-${provider.id}`}>
                  Pool
                </label>
                <select
                  id={`cloud-add-model-pool-${provider.id}`}
                  name={`cloud_add_model_pool_${provider.id}`}
                  className="select-input"
                  value={newPool}
                  onChange={(e) => setNewPool(e.target.value as CloudPoolKind)}
                  disabled={addingModel}
                >
                  <option value="free">Free Pool</option>
                  <option value="paid">Paid Pool</option>
                </select>
              </div>

              <div className="form-field">
                <label
                  className="field-label"
                  htmlFor={`cloud-add-model-priority-${provider.id}`}
                >
                  Priority (lower = first)
                </label>
                <input
                  id={`cloud-add-model-priority-${provider.id}`}
                  name={`cloud_add_model_priority_${provider.id}`}
                  type="number"
                  min={0}
                  max={100000}
                  className="text-input"
                  value={newPriority}
                  onChange={(e) => setNewPriority(e.target.value)}
                  disabled={addingModel}
                />
              </div>

              <div className="form-field">
                <label className="field-label" htmlFor={`cloud-add-model-ctx-${provider.id}`}>
                  Context Window
                </label>
                <input
                  id={`cloud-add-model-ctx-${provider.id}`}
                  name={`cloud_add_model_ctx_${provider.id}`}
                  type="number"
                  min={1024}
                  max={4000000}
                  className="text-input"
                  value={newContextWindow}
                  onChange={(e) => setNewContextWindow(e.target.value)}
                  disabled={addingModel}
                />
              </div>

              <div className="form-field">
                <label
                  className="field-label"
                  htmlFor={`cloud-add-model-in-cost-${provider.id}`}
                >
                  Input $/1M
                </label>
                <input
                  id={`cloud-add-model-in-cost-${provider.id}`}
                  name={`cloud_add_model_in_cost_${provider.id}`}
                  type="number"
                  step="0.01"
                  min={0}
                  className="text-input"
                  value={newInputCost}
                  onChange={(e) => setNewInputCost(e.target.value)}
                  disabled={addingModel}
                />
              </div>

              <div className="form-field">
                <label
                  className="field-label"
                  htmlFor={`cloud-add-model-out-cost-${provider.id}`}
                >
                  Output $/1M
                </label>
                <input
                  id={`cloud-add-model-out-cost-${provider.id}`}
                  name={`cloud_add_model_out_cost_${provider.id}`}
                  type="number"
                  step="0.01"
                  min={0}
                  className="text-input"
                  value={newOutputCost}
                  onChange={(e) => setNewOutputCost(e.target.value)}
                  disabled={addingModel}
                />
              </div>
            </div>

            <div className="service-checkbox-row">
              <label className="cloud-inline-toggle" htmlFor={`cloud-add-model-chat-${provider.id}`}>
                <input
                  id={`cloud-add-model-chat-${provider.id}`}
                  name={`cloud_add_model_chat_${provider.id}`}
                  type="checkbox"
                  checked={newAllowChat}
                  onChange={(e) => setNewAllowChat(e.target.checked)}
                  disabled={addingModel}
                />
                <span>Allow in Chat</span>
              </label>

              <label
                className="cloud-inline-toggle"
                htmlFor={`cloud-add-model-consult-${provider.id}`}
              >
                <input
                  id={`cloud-add-model-consult-${provider.id}`}
                  name={`cloud_add_model_consult_${provider.id}`}
                  type="checkbox"
                  checked={newAllowConsult}
                  onChange={(e) => setNewAllowConsult(e.target.checked)}
                  disabled={addingModel}
                />
                <span>Allow in Consult</span>
              </label>

              <label
                className="cloud-inline-toggle"
                htmlFor={`cloud-add-model-tools-${provider.id}`}
              >
                <input
                  id={`cloud-add-model-tools-${provider.id}`}
                  name={`cloud_add_model_tools_${provider.id}`}
                  type="checkbox"
                  checked={newSupportsTools}
                  onChange={(e) => setNewSupportsTools(e.target.checked)}
                  disabled={addingModel}
                />
                <span>Supports Tools</span>
              </label>

              <label
                className="cloud-inline-toggle"
                htmlFor={`cloud-add-model-vision-${provider.id}`}
              >
                <input
                  id={`cloud-add-model-vision-${provider.id}`}
                  name={`cloud_add_model_vision_${provider.id}`}
                  type="checkbox"
                  checked={newSupportsVision}
                  onChange={(e) => setNewSupportsVision(e.target.checked)}
                  disabled={addingModel}
                />
                <span>Supports Vision</span>
              </label>
            </div>

            <div className="form-actions">
              <button type="submit" className="btn-primary btn-xs" disabled={addingModel}>
                {addingModel ? "Adding..." : "Add Model"}
              </button>
              <button
                type="button"
                className="btn-ghost btn-xs"
                disabled={addingModel}
                onClick={() => setAddModelOpen(false)}
              >
                Cancel
              </button>
            </div>
          </form>
        )}

        {models.length === 0 ? (
          <p className="muted-note">
            No models registered for this provider yet. Click <strong>Sync Models</strong> or{" "}
            <strong>+ Add Model</strong> to add an upstream model ID.
          </p>
        ) : (
          <div className="cloud-models-list">
            <div className="cloud-model-search-row">
              <label
                className="sr-only"
                htmlFor={`cloud-model-search-${provider.id}`}
              >
                Search models for {provider.name}
              </label>
              <input
                id={`cloud-model-search-${provider.id}`}
                name={`cloud_model_search_${provider.id}`}
                type="search"
                className="text-input cloud-model-search-input"
                placeholder={`Filter ${provider.name} models by name or ID...`}
                value={modelSearch}
                onChange={(e) => setModelSearch(e.target.value)}
              />
              {modelSearch.trim() && (
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  onClick={() => setModelSearch("")}
                >
                  Clear Filter
                </button>
              )}
            </div>
            {(() => {
              const query = modelSearch.trim().toLowerCase();
              const filteredModels = models.filter((model) => {
                if (capabilityTab === "deprecated" && !model.deprecated) {
                  return false;
                }
                if (
                  capabilityTab === "text" &&
                  (model.deprecated || getModelCapability(model) !== "text")
                ) {
                  return false;
                }
                if (
                  capabilityTab === "text+vision" &&
                  (model.deprecated || getModelCapability(model) !== "text+vision")
                ) {
                  return false;
                }
                if (!query) {
                  return true;
                }
                return (
                  model.display_name.toLowerCase().includes(query) ||
                  model.id.toLowerCase().includes(query) ||
                  model.model_id.toLowerCase().includes(query)
                );
              });

              if (filteredModels.length === 0) {
                return (
                  <p className="muted-note">
                    {query
                      ? "No models match your search and capability filter."
                      : "No models match this capability filter."}
                  </p>
                );
              }

              return filteredModels.map((model) => {
              const health = getHealthBadge(model);
              const isModelBusy = busyModelId === model.id;
              const isEditingId = editingModelId === model.id;
              const isEditingScore = editingScoreModelId === model.id;
              const isConfirmingDelete = confirmDeleteModelId === model.id;
              const isUnhealthy = model.health_status !== "healthy";
              const cap = getModelCapability(model);
              const baseQuality = model.quality_score ?? 50;
              const effectiveQuality = model.effective_quality_score ?? baseQuality;
              const penalty = model.reliability_penalty ?? 0;
              const sampleCount = model.reliability_sample_count ?? 0;
              const isScoreOverridden = Boolean(
                model.user_overridden_score || model.priority_override,
              );
              const ctxLabel = formatContextWindow(model.context_window);
              const metaSourceLabel = formatMetadataSourceLabel(model);
              const qualityTooltip =
                penalty > 0
                  ? `Rolling 24h reliability penalty (-${penalty} from ${sampleCount} calls); auto-recovers up to base Q${baseQuality} as recent calls succeed.`
                  : sampleCount > 0
                    ? `Base Q${baseQuality} · ${sampleCount} recent 24h calls (no penalty)`
                    : `Base Q${baseQuality} (from ${metaSourceLabel})`;

              return (
                <div
                  key={model.id}
                  className={`cloud-model-row ${model.deprecated ? "is-deprecated" : ""}`}
                >
                  <div className="cloud-model-top">
                    <div className="connector-title-line">
                      <strong>{model.display_name}</strong>
                      <code className="tool-name">{model.id}</code>
                      <span
                        className={`pill ${model.pool === "paid" ? "pill-mcp" : "pill-ok"}`}
                      >
                        {model.pool === "paid" ? "Paid" : "Free"}
                      </span>
                      <span className="pill pill-neutral">
                        {cap === "text+vision" ? "Vision" : "Text"}
                      </span>
                      {ctxLabel && (
                        <span
                          className="pill pill-neutral"
                          title={`Context window: ${model.context_window.toLocaleString()} tokens · Max output: ${model.max_output_tokens.toLocaleString()} tokens`}
                        >
                          {ctxLabel}
                        </span>
                      )}
                      {model.supports_tools && (
                        <span className="pill pill-neutral">Tools</span>
                      )}
                      {model.supports_reasoning && (
                        <span className="pill pill-mcp">Reasoning</span>
                      )}
                      <span
                        className={`pill ${penalty > 0 ? "pill-amber" : "pill-neutral"}`}
                        title={qualityTooltip}
                      >
                        {penalty > 0
                          ? `Q${effectiveQuality} (base ${baseQuality}, -${penalty})`
                          : `Q${effectiveQuality}`}
                      </span>
                      {isScoreOverridden && (
                        <span
                          className="pill pill-mcp"
                          title="Custom P/Q override protected from auto-sync"
                        >
                          Custom
                        </span>
                      )}
                      {model.is_meta_router && (
                        <span className="pill pill-mcp">Meta-Router</span>
                      )}
                      {model.provider_may_log && (
                        <span
                          className="pill pill-amber"
                          title="Free tier provider may log prompts or completions"
                        >
                          Free · Provider May Log
                        </span>
                      )}
                      <span
                        className="pill pill-neutral"
                        title={`Metadata enriched via ${metaSourceLabel}`}
                      >
                        {metaSourceLabel}
                      </span>
                      {model.deprecated && (
                        <span className="pill pill-err">Deprecated</span>
                      )}
                      <span className="pill pill-neutral">P{model.priority}</span>
                      <span className={health.className}>{health.label}</span>
                      {model.pool === "paid" && (
                        <span className="muted-note">
                          ${model.input_cost_per_1m_usd.toFixed(2)} in / $
                          {model.output_cost_per_1m_usd.toFixed(2)} out per 1M
                        </span>
                      )}
                    </div>

                    <div className="connector-actions-row">
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        aria-label={`Test Model ${model.id}`}
                        disabled={isModelBusy}
                        onClick={() => void handleTestModel(model.id)}
                      >
                        {isModelBusy ? "Working..." : "Test Model"}
                      </button>

                      {isUnhealthy && (
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          aria-label={`Reset Status ${model.id}`}
                          disabled={isModelBusy}
                          onClick={() => void handleResetModel(model.id)}
                        >
                          Reset Status
                        </button>
                      )}

                      {isConfirmingDelete ? (
                        <span className="session-confirm-row">
                          <button
                            type="button"
                            className="btn-deny btn-xs"
                            aria-label={`Confirm delete model ${model.id}`}
                            disabled={isModelBusy}
                            onClick={() => void handleDeleteModel(model.id)}
                          >
                            Confirm
                          </button>
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            aria-label={`Cancel delete model ${model.id}`}
                            disabled={isModelBusy}
                            onClick={() => setConfirmDeleteModelId(null)}
                          >
                            Cancel
                          </button>
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="btn-deny btn-xs"
                          aria-label={`Delete model ${model.id}`}
                          disabled={isModelBusy}
                          onClick={() => setConfirmDeleteModelId(model.id)}
                        >
                          Delete
                        </button>
                      )}
                    </div>
                  </div>

                  <div className="cloud-model-mid">
                    <div className="cloud-model-id-line">
                      <span className="muted-note">Upstream ID:</span>
                      {isEditingId ? (
                        <form
                          className="inline-rename-form"
                          onSubmit={(e) => void handleSaveModelId(e, model.id)}
                        >
                          <label className="sr-only" htmlFor={`cloud-model-edit-id-${model.id}`}>
                            Upstream model ID for {model.id}
                          </label>
                          <input
                            id={`cloud-model-edit-id-${model.id}`}
                            name={`cloud_model_edit_id_${model.id}`}
                            type="text"
                            className="text-input inline-rename-input"
                            value={editModelIdDraft}
                            onChange={(e) => setEditModelIdDraft(e.target.value)}
                            disabled={isModelBusy}
                          />
                          <button type="submit" className="btn-primary btn-xs" disabled={isModelBusy}>
                            Save
                          </button>
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            disabled={isModelBusy}
                            onClick={() => {
                              setEditingModelId(null);
                              setEditModelIdDraft("");
                            }}
                          >
                            Cancel
                          </button>
                        </form>
                      ) : (
                        <>
                          <code className="tool-name">{model.model_id}</code>
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            aria-label={`Edit ID for ${model.id}`}
                            disabled={isModelBusy}
                            onClick={() => {
                              setEditingModelId(model.id);
                              setEditModelIdDraft(model.model_id);
                            }}
                          >
                            Edit ID
                          </button>
                        </>
                      )}
                    </div>

                    <div className="service-checkbox-row">
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        aria-label={`Edit P/Q for ${model.id}`}
                        disabled={isModelBusy}
                        onClick={() => {
                          if (isEditingScore) {
                            setEditingScoreModelId(null);
                          } else {
                            setEditingScoreModelId(model.id);
                            setEditPriorityDraft(String(model.priority));
                            setEditQualityDraft(String(baseQuality));
                          }
                        }}
                      >
                        {isEditingScore ? "Close P/Q" : "Edit P/Q"}
                      </button>

                      <label
                        className="cloud-inline-toggle"
                        htmlFor={`cloud-model-enabled-${model.id}`}
                      >
                        <input
                          id={`cloud-model-enabled-${model.id}`}
                          name={`cloud_model_enabled_${model.id}`}
                          type="checkbox"
                          checked={model.enabled}
                          disabled={isModelBusy}
                          onChange={() =>
                            void handlePatchModel(
                              model.id,
                              { enabled: !model.enabled },
                              `${model.id} ${model.enabled ? "disabled" : "enabled"}.`,
                            )
                          }
                        />
                        <span>Enabled</span>
                      </label>

                      <label
                        className="cloud-inline-toggle"
                        htmlFor={`cloud-model-chat-${model.id}`}
                      >
                        <input
                          id={`cloud-model-chat-${model.id}`}
                          name={`cloud_model_chat_${model.id}`}
                          type="checkbox"
                          checked={model.allow_in_chat}
                          disabled={isModelBusy}
                          onChange={() =>
                            void handlePatchModel(
                              model.id,
                              { allow_in_chat: !model.allow_in_chat },
                              `Updated Chat eligibility for ${model.id}.`,
                            )
                          }
                        />
                        <span>Chat</span>
                      </label>

                      <label
                        className="cloud-inline-toggle"
                        htmlFor={`cloud-model-consult-${model.id}`}
                      >
                        <input
                          id={`cloud-model-consult-${model.id}`}
                          name={`cloud_model_consult_${model.id}`}
                          type="checkbox"
                          checked={model.allow_in_consult}
                          disabled={isModelBusy}
                          onChange={() =>
                            void handlePatchModel(
                              model.id,
                              { allow_in_consult: !model.allow_in_consult },
                              `Updated Consult eligibility for ${model.id}.`,
                            )
                          }
                        />
                        <span>Consult</span>
                      </label>
                    </div>
                  </div>

                  {isEditingScore && (
                    <form
                      className="cloud-score-edit-form"
                      aria-label={`Edit P/Q Form ${model.id}`}
                      onSubmit={(e) => void handleSaveScoreOverride(e, model)}
                    >
                      <div className="cloud-limit-group">
                        <label
                          className="field-label"
                          htmlFor={`cloud-model-edit-priority-${model.id}`}
                        >
                          Priority (1–999)
                        </label>
                        <input
                          id={`cloud-model-edit-priority-${model.id}`}
                          name={`cloud_model_edit_priority_${model.id}`}
                          type="number"
                          min={1}
                          max={999}
                          className="text-input cloud-num-input"
                          value={editPriorityDraft}
                          onChange={(e) => setEditPriorityDraft(e.target.value)}
                          disabled={isModelBusy}
                        />
                      </div>

                      <div className="cloud-limit-group">
                        <label
                          className="field-label"
                          htmlFor={`cloud-model-edit-quality-${model.id}`}
                        >
                          Quality (1–100)
                        </label>
                        <input
                          id={`cloud-model-edit-quality-${model.id}`}
                          name={`cloud_model_edit_quality_${model.id}`}
                          type="number"
                          min={1}
                          max={100}
                          className="text-input cloud-num-input"
                          value={editQualityDraft}
                          onChange={(e) => setEditQualityDraft(e.target.value)}
                          disabled={isModelBusy}
                        />
                      </div>

                      <button type="submit" className="btn-primary btn-xs" disabled={isModelBusy}>
                        Save P/Q
                      </button>
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        disabled={isModelBusy}
                        onClick={() => setEditingScoreModelId(null)}
                      >
                        Cancel
                      </button>
                      {isScoreOverridden && (
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          aria-label={`Reset to Auto for ${model.id}`}
                          disabled={isModelBusy}
                          onClick={() => void handleResetScoreOverride(model)}
                        >
                          Reset to Auto
                        </button>
                      )}
                    </form>
                  )}

                  {isUnhealthy && (
                    <div
                      className={`status-banner ${
                        model.health_status === "unusable" ? "status-err" : "status-warn"
                      }`}
                      role="status"
                    >
                      <strong>
                        {model.last_status_code ? `HTTP ${model.last_status_code}: ` : ""}
                      </strong>
                      {model.last_error ||
                        `Circuit breaker marked this model as ${model.health_status}.`}
                    </div>
                  )}
                </div>
              );
              });
            })()}
          </div>
        )}
      </div>
    </article>
  );
}
