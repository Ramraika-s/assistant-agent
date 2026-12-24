import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { ChevronDown, ChevronRight, ChevronUp, Network } from "lucide-react";

import type { ModelProfileSummary, SessionMode, SessionReasoningEffort } from "../../types";
import { usePopoverClamp } from "../../hooks/usePopoverClamp";
import { REASONING_EFFORT_PILL_LABELS } from "./chatUtils";

const EFFORT_SEGMENTS: Array<{ value: SessionReasoningEffort; label: string }> = [
  { value: "low", label: "Low" },
  { value: "medium", label: "Med" },
  { value: "high", label: "High" },
  { value: "xhigh", label: "XHigh" },
];

export interface ModelPickerPopoverProps {
  models: ModelProfileSummary[];
  selectedProfile: string;
  onSelectProfile: (profile: string) => void;
  sessionMode?: SessionMode;
  onChangeSessionMode?: (mode: SessionMode) => Promise<void> | void;
  reasoningEffort?: SessionReasoningEffort;
  onChangeReasoningEffort?: (effort: SessionReasoningEffort) => Promise<void> | void;
  disabled?: boolean;
  includeWebLlm?: boolean;
  webLlmActive?: boolean;
  onSelectWebLlm?: (active: boolean) => void;
  /** True when the active session's saved last_model_id is currently unavailable. */
  selectedUnavailable?: boolean;
}

function getModelDisplayName(model: ModelProfileSummary): string {
  return model.short_label || model.display_name || model.name;
}

function getHealthDotClass(model?: ModelProfileSummary, unavailable = false): string {
  if (unavailable) {
    return "model-health-dot is-unusable";
  }
  if (!model || !model.is_cloud) {
    return "model-health-dot is-healthy";
  }
  switch (model.health_status) {
    case "unusable":
      return "model-health-dot is-unusable";
    case "rate_limited":
    case "cooling_down":
      return "model-health-dot is-degraded";
    case "healthy":
    default:
      return "model-health-dot is-healthy";
  }
}

function sortCloudModels(models: ModelProfileSummary[]): ModelProfileSummary[] {
  return [...models].sort((a, b) => {
    const aMeta = a.is_meta_router ? 1 : 0;
    const bMeta = b.is_meta_router ? 1 : 0;
    if (aMeta !== bMeta) {
      return aMeta - bMeta;
    }
    const aQuality = a.effective_quality_score ?? a.quality_score ?? 50;
    const bQuality = b.effective_quality_score ?? b.quality_score ?? 50;
    if (aQuality !== bQuality) {
      return bQuality - aQuality;
    }
    return getModelDisplayName(a).localeCompare(getModelDisplayName(b));
  });
}

function matchesQuery(model: ModelProfileSummary, query: string): boolean {
  if (!query) {
    return true;
  }
  const tokens = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (tokens.length === 0) {
    return true;
  }
  const poolLabel = model.is_cloud
    ? model.pool === "paid"
      ? "cloud paid"
      : "cloud free"
    : "local";
  const capabilityLabel =
    model.supports_vision || model.capability === "text+vision"
      ? "text+vision vision"
      : "text";
  const searchable = [
    model.display_name ?? "",
    model.short_label ?? "",
    model.name,
    model.model,
    model.provider_id ?? "",
    model.capability ?? "",
    capabilityLabel,
    model.supports_reasoning ? "reasoning" : "",
    poolLabel,
  ]
    .join(" ")
    .toLowerCase();

  return tokens.every((tok) => searchable.includes(tok));
}

export function ModelPickerPopover({
  models,
  selectedProfile,
  onSelectProfile,
  sessionMode = "solo",
  onChangeSessionMode,
  reasoningEffort = "high",
  onChangeReasoningEffort,
  disabled = false,
  includeWebLlm = false,
  webLlmActive = false,
  onSelectWebLlm,
  selectedUnavailable = false,
}: ModelPickerPopoverProps) {
  const [open, setOpen] = useState(false);
  const [orchFlyoutOpen, setOrchFlyoutOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [highlightedIndex, setHighlightedIndex] = useState(0);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const orchHoverTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  usePopoverClamp(popoverRef, open, [orchFlyoutOpen]);

  const openOrchFlyout = () => {
    if (orchHoverTimerRef.current) {
      clearTimeout(orchHoverTimerRef.current);
      orchHoverTimerRef.current = null;
    }
    setOrchFlyoutOpen(true);
  };

  const scheduleCloseOrchFlyout = () => {
    if (orchHoverTimerRef.current) {
      clearTimeout(orchHoverTimerRef.current);
    }
    orchHoverTimerRef.current = setTimeout(() => {
      setOrchFlyoutOpen(false);
      orchHoverTimerRef.current = null;
    }, 120);
  };

  useEffect(() => {
    return () => {
      if (orchHoverTimerRef.current) {
        clearTimeout(orchHoverTimerRef.current);
      }
    };
  }, []);

  const activeModel = useMemo(
    () => models.find((m) => m.name === selectedProfile),
    [models, selectedProfile],
  );

  const eligibleModels = useMemo(
    () => models.filter((m) => !m.hidden_in_selector && !m.deprecated),
    [models],
  );

  const { localGroup, freeCloudGroup, paidCloudGroup, flatOptions } = useMemo(() => {
    const trimmed = query.trim();
    const filtered = eligibleModels.filter((m) => matchesQuery(m, trimmed));
    const local = filtered.filter((m) => !m.is_cloud);
    const freeCloud = sortCloudModels(filtered.filter((m) => m.is_cloud && m.pool !== "paid"));
    const paidCloud = sortCloudModels(filtered.filter((m) => m.is_cloud && m.pool === "paid"));
    return {
      localGroup: local,
      freeCloudGroup: freeCloud,
      paidCloudGroup: paidCloud,
      flatOptions: [...local, ...freeCloud, ...paidCloud],
    };
  }, [eligibleModels, query]);

  const allOrchModels = useMemo(() => {
    const local = eligibleModels.filter((m) => !m.is_cloud);
    const freeCloud = sortCloudModels(eligibleModels.filter((m) => m.is_cloud && m.pool !== "paid"));
    const paidCloud = sortCloudModels(eligibleModels.filter((m) => m.is_cloud && m.pool === "paid"));
    return { local, freeCloud, paidCloud };
  }, [eligibleModels]);

  const optionIndexByName = useMemo(() => {
    const map = new Map<string, number>();
    flatOptions.forEach((m, idx) => map.set(m.name, idx));
    return map;
  }, [flatOptions]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const selectedIdx = flatOptions.findIndex((m) => m.name === selectedProfile);
    setHighlightedIndex(selectedIdx >= 0 ? selectedIdx : 0);
  }, [open, query, flatOptions, selectedProfile]);

  const closePicker = (focusTrigger = false) => {
    setOpen(false);
    setOrchFlyoutOpen(false);
    setQuery("");
    if (focusTrigger) {
      triggerRef.current?.focus();
    }
  };

  useEffect(() => {
    if (!open) {
      return;
    }
    searchInputRef.current?.focus();

    const onDocMouseDown = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        closePicker(false);
      }
    };
    const onDocKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        if (orchFlyoutOpen) {
          setOrchFlyoutOpen(false);
        } else {
          closePicker(true);
        }
      }
    };
    document.addEventListener("mousedown", onDocMouseDown);
    document.addEventListener("keydown", onDocKeyDown);
    return () => {
      document.removeEventListener("mousedown", onDocMouseDown);
      document.removeEventListener("keydown", onDocKeyDown);
    };
  }, [open, orchFlyoutOpen]);

  const handleSelectIndividual = (profileName: string) => {
    onSelectWebLlm?.(false);
    if (sessionMode === "orchestrator") {
      void onChangeSessionMode?.("solo");
    }
    onSelectProfile(profileName);
    closePicker(true);
  };

  const handleSelectWebLlmIndividual = () => {
    onSelectWebLlm?.(true);
    if (sessionMode === "orchestrator") {
      void onChangeSessionMode?.("solo");
    }
    closePicker(true);
  };

  const handleSelectOrchestratorLead = (profileName: string) => {
    onSelectWebLlm?.(false);
    void onChangeSessionMode?.("orchestrator");
    onSelectProfile(profileName);
    closePicker(true);
  };

  const handleSelectOrchestratorWebLlm = () => {
    onSelectWebLlm?.(true);
    void onChangeSessionMode?.("orchestrator");
    closePicker(true);
  };

  const handlePopoverKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      if (orchFlyoutOpen) {
        setOrchFlyoutOpen(false);
      } else {
        closePicker(true);
      }
      return;
    }
    // Let buttons inside the orchestrator flyout or effort selector handle their own keys.
    if (
      (event.target as HTMLElement)?.closest?.(".model-picker-effort-section") ||
      (orchFlyoutOpen && (event.target as HTMLElement)?.closest?.(".orch-flyout-panel"))
    ) {
      return;
    }
    if ((event.target as HTMLElement)?.id === "console-orchestrator-flyout-trigger") {
      if (event.key === "ArrowRight" || event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        setOrchFlyoutOpen((prev) => (event.key === "ArrowRight" ? true : !prev));
      }
      return;
    }
    if (flatOptions.length === 0) {
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setHighlightedIndex((prev) => (prev + 1) % flatOptions.length);
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      setHighlightedIndex((prev) => (prev - 1 + flatOptions.length) % flatOptions.length);
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      const chosen = flatOptions[highlightedIndex] ?? flatOptions[0];
      if (chosen) {
        handleSelectIndividual(chosen.name);
      }
    }
  };

  const baseModelLabel = webLlmActive
    ? "@web_llm"
    : activeModel
      ? getModelDisplayName(activeModel)
      : selectedProfile || "Select Model";

  const isOrchMode = sessionMode === "orchestrator";
  const triggerLabel = isOrchMode ? `Orch · ${baseModelLabel}` : baseModelLabel;
  const activeEffort: SessionReasoningEffort =
    reasoningEffort === "low" ||
    reasoningEffort === "medium" ||
    reasoningEffort === "high" ||
    reasoningEffort === "xhigh"
      ? reasoningEffort
      : "high";
  const effortPillLabel = REASONING_EFFORT_PILL_LABELS[activeEffort];
  const modelSupportsXHigh = Boolean(
    activeModel?.supported_reasoning_efforts?.includes("xhigh"),
  );
  const showXHighClampNote =
    activeEffort === "xhigh" && Boolean(activeModel) && !modelSupportsXHigh;

  const isCloudSelected = Boolean(
    !webLlmActive && (activeModel?.is_cloud || selectedProfile.startsWith("cloud:")),
  );
  const selectedPoolLabel = selectedUnavailable
    ? "Unavailable"
    : webLlmActive
      ? "Web-LLM"
      : isCloudSelected
        ? activeModel?.pool === "paid"
          ? "Cloud · Paid"
          : "Cloud · Free"
        : "Local";

  const renderGroup = (title: string, groupModels: ModelProfileSummary[]) => {
    if (groupModels.length === 0) {
      return null;
    }
    return (
      <div className="model-picker-group" role="group" aria-label={title}>
        <div className="model-picker-group-label">{title}</div>
        {groupModels.map((model) => {
          const idx = optionIndexByName.get(model.name) ?? -1;
          const isHighlighted = idx === highlightedIndex;
          const isSelected =
            !isOrchMode && model.name === selectedProfile && !webLlmActive;
          const hasVision = Boolean(
            model.supports_vision || model.capability === "text+vision",
          );
          const sublabel = model.is_cloud
            ? `${model.provider_id ?? "cloud"} · ${model.model}`
            : model.parameter_size
              ? `Local · ${model.parameter_size}`
              : `Local · ${model.model}`;

          return (
            <button
              key={model.name}
              type="button"
              role="option"
              aria-selected={isSelected}
              data-model-name={model.name}
              className={`model-picker-option ${isHighlighted ? "is-highlighted" : ""} ${
                isSelected ? "is-selected" : ""
              }`}
              onMouseEnter={() => {
                setOrchFlyoutOpen(false);
                if (idx >= 0) {
                  setHighlightedIndex(idx);
                }
              }}
              onClick={() => handleSelectIndividual(model.name)}
            >
              <div className="model-picker-option-main">
                <span className={getHealthDotClass(model)} aria-hidden="true" />
                <div className="model-picker-option-text">
                  <span className="model-picker-option-name">{getModelDisplayName(model)}</span>
                  <span className="model-picker-option-sub">{sublabel}</span>
                </div>
              </div>
              <div className="model-picker-option-badges">
                {hasVision && <span className="pill pill-mcp">Vision</span>}
                {model.supports_reasoning && <span className="pill pill-mcp">Reasoning</span>}
                {(model.effective_quality_score ?? model.quality_score) !== undefined &&
                  (model.effective_quality_score ?? model.quality_score) !== null && (
                    <span className="pill pill-neutral">
                      Q{model.effective_quality_score ?? model.quality_score}
                    </span>
                  )}
                {model.provider_may_log && <span className="pill pill-amber">May Log</span>}
                {model.is_meta_router && <span className="pill pill-neutral">Meta-Router</span>}
              </div>
            </button>
          );
        })}
      </div>
    );
  };

  const renderOrchGroup = (title: string, groupModels: ModelProfileSummary[]) => {
    if (groupModels.length === 0) {
      return null;
    }
    return (
      <div className="model-picker-group" role="group" aria-label={`Orchestrator ${title}`}>
        <div className="model-picker-group-label">{title}</div>
        {groupModels.map((model) => {
          const isSelected =
            isOrchMode && model.name === selectedProfile && !webLlmActive;
          return (
            <button
              key={`orch:${model.name}`}
              type="button"
              role="option"
              aria-selected={isSelected}
              data-orch-model-name={model.name}
              className={`model-picker-option ${isSelected ? "is-selected" : ""}`}
              onClick={() => handleSelectOrchestratorLead(model.name)}
            >
              <div className="model-picker-option-main">
                <span className={getHealthDotClass(model)} aria-hidden="true" />
                <div className="model-picker-option-text">
                  <span className="model-picker-option-name">{getModelDisplayName(model)}</span>
                  <span className="model-picker-option-sub">
                    {model.is_cloud
                      ? `${model.provider_id ?? "cloud"} · ${model.pool === "paid" ? "Paid" : "Free"}`
                      : `Local${model.parameter_size ? ` · ${model.parameter_size}` : ""}`}
                  </span>
                </div>
              </div>
              <div className="model-picker-option-badges">
                {isSelected && <span className="pill pill-orch">Lead</span>}
              </div>
            </button>
          );
        })}
      </div>
    );
  };

  const showOrchEntry =
    Boolean(onChangeSessionMode) &&
    (!query.trim() || "orchestrator orch lead multi agent".includes(query.trim().toLowerCase()));

  return (
    <div className="model-picker-wrap" ref={containerRef}>
      <button
        ref={triggerRef}
        id="console-model-picker-trigger"
        type="button"
        className={`model-picker-trigger ${isOrchMode ? "is-orchestrator" : ""}`}
        aria-label="Active model selector"
        aria-haspopup="listbox"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => (open ? closePicker(false) : setOpen(true))}
      >
        <span className={getHealthDotClass(activeModel, selectedUnavailable)} aria-hidden="true" />
        <span className="model-picker-trigger-name" title={`${triggerLabel} (${selectedPoolLabel})`}>
          {triggerLabel}
        </span>
        <span className="model-picker-trigger-effort" aria-label={`Reasoning effort ${effortPillLabel}`}>
          · {effortPillLabel}
        </span>
        {selectedUnavailable && (
          <span className="pill pill-amber">Unavailable</span>
        )}
        {open ? (
          <ChevronUp size={12} aria-hidden="true" />
        ) : (
          <ChevronDown size={12} aria-hidden="true" />
        )}
      </button>

      {open && (
        <div
          ref={popoverRef}
          className="model-picker-popover agent-popover-clamped"
          role="dialog"
          aria-label="Select model profile"
          onKeyDown={handlePopoverKeyDown}
        >
          <div className="model-picker-search-wrap">
            <label className="sr-only" htmlFor="console-model-picker-search">
              Search models
            </label>
            <input
              ref={searchInputRef}
              id="console-model-picker-search"
              name="console_model_picker_search"
              type="search"
              className="model-picker-search-input"
              placeholder="Search models, providers, vision, free/paid..."
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>

          <div className="model-picker-effort-section">
            <div
              className="model-picker-effort-header"
              title="Default: High. XHigh automatically clamps to High on models capped at high effort."
            >
              <span className="model-picker-effort-label">Reasoning Effort</span>
              {showXHighClampNote && (
                <span className="model-picker-effort-hint">Clamps to High on this model</span>
              )}
            </div>
            <div
              className="model-picker-effort-segmented"
              role="radiogroup"
              aria-label="Reasoning effort"
            >
              {EFFORT_SEGMENTS.map((seg) => {
                const isActive = activeEffort === seg.value;
                return (
                  <button
                    key={seg.value}
                    type="button"
                    role="radio"
                    aria-checked={isActive}
                    data-effort-value={seg.value}
                    className={`model-picker-effort-btn ${isActive ? "is-active" : ""}`}
                    title={
                      seg.value === "xhigh"
                        ? "XHigh (clamps to High on models capped at high)"
                        : seg.value === "high"
                          ? "High (default)"
                          : `${REASONING_EFFORT_PILL_LABELS[seg.value]} reasoning effort`
                    }
                    onClick={() => void onChangeReasoningEffort?.(seg.value)}
                  >
                    {seg.label}
                  </button>
                );
              })}
            </div>
          </div>

          {showOrchEntry && (
            <div
              className="orch-pinned-section"
              onMouseEnter={openOrchFlyout}
              onMouseLeave={scheduleCloseOrchFlyout}
            >
              <button
                id="console-orchestrator-flyout-trigger"
                type="button"
                className={`model-picker-option orch-trigger-row ${
                  isOrchMode ? "is-selected" : ""
                } ${orchFlyoutOpen ? "is-open" : ""}`}
                aria-haspopup="listbox"
                aria-expanded={orchFlyoutOpen}
                onClick={() => (orchFlyoutOpen ? setOrchFlyoutOpen(false) : openOrchFlyout())}
                onFocus={openOrchFlyout}
              >
                <div className="model-picker-option-main">
                  <Network size={14} className="orch-trigger-icon" aria-hidden="true" />
                  <div className="model-picker-option-text">
                    <span className="model-picker-option-name">Orchestrator</span>
                    <span className="model-picker-option-sub">
                      Pick lead model for multi-agent delegation
                    </span>
                  </div>
                </div>
                <div className="model-picker-option-badges">
                  {isOrchMode && <span className="pill pill-orch">Active</span>}
                  <ChevronRight size={14} aria-hidden="true" />
                </div>
              </button>

              {orchFlyoutOpen && (
                <div
                  className="orch-flyout-panel"
                  role="listbox"
                  aria-label="Orchestrator lead models"
                >
                  <div className="orch-flyout-header">Lead Orchestrator Model</div>
                  <div className="orch-flyout-list">
                    {includeWebLlm && (
                      <div className="model-picker-group" role="group" aria-label="Orchestrator Web-LLM">
                        <div className="model-picker-group-label">Web-LLM Browser</div>
                        <button
                          type="button"
                          role="option"
                          aria-selected={isOrchMode && webLlmActive}
                          data-orch-model-name="@web_llm"
                          className={`model-picker-option ${
                            isOrchMode && webLlmActive ? "is-selected" : ""
                          }`}
                          onClick={handleSelectOrchestratorWebLlm}
                        >
                          <div className="model-picker-option-main">
                            <span className="model-health-dot is-healthy" aria-hidden="true" />
                            <div className="model-picker-option-text">
                              <span className="model-picker-option-name">@web_llm</span>
                              <span className="model-picker-option-sub">Browser LLM lead</span>
                            </div>
                          </div>
                          <div className="model-picker-option-badges">
                            {isOrchMode && webLlmActive && <span className="pill pill-orch">Lead</span>}
                          </div>
                        </button>
                      </div>
                    )}
                    {renderOrchGroup("Local", allOrchModels.local)}
                    {renderOrchGroup("Cloud — Free", allOrchModels.freeCloud)}
                    {renderOrchGroup("Cloud — Paid", allOrchModels.paidCloud)}
                  </div>
                </div>
              )}
            </div>
          )}

          <div className="model-picker-list" role="listbox" aria-label="Available models">
            {includeWebLlm &&
              (!query.trim() ||
                "@web_llm web llm browser".includes(query.trim().toLowerCase())) && (
                <div className="model-picker-group" role="group" aria-label="Web-LLM Browser">
                  <div className="model-picker-group-label">Web-LLM Browser</div>
                  <button
                    type="button"
                    role="option"
                    aria-selected={!isOrchMode && webLlmActive}
                    data-model-name="@web_llm"
                    className={`model-picker-option ${
                      !isOrchMode && webLlmActive ? "is-selected" : ""
                    }`}
                    onMouseEnter={() => setOrchFlyoutOpen(false)}
                    onClick={handleSelectWebLlmIndividual}
                  >
                    <div className="model-picker-option-main">
                      <span className="model-health-dot is-healthy" aria-hidden="true" />
                      <div className="model-picker-option-text">
                        <span className="model-picker-option-name">@web_llm</span>
                        <span className="model-picker-option-sub">
                          Browser LLM fallback (Gemini / ChatGPT)
                        </span>
                      </div>
                    </div>
                    <div className="model-picker-option-badges">
                      <span className="pill pill-mcp">Web-LLM</span>
                    </div>
                  </button>
                </div>
              )}
            {flatOptions.length === 0 && !includeWebLlm ? (
              <div className="model-picker-empty">No matching models found.</div>
            ) : (
              <>
                {renderGroup("Local Models", localGroup)}
                {renderGroup("Cloud Models — Free", freeCloudGroup)}
                {renderGroup("Cloud Models — Paid", paidCloudGroup)}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
