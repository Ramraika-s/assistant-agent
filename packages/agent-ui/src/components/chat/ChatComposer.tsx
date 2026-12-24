import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type ClipboardEvent,
  type KeyboardEvent,
} from "react";
import {
  ArrowUp,
  ChevronDown,
  Folder,
  FolderPlus,
  GitBranch,
  Mic,
  Plus,
  Square,
  X,
} from "lucide-react";

import { useSpeechRecognition } from "../../hooks/useSpeechRecognition";
import { usePopoverClamp } from "../../hooks/usePopoverClamp";
import type {
  AgentsMdSummary,
  CodingMode,
  ConnectorItem,
  ModelProfileSummary,
  PermissionMode,
  SessionMode,
  SkillSummaryResponse,
  SkillWarning,
  SlashCommandItem,
  ThinkingLevel,
  UploadImageRequest,
  UploadImageResponse,
  WebLlmStatusResponse,
  WorkspaceAttachmentResponse,
  WorkspaceRepoResponse,
} from "../../types";
import {
  ComposerAutocomplete,
  detectActiveTrigger,
  extractInlineFileConnectors,
  type AutocompleteOption,
} from "../ComposerAutocomplete";
import {
  AgentsMdPill,
  SkillSourceBadge,
  WorkspaceWarningsBanner,
} from "../WorkspaceContextBadges";
import {
  detectWebLlmMention,
  formatSizeShort,
  getThinkingOptions,
  normalizeSessionReasoningEffort,
  readBlobAsBase64,
  THINKING_OPTION_LABELS,
  WEB_LLM_AUTOCOMPLETE_CONNECTORS,
} from "./chatUtils";
import { LocalPermissionsPopover } from "./LocalPermissionsPopover";
import { ModelPickerPopover } from "./ModelPickerPopover";

export interface ExtraSlashCommand extends SlashCommandItem {
  onExecute?: (args: string) => Promise<void> | void;
}

const BUILTIN_SLASH_COMMANDS: SlashCommandItem[] = [
  {
    name: "plan",
    command: "/plan",
    argument_hint: "[prompt]",
    description: "Switch to Plan mode (read-only exploration)",
  },
  {
    name: "ask",
    command: "/ask",
    argument_hint: "[prompt]",
    description: "Switch to Ask mode (approve writes & commands)",
  },
  {
    name: "code",
    command: "/code",
    argument_hint: "[prompt]",
    description: "Switch to Code mode (write inside active workspace)",
  },
  {
    name: "orch",
    command: "/orch",
    argument_hint: "[prompt]",
    description: "Switch to Orchestrator mode (multi-agent delegation)",
  },
  {
    name: "new",
    command: "/new",
    argument_hint: "",
    description: "Start a fresh chat session",
  },
  {
    name: "compact",
    command: "/compact",
    argument_hint: "",
    description: "Compact older messages to free context",
  },
];

const CODING_MODE_META: Record<CodingMode, { label: string; description: string }> = {
  plan: { label: "Plan", description: "Read-only exploration & planning" },
  ask: { label: "Ask", description: "Approve file writes and commands" },
  code: { label: "Code", description: "Edit files directly in workspace" },
};

function folderBasename(rawPath: string): string {
  const parts = rawPath.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] ?? rawPath;
}

export interface ChatComposerProps {
  draft: string;
  onChangeDraft: (next: string) => void;
  sessionMode: SessionMode;
  updatingMode: boolean;
  onChangeSessionMode?: (mode: SessionMode) => Promise<void> | void;
  codingMode: CodingMode;
  updatingCodingMode: boolean;
  onChangeCodingMode?: (mode: CodingMode) => Promise<void> | void;
  permissionMode?: PermissionMode;
  updatingPermissionMode?: boolean;
  onChangePermissionMode?: (mode: PermissionMode) => Promise<void> | void;
  autoApplyEdits?: boolean;
  onChangeAutoApplyEdits?: (enabled: boolean) => Promise<void> | void;
  restrictCodeMode?: boolean;
  restrictAutoApply?: boolean;
  workspacePath?: string | null;
  workspaceBranch?: string | null;
  agentsMd?: AgentsMdSummary | null;
  workspaceWarnings?: SkillWarning[];
  onAttachFolder?: () => void;
  onClearWorkspaceFolder?: () => void;
  onNewChat?: () => Promise<void> | void;
  onCompactSession?: () => Promise<void> | void;
  models: ModelProfileSummary[];
  selectedProfile: string;
  onSelectProfile: (profile: string) => void;
  selectedModelUnavailable?: boolean;
  webLlmMainActive: boolean;
  onSelectWebLlmMain?: (active: boolean) => void;
  reasoningEffort: ThinkingLevel;
  onChangeReasoningEffort: (effort: ThinkingLevel) => void;
  sending: boolean;
  stopping: boolean;
  localGpuLocked: boolean;
  currentModelPool: string;
  onStopRun?: (sessionId?: string) => Promise<void>;
  onSendMessage: (
    content: string,
    attachments?: string[],
    options?: { activeSkills?: string[]; connectors?: string[] },
  ) => Promise<boolean | void>;
  onUploadImage: (payload: UploadImageRequest) => Promise<UploadImageResponse>;
  workspaceAttachments: WorkspaceAttachmentResponse[];
  workspaceRepos: WorkspaceRepoResponse[];
  onUploadWorkspaceFile?: (file: File) => Promise<void>;
  onDeleteWorkspaceAttachment?: (attachmentId: string) => Promise<void>;
  onOpenCloneModal?: () => void;
  onUnshallowWorkspaceRepo?: (repoId: string) => Promise<void>;
  onDetachWorkspaceRepo?: (repoId: string) => Promise<void>;
  onDeleteWorkspaceRepo?: (repoId: string) => Promise<void>;
  availableSkills: SkillSummaryResponse[];
  connectors: ConnectorItem[];
  slashCommands: SlashCommandItem[];
  extraSlashCommands?: ExtraSlashCommand[];
  pinnedSkills: string[];
  onUpdatePinnedSkills?: (nextSlugs: string[]) => Promise<void>;
  webLlmStatus: WebLlmStatusResponse | null;
  onOpenBrowser?: () => void;
  visionOpen: boolean;
  onToggleVision?: () => void;
  contextChips?: Array<{ id: string; label: string; title?: string }>;
  onRemoveContextChip?: (id: string) => void;
  focusNonce?: number;
  pauseHint?: string | null;
  onDismissPauseHint?: () => void;
  liveStatusLabel?: string | null;
  enableDictation?: boolean;
}

export function ChatComposer({
  draft,
  onChangeDraft,
  sessionMode,
  updatingMode,
  onChangeSessionMode,
  codingMode,
  updatingCodingMode,
  onChangeCodingMode,
  permissionMode = "request_review",
  updatingPermissionMode = false,
  onChangePermissionMode,
  autoApplyEdits = false,
  onChangeAutoApplyEdits,
  restrictCodeMode = false,
  restrictAutoApply = false,
  workspacePath = null,
  workspaceBranch = null,
  agentsMd = null,
  workspaceWarnings = [],
  onAttachFolder,
  onClearWorkspaceFolder,
  onNewChat,
  onCompactSession,
  models,
  selectedProfile,
  onSelectProfile,
  selectedModelUnavailable = false,
  webLlmMainActive,
  onSelectWebLlmMain,
  reasoningEffort,
  onChangeReasoningEffort,
  sending,
  stopping,
  localGpuLocked,
  currentModelPool,
  onStopRun,
  onSendMessage,
  onUploadImage,
  workspaceAttachments,
  workspaceRepos,
  onUploadWorkspaceFile,
  onDeleteWorkspaceAttachment,
  onOpenCloneModal,
  onUnshallowWorkspaceRepo,
  onDetachWorkspaceRepo,
  onDeleteWorkspaceRepo,
  availableSkills,
  connectors,
  slashCommands,
  extraSlashCommands = [],
  pinnedSkills,
  onUpdatePinnedSkills,
  webLlmStatus,
  onOpenBrowser,
  visionOpen,
  onToggleVision,
  contextChips = [],
  onRemoveContextChip,
  focusNonce,
  pauseHint = null,
  onDismissPauseHint,
  liveStatusLabel = null,
  enableDictation = true,
}: ChatComposerProps) {
  const [cursorPos, setCursorPos] = useState(0);
  const [highlightedIndex, setHighlightedIndex] = useState(0);
  const [dismissedTriggerKey, setDismissedTriggerKey] = useState<string | null>(null);
  const [activeSkills, setActiveSkills] = useState<string[]>([]);
  const [activeConnectors, setActiveConnectors] = useState<string[]>([]);
  const [pinningSlug, setPinningSlug] = useState<string | null>(null);
  const [attachments, setAttachments] = useState<string[]>([]);
  const [localPathDraft, setLocalPathDraft] = useState("");
  const [uploadingImage, setUploadingImage] = useState(false);
  const [uploadingWorkspaceFile, setUploadingWorkspaceFile] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [plusMenuOpen, setPlusMenuOpen] = useState(false);
  const [modeMenuOpen, setModeMenuOpen] = useState(false);
  const [confirmDeleteAttId, setConfirmDeleteAttId] = useState<string | null>(null);
  const [confirmDeleteRepoId, setConfirmDeleteRepoId] = useState<string | null>(null);
  const [expandedTreeRepoId, setExpandedTreeRepoId] = useState<string | null>(null);
  const [busyRepoId, setBusyRepoId] = useState<string | null>(null);

  const composerInputRef = useRef<HTMLTextAreaElement | null>(null);
  const pendingSelectionRef = useRef<number | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const workspaceFileInputRef = useRef<HTMLInputElement | null>(null);
  const plusImageInputRef = useRef<HTMLInputElement | null>(null);
  const plusMenuRef = useRef<HTMLDivElement | null>(null);
  const plusPopoverRef = useRef<HTMLDivElement | null>(null);
  const modeMenuRef = useRef<HTMLDivElement | null>(null);
  const modePopoverRef = useRef<HTMLDivElement | null>(null);
  const dictationBaseDraftRef = useRef<string>("");

  usePopoverClamp(plusPopoverRef, plusMenuOpen);
  usePopoverClamp(modePopoverRef, modeMenuOpen);

  const stt = useSpeechRecognition({
    enabled: enableDictation,
    lang: "en-IN",
    onTranscript: ({ combinedText }) => {
      const base = dictationBaseDraftRef.current;
      const sep = base && combinedText && !/\s$/.test(base) ? " " : "";
      const nextDraft = `${base}${sep}${combinedText}`;
      onChangeDraft(nextDraft);
      setCursorPos(nextDraft.length);
    },
  });

  // Auto-grow textarea height smoothly as the user types.
  useLayoutEffect(() => {
    const el = composerInputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 220)}px`;
  }, [draft]);

  // Focus empty composer after Soft Stop / pause when requested by parent.
  useEffect(() => {
    if (focusNonce && focusNonce > 0 && !sending) {
      composerInputRef.current?.focus();
    }
  }, [focusNonce, sending]);

  useEffect(() => {
    if (!plusMenuOpen) {
      return;
    }
    const onDocMouseDown = (event: MouseEvent) => {
      if (plusMenuRef.current && !plusMenuRef.current.contains(event.target as Node)) {
        setPlusMenuOpen(false);
      }
    };
    const onDocKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        setPlusMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", onDocMouseDown);
    document.addEventListener("keydown", onDocKeyDown);
    return () => {
      document.removeEventListener("mousedown", onDocMouseDown);
      document.removeEventListener("keydown", onDocKeyDown);
    };
  }, [plusMenuOpen]);

  useEffect(() => {
    if (!modeMenuOpen) {
      return;
    }
    const onDocMouseDown = (event: MouseEvent) => {
      if (modeMenuRef.current && !modeMenuRef.current.contains(event.target as Node)) {
        setModeMenuOpen(false);
      }
    };
    const onDocKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        setModeMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", onDocMouseDown);
    document.addEventListener("keydown", onDocKeyDown);
    return () => {
      document.removeEventListener("mousedown", onDocMouseDown);
      document.removeEventListener("keydown", onDocKeyDown);
    };
  }, [modeMenuOpen]);

  const activeModel = models.find((m) => m.name === selectedProfile);
  const thinkingOptions = getThinkingOptions(activeModel);
  const resolvedThinkingValue = thinkingOptions.includes(reasoningEffort)
    ? reasoningEffort
    : (activeModel?.default_thinking ?? thinkingOptions[0] ?? reasoningEffort);
  const supportsVision = Boolean(activeModel?.supports_vision);
  const sendBlockedByUnavailableModel = selectedModelUnavailable && !webLlmMainActive;

  const mergedSlashCommands = useMemo(() => {
    const map = new Map<string, SlashCommandItem>();
    for (const cmd of BUILTIN_SLASH_COMMANDS) {
      map.set(cmd.command.toLowerCase(), cmd);
    }
    for (const cmd of slashCommands) {
      map.set(cmd.command.toLowerCase(), cmd);
    }
    for (const cmd of extraSlashCommands) {
      map.set(cmd.command.toLowerCase(), cmd);
    }
    return Array.from(map.values());
  }, [slashCommands, extraSlashCommands]);

  const uploadBlob = async (blob: Blob, filename: string) => {
    const mime = blob.type;
    if (mime !== "image/png" && mime !== "image/jpeg" && mime !== "image/webp") {
      setUploadError("Only PNG, JPEG, or WEBP images are supported.");
      return;
    }
    if (attachments.length >= 4) {
      setUploadError("Maximum of 4 image attachments per message.");
      return;
    }
    setUploadingImage(true);
    setUploadError(null);
    try {
      const dataBase64 = await readBlobAsBase64(blob);
      const uploaded = await onUploadImage({
        filename,
        mime_type: mime,
        data_base64: dataBase64,
      });
      setAttachments((prev) => (prev.includes(uploaded.path) ? prev : [...prev, uploaded.path]));
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : String(err));
    } finally {
      setUploadingImage(false);
    }
  };

  const handleFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    await uploadBlob(file, file.name);
  };

  const handleWorkspaceFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || !onUploadWorkspaceFile) return;
    setUploadingWorkspaceFile(true);
    setUploadError(null);
    try {
      await onUploadWorkspaceFile(file);
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : String(err));
    } finally {
      setUploadingWorkspaceFile(false);
    }
  };

  const handlePlusImageChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (supportsVision) {
      await uploadBlob(file, file.name);
      return;
    }
    if (!onUploadWorkspaceFile) return;
    setUploadingWorkspaceFile(true);
    setUploadError(null);
    try {
      await onUploadWorkspaceFile(file);
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : String(err));
    } finally {
      setUploadingWorkspaceFile(false);
    }
  };

  const handlePaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    if (!supportsVision || !event.clipboardData) return;
    for (const item of Array.from(event.clipboardData.items)) {
      if (item.kind === "file" && item.type.startsWith("image/")) {
        const blob = item.getAsFile();
        if (blob) {
          event.preventDefault();
          void uploadBlob(blob, blob.name || "pasted-image.png");
          break;
        }
      }
    }
  };

  const handleAddLocalPath = () => {
    const cleaned = localPathDraft.trim();
    if (!cleaned) return;
    if (attachments.length >= 4) {
      setUploadError("Maximum of 4 image attachments per message.");
      return;
    }
    setUploadError(null);
    setAttachments((prev) => (prev.includes(cleaned) ? prev : [...prev, cleaned]));
    setLocalPathDraft("");
  };

  const activeTrigger = detectActiveTrigger(draft, cursorPos);
  const triggerKey = activeTrigger
    ? `${activeTrigger.trigger}:${activeTrigger.start}:${activeTrigger.query}`
    : null;

  const autocompleteOptions: AutocompleteOption[] = (() => {
    if (!activeTrigger) return [];
    const q = activeTrigger.query.trim().toLowerCase();
    if (activeTrigger.trigger === "/") {
      const cmdOpts: AutocompleteOption[] = mergedSlashCommands
        .filter(
          (cmd) =>
            !q ||
            cmd.name.toLowerCase().includes(q) ||
            cmd.command.toLowerCase().includes(q) ||
            cmd.description.toLowerCase().includes(q),
        )
        .map((cmd) => ({
          id: cmd.name,
          key: `cmd:${cmd.name}`,
          label: cmd.command,
          badge: "Command",
          badgeTone: "command",
          description: cmd.description,
          kind: "command",
          argumentHint: cmd.argument_hint,
          command: cmd.command,
        }));
      const skillOpts: AutocompleteOption[] = availableSkills
        .filter((s) => s.enabled && !s.parse_error)
        .filter(
          (s) =>
            !q ||
            s.slug.toLowerCase().includes(q) ||
            s.name.toLowerCase().includes(q) ||
            s.description.toLowerCase().includes(q),
        )
        .map((s) => ({
          id: s.slug,
          key: `skill:${s.slug}`,
          label: `/${s.slug}`,
          badge: "Skill",
          badgeTone: "skill",
          description: s.description,
          kind: "skill",
          argumentHint: s.argument_hint,
          slug: s.slug,
          skillSource: s.source ?? "system",
          skillResources: s.resources ?? s.references ?? [],
        }));
      return [...cmdOpts, ...skillOpts];
    }

    const backendOpts: AutocompleteOption[] = connectors
      .filter(
        (c) =>
          !q ||
          c.id.toLowerCase().includes(q) ||
          c.mention.toLowerCase().includes(q) ||
          c.label.toLowerCase().includes(q) ||
          c.description.toLowerCase().includes(q),
      )
      .map((c) => ({
        id: c.id,
        key: `conn:${c.id}`,
        label: c.mention,
        badge: c.kind === "mcp" ? `MCP · ${c.tool_count} tools` : "Built-in",
        badgeTone: c.kind === "mcp" ? "mcp" : "builtin",
        description: c.description,
        kind: "connector",
        requiresArgument: c.requires_argument,
        argumentHint: c.argument_hint,
        connectorId: c.id,
      }));
    const seenIds = new Set(backendOpts.map((opt) => opt.id));
    const webLlmOpts = WEB_LLM_AUTOCOMPLETE_CONNECTORS.filter(
      (opt) =>
        !seenIds.has(opt.id) &&
        (!q ||
          opt.id.toLowerCase().includes(q) ||
          opt.label.toLowerCase().includes(q) ||
          opt.description.toLowerCase().includes(q)),
    );
    return [...backendOpts, ...webLlmOpts];
  })();

  const webLlmMentionInfo = useMemo(
    () => detectWebLlmMention(draft, activeConnectors),
    [draft, activeConnectors],
  );

  const autocompleteOpen =
    Boolean(activeTrigger) &&
    autocompleteOptions.length > 0 &&
    dismissedTriggerKey !== triggerKey;

  useEffect(() => {
    setHighlightedIndex(0);
  }, [triggerKey]);

  useLayoutEffect(() => {
    if (pendingSelectionRef.current === null) return;
    const pos = pendingSelectionRef.current;
    pendingSelectionRef.current = null;
    const el = composerInputRef.current;
    if (el) {
      el.focus();
      el.setSelectionRange(pos, pos);
    }
  }, [draft]);

  useEffect(() => {
    if (!autocompleteOpen) return;
    const onDocKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        setDismissedTriggerKey(triggerKey);
      }
    };
    document.addEventListener("keydown", onDocKeyDown);
    return () => document.removeEventListener("keydown", onDocKeyDown);
  }, [autocompleteOpen, triggerKey]);

  const stripTriggerToken = (start: number, end: number, replacement = ""): string => {
    const before = draft.slice(0, start);
    const after = draft.slice(end);
    const combined = `${before}${replacement}${after}`;
    return replacement ? combined : combined.replace(/[ \t]{2,}/g, " ").replace(/^\s+/, "");
  };

  const handleSelectAutocomplete = (opt: AutocompleteOption) => {
    if (!activeTrigger) return;
    const { start, end } = activeTrigger;
    let nextDraft = draft;
    let nextCursor = start;

    if (opt.kind === "command" && opt.command) {
      const insertText = `${opt.command} `;
      nextDraft = `${draft.slice(0, start)}${insertText}${draft.slice(end)}`;
      nextCursor = start + insertText.length;
    } else if (opt.kind === "skill" && opt.slug) {
      const slug = opt.slug;
      if (!pinnedSkills.includes(slug)) {
        setActiveSkills((prev) => (prev.includes(slug) ? prev : [...prev, slug]));
      }
      nextDraft = stripTriggerToken(start, end);
      nextCursor = Math.min(start, nextDraft.length);
    } else if (opt.kind === "connector" && opt.connectorId) {
      if (opt.requiresArgument) {
        const insertText = `@${opt.connectorId}:`;
        nextDraft = `${draft.slice(0, start)}${insertText}${draft.slice(end)}`;
        nextCursor = start + insertText.length;
      } else {
        const cid = opt.connectorId;
        setActiveConnectors((prev) => (prev.includes(cid) ? prev : [...prev, cid]));
        nextDraft = stripTriggerToken(start, end);
        nextCursor = Math.min(start, nextDraft.length);
      }
    }

    pendingSelectionRef.current = nextCursor;
    onChangeDraft(nextDraft);
    setCursorPos(nextCursor);
    setDismissedTriggerKey(null);
  };

  const handlePinSkill = async (slug: string) => {
    if (!onUpdatePinnedSkills || pinningSlug) return;
    setPinningSlug(slug);
    try {
      const next = pinnedSkills.includes(slug) ? pinnedSkills : [...pinnedSkills, slug];
      await onUpdatePinnedSkills(next);
      setActiveSkills((prev) => prev.filter((item) => item !== slug));
    } finally {
      setPinningSlug(null);
    }
  };

  const handleUnpinSkill = async (slug: string) => {
    if (!onUpdatePinnedSkills || pinningSlug) return;
    setPinningSlug(slug);
    try {
      await onUpdatePinnedSkills(pinnedSkills.filter((item) => item !== slug));
    } finally {
      setPinningSlug(null);
    }
  };

  const tryExecuteSlashCommand = async (rawTrimmed: string): Promise<string | null | undefined> => {
    const match = /^\/([a-zA-Z0-9_-]+)(?:\s+([\s\S]*))?$/.exec(rawTrimmed);
    if (!match) {
      return rawTrimmed;
    }
    const name = match[1].toLowerCase();
    const rest = (match[2] ?? "").trim();

    const custom = extraSlashCommands.find(
      (cmd) => cmd.name.toLowerCase() === name || cmd.command.toLowerCase() === `/${name}`,
    );
    if (custom?.onExecute) {
      await custom.onExecute(rest);
      return null;
    }

    if (name === "plan" || name === "ask" || name === "code") {
      if (name === "code" && restrictCodeMode) {
        return rest ? rest : null;
      }
      await onChangeCodingMode?.(name);
      return rest ? rest : null;
    }
    if (name === "orch") {
      await onChangeSessionMode?.("orchestrator");
      return rest ? rest : null;
    }
    if (name === "new" && !rest && onNewChat) {
      await onNewChat();
      return null;
    }
    if (name === "compact" && !rest && onCompactSession) {
      await onCompactSession();
      return null;
    }
    return rawTrimmed;
  };

  const submitDraft = async () => {
    const trimmed = draft.trim();
    if (!trimmed || sending || uploadingImage || localGpuLocked) {
      return;
    }

    // Allow slash commands that only change mode/session even if model is unavailable.
    const isStandaloneBuiltinCmd = /^\/(plan|ask|code|orch|new|compact)$/i.test(trimmed);
    if (!isStandaloneBuiltinCmd && sendBlockedByUnavailableModel) {
      return;
    }

    if (stt.isListening) {
      stt.stop();
    }
    dictationBaseDraftRef.current = "";

    const slashOutcome = await tryExecuteSlashCommand(trimmed);
    if (slashOutcome === null) {
      onChangeDraft("");
      setCursorPos(0);
      setDismissedTriggerKey(null);
      return;
    }
    const finalInput = slashOutcome ?? trimmed;
    if (sendBlockedByUnavailableModel) {
      return;
    }

    const { cleanedText, fileConnectors } = extractInlineFileConnectors(finalInput);
    const outgoingConnectors = [...activeConnectors];
    if (webLlmMainActive && !outgoingConnectors.includes("web_llm")) {
      outgoingConnectors.push("web_llm");
    }
    for (const fc of fileConnectors) {
      if (!outgoingConnectors.includes(fc)) {
        outgoingConnectors.push(fc);
      }
    }
    const previousDraft = draft;
    const previousCursorPos = cursorPos;
    const previousSkills = [...activeSkills];
    const previousConnectors = [...activeConnectors];
    const previousAttachments = [...attachments];
    const outgoingSkills = [...activeSkills];
    const outgoingAttachments = supportsVision ? [...attachments] : [];
    onChangeDraft("");
    setCursorPos(0);
    setActiveSkills([]);
    setActiveConnectors([]);
    setDismissedTriggerKey(null);
    if (supportsVision) {
      setAttachments([]);
    }
    setUploadError(null);
    const sendResult = await onSendMessage(cleanedText, outgoingAttachments, {
      activeSkills: outgoingSkills,
      connectors: outgoingConnectors,
    });
    if (sendResult === false) {
      onChangeDraft(previousDraft);
      setCursorPos(previousCursorPos);
      setActiveSkills(previousSkills);
      setActiveConnectors(previousConnectors);
      if (supportsVision) {
        setAttachments(previousAttachments);
      }
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (autocompleteOpen) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        setHighlightedIndex((prev) => (prev + 1) % autocompleteOptions.length);
        return;
      }
      if (event.key === "ArrowUp") {
        event.preventDefault();
        setHighlightedIndex(
          (prev) => (prev - 1 + autocompleteOptions.length) % autocompleteOptions.length,
        );
        return;
      }
      if (event.key === "Tab" || (event.key === "Enter" && !event.shiftKey)) {
        event.preventDefault();
        const chosen = autocompleteOptions[highlightedIndex] ?? autocompleteOptions[0];
        if (chosen) {
          handleSelectAutocomplete(chosen);
        }
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        setDismissedTriggerKey(triggerKey);
        return;
      }
    }

    if (event.key === " ") {
      const pos = event.currentTarget.selectionStart ?? draft.length;
      const before = draft.slice(0, pos);
      const match = before.match(/(^|\s)@file:([^\s]+)$/);
      if (match) {
        event.preventDefault();
        const fileToken = `file:${match[2]}`;
        setActiveConnectors((prev) => (prev.includes(fileToken) ? prev : [...prev, fileToken]));
        const tokenStart = pos - `@file:${match[2]}`.length;
        const nextDraft = `${draft.slice(0, tokenStart)}${draft.slice(pos)}`.replace(/^\s+/, "");
        const nextCursor = Math.min(tokenStart, nextDraft.length);
        onChangeDraft(nextDraft);
        setCursorPos(nextCursor);
        return;
      }
    }

    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void submitDraft();
    }
  };

  const cleanWorkspacePath = workspacePath?.trim() || null;
  const hasImageAttachments =
    attachments.length > 0 || workspaceAttachments.some((att) => att.is_image);
  const skillsBySlug = useMemo(
    () => new Map(availableSkills.map((s) => [s.slug, s])),
    [availableSkills],
  );

  return (
    <div className="chat-composer-dock">
      <form
        className="chat-composer-card"
        onSubmit={(e) => {
          e.preventDefault();
          void submitDraft();
        }}
      >
        {/* Optional Top Workspace Shelf — hidden when workspacePath is null */}
        {cleanWorkspacePath && (
          <div className="agent-workspace-shelf" aria-label="Active workspace">
            <span className="agent-workspace-pill" title={cleanWorkspacePath}>
              <Folder size={12} aria-hidden="true" />
              <span className="agent-workspace-pill-name">
                {folderBasename(cleanWorkspacePath)}
              </span>
            </span>
            {workspaceBranch && (
              <span className="agent-workspace-branch-pill" title={`Branch: ${workspaceBranch}`}>
                <GitBranch size={11} aria-hidden="true" />
                <span>{workspaceBranch}</span>
              </span>
            )}
            <AgentsMdPill agentsMd={agentsMd} />
            <div className="agent-workspace-shelf-actions">
              {onAttachFolder && (
                <button
                  type="button"
                  className="agent-workspace-shelf-btn"
                  title="Change attached folder"
                  onClick={onAttachFolder}
                >
                  Change
                </button>
              )}
              {onClearWorkspaceFolder && (
                <button
                  type="button"
                  className="agent-workspace-shelf-btn is-icon"
                  aria-label="Detach workspace folder"
                  title="Detach workspace folder"
                  onClick={onClearWorkspaceFolder}
                >
                  <X size={12} aria-hidden="true" />
                </button>
              )}
            </div>
          </div>
        )}

        {workspaceWarnings.length > 0 && (
          <WorkspaceWarningsBanner warnings={workspaceWarnings} />
        )}

        <label className="sr-only" htmlFor="console-workspace-file-input">
          Upload workspace file
        </label>
        <input
          ref={workspaceFileInputRef}
          id="console-workspace-file-input"
          name="workspace_file"
          type="file"
          accept=".pdf,.docx,.xlsx,.xlsm,.csv,.tsv,.md,.txt,.json,.yaml,.yml,.toml,.py,.ts,.tsx,.js,.jsx,.html,.css,.sh,.sql,.xml,.ini,.cfg,.log,.rs,.go,.c,.cpp,.h,.java,.rb,image/*"
          className="sr-only"
          onChange={(e) => void handleWorkspaceFileChange(e)}
          disabled={sending || uploadingWorkspaceFile}
        />

        <label className="sr-only" htmlFor="console-plus-image-input">
          Attach image via plus menu
        </label>
        <input
          ref={plusImageInputRef}
          id="console-plus-image-input"
          name="plus_image_file"
          type="file"
          accept="image/*"
          className="sr-only"
          onChange={(e) => void handlePlusImageChange(e)}
          disabled={sending || uploadingImage || uploadingWorkspaceFile}
        />

        {(workspaceAttachments.length > 0 || workspaceRepos.length > 0) && (
          <div className="workspace-chips-strip" aria-label="Session workspace attachments and repos">
            {workspaceAttachments.map((att) => {
              const isConfirming = confirmDeleteAttId === att.id;
              return (
                <div key={att.id} className="workspace-chip">
                  <span className="pill pill-neutral">{att.file_type.toUpperCase()}</span>
                  <span className="workspace-chip-name" title={att.abs_path}>
                    {att.filename}
                  </span>
                  <span className="workspace-chip-meta">{formatSizeShort(att.size_bytes)}</span>
                  {att.parse_error && (
                    <span className="pill pill-err" title={att.parse_error}>
                      Parse Error
                    </span>
                  )}
                  {onDeleteWorkspaceAttachment &&
                    (isConfirming ? (
                      <>
                        <button
                          type="button"
                          className="btn-deny btn-xs"
                          onClick={() => {
                            setConfirmDeleteAttId(null);
                            void onDeleteWorkspaceAttachment(att.id);
                          }}
                        >
                          Confirm
                        </button>
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          onClick={() => setConfirmDeleteAttId(null)}
                        >
                          Cancel
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="attachment-chip-remove"
                        aria-label={`Delete workspace file ${att.filename}`}
                        onClick={() => setConfirmDeleteAttId(att.id)}
                      >
                        ×
                      </button>
                    ))}
                </div>
              );
            })}

            {workspaceRepos.map((repo) => {
              const isConfirming = confirmDeleteRepoId === repo.id;
              const isTreeOpen = expandedTreeRepoId === repo.id;
              const isBusy = busyRepoId === repo.id;
              return (
                <div key={repo.id} className="workspace-chip workspace-chip-repo">
                  <div className="workspace-repo-row">
                    <span className={`pill ${repo.is_full_clone ? "pill-ok" : "pill-amber"}`}>
                      {repo.is_full_clone ? "full" : "shallow"}
                    </span>
                    <strong className="workspace-chip-name" title={repo.local_path}>
                      {repo.owner}/{repo.repo}
                    </strong>
                    <span className="workspace-chip-meta">{repo.file_count} files</span>
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-expanded={isTreeOpen}
                      onClick={() =>
                        setExpandedTreeRepoId((prev) => (prev === repo.id ? null : repo.id))
                      }
                    >
                      {isTreeOpen ? "Hide Tree" : "Tree"}
                    </button>
                    {!repo.is_full_clone && onUnshallowWorkspaceRepo && (
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        disabled={isBusy}
                        onClick={() => {
                          setBusyRepoId(repo.id);
                          void onUnshallowWorkspaceRepo(repo.id).finally(() => setBusyRepoId(null));
                        }}
                      >
                        {isBusy ? "Fetching..." : "Full Clone"}
                      </button>
                    )}
                    {onDetachWorkspaceRepo && (
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        disabled={isBusy}
                        onClick={() => void onDetachWorkspaceRepo(repo.id)}
                      >
                        Detach
                      </button>
                    )}
                    {onDeleteWorkspaceRepo &&
                      (isConfirming ? (
                        <>
                          <button
                            type="button"
                            className="btn-deny btn-xs"
                            disabled={isBusy}
                            onClick={() => {
                              setConfirmDeleteRepoId(null);
                              void onDeleteWorkspaceRepo(repo.id);
                            }}
                          >
                            Confirm
                          </button>
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            onClick={() => setConfirmDeleteRepoId(null)}
                          >
                            Cancel
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          onClick={() => setConfirmDeleteRepoId(repo.id)}
                        >
                          Delete Clone
                        </button>
                      ))}
                  </div>
                  {isTreeOpen && (
                    <div className="workspace-tree-drawer">
                      <pre className="mono-preview workspace-tree-pre">
                        {repo.tree_text || "(empty repository)"}
                      </pre>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        <label className="sr-only" htmlFor="composer-image-upload">
          Upload image
        </label>
        <input
          ref={fileInputRef}
          id="composer-image-upload"
          name="composer_image_upload"
          type="file"
          accept="image/png,image/jpeg,image/webp"
          className="sr-only"
          onChange={(e) => void handleFileChange(e)}
          disabled={sending || uploadingImage}
        />

        {uploadError && (
          <div className="upload-error-text" role="status">
            {uploadError}
          </div>
        )}

        {attachments.length > 0 && (
          <div className="attachment-chips" aria-label="Attached images">
            {attachments.map((att) => (
              <span key={att} className="attachment-chip">
                <span className="attachment-chip-label">{att}</span>
                <button
                  type="button"
                  className="attachment-chip-remove"
                  aria-label={`Remove attachment ${att}`}
                  onClick={() =>
                    setAttachments((prev) => prev.filter((item) => item !== att))
                  }
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        )}

        {(contextChips.length > 0 ||
          pinnedSkills.length > 0 ||
          activeSkills.length > 0 ||
          activeConnectors.length > 0) && (
          <div className="composer-chips-bar" aria-label="Active skills and connectors">
            {contextChips.map((chip) => (
              <span
                key={`ctx:${chip.id}`}
                className="composer-chip composer-chip-connector composer-chip-context"
                title={chip.title}
              >
                <code>{chip.label}</code>
                {onRemoveContextChip && (
                  <button
                    type="button"
                    className="attachment-chip-remove"
                    aria-label={`Remove context ${chip.label}`}
                    onClick={() => onRemoveContextChip(chip.id)}
                  >
                    ×
                  </button>
                )}
              </span>
            ))}
            {pinnedSkills.map((slug) => {
              const meta = skillsBySlug.get(slug);
              const res = meta?.resources ?? meta?.references ?? [];
              const chipTitle = res.length > 0 ? `Resources: ${res.join(", ")}` : meta?.description;
              return (
                <span
                  key={`pinned:${slug}`}
                  className="composer-chip composer-chip-pinned"
                  title={chipTitle}
                >
                  <span className="pill pill-ok">Pinned</span>
                  <code>/{slug}</code>
                  <SkillSourceBadge source={meta?.source ?? "system"} resources={res} />
                  {onUpdatePinnedSkills && (
                    <button
                      type="button"
                      className="attachment-chip-remove"
                      aria-label={`Unpin skill ${slug}`}
                      disabled={pinningSlug === slug}
                      onClick={() => void handleUnpinSkill(slug)}
                    >
                      ×
                    </button>
                  )}
                </span>
              );
            })}

            {activeSkills.map((slug) => {
              const meta = skillsBySlug.get(slug);
              const res = meta?.resources ?? meta?.references ?? [];
              const chipTitle = res.length > 0 ? `Resources: ${res.join(", ")}` : meta?.description;
              return (
                <span
                  key={`skill:${slug}`}
                  className="composer-chip composer-chip-skill"
                  title={chipTitle}
                >
                  <code>/{slug}</code>
                  <SkillSourceBadge source={meta?.source ?? "system"} resources={res} />
                  {onUpdatePinnedSkills && (
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      disabled={pinningSlug === slug}
                      onClick={() => void handlePinSkill(slug)}
                    >
                      {pinningSlug === slug ? "Pinning..." : "Pin"}
                    </button>
                  )}
                  <button
                    type="button"
                    className="attachment-chip-remove"
                    aria-label={`Remove skill ${slug}`}
                    onClick={() => setActiveSkills((prev) => prev.filter((item) => item !== slug))}
                  >
                    ×
                  </button>
                </span>
              );
            })}

            {activeConnectors.map((conn) => (
              <span key={`conn:${conn}`} className="composer-chip composer-chip-connector">
                <code>@{conn}</code>
                <button
                  type="button"
                  className="attachment-chip-remove"
                  aria-label={`Remove connector ${conn}`}
                  onClick={() =>
                    setActiveConnectors((prev) => prev.filter((item) => item !== conn))
                  }
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        )}

        {webLlmMentionInfo && (
          <div className="composer-chips-bar">
            <span className="pill pill-mcp web-llm-routing-pill" role="status">
              {webLlmMentionInfo.label}
            </span>
            {webLlmStatus &&
              !webLlmStatus.enabled &&
              (onOpenBrowser ? (
                <button
                  type="button"
                  className="pill pill-amber web-llm-routing-warn-btn"
                  onClick={onOpenBrowser}
                >
                  Enable Web-LLM in Browser
                </button>
              ) : (
                <span className="pill pill-amber">Enable Web-LLM in Browser</span>
              ))}
          </div>
        )}

        {enableDictation && stt.packInstallNeeded && (
          <div className="stt-notice-banner" role="status">
            <span>On-device speech pack is required for local live transcription.</span>
            <button
              type="button"
              className="btn-primary btn-xs"
              disabled={stt.installingPack}
              onClick={() => void stt.installVoicePack()}
            >
              {stt.installingPack ? "Downloading..." : "Download on-device voice pack"}
            </button>
          </div>
        )}

        {enableDictation && stt.statusNotice && !stt.packInstallNeeded && (
          <div className="stt-notice-banner" role="status">
            <span>{stt.statusNotice}</span>
          </div>
        )}

        {enableDictation && stt.error && (
          <div className="stt-error-banner" role="status">
            <span>{stt.error}</span>
            <button
              type="button"
              className="btn-ghost btn-xs"
              aria-label="Dismiss dictation notice"
              onClick={stt.clearError}
            >
              ×
            </button>
          </div>
        )}

        {sending && liveStatusLabel && (
          <div className="composer-live-status" role="status" aria-live="polite">
            <span className="composer-live-dot" aria-hidden="true" />
            <span>{liveStatusLabel}</span>
          </div>
        )}

        {!sending && pauseHint && (
          <div className="composer-pause-hint" role="status">
            <span>{pauseHint}</span>
            {onDismissPauseHint && (
              <button
                type="button"
                className="btn-ghost btn-xs"
                aria-label="Dismiss pause hint"
                onClick={onDismissPauseHint}
              >
                ×
              </button>
            )}
          </div>
        )}

        <div className="composer-autocomplete-wrap">
          <ComposerAutocomplete
            open={autocompleteOpen}
            trigger={activeTrigger?.trigger ?? "/"}
            options={autocompleteOptions}
            highlightedIndex={highlightedIndex}
            onHighlight={setHighlightedIndex}
            onSelect={handleSelectAutocomplete}
          />
          <label className="sr-only" htmlFor="chat-composer-input">
            Message
          </label>
          <textarea
            ref={composerInputRef}
            id="chat-composer-input"
            name="chat_message"
            className="chat-composer-textarea"
            rows={1}
            placeholder={
              hasImageAttachments
                ? "Ask about the attached image, or type / for commands & @ for connectors..."
                : "Ask anything, or type / for commands & @ for connectors..."
            }
            value={draft}
            onChange={(e) => {
              onChangeDraft(e.target.value);
              setCursorPos(e.target.selectionStart ?? e.target.value.length);
              setDismissedTriggerKey(null);
            }}
            onClick={(e) => setCursorPos(e.currentTarget.selectionStart ?? draft.length)}
            onKeyUp={(e) => setCursorPos(e.currentTarget.selectionStart ?? draft.length)}
            onPaste={handlePaste}
            onKeyDown={handleKeyDown}
            disabled={sending}
          />
        </div>

        {/* Clean Single-Row Bottom Control Bar */}
        <div className="chat-composer-bar">
          <div className="chat-composer-controls">
            {/* 1. + Action Menu */}
            <div className="composer-plus-wrap" ref={plusMenuRef}>
              <button
                id="console-plus-menu-btn"
                type="button"
                className="chat-tool-icon-btn"
                aria-label="Add files, images, folder, or settings"
                aria-expanded={plusMenuOpen}
                aria-haspopup="menu"
                disabled={sending || uploadingWorkspaceFile}
                onClick={() => setPlusMenuOpen((prev) => !prev)}
              >
                {uploadingWorkspaceFile ? "…" : <Plus size={16} aria-hidden="true" />}
              </button>
              {plusMenuOpen && (
                <div
                  ref={plusPopoverRef}
                  className="composer-plus-menu agent-popover-clamped"
                  role="menu"
                >
                  {onUploadWorkspaceFile && (
                    <button
                      type="button"
                      role="menuitem"
                      className="composer-plus-item"
                      onClick={() => {
                        setPlusMenuOpen(false);
                        workspaceFileInputRef.current?.click();
                      }}
                    >
                      Upload File (PDF, DOCX, XLSX, MD, Code)
                    </button>
                  )}
                  <button
                    type="button"
                    role="menuitem"
                    className="composer-plus-item"
                    onClick={() => {
                      setPlusMenuOpen(false);
                      (supportsVision ? fileInputRef.current : plusImageInputRef.current)?.click();
                    }}
                  >
                    {uploadingImage ? "Uploading Image..." : "Attach Image"}
                  </button>
                  {supportsVision && (
                    <div className="composer-plus-section vision-attachment-bar">
                      <label className="composer-plus-section-label" htmlFor="composer-attach-path">
                        Attach Local Image Path
                      </label>
                      <div className="vision-attachment-controls composer-plus-attach-row">
                        <input
                          id="composer-attach-path"
                          name="composer_attach_path"
                          type="text"
                          className="text-input text-input-compact"
                          placeholder="runtime/screenshots/shot.png"
                          value={localPathDraft}
                          onChange={(e) => setLocalPathDraft(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" && localPathDraft.trim()) {
                              e.preventDefault();
                              handleAddLocalPath();
                              setPlusMenuOpen(false);
                            }
                          }}
                          disabled={sending || uploadingImage}
                        />
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          onClick={() => {
                            handleAddLocalPath();
                            setPlusMenuOpen(false);
                          }}
                          disabled={sending || uploadingImage || !localPathDraft.trim()}
                        >
                          Attach Path
                        </button>
                      </div>
                    </div>
                  )}
                  {onAttachFolder && (
                    <button
                      type="button"
                      role="menuitem"
                      className="composer-plus-item"
                      onClick={() => {
                        setPlusMenuOpen(false);
                        onAttachFolder();
                      }}
                    >
                      <FolderPlus size={14} aria-hidden="true" />
                      <span>Attach Folder</span>
                    </button>
                  )}
                  {onOpenCloneModal && (
                    <button
                      type="button"
                      role="menuitem"
                      className="composer-plus-item"
                      onClick={() => {
                        setPlusMenuOpen(false);
                        onOpenCloneModal();
                      }}
                    >
                      Clone GitHub Repo
                    </button>
                  )}
                  {onToggleVision && (
                    <button
                      type="button"
                      role="menuitem"
                      className="composer-plus-item"
                      onClick={() => {
                        setPlusMenuOpen(false);
                        onToggleVision();
                      }}
                    >
                      {visionOpen ? "Close Vision Inspector" : "Inspect Image Path"}
                    </button>
                  )}
                  {thinkingOptions.length > 0 && (
                    <div className="composer-plus-section">
                      <div className="composer-plus-section-label">Reasoning Effort</div>
                      <label className="sr-only" htmlFor="composer-reasoning-select">
                        Thinking level
                      </label>
                      <select
                        id="composer-reasoning-select"
                        name="composer_reasoning_effort"
                        className="chat-reasoning-select composer-plus-select"
                        value={resolvedThinkingValue}
                        onChange={(e) => onChangeReasoningEffort(e.target.value as ThinkingLevel)}
                        disabled={sending}
                      >
                        {thinkingOptions.map((opt) => (
                          <option key={opt} value={opt}>
                            {THINKING_OPTION_LABELS[opt] ?? `Thinking: ${opt}`}
                          </option>
                        ))}
                      </select>
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* 2. Compact Mode Dropdown (Ask ▾ / Plan ▾ / Code ▾) */}
            <div className="agent-mode-dropdown-wrap" ref={modeMenuRef}>
              <button
                id="agent-coding-mode-trigger"
                type="button"
                className="agent-mode-trigger"
                aria-label={`Coding mode: ${CODING_MODE_META[codingMode].label}`}
                aria-haspopup="menu"
                aria-expanded={modeMenuOpen}
                disabled={sending || updatingCodingMode}
                onClick={() => setModeMenuOpen((prev) => !prev)}
              >
                <span>{CODING_MODE_META[codingMode].label}</span>
                <ChevronDown size={12} aria-hidden="true" />
              </button>
              {modeMenuOpen && (
                <div
                  ref={modePopoverRef}
                  className="agent-mode-menu agent-popover-clamped"
                  role="menu"
                  aria-label="Coding mode"
                >
                  {(["ask", "plan", "code"] as CodingMode[]).map((cm) => {
                    const isActive = codingMode === cm;
                    const isLocked = cm === "code" && restrictCodeMode;
                    return (
                      <button
                        key={cm}
                        type="button"
                        role="menuitemradio"
                        aria-checked={isActive}
                        disabled={isLocked}
                        className={`agent-mode-menu-item ${isActive ? "is-active" : ""}`}
                        onClick={() => {
                          if (isLocked) {
                            return;
                          }
                          setModeMenuOpen(false);
                          void onChangeCodingMode?.(cm);
                        }}
                      >
                        <span className="agent-mode-menu-title">{CODING_MODE_META[cm].label}</span>
                        <span className="agent-mode-menu-desc">
                          {isLocked
                            ? "Trust workspace to enable Code mode"
                            : CODING_MODE_META[cm].description}
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>

            {/* 3. Unified Model Dropdown with Orchestrator ▸ Flyout */}
            <ModelPickerPopover
              models={models}
              selectedProfile={selectedProfile}
              onSelectProfile={onSelectProfile}
              sessionMode={sessionMode}
              onChangeSessionMode={onChangeSessionMode}
              reasoningEffort={normalizeSessionReasoningEffort(reasoningEffort)}
              onChangeReasoningEffort={onChangeReasoningEffort}
              disabled={sending || updatingMode}
              includeWebLlm={Boolean(onSelectWebLlmMain)}
              webLlmActive={webLlmMainActive}
              onSelectWebLlm={onSelectWebLlmMain}
              selectedUnavailable={selectedModelUnavailable}
            />

            {/* 4. Local Permissions Popover */}
            <LocalPermissionsPopover
              permissionMode={permissionMode}
              onChangePermissionMode={onChangePermissionMode}
              autoApplyEdits={autoApplyEdits}
              onChangeAutoApplyEdits={onChangeAutoApplyEdits}
              restrictAutoApply={restrictAutoApply}
              disabled={sending}
              updating={updatingPermissionMode}
            />
          </div>

          {/* 5. Voice Mic + Send / Stop Button */}
          <div className="chat-composer-actions">
            {enableDictation && (
              <button
                id="console-mic-dictation-btn"
                type="button"
                className={`chat-tool-icon-btn composer-mic-btn ${stt.isListening ? "is-listening" : ""}`}
                aria-label={
                  stt.isListening ? "Stop live voice dictation" : "Start live voice dictation"
                }
                aria-pressed={stt.isListening}
                title={
                  !stt.supported
                    ? "Live dictation is not supported in this browser"
                    : stt.isListening
                      ? "Stop live voice dictation"
                      : "Start live voice dictation"
                }
                disabled={!stt.supported || sending || localGpuLocked}
                onClick={() => {
                  if (stt.isListening) {
                    stt.stop();
                  } else {
                    dictationBaseDraftRef.current = draft;
                    void stt.start();
                  }
                }}
              >
                <Mic size={15} aria-hidden="true" />
              </button>
            )}

            {sending ? (
              <button
                type="button"
                className="chat-stop-btn"
                aria-label="Stop generation"
                disabled={stopping}
                onClick={() => void onStopRun?.()}
              >
                <Square size={12} fill="currentColor" aria-hidden="true" />
                <span>{stopping ? "Stopping" : "Stop"}</span>
              </button>
            ) : (
              <button
                type="submit"
                className="chat-send-btn is-icon-pill"
                aria-label="Send message"
                disabled={
                  uploadingImage ||
                  !draft.trim() ||
                  localGpuLocked ||
                  (sendBlockedByUnavailableModel &&
                    !/^\/(plan|ask|code|orch|new|compact)$/i.test(draft.trim()))
                }
                title={
                  sendBlockedByUnavailableModel
                    ? "Select an available model to continue"
                    : "Send message"
                }
              >
                <ArrowUp size={15} strokeWidth={2.4} aria-hidden="true" />
              </button>
            )}
          </div>
        </div>

        {sending && (
          <div className="streaming-note" style={{ paddingLeft: "6px" }}>
            {currentModelPool === "local_gpu" ? "Running local turn..." : "Running cloud turn..."}
          </div>
        )}
      </form>
    </div>
  );
}
