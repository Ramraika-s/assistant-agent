import { useEffect, useState, type FormEvent } from "react";

import { DaemonApiClient } from "../lib/api";
import type {
  CloudModelResponse,
  CloudPoolKind,
  CloudProviderResponse,
} from "../types";

interface CloudProviderCardProps {
  client: DaemonApiClient;
  provider: CloudProviderResponse;
  models: CloudModelResponse[];
  defaultPool: CloudPoolKind;
  onChanged: () => Promise<void>;
}

function getHealthBadge(model: CloudModelResponse): { label: string; className: string } {
  switch (model.health_status) {
    case "rate_limited":
      return {
        label:
          model.retry_after_seconds !== null && model.retry_after_seconds > 0
            ? `Rate Limited (${model.retry_after_seconds}s)`
            : "Rate Limited",
        className: "pill pill-amber",
      };
    case "cooling_down":
      return {
        label:
          model.retry_after_seconds !== null && model.retry_after_seconds > 0
            ? `Cooling Down (${model.retry_after_seconds}s)`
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

function formatAdapterLabel(adapter: CloudProviderResponse["adapter"]): string {
  return adapter === "anthropic" ? "Anthropic Messages" : "OpenAI-Compatible";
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

      <div className="cloud-models-section">
        <div className="panel-header-row">
          <div className="connector-title-line">
            <strong className="cloud-models-heading">Models ({models.length})</strong>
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
            No models registered for this provider yet. Click <strong>+ Add Model</strong> to add
            an upstream model ID.
          </p>
        ) : (
          <div className="cloud-models-list">
            {models.map((model) => {
              const health = getHealthBadge(model);
              const isModelBusy = busyModelId === model.id;
              const isEditingId = editingModelId === model.id;
              const isConfirmingDelete = confirmDeleteModelId === model.id;
              const isUnhealthy = model.health_status !== "healthy";

              return (
                <div key={model.id} className="cloud-model-row">
                  <div className="cloud-model-top">
                    <div className="connector-title-line">
                      <strong>{model.display_name}</strong>
                      <code className="tool-name">{model.id}</code>
                      <span
                        className={`pill ${model.pool === "paid" ? "pill-mcp" : "pill-ok"}`}
                      >
                        {model.pool === "paid" ? "Paid" : "Free"}
                      </span>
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
            })}
          </div>
        )}
      </div>
    </article>
  );
}
