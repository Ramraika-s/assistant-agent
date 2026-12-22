import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { Check, Copy, Eye, Lock, RotateCcw, ShieldAlert, Unlock } from "lucide-react";

import { SettingsLayout } from "../../components/settings/SettingsLayout";
import { SlideDrawer } from "../../components/settings/SlideDrawer";
import { DaemonApiClient } from "../../lib/api";
import type {
  CodingMode,
  PromptFamily,
  PromptGroup,
  PromptPreviewResponse,
  PromptSectionResponse,
  PromptSettingsResponse,
  PromptTier,
} from "../../types";

export interface PromptsSettingsPageProps {
  client: DaemonApiClient;
}

interface NormalizedPromptItem {
  key: string;
  group: PromptGroup;
  title: string;
  description: string;
  warn_on_edit: boolean;
  max_length: number;
  full_content: string;
  compact_content: string;
  default_full: string;
  default_compact: string;
  is_overridden_full: boolean;
  is_overridden_compact: boolean;
  source_path: string;
}

const GROUP_ORDER: ReadonlyArray<PromptGroup> = ["core", "modes", "workers", "namespaces"];

const GROUP_META: Record<PromptGroup, { title: string; subtitle: string }> = {
  core: {
    title: "Core",
    subtitle: "Static KV-cached prefix pinned at the top of every turn.",
  },
  modes: {
    title: "Modes",
    subtitle: "Dynamic coding-mode overlays injected alongside Runtime Context.",
  },
  workers: {
    title: "Workers",
    subtitle:
      "Dedicated prompts for coordinator, subagents, browser, compaction, and background tasks.",
  },
  namespaces: {
    title: "Namespaces",
    subtitle: "Just-in-time behavioral micro-rules injected only when the toolset is active.",
  },
};

function estTokens(text: string): number {
  return text.length === 0 ? 0 : Math.ceil(text.length / 4);
}

function normalizePromptItem(raw: PromptSectionResponse): NormalizedPromptItem {
  const inferredGroup: PromptGroup =
    raw.group && GROUP_ORDER.includes(raw.group)
      ? raw.group
      : raw.key.startsWith("mode_")
        ? "modes"
        : raw.key.startsWith("namespace_")
          ? "namespaces"
          : [
                "orchestrator_coordinator",
                "subagent_worker",
                "browser_subagent",
                "compaction",
                "commit_message",
                "cloud_consultant",
                "memory_summarizer",
                "vision_inspector",
              ].includes(raw.key)
            ? "workers"
            : "core";

  const fullContent = raw.full_content ?? raw.content;
  const defaultFull = raw.default_full ?? raw.default_content;
  const compactContent = raw.compact_content ?? fullContent;
  const defaultCompact = raw.default_compact ?? defaultFull;

  return {
    key: raw.key,
    group: inferredGroup,
    title: raw.title,
    description: raw.description,
    warn_on_edit: raw.warn_on_edit,
    max_length: raw.max_length ?? 4000,
    full_content: fullContent,
    compact_content: compactContent,
    default_full: defaultFull,
    default_compact: defaultCompact,
    is_overridden_full: raw.is_overridden_full ?? raw.is_overridden ?? raw.is_customized,
    is_overridden_compact: raw.is_overridden_compact ?? false,
    source_path: raw.source_path || `prompts/${inferredGroup}/${raw.key}.md`,
  };
}

function contentForTier(item: NormalizedPromptItem, tier: PromptTier): string {
  return tier === "compact" ? item.compact_content : item.full_content;
}

function defaultForTier(item: NormalizedPromptItem, tier: PromptTier): string {
  return tier === "compact" ? item.default_compact : item.default_full;
}

function isOverriddenForTier(item: NormalizedPromptItem, tier: PromptTier): boolean {
  return tier === "compact" ? item.is_overridden_compact : item.is_overridden_full;
}

function tierLabel(tier: PromptTier): string {
  return tier === "compact" ? "Compact" : "Full";
}

export function PromptsSettingsPage({ client }: PromptsSettingsPageProps) {
  const [items, setItems] = useState<NormalizedPromptItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [activeTier, setActiveTier] = useState<PromptTier>("full");
  const [groupFilter, setGroupFilter] = useState<"all" | PromptGroup>("all");
  const [confirmResetTier, setConfirmResetTier] = useState(false);
  const [resettingKey, setResettingKey] = useState<string | null>(null);
  const [pageNotice, setPageNotice] = useState<string | null>(null);
  const [pageError, setPageError] = useState<string | null>(null);

  // Prompt Editor SlideDrawer state
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [drawerTier, setDrawerTier] = useState<PromptTier>("full");
  const [draftText, setDraftText] = useState("");
  const [unlockedKeys, setUnlockedKeys] = useState<Record<string, boolean>>({});
  const [showDefaultCompare, setShowDefaultCompare] = useState(false);
  const [savingDraft, setSavingDraft] = useState(false);
  const [drawerNotice, setDrawerNotice] = useState<string | null>(null);
  const [drawerError, setDrawerError] = useState<string | null>(null);

  // Composed Preview SlideDrawer state
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewTier, setPreviewTier] = useState<PromptTier>("full");
  const [previewFamily, setPreviewFamily] = useState<PromptFamily>("markdown");
  const [previewMode, setPreviewMode] = useState<CodingMode>("ask");
  const [previewData, setPreviewData] = useState<PromptPreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [copiedTarget, setCopiedTarget] = useState<"static" | "dynamic" | "full" | null>(null);

  const applyResponse = useCallback((res: PromptSettingsResponse) => {
    setItems(res.sections.map(normalizePromptItem));
  }, []);

  const loadPrompts = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const res = await client.fetchPrompts();
      applyResponse(res);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [client, applyResponse]);

  useEffect(() => {
    void loadPrompts();
  }, [loadPrompts]);

  const grouped = useMemo(() => {
    const map: Record<PromptGroup, NormalizedPromptItem[]> = {
      core: [],
      modes: [],
      workers: [],
      namespaces: [],
    };
    for (const item of items) {
      map[item.group].push(item);
    }
    return map;
  }, [items]);

  const fullOverrideCount = useMemo(
    () => items.filter((item) => item.is_overridden_full).length,
    [items],
  );
  const compactOverrideCount = useMemo(
    () => items.filter((item) => item.is_overridden_compact).length,
    [items],
  );
  const activeTierOverrideCount =
    activeTier === "compact" ? compactOverrideCount : fullOverrideCount;

  const visibleGroups = useMemo(
    () =>
      groupFilter === "all"
        ? GROUP_ORDER.filter((grp) => grouped[grp].length > 0)
        : [groupFilter],
    [groupFilter, grouped],
  );

  const editingItem = useMemo(
    () => (editingKey ? items.find((item) => item.key === editingKey) ?? null : null),
    [editingKey, items],
  );

  const openEditor = (item: NormalizedPromptItem, tier: PromptTier = activeTier) => {
    setEditingKey(item.key);
    setDrawerTier(tier);
    setDraftText(contentForTier(item, tier));
    setShowDefaultCompare(false);
    setDrawerNotice(null);
    setDrawerError(null);
  };

  const closeEditor = () => {
    setEditingKey(null);
    setDrawerNotice(null);
    setDrawerError(null);
  };

  const handleSwitchDrawerTier = (nextTier: PromptTier) => {
    setDrawerTier(nextTier);
    setDrawerNotice(null);
    setDrawerError(null);
    if (editingItem) {
      setDraftText(contentForTier(editingItem, nextTier));
    }
  };

  const isEditingLocked = Boolean(editingItem?.warn_on_edit && !unlockedKeys[editingItem.key]);
  const isDraftDirty = editingItem ? draftText !== contentForTier(editingItem, drawerTier) : false;
  const isDraftOverLimit = editingItem ? draftText.length > editingItem.max_length : false;
  const editingDefaultText = editingItem ? defaultForTier(editingItem, drawerTier) : "";
  const isEditingOverridden = editingItem ? isOverriddenForTier(editingItem, drawerTier) : false;

  const handleSaveDraft = async (event: FormEvent) => {
    event.preventDefault();
    if (!editingItem || isEditingLocked || isDraftOverLimit || !isDraftDirty) {
      return;
    }
    setSavingDraft(true);
    setDrawerNotice(null);
    setDrawerError(null);
    setPageNotice(null);
    setPageError(null);
    try {
      const res = await client.updatePrompts({
        tier: drawerTier,
        updates: { [editingItem.key]: draftText },
      });
      applyResponse(res);
      const updated = res.sections.find((s) => s.key === editingItem.key);
      if (updated) {
        setDraftText(contentForTier(normalizePromptItem(updated), drawerTier));
      }
      setDrawerNotice(`Saved "${editingItem.title}" (${tierLabel(drawerTier)}).`);
      setPageNotice(`Saved "${editingItem.title}" (${tierLabel(drawerTier)}).`);
    } catch (err) {
      setDrawerError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingDraft(false);
    }
  };

  const handleResetSingle = async (key: string, title: string, tier: PromptTier) => {
    setResettingKey(`${key}:${tier}`);
    setPageNotice(null);
    setPageError(null);
    setDrawerNotice(null);
    setDrawerError(null);
    try {
      const res = await client.resetPrompts({ section_key: key, tier });
      applyResponse(res);
      if (editingKey === key && drawerTier === tier) {
        const updated = res.sections.find((s) => s.key === key);
        if (updated) {
          setDraftText(contentForTier(normalizePromptItem(updated), tier));
        }
        setDrawerNotice(`Reset "${title}" (${tierLabel(tier)}) to disk default.`);
      }
      setPageNotice(`Reset "${title}" (${tierLabel(tier)}) to disk default.`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setPageError(msg);
      if (editingKey === key) {
        setDrawerError(msg);
      }
    } finally {
      setResettingKey(null);
    }
  };

  const handleResetTier = async () => {
    setPageNotice(null);
    setPageError(null);
    setResettingKey(`__tier__:${activeTier}`);
    try {
      const res = await client.resetPrompts({ section_key: null, tier: activeTier });
      applyResponse(res);
      setConfirmResetTier(false);
      setPageNotice(`All ${tierLabel(activeTier)} tier overrides reset to disk defaults.`);
    } catch (err) {
      setPageError(err instanceof Error ? err.message : String(err));
    } finally {
      setResettingKey(null);
    }
  };

  const openPreviewDrawer = () => {
    setPreviewTier(activeTier);
    setPreviewFamily(activeTier === "compact" ? "flat" : "markdown");
    setPreviewOpen(true);
  };

  useEffect(() => {
    if (!previewOpen) {
      return;
    }
    let cancelled = false;
    setPreviewLoading(true);
    setPreviewError(null);
    client
      .fetchPromptPreview({
        tier: previewTier,
        family: previewFamily,
        coding_mode: previewMode,
      })
      .then((res) => {
        if (!cancelled) {
          setPreviewData(res);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setPreviewError(err instanceof Error ? err.message : String(err));
        }
      })
      .finally(() => {
        if (!cancelled) {
          setPreviewLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [client, previewOpen, previewTier, previewFamily, previewMode]);

  const handleCopy = async (target: "static" | "dynamic" | "full", text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedTarget(target);
      window.setTimeout(() => setCopiedTarget((prev) => (prev === target ? null : prev)), 1500);
    } catch {
      // Clipboard API may be unavailable in restricted contexts; ignore silently.
    }
  };

  return (
    <SettingsLayout
      title="System Prompts"
      subtitle="Hot-reloaded root prompt library across Full (20B+ / Cloud) and Compact (4B–9B) tiers."
      actions={
        <>
          <button
            type="button"
            className="btn-ghost btn-xs"
            onClick={openPreviewDrawer}
          >
            <Eye size={13} aria-hidden="true" />
            <span>Preview Composed</span>
          </button>
          {confirmResetTier ? (
            <>
              <button
                type="button"
                className="btn-deny btn-xs"
                disabled={resettingKey !== null}
                onClick={() => void handleResetTier()}
              >
                Confirm Reset ({tierLabel(activeTier)})
              </button>
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => setConfirmResetTier(false)}
              >
                Cancel
              </button>
            </>
          ) : (
            <button
              type="button"
              className="btn-ghost btn-xs"
              disabled={activeTierOverrideCount === 0 || resettingKey !== null}
              onClick={() => setConfirmResetTier(true)}
            >
              <RotateCcw size={13} aria-hidden="true" />
              <span>Reset Tier Overrides</span>
            </button>
          )}
        </>
      }
    >
      <div className="prompts-page-stack">
        <div className="prompts-toolbar">
          <div className="prompts-segmented" role="group" aria-label="Prompt tier">
            <button
              type="button"
              className={`prompts-seg-btn ${activeTier === "full" ? "active" : ""}`}
              aria-pressed={activeTier === "full"}
              onClick={() => {
                setActiveTier("full");
                setConfirmResetTier(false);
              }}
            >
              <span>Full (20B+ / Cloud)</span>
              {fullOverrideCount > 0 && (
                <span className="prompts-edited-count">{fullOverrideCount} edited</span>
              )}
            </button>
            <button
              type="button"
              className={`prompts-seg-btn ${activeTier === "compact" ? "active" : ""}`}
              aria-pressed={activeTier === "compact"}
              onClick={() => {
                setActiveTier("compact");
                setConfirmResetTier(false);
              }}
            >
              <span>Compact (4B–9B)</span>
              {compactOverrideCount > 0 && (
                <span className="prompts-edited-count">{compactOverrideCount} edited</span>
              )}
            </button>
          </div>

          <div className="prompts-filter-pills" role="group" aria-label="Prompt groups">
            <button
              type="button"
              className={`prompts-filter-pill ${groupFilter === "all" ? "active" : ""}`}
              aria-pressed={groupFilter === "all"}
              onClick={() => setGroupFilter("all")}
            >
              All ({items.length})
            </button>
            {GROUP_ORDER.map((grp) => (
              <button
                key={grp}
                type="button"
                className={`prompts-filter-pill ${groupFilter === grp ? "active" : ""}`}
                aria-pressed={groupFilter === grp}
                onClick={() => setGroupFilter(grp)}
              >
                {GROUP_META[grp].title} ({grouped[grp].length})
              </button>
            ))}
          </div>
        </div>

        {pageNotice && (
          <div className="status-banner status-ok" role="status">
            {pageNotice}
          </div>
        )}
        {pageError && (
          <div className="status-banner status-err" role="alert">
            {pageError}
          </div>
        )}

        {loading ? (
          <p className="muted-note">Loading prompt registry...</p>
        ) : loadError ? (
          <div className="status-banner status-err" role="alert">
            {loadError}
          </div>
        ) : (
          <div className="prompts-groups-stack">
            {visibleGroups.map((grp) => {
              const groupItems = grouped[grp];
              const meta = GROUP_META[grp];
              const editedInGroup = groupItems.filter((item) =>
                isOverriddenForTier(item, activeTier),
              ).length;
              return (
                <section
                  key={grp}
                  className="prompts-section-tile"
                  data-testid={`prompt-group-${grp}`}
                  aria-label={`${meta.title} prompts`}
                >
                  <div className="prompts-section-header">
                    <div className="prompts-section-heading">
                      <h2 className="prompts-section-title">{meta.title}</h2>
                      <p className="prompts-section-subtitle">{meta.subtitle}</p>
                    </div>
                    <div className="prompts-section-badges">
                      <span className="pill">{groupItems.length}</span>
                      {editedInGroup > 0 && (
                        <span className="pill pill-mcp">{editedInGroup} edited</span>
                      )}
                    </div>
                  </div>

                  <div className="prompts-cards-grid">
                    {groupItems.map((item) => {
                      const body = contentForTier(item, activeTier);
                      const overridden = isOverriddenForTier(item, activeTier);
                      const tokens = estTokens(body);
                      return (
                        <article
                          key={item.key}
                          className={`prompt-card ${overridden ? "is-edited" : ""}`}
                          data-testid={`prompt-card-${item.key}`}
                        >
                          <div className="prompt-card-top">
                            <div className="prompt-card-title-row">
                              <h3 className="prompt-card-title">{item.title}</h3>
                              <div className="prompt-card-badges">
                                {overridden && <span className="pill pill-mcp">Edited</span>}
                                {item.warn_on_edit && (
                                  <span className="pill pill-amber">
                                    <ShieldAlert size={11} aria-hidden="true" />
                                    <span>Protected</span>
                                  </span>
                                )}
                              </div>
                            </div>
                            <code className="prompt-source-path">{item.source_path}</code>
                          </div>

                          <p className="prompt-card-desc">{item.description}</p>

                          <div className="prompt-card-footer">
                            <span className="prompt-card-metrics">
                              {body.length} chars · ~{tokens} tok
                            </span>
                            <div className="prompt-card-actions">
                              {overridden && (
                                <button
                                  type="button"
                                  className="btn-ghost btn-xs"
                                  aria-label={`Reset ${item.title}`}
                                  disabled={resettingKey !== null}
                                  onClick={() =>
                                    void handleResetSingle(item.key, item.title, activeTier)
                                  }
                                >
                                  Reset
                                </button>
                              )}
                              <button
                                type="button"
                                className="btn-ghost btn-xs"
                                aria-label={`Edit ${item.title}`}
                                onClick={() => openEditor(item, activeTier)}
                              >
                                Edit
                              </button>
                            </div>
                          </div>
                        </article>
                      );
                    })}
                  </div>
                </section>
              );
            })}
          </div>
        )}
      </div>

      {/* Prompt Editor SlideDrawer */}
      <SlideDrawer
        open={Boolean(editingItem)}
        onClose={closeEditor}
        title={editingItem?.title ?? "Edit Prompt"}
        subtitle={editingItem ? `${editingItem.key} · ${editingItem.source_path}` : undefined}
        ariaLabel={editingItem ? `Edit ${editingItem.title}` : "Edit Prompt"}
        width="lg"
        headerActions={
          editingItem && (
            <div className="prompts-segmented prompts-segmented-sm" role="group" aria-label="Editor tier">
              <button
                type="button"
                className={`prompts-seg-btn ${drawerTier === "full" ? "active" : ""}`}
                aria-pressed={drawerTier === "full"}
                onClick={() => handleSwitchDrawerTier("full")}
              >
                Full
              </button>
              <button
                type="button"
                className={`prompts-seg-btn ${drawerTier === "compact" ? "active" : ""}`}
                aria-pressed={drawerTier === "compact"}
                onClick={() => handleSwitchDrawerTier("compact")}
              >
                Compact
              </button>
            </div>
          )
        }
        footer={
          editingItem && (
            <div className="prompt-drawer-footer">
              <button
                type="button"
                className="btn-ghost btn-xs"
                disabled={!isEditingOverridden || resettingKey !== null || savingDraft}
                onClick={() =>
                  void handleResetSingle(editingItem.key, editingItem.title, drawerTier)
                }
              >
                Reset to Default ({tierLabel(drawerTier)})
              </button>
              <div className="prompt-drawer-footer-right">
                <button type="button" className="btn-ghost" onClick={closeEditor}>
                  Cancel
                </button>
                <button
                  type="submit"
                  form={`prompt-editor-form-${editingItem.key}`}
                  className="btn-primary"
                  disabled={savingDraft || isEditingLocked || isDraftOverLimit || !isDraftDirty}
                >
                  {savingDraft ? "Saving..." : `Save (${tierLabel(drawerTier)})`}
                </button>
              </div>
            </div>
          )
        }
      >
        {editingItem && (
          <form
            id={`prompt-editor-form-${editingItem.key}`}
            className="prompt-editor-stack"
            onSubmit={(e) => void handleSaveDraft(e)}
          >
            {editingItem.warn_on_edit && (
              <div className="prompt-warning-banner" role="note">
                <div className="prompt-warning-text">
                  <ShieldAlert size={16} aria-hidden="true" />
                  <div>
                    <strong>Protected Security Prompt:</strong> Altering these guardrails can
                    degrade policy honesty, prompt-injection resistance, and secret protection.
                  </div>
                </div>
                <label
                  className="prompt-unlock-label"
                  htmlFor={`unlock-prompt-${editingItem.key}`}
                >
                  <input
                    id={`unlock-prompt-${editingItem.key}`}
                    name={`unlock_prompt_${editingItem.key}`}
                    type="checkbox"
                    checked={Boolean(unlockedKeys[editingItem.key])}
                    onChange={(e) =>
                      setUnlockedKeys((prev) => ({
                        ...prev,
                        [editingItem.key]: e.target.checked,
                      }))
                    }
                  />
                  {unlockedKeys[editingItem.key] ? (
                    <Unlock size={13} aria-hidden="true" />
                  ) : (
                    <Lock size={13} aria-hidden="true" />
                  )}
                  <span>Unlock to edit</span>
                </label>
              </div>
            )}

            {editingItem.key === "tool_guidance" && (
              <div className="prompt-hint-banner">
                Placeholder <code>{"{{tool_call_parallelism_rule}}"}</code> is dynamically
                substituted based on each model&apos;s parallel tool-call capability (and appended
                automatically if removed).
              </div>
            )}

            <div className="form-field">
              <div className="prompt-editor-label-row">
                <label
                  className="field-label"
                  htmlFor={`prompt-editor-${editingItem.key}-${drawerTier}`}
                >
                  {editingItem.title} ({tierLabel(drawerTier)})
                </label>
                <span className={`char-counter ${isDraftOverLimit ? "is-over" : ""}`}>
                  {draftText.length} / {editingItem.max_length} chars · ~{estTokens(draftText)} tok
                </span>
              </div>
              <textarea
                id={`prompt-editor-${editingItem.key}-${drawerTier}`}
                name={`prompt_editor_${editingItem.key}_${drawerTier}`}
                aria-label={editingItem.title}
                className="prompt-editor-textarea"
                rows={16}
                value={draftText}
                readOnly={isEditingLocked}
                disabled={isEditingLocked || savingDraft}
                onChange={(e) => setDraftText(e.target.value)}
              />
              {isDraftOverLimit && (
                <p className="prompt-validation-err" role="alert">
                  Exceeds maximum length ({draftText.length} / {editingItem.max_length} chars).
                </p>
              )}
            </div>

            <div className="prompt-compare-wrap">
              <button
                type="button"
                className="btn-ghost btn-xs"
                aria-expanded={showDefaultCompare}
                onClick={() => setShowDefaultCompare((prev) => !prev)}
              >
                {showDefaultCompare ? "Hide Disk Default" : "Compare Disk Default"}
              </button>
              {showDefaultCompare && (
                <div className="prompt-default-compare">
                  <div className="field-label">
                    On-disk default ({editingItem.source_path} · {tierLabel(drawerTier)})
                  </div>
                  <pre className="mono-preview">{editingDefaultText || "(empty default)"}</pre>
                </div>
              )}
            </div>

            {drawerNotice && (
              <div className="status-banner status-ok" role="status">
                {drawerNotice}
              </div>
            )}
            {drawerError && (
              <div className="status-banner status-err" role="alert">
                {drawerError}
              </div>
            )}
          </form>
        )}
      </SlideDrawer>

      {/* Composed Prompt Preview SlideDrawer */}
      <SlideDrawer
        open={previewOpen}
        onClose={() => setPreviewOpen(false)}
        title="Composed Prompt Preview"
        subtitle="Inspect the exact Static Core Prefix (KV-cached) and Dynamic Suffix rendered for any target."
        ariaLabel="Composed Prompt Preview"
        width="xl"
      >
        <div className="prompt-editor-stack">
          <div className="prompt-preview-controls">
            <div className="form-field">
              <label className="field-label" htmlFor="prompt-preview-tier">
                Tier
              </label>
              <select
                id="prompt-preview-tier"
                name="prompt_preview_tier"
                className="select-input"
                value={previewTier}
                onChange={(e) => setPreviewTier(e.target.value as PromptTier)}
              >
                <option value="full">Full (20B+ / Cloud)</option>
                <option value="compact">Compact (4B–9B)</option>
              </select>
            </div>
            <div className="form-field">
              <label className="field-label" htmlFor="prompt-preview-family">
                Family
              </label>
              <select
                id="prompt-preview-family"
                name="prompt_preview_family"
                className="select-input"
                value={previewFamily}
                onChange={(e) => setPreviewFamily(e.target.value as PromptFamily)}
              >
                <option value="flat">Flat (Title:)</option>
                <option value="markdown">Markdown (## Title)</option>
                <option value="xml">XML (&lt;key&gt;)</option>
              </select>
            </div>
            <div className="form-field">
              <label className="field-label" htmlFor="prompt-preview-mode">
                Coding Mode
              </label>
              <select
                id="prompt-preview-mode"
                name="prompt_preview_mode"
                className="select-input"
                value={previewMode}
                onChange={(e) => setPreviewMode(e.target.value as CodingMode)}
              >
                <option value="ask">Ask</option>
                <option value="plan">Plan</option>
                <option value="code">Code</option>
              </select>
            </div>
          </div>

          {previewLoading ? (
            <p className="muted-note">Rendering preview...</p>
          ) : previewError ? (
            <div className="status-banner status-err" role="alert">
              {previewError}
            </div>
          ) : previewData ? (
            <>
              <div className="prompt-preview-metrics">
                <span className="pill pill-mcp">
                  Static Core: {previewData.static_core_chars} chars (~
                  {previewData.static_core_estimated_tokens} tok)
                </span>
                <span className="pill">
                  Dynamic Suffix: {previewData.dynamic_suffix.length} chars (~
                  {estTokens(previewData.dynamic_suffix)} tok)
                </span>
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  onClick={() => void handleCopy("full", previewData.composed_prompt)}
                >
                  {copiedTarget === "full" ? (
                    <Check size={12} aria-hidden="true" />
                  ) : (
                    <Copy size={12} aria-hidden="true" />
                  )}
                  <span>{copiedTarget === "full" ? "Copied Full" : "Copy Full"}</span>
                </button>
              </div>

              <div className="prompt-preview-section">
                <div className="prompt-preview-section-head">
                  <span className="field-label">Static Core Prefix (KV-Cached)</span>
                  <button
                    type="button"
                    className="btn-ghost btn-xs"
                    onClick={() => void handleCopy("static", previewData.static_core)}
                  >
                    {copiedTarget === "static" ? "Copied" : "Copy"}
                  </button>
                </div>
                <pre className="mono-preview prompt-preview-pre">{previewData.static_core}</pre>
              </div>

              <div className="prompt-preview-section">
                <div className="prompt-preview-section-head">
                  <span className="field-label">Dynamic Suffix</span>
                  <button
                    type="button"
                    className="btn-ghost btn-xs"
                    onClick={() => void handleCopy("dynamic", previewData.dynamic_suffix)}
                  >
                    {copiedTarget === "dynamic" ? "Copied" : "Copy"}
                  </button>
                </div>
                <pre className="mono-preview prompt-preview-pre">
                  {previewData.dynamic_suffix}
                </pre>
              </div>
            </>
          ) : null}
        </div>
      </SlideDrawer>
    </SettingsLayout>
  );
}
