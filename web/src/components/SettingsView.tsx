import { useCallback, useEffect, useState, type FormEvent } from "react";

import { DaemonApiClient } from "../lib/api";
import type {
  ModelProfileSummary,
  PromptSectionResponse,
  ReasoningEffort,
  UserProfileResponse,
} from "../types";

interface SettingsViewProps {
  client: DaemonApiClient;
  models: ModelProfileSummary[];
  userProfile: UserProfileResponse | null;
  onProfileUpdated: (profile: UserProfileResponse) => void;
}

export function SettingsView({
  client,
  models,
  userProfile,
  onProfileUpdated,
}: SettingsViewProps) {
  const visibleModels = models.filter((m) => !m.hidden_in_selector);

  const [preferredModel, setPreferredModel] = useState(
    userProfile?.preferred_model ?? "primary",
  );
  const [defaultEffort, setDefaultEffort] = useState<ReasoningEffort>(
    userProfile?.default_reasoning_effort ?? "medium",
  );
  const [memoryEnabled, setMemoryEnabled] = useState(userProfile?.memory_enabled ?? true);
  const [autoEpisodic, setAutoEpisodic] = useState(userProfile?.auto_episodic_summary ?? true);
  const [savingDefaults, setSavingDefaults] = useState(false);
  const [defaultsNotice, setDefaultsNotice] = useState<string | null>(null);
  const [defaultsError, setDefaultsError] = useState<string | null>(null);

  const [sections, setSections] = useState<PromptSectionResponse[]>([]);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [composedPreview, setComposedPreview] = useState("");
  const [securityUnlocked, setSecurityUnlocked] = useState(false);
  const [loadingPrompts, setLoadingPrompts] = useState(false);
  const [savingPrompts, setSavingPrompts] = useState(false);
  const [confirmResetAll, setConfirmResetAll] = useState(false);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [promptNotice, setPromptNotice] = useState<string | null>(null);
  const [promptError, setPromptError] = useState<string | null>(null);

  useEffect(() => {
    if (userProfile) {
      setPreferredModel(userProfile.preferred_model);
      setDefaultEffort(userProfile.default_reasoning_effort);
      setMemoryEnabled(userProfile.memory_enabled);
      setAutoEpisodic(userProfile.auto_episodic_summary);
    }
  }, [userProfile]);

  const applyPromptResponse = (res: {
    sections: PromptSectionResponse[];
    composed_preview: string;
  }) => {
    setSections(res.sections);
    setComposedPreview(res.composed_preview);
    const nextDrafts: Record<string, string> = {};
    for (const s of res.sections) {
      nextDrafts[s.key] = s.content;
    }
    setDrafts(nextDrafts);
  };

  const loadPrompts = useCallback(async () => {
    setLoadingPrompts(true);
    setPromptError(null);
    try {
      const res = await client.getPromptSettings();
      applyPromptResponse(res);
    } catch (err) {
      setPromptError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoadingPrompts(false);
    }
  }, [client]);

  useEffect(() => {
    void loadPrompts();
  }, [loadPrompts]);

  const handleSaveDefaults = async (event: FormEvent) => {
    event.preventDefault();
    setSavingDefaults(true);
    setDefaultsNotice(null);
    setDefaultsError(null);
    try {
      const updated = await client.updateProfile({
        preferred_model: preferredModel,
        default_reasoning_effort: defaultEffort,
        memory_enabled: memoryEnabled,
        auto_episodic_summary: autoEpisodic,
      });
      onProfileUpdated(updated);
      setDefaultsNotice("Assistant & memory defaults saved.");
    } catch (err) {
      setDefaultsError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingDefaults(false);
    }
  };

  const handleSavePrompts = async (event: FormEvent) => {
    event.preventDefault();
    setSavingPrompts(true);
    setPromptNotice(null);
    setPromptError(null);
    try {
      const payload: Record<string, string> = {};
      for (const s of sections) {
        if (s.warn_on_edit && !securityUnlocked) {
          continue;
        }
        payload[s.key] = drafts[s.key] ?? s.content;
      }
      const res = await client.updatePromptSettings(payload);
      applyPromptResponse(res);
      setPromptNotice("System prompt sections saved.");
    } catch (err) {
      setPromptError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingPrompts(false);
    }
  };

  const handleResetSection = async (sectionKey: string) => {
    setPromptNotice(null);
    setPromptError(null);
    try {
      const res = await client.resetPromptSettings(sectionKey);
      applyPromptResponse(res);
      setPromptNotice(`Reset "${sectionKey}" to default.`);
    } catch (err) {
      setPromptError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleResetAll = async () => {
    setPromptNotice(null);
    setPromptError(null);
    try {
      const res = await client.resetPromptSettings(null);
      applyPromptResponse(res);
      setConfirmResetAll(false);
      setSecurityUnlocked(false);
      setPromptNotice("All prompt sections reset to defaults.");
    } catch (err) {
      setPromptError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <main className="page-view">
      <div className="page-header">
        <div>
          <h1 className="page-title">Settings &amp; System Prompts</h1>
          <p className="page-subtitle">
            Configure default model/thinking behavior, memory toggles, and modular system prompt
            sections.
          </p>
        </div>
      </div>

      <section className="panel-card" aria-label="Assistant and Memory Defaults">
        <h2 className="panel-title">Assistant &amp; Memory Defaults</h2>
        <form className="defaults-form" onSubmit={(e) => void handleSaveDefaults(e)}>
          <div className="form-grid-2">
            <div className="form-field">
              <label className="field-label" htmlFor="settings-default-model">
                Default Model
              </label>
              <select
                id="settings-default-model"
                name="settings_default_model"
                className="select-input"
                value={preferredModel}
                onChange={(e) => setPreferredModel(e.target.value)}
                disabled={savingDefaults}
              >
                {visibleModels.length === 0 ? (
                  <option value={preferredModel}>{preferredModel}</option>
                ) : (
                  visibleModels.map((m) => (
                    <option key={m.name} value={m.name}>
                      {m.short_label || m.display_name || m.name}
                    </option>
                  ))
                )}
              </select>
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="settings-default-reasoning">
                Default Thinking Level
              </label>
              <select
                id="settings-default-reasoning"
                name="settings_default_reasoning"
                className="select-input"
                value={defaultEffort}
                onChange={(e) => setDefaultEffort(e.target.value as ReasoningEffort)}
                disabled={savingDefaults}
              >
                <option value="low">Low</option>
                <option value="medium">Medium</option>
                <option value="high">High</option>
              </select>
            </div>
          </div>

          <div className="checkbox-stack">
            <label className="checkbox-row" htmlFor="settings-memory-enabled">
              <input
                id="settings-memory-enabled"
                name="settings_memory_enabled"
                type="checkbox"
                checked={memoryEnabled}
                onChange={(e) => setMemoryEnabled(e.target.checked)}
                disabled={savingDefaults}
              />
              <span>Enable Persistent Local Memory (core + hybrid turn retrieval)</span>
            </label>

            <label className="checkbox-row" htmlFor="settings-auto-episodic">
              <input
                id="settings-auto-episodic"
                name="settings_auto_episodic"
                type="checkbox"
                checked={autoEpisodic}
                onChange={(e) => setAutoEpisodic(e.target.checked)}
                disabled={savingDefaults}
              />
              <span>Auto-Summarize Sessions (Episodic Memory)</span>
            </label>
          </div>

          <div className="form-actions">
            <button type="submit" className="btn-primary" disabled={savingDefaults}>
              {savingDefaults ? "Saving..." : "Save Defaults"}
            </button>
          </div>
        </form>
        {defaultsNotice && (
          <div className="status-banner status-ok" role="status">
            {defaultsNotice}
          </div>
        )}
        {defaultsError && (
          <div className="status-banner status-err" role="alert">
            {defaultsError}
          </div>
        )}
      </section>

      <section className="panel-card" aria-label="Modular System Prompt Editor">
        <div className="panel-header-row">
          <h2 className="panel-title">Modular System Prompt</h2>
          <div className="form-actions">
            <button
              type="button"
              className="btn-ghost btn-xs"
              aria-expanded={previewOpen}
              onClick={() => setPreviewOpen((prev) => !prev)}
            >
              {previewOpen ? "Hide Composed Preview" : "Preview Composed System Prompt"}
            </button>
            {confirmResetAll ? (
              <>
                <button
                  type="button"
                  className="btn-deny btn-xs"
                  onClick={() => void handleResetAll()}
                >
                  Confirm Reset All
                </button>
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  onClick={() => setConfirmResetAll(false)}
                >
                  Cancel
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => setConfirmResetAll(true)}
              >
                Reset All Prompts
              </button>
            )}
          </div>
        </div>

        {previewOpen && (
          <div className="composed-preview-box">
            <div className="field-label">Composed Static System Prompt</div>
            <pre className="mono-preview">{composedPreview}</pre>
          </div>
        )}

        {loadingPrompts ? (
          <p className="muted-note">Loading prompt sections...</p>
        ) : (
          <form className="prompt-sections-form" onSubmit={(e) => void handleSavePrompts(e)}>
            {sections.map((section) => {
              const currentDraft = drafts[section.key] ?? section.content;
              const isSecurityLocked = section.warn_on_edit && !securityUnlocked;

              return (
                <div key={section.key} className="prompt-section-card">
                  <div className="prompt-section-header">
                    <div>
                      <div className="prompt-section-title-row">
                        <label
                          className="prompt-section-title"
                          htmlFor={`prompt-section-${section.key}`}
                        >
                          {section.title}
                        </label>
                        {section.is_customized && (
                          <span className="pill pill-amber">Customized</span>
                        )}
                      </div>
                      <p className="prompt-section-desc">{section.description}</p>
                    </div>
                    <div className="prompt-section-actions">
                      <span className="char-counter">{currentDraft.length} chars</span>
                      {section.warn_on_edit && securityUnlocked && (
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          onClick={() => setSecurityUnlocked(false)}
                        >
                          Re-lock
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        onClick={() => void handleResetSection(section.key)}
                      >
                        Reset
                      </button>
                    </div>
                  </div>

                  {section.warn_on_edit && !securityUnlocked && (
                    <div className="security-warning-callout" role="note">
                      <div>
                        <strong>Security Guardrails Locked:</strong> Weakening these instructions
                        can degrade policy tier honesty, dry-run transparency, and DLP discipline.
                      </div>
                      <button
                        type="button"
                        className="btn-deny btn-xs"
                        onClick={() => setSecurityUnlocked(true)}
                      >
                        I understand — Unlock Security Guardrails
                      </button>
                    </div>
                  )}

                  <textarea
                    id={`prompt-section-${section.key}`}
                    name={`prompt_section_${section.key}`}
                    className="composer-input prompt-textarea"
                    rows={4}
                    value={currentDraft}
                    readOnly={isSecurityLocked}
                    disabled={isSecurityLocked || savingPrompts}
                    onChange={(e) =>
                      setDrafts((prev) => ({ ...prev, [section.key]: e.target.value }))
                    }
                  />
                </div>
              );
            })}

            <div className="form-actions">
              <button type="submit" className="btn-primary" disabled={savingPrompts}>
                {savingPrompts ? "Saving..." : "Save Prompt Changes"}
              </button>
            </div>
          </form>
        )}

        {promptNotice && (
          <div className="status-banner status-ok" role="status">
            {promptNotice}
          </div>
        )}
        {promptError && (
          <div className="status-banner status-err" role="alert">
            {promptError}
          </div>
        )}
      </section>
    </main>
  );
}
