import type {
  MessageResponse,
  ModelProfileSummary,
  SessionReasoningEffort,
  SubagentBatchResponse,
  ThinkingLevel,
  ToolTraceItem,
  WebLlmProviderStatus,
  WebLlmSiteId,
} from "../../types";
import type { AutocompleteOption } from "../ComposerAutocomplete";

export const THINKING_OPTION_LABELS: Record<ThinkingLevel, string> = {
  low: "Thinking: Low",
  medium: "Thinking: Medium",
  high: "Thinking: High",
  xhigh: "Thinking: XHigh",
  off: "Thinking: Off",
  on: "Thinking: On",
};

export const REASONING_EFFORT_PILL_LABELS: Record<SessionReasoningEffort, string> = {
  low: "Low",
  medium: "Medium",
  high: "High",
  xhigh: "XHigh",
};

export function normalizeSessionReasoningEffort(value: unknown): SessionReasoningEffort {
  if (value === "low" || value === "medium" || value === "high" || value === "xhigh") {
    return value;
  }
  return "high";
}

export const WEB_LLM_AUTOCOMPLETE_CONNECTORS: AutocompleteOption[] = [
  {
    id: "web_llm",
    key: "conn:web_llm",
    label: "@web_llm",
    badge: "Web-LLM",
    badgeTone: "builtin",
    description: "Prioritize Web-LLM Chrome tab ahead of cloud APIs.",
    kind: "connector",
    connectorId: "web_llm",
  },
  {
    id: "web_llm:gemini",
    key: "conn:web_llm:gemini",
    label: "@web_llm:gemini",
    badge: "Web-LLM",
    badgeTone: "builtin",
    description: "Prioritize Google Gemini in a Web-LLM Chrome tab ahead of cloud APIs.",
    kind: "connector",
    connectorId: "web_llm:gemini",
  },
  {
    id: "web_llm:chatgpt",
    key: "conn:web_llm:chatgpt",
    label: "@web_llm:chatgpt",
    badge: "Web-LLM",
    badgeTone: "builtin",
    description: "Prioritize ChatGPT in a Web-LLM Chrome tab ahead of cloud APIs.",
    kind: "connector",
    connectorId: "web_llm:chatgpt",
  },
];

export function readBlobAsBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = typeof reader.result === "string" ? reader.result : "";
      const b64 = result.includes(",") ? result.split(",", 2)[1] : result;
      resolve(b64);
    };
    reader.onerror = () => reject(reader.error ?? new Error("Failed to read image"));
    reader.readAsDataURL(blob);
  });
}

export function detectWebLlmMention(
  draft: string,
  activeConnectors: string[],
): { active: boolean; site: WebLlmSiteId | null; label: string } | null {
  let active = false;
  let site: WebLlmSiteId | null = null;

  for (const conn of activeConnectors) {
    const low = conn.trim().toLowerCase();
    if (low === "web_llm") {
      active = true;
    } else if (low === "web_llm:gemini") {
      active = true;
      site = "gemini";
    } else if (low === "web_llm:chatgpt") {
      active = true;
      site = "chatgpt";
    }
  }

  const pattern = /(?:^|\s)@web_llm(?::(gemini|chatgpt))?(?=$|[\s.,;:!?)\]])/gi;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(draft)) !== null) {
    active = true;
    const rawSite = match[1]?.toLowerCase();
    if (rawSite === "gemini" || rawSite === "chatgpt") {
      site = rawSite;
    }
  }

  if (!active) {
    return null;
  }
  const suffix = site === "gemini" ? "Gemini" : site === "chatgpt" ? "ChatGPT" : "Default";
  return {
    active: true,
    site,
    label: `Web-LLM Priority · ${suffix}`,
  };
}

export function getThinkingOptions(model?: ModelProfileSummary): ThinkingLevel[] {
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

/** Canonical alias shared by Web UI and VSCodium IDE (BUG-05 / BUG-08). */
export const getModelThinkingOptions = getThinkingOptions;

export function reconcileThinkingLevel(
  model: ModelProfileSummary | undefined,
  current: ThinkingLevel,
): ThinkingLevel {
  const options = getThinkingOptions(model);
  if (options.length === 0) {
    return current;
  }
  if (options.includes(current)) {
    return current;
  }
  const fallback = model?.default_thinking ?? model?.default_reasoning_effort ?? options[0];
  return fallback && options.includes(fallback) ? fallback : options[0];
}

/**
 * Incrementally append a live `reasoning_chunk` delta without injecting `\n\n`
 * between tokens of the same reasoning step. Starts a new paragraph only when
 * `step` advances or a new chunk arrives after `reasoning_done`.
 */
export function appendReasoningDelta(
  prev: string | null,
  text: string,
  opts?: { step?: number | null; lastStep?: number | null; afterDone?: boolean },
): string {
  if (!text) {
    return prev ?? "";
  }
  if (!prev) {
    return text;
  }
  const stepChanged =
    typeof opts?.step === "number" &&
    typeof opts?.lastStep === "number" &&
    opts.step !== opts.lastStep;
  if (opts?.afterDone || stepChanged) {
    return `${prev}\n\n${text}`;
  }
  return `${prev}${text}`;
}

export function formatTokenShort(tokens: number): string {
  if (tokens >= 1000) {
    const k = tokens / 1000;
    return Number.isInteger(k) ? `${k}k` : `${k.toFixed(1)}k`;
  }
  return String(tokens);
}

export function formatSizeShort(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
}

export function normalizeToolName(rawName: string): string {
  const trimmed = rawName.trim();
  if (!trimmed) {
    return "tool";
  }
  const sepIdx = trimmed.indexOf("__");
  if (sepIdx > 0) {
    return `${trimmed.slice(0, sepIdx)}.${trimmed.slice(sepIdx + 2)}`;
  }
  return trimmed;
}

export function parseJsonSafe(raw: string | null | undefined): unknown {
  if (!raw || !raw.trim()) {
    return null;
  }
  try {
    return JSON.parse(raw) as unknown;
  } catch {
    return null;
  }
}

export interface ConsultProviderBadge {
  label: string;
  providerId: string | null;
  modelSlug: string | null;
  hasFailover: boolean;
  failoverAttempts: string[];
  tooltip: string;
}

export function getWebLlmAlertFingerprint(prov: WebLlmProviderStatus): string {
  return `${prov.id}:${prov.last_error_at ?? prov.last_error ?? "active"}`;
}

function decodeJsonStringFragment(fragment: string): string {
  try {
    return JSON.parse(`"${fragment}"`) as string;
  } catch {
    return fragment;
  }
}

function extractTruncatedJsonStringField(raw: string, fieldName: string): string | null {
  const escaped = fieldName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const re = new RegExp(`"${escaped}"\\s*:\\s*"((?:[^"\\\\]|\\\\.)*)"`);
  const match = raw.match(re);
  if (!match) {
    return null;
  }
  const value = decodeJsonStringFragment(match[1]).trim();
  return value || null;
}

function extractTruncatedFailoverAttempts(raw: string): string[] {
  const startMatch = raw.match(/"failover_attempts"\s*:\s*\[/);
  if (!startMatch || startMatch.index === undefined) {
    return [];
  }
  const startIdx = startMatch.index + startMatch[0].length;
  let inString = false;
  let escaped = false;
  let endIdx = -1;

  for (let i = startIdx; i < raw.length; i += 1) {
    const ch = raw[i];
    if (escaped) {
      escaped = false;
      continue;
    }
    if (ch === "\\" && inString) {
      escaped = true;
      continue;
    }
    if (ch === '"') {
      inString = !inString;
      continue;
    }
    if (!inString && ch === "]") {
      endIdx = i;
      break;
    }
  }

  if (endIdx !== -1) {
    const arrayText = `[${raw.slice(startIdx, endIdx)}]`;
    try {
      const parsed = JSON.parse(arrayText) as unknown;
      if (Array.isArray(parsed)) {
        return parsed
          .map((entry) => (typeof entry === "string" ? entry.trim() : String(entry ?? "").trim()))
          .filter(Boolean);
      }
    } catch {
      /* fall through to token extraction */
    }
  }

  const tail = raw.slice(startIdx, endIdx === -1 ? raw.length : endIdx);
  const attempts: string[] = [];
  const itemRe = /"((?:[^"\\]|\\.)*)"/g;
  let match: RegExpExecArray | null;
  let lastMatchedEnd = 0;
  while ((match = itemRe.exec(tail)) !== null) {
    const val = decodeJsonStringFragment(match[1]).trim();
    if (val) {
      attempts.push(val);
    }
    lastMatchedEnd = match.index + match[0].length;
  }

  if (endIdx === -1) {
    const remainder = tail.slice(lastMatchedEnd);
    const partialMatch = remainder.match(/"([^"]*)$/);
    if (partialMatch) {
      const cleaned = partialMatch[1]
        .replace(/\.\.\.\s*\[truncated\]$/i, "")
        .replace(/…\s*\(truncated\)$/i, "")
        .trim();
      if (cleaned) {
        attempts.push(cleaned);
      }
    }
  }

  return attempts;
}

function parseConsultOutput(output: unknown): {
  ok: boolean | null;
  providerId: string | null;
  modelSlug: string | null;
  failoverAttempts: string[];
} | null {
  if (output === null || output === undefined) {
    return null;
  }

  if (typeof output === "object" && !Array.isArray(output)) {
    const obj = output as Record<string, unknown>;
    const ok = typeof obj.ok === "boolean" ? obj.ok : null;
    const providerId =
      typeof obj.provider_id === "string" && obj.provider_id.trim()
        ? obj.provider_id.trim()
        : null;
    const modelSlug =
      typeof obj.model_slug === "string" && obj.model_slug.trim()
        ? obj.model_slug.trim()
        : null;
    const failoverAttempts = Array.isArray(obj.failover_attempts)
      ? obj.failover_attempts
          .map((entry) => (typeof entry === "string" ? entry.trim() : String(entry ?? "").trim()))
          .filter(Boolean)
      : [];
    return { ok, providerId, modelSlug, failoverAttempts };
  }

  if (typeof output === "string") {
    const trimmed = output.trim();
    if (!trimmed) {
      return null;
    }
    try {
      const parsed = JSON.parse(trimmed) as unknown;
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return parseConsultOutput(parsed);
      }
      return null;
    } catch {
      const okFalse = /"ok"\s*:\s*false\b/.test(trimmed);
      const okTrue = /"ok"\s*:\s*true\b/.test(trimmed);
      const providerId = extractTruncatedJsonStringField(trimmed, "provider_id");
      const modelSlug = extractTruncatedJsonStringField(trimmed, "model_slug");
      const failoverAttempts = extractTruncatedFailoverAttempts(trimmed);
      if (!providerId && !modelSlug) {
        return null;
      }
      return {
        ok: okFalse ? false : okTrue ? true : null,
        providerId,
        modelSlug,
        failoverAttempts,
      };
    }
  }

  return null;
}

/** Extract provider and failover badge metadata from the last completed cloud.consult call. */
export function extractConsultProviderBadge(
  toolTraces: ToolTraceItem[] | null | undefined,
): ConsultProviderBadge | null {
  if (!Array.isArray(toolTraces) || toolTraces.length === 0) {
    return null;
  }

  for (let i = toolTraces.length - 1; i >= 0; i -= 1) {
    const item = toolTraces[i];
    if (!item || normalizeToolName(item.tool_name) !== "cloud.consult") {
      continue;
    }
    if (item.status !== "completed") {
      continue;
    }
    const parsed = parseConsultOutput(item.output);
    if (!parsed || parsed.ok === false) {
      continue;
    }

    const { providerId, modelSlug, failoverAttempts } = parsed;
    let label: string | null = null;
    if (modelSlug && modelSlug.startsWith("web_llm:")) {
      label = modelSlug;
    } else if (providerId) {
      label = providerId;
    } else if (modelSlug) {
      if (modelSlug.startsWith("cloud:")) {
        const parts = modelSlug.split(":");
        label = parts[1] || modelSlug;
      } else {
        label = modelSlug;
      }
    }

    if (!label) {
      continue;
    }

    const hasFailover = failoverAttempts.length > 0;
    const baseTooltip = modelSlug ? `Model: ${modelSlug}` : `Provider: ${label}`;
    const tooltip = hasFailover
      ? `${baseTooltip} · Failover (${failoverAttempts.length}): ${failoverAttempts.join("; ")}`
      : baseTooltip;

    return {
      label,
      providerId,
      modelSlug,
      hasFailover,
      failoverAttempts,
      tooltip,
    };
  }

  return null;
}

export interface TimelineEntry {
  key: string;
  kind: "user" | "assistant";
  message: MessageResponse;
  toolTrace: ToolTraceItem[];
  subagentBatches: SubagentBatchResponse[];
  reasoningContent: string | null;
  foldedMessageIds: string[];
  isIntermediateOnly: boolean;
}

export function mergeBatchLists(
  existing: SubagentBatchResponse[],
  incoming: SubagentBatchResponse[],
): SubagentBatchResponse[] {
  if (incoming.length === 0) {
    return existing;
  }
  const byId = new Map<string, SubagentBatchResponse>();
  for (const batch of existing) {
    byId.set(batch.id, batch);
  }
  for (const batch of incoming) {
    byId.set(batch.id, batch);
  }
  return Array.from(byId.values());
}

export function buildTimelineEntries(messages: MessageResponse[]): TimelineEntry[] {
  const entries: TimelineEntry[] = [];
  let pendingCalls: ToolTraceItem[] = [];
  let pendingBatches: SubagentBatchResponse[] = [];
  let pendingReasonings: string[] = [];
  let foldedIds: string[] = [];
  let lastIntermediateStub: MessageResponse | null = null;

  const flushIntermediate = () => {
    if (
      pendingCalls.length === 0 &&
      pendingBatches.length === 0 &&
      pendingReasonings.length === 0 &&
      !lastIntermediateStub
    ) {
      return;
    }
    const anchor = lastIntermediateStub ?? {
      id: `folded-${foldedIds[0] ?? entries.length}`,
      session_id: "",
      role: "assistant",
      content: "",
      reasoning_content: null,
      tool_calls_json: null,
      created_at: "",
    };
    entries.push({
      key: anchor.id,
      kind: "assistant",
      message: anchor,
      toolTrace: pendingCalls,
      subagentBatches: pendingBatches,
      reasoningContent: pendingReasonings.length > 0 ? pendingReasonings.join("\n\n") : null,
      foldedMessageIds: [...foldedIds],
      isIntermediateOnly: true,
    });
    pendingCalls = [];
    pendingBatches = [];
    pendingReasonings = [];
    foldedIds = [];
    lastIntermediateStub = null;
  };

  for (const msg of messages) {
    if (msg.role === "user") {
      flushIntermediate();
      entries.push({
        key: msg.id,
        kind: "user",
        message: msg,
        toolTrace: [],
        subagentBatches: [],
        reasoningContent: null,
        foldedMessageIds: [msg.id],
        isIntermediateOnly: false,
      });
      continue;
    }

    if (msg.role === "tool") {
      foldedIds.push(msg.id);
      if (Array.isArray(msg.subagent_batches) && msg.subagent_batches.length > 0) {
        pendingBatches = mergeBatchLists(pendingBatches, msg.subagent_batches);
      }
      const meta = parseJsonSafe(msg.tool_calls_json);
      const metaObj =
        meta && typeof meta === "object" && !Array.isArray(meta)
          ? (meta as Record<string, unknown>)
          : null;
      const toolCallId = typeof metaObj?.tool_call_id === "string" ? metaObj.tool_call_id : "";
      const rawName = typeof metaObj?.name === "string" ? metaObj.name : "tool";

      const parsedContent = parseJsonSafe(msg.content);
      const contentObj =
        parsedContent && typeof parsedContent === "object" && !Array.isArray(parsedContent)
          ? (parsedContent as Record<string, unknown>)
          : null;
      const inferredStatus =
        contentObj?.ok === false ||
        (typeof contentObj?.exit_code === "number" && contentObj.exit_code !== 0)
          ? "failed"
          : contentObj?.status === "awaiting_approval"
            ? "awaiting_approval"
            : "completed";

      let matched = toolCallId
        ? pendingCalls.find((c) => c.call_id === toolCallId)
        : undefined;
      if (!matched && toolCallId.startsWith("approval_")) {
        const approvalId = toolCallId.slice("approval_".length);
        if (approvalId) {
          matched = pendingCalls.find((c) => {
            if (typeof c.output !== "string") return false;
            const outObj = parseJsonSafe(c.output);
            return (
              outObj &&
              typeof outObj === "object" &&
              !Array.isArray(outObj) &&
              (outObj as Record<string, unknown>).approval_id === approvalId
            );
          });
        }
      }
      if (!matched) {
        matched = pendingCalls.find((c) => c.output === null);
      }
      if (matched) {
        matched.output = msg.content;
        if (
          matched.status === "running" ||
          matched.status === "pending" ||
          matched.status === "awaiting_approval"
        ) {
          matched.status = inferredStatus;
        }
      } else {
        pendingCalls.push({
          call_id: toolCallId || msg.id,
          tool_name: normalizeToolName(rawName),
          arguments: {},
          output: msg.content,
          tier: "pending",
          decision: "pending",
          duration_ms: null,
          status: inferredStatus,
        });
      }
      continue;
    }

    const isIntermediateStub =
      msg.role === "assistant" && Boolean(msg.tool_calls_json && msg.tool_calls_json.trim());

    if (isIntermediateStub) {
      foldedIds.push(msg.id);
      lastIntermediateStub = msg;
      if (Array.isArray(msg.subagent_batches) && msg.subagent_batches.length > 0) {
        pendingBatches = mergeBatchLists(pendingBatches, msg.subagent_batches);
      }
      if (msg.reasoning_content && msg.reasoning_content.trim()) {
        pendingReasonings.push(msg.reasoning_content.trim());
      }
      if (Array.isArray(msg.tool_trace) && msg.tool_trace.length > 0) {
        for (const item of msg.tool_trace) {
          pendingCalls.push({ ...item });
        }
      } else {
        const parsedCalls = parseJsonSafe(msg.tool_calls_json);
        if (Array.isArray(parsedCalls)) {
          parsedCalls.forEach((rawCall, idx) => {
            if (!rawCall || typeof rawCall !== "object") {
              return;
            }
            const callObj = rawCall as Record<string, unknown>;
            const fnObj =
              callObj.function && typeof callObj.function === "object"
                ? (callObj.function as Record<string, unknown>)
                : null;
            const callId =
              typeof callObj.id === "string"
                ? callObj.id
                : typeof callObj.call_id === "string"
                  ? callObj.call_id
                  : `${msg.id}-call-${idx}`;
            const rawName =
              typeof fnObj?.name === "string"
                ? fnObj.name
                : typeof callObj.tool_name === "string"
                  ? callObj.tool_name
                  : typeof callObj.name === "string"
                    ? callObj.name
                    : "tool";
            const rawArgs = fnObj?.arguments ?? callObj.arguments ?? {};
            const parsedArgs =
              typeof rawArgs === "string" ? (parseJsonSafe(rawArgs) ?? rawArgs) : rawArgs;
            pendingCalls.push({
              call_id: callId,
              tool_name: normalizeToolName(rawName),
              arguments: parsedArgs,
              output: null,
              tier: "pending",
              decision: "pending",
              duration_ms: null,
              status: "completed",
            });
          });
        }
      }
      continue;
    }

    const authoritativeTrace =
      Array.isArray(msg.tool_trace) && msg.tool_trace.length > 0
        ? msg.tool_trace
        : pendingCalls;
    const authoritativeBatches = mergeBatchLists(
      pendingBatches,
      Array.isArray(msg.subagent_batches) ? msg.subagent_batches : [],
    );
    const effectiveReasoning =
      msg.reasoning_content && msg.reasoning_content.trim()
        ? msg.reasoning_content
        : pendingReasonings.length > 0
          ? pendingReasonings.join("\n\n")
          : null;
    foldedIds.push(msg.id);
    entries.push({
      key: msg.id,
      kind: "assistant",
      message: msg,
      toolTrace: authoritativeTrace,
      subagentBatches: authoritativeBatches,
      reasoningContent: effectiveReasoning,
      foldedMessageIds: [...foldedIds],
      isIntermediateOnly: false,
    });
    pendingCalls = [];
    pendingBatches = [];
    pendingReasonings = [];
    foldedIds = [];
    lastIntermediateStub = null;
  }

  flushIntermediate();
  return entries;
}
