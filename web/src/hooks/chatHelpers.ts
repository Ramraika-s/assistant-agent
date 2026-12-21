import type {
  BrowserSubagentStepEvent,
  LiveBrowserRunState,
  ModelProfileSummary,
  ThinkingLevel,
  ToolEventResponse,
  ToolTraceItem,
} from "../types";

export function formatCompactTokens(tokens: number): string {
  if (tokens >= 1000) {
    return `${(tokens / 1000).toFixed(1)}k`;
  }
  return String(tokens);
}

export function formatCompactionNotice(res: {
  compacted: boolean;
  reason: string;
  tokens_before: number;
  tokens_after: number;
  messages_compacted: number;
}): string {
  if (!res.compacted) {
    return res.reason || "Not enough older history to compact yet.";
  }
  const saved = Math.max(0, res.tokens_before - res.tokens_after);
  return (
    `Context compacted: ${formatCompactTokens(res.tokens_before)} -> ` +
    `${formatCompactTokens(res.tokens_after)} tokens ` +
    `(saved ${formatCompactTokens(saved)}, ${res.messages_compacted} messages condensed)`
  );
}

export function getModelThinkingOptions(model?: ModelProfileSummary): ThinkingLevel[] {
  if (!model) {
    return [];
  }
  if (model.thinking_options && model.thinking_options.length > 0) {
    return model.thinking_options;
  }
  if (model.supports_reasoning_effort) {
    return model.reasoning_efforts && model.reasoning_efforts.length > 0
      ? model.reasoning_efforts
      : ["low", "medium", "high"];
  }
  return [];
}

export function reconcileThinkingLevel(
  model: ModelProfileSummary | undefined,
  current: ThinkingLevel,
): ThinkingLevel {
  const options = getModelThinkingOptions(model);
  if (options.length === 0) {
    return current;
  }
  if (options.includes(current)) {
    return current;
  }
  const fallback = model?.default_thinking ?? model?.default_reasoning_effort ?? options[0];
  return fallback && options.includes(fallback) ? fallback : options[0];
}

export function resolvePoolForProfile(
  models: ModelProfileSummary[],
  profileName: string,
): string {
  const activeModel = models.find((m) => m.name === profileName);
  if (activeModel) {
    if (activeModel.is_cloud) {
      return activeModel.resource_pool ?? `cloud:${activeModel.provider_id ?? "api"}`;
    }
    return activeModel.resource_pool ?? "local_gpu";
  }
  if (profileName.startsWith("cloud:")) {
    return "cloud_api";
  }
  return "local_gpu";
}

export function isSuccessfulConsultOutput(output: unknown): boolean {
  if (!output) {
    return false;
  }
  if (typeof output === "object" && !Array.isArray(output)) {
    return (output as Record<string, unknown>).ok === true;
  }
  if (typeof output === "string") {
    const trimmed = output.trim();
    if (!trimmed) {
      return false;
    }
    try {
      const parsed = JSON.parse(trimmed) as unknown;
      return Boolean(
        parsed &&
        typeof parsed === "object" &&
        !Array.isArray(parsed) &&
        (parsed as Record<string, unknown>).ok === true,
      );
    } catch {
      return /"ok"\s*:\s*true\b/.test(trimmed);
    }
  }
  return false;
}

export function isCloudConsultToolName(rawName: string | undefined): boolean {
  const trimmed = (rawName ?? "").trim();
  return trimmed === "cloud.consult" || trimmed === "cloud__consult";
}

export function hasSuccessfulCloudConsult(toolTrace: ToolTraceItem[] | null | undefined): boolean {
  if (!Array.isArray(toolTrace) || toolTrace.length === 0) {
    return false;
  }
  return toolTrace.some(
    (item) =>
      item &&
      isCloudConsultToolName(item.tool_name) &&
      item.status === "completed" &&
      isSuccessfulConsultOutput(item.output),
  );
}

export function hasSuccessfulCloudConsultEvents(
  toolEvents: ToolEventResponse[] | null | undefined,
): boolean {
  if (!Array.isArray(toolEvents) || toolEvents.length === 0) {
    return false;
  }
  return toolEvents.some(
    (ev) =>
      ev &&
      isCloudConsultToolName(ev.tool_name) &&
      !ev.error_text &&
      isSuccessfulConsultOutput(ev.result_summary),
  );
}

export function browserRunStateFromStep(
  event: BrowserSubagentStepEvent,
  prev: LiveBrowserRunState | null,
): LiveBrowserRunState {
  const stepsCompleted =
    typeof event.steps_completed === "number"
      ? event.steps_completed
      : typeof event.step === "number"
        ? event.step
        : (prev?.steps_completed ?? 0);
  const stepLimit =
    typeof event.step_limit === "number" ? event.step_limit : (prev?.step_limit ?? 25);
  return {
    run_id: event.run_id,
    session_id: event.session_id ?? prev?.session_id ?? null,
    step: typeof event.step === "number" ? event.step : stepsCompleted,
    steps_completed: stepsCompleted,
    step_limit: stepLimit,
    action: event.action || prev?.action || "",
    target: event.target ?? prev?.target ?? "",
    status: event.status || prev?.status || "running",
    url: event.url ?? prev?.url ?? "",
    summary: event.summary ?? prev?.summary ?? "",
    error: null,
  };
}

export function extractCheckpointFromToolTrace(
  sessionId: string,
  toolTrace: ToolTraceItem[] | null | undefined,
): LiveBrowserRunState | null {
  if (!Array.isArray(toolTrace) || toolTrace.length === 0) {
    return null;
  }
  for (let i = toolTrace.length - 1; i >= 0; i -= 1) {
    const item = toolTrace[i];
    if (!item || typeof item.output !== "string") {
      continue;
    }
    try {
      const parsed = JSON.parse(item.output) as Record<string, unknown>;
      if (
        parsed &&
        typeof parsed === "object" &&
        parsed.status === "checkpoint_reached" &&
        typeof parsed.run_id === "string"
      ) {
        const stepsCompleted =
          typeof parsed.steps_completed === "number" ? parsed.steps_completed : 25;
        const stepLimit = typeof parsed.step_limit === "number" ? parsed.step_limit : stepsCompleted;
        return {
          run_id: parsed.run_id,
          session_id: sessionId,
          step: stepsCompleted,
          steps_completed: stepsCompleted,
          step_limit: stepLimit,
          action: "checkpoint",
          target: typeof parsed.current_url === "string" ? parsed.current_url : "",
          status: "checkpoint_reached",
          url: typeof parsed.current_url === "string" ? parsed.current_url : "",
          summary: typeof parsed.summary === "string" ? parsed.summary : "",
          error: typeof parsed.error === "string" ? parsed.error : null,
        };
      }
    } catch {
      /* ignore non-JSON outputs */
    }
  }
  return null;
}

export function extractLatestBrowserStepFromEvents(
  events: Array<Record<string, unknown>> | null | undefined,
): LiveBrowserRunState | null {
  if (!Array.isArray(events) || events.length === 0) {
    return null;
  }
  let state: LiveBrowserRunState | null = null;
  for (const ev of events) {
    if (ev && ev.type === "browser_subagent_step" && typeof ev.run_id === "string") {
      state = browserRunStateFromStep(ev as unknown as BrowserSubagentStepEvent, state);
    }
  }
  return state;
}
