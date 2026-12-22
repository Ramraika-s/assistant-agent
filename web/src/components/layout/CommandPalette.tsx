import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";
import {
  Activity,
  Check,
  Code2,
  Cpu,
  FileText,
  FolderGit2,
  FolderPlus,
  Globe,
  MessageSquare,
  Minimize2,
  Plug,
  Plus,
  Search,
  Send,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  ToggleLeft,
  ToggleRight,
} from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";

import { useAppStore } from "../../store/useAppStore";
import type { CodingMode, ModelProfileSummary, PermissionMode } from "../../types";

export interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  onNewChat: () => void;
  onSelectSession: (sessionId: string) => void;
  activeSessionId: string | null;
  selectedProfile: string;
  onSelectProfile: (profileName: string) => void;
  codingMode: CodingMode;
  onChangeCodingMode: (mode: CodingMode) => Promise<void> | void;
  permissionMode: PermissionMode;
  onChangePermissionMode: (mode: PermissionMode) => Promise<void> | void;
  autoApplyEdits: boolean;
  onChangeAutoApplyEdits: (enabled: boolean) => Promise<void> | void;
  onCompactSession: () => Promise<void> | void;
  onAttachFolder: () => Promise<void> | void;
  chatBusy?: boolean;
}

type CommandGroupId = "Active Chat" | "Chats" | "Navigation";

interface CommandItem {
  id: string;
  group: CommandGroupId;
  label: string;
  subtitle?: string;
  badge?: string;
  active?: boolean;
  keywords: string;
  icon: ReactNode;
  disabled?: boolean;
  onExecute: () => void | Promise<void>;
}

function scoreCommand(item: CommandItem, rawQuery: string): number {
  const q = rawQuery.trim().toLowerCase();
  if (!q) {
    return 1;
  }
  const label = item.label.toLowerCase();
  const haystack = `${label} ${item.subtitle ?? ""} ${item.group} ${item.badge ?? ""} ${item.keywords}`.toLowerCase();

  if (label === q) return 100;
  if (label.startsWith(q)) return 80;
  if (label.includes(q)) return 60;
  if (haystack.includes(q)) return 40;

  const tokens = q.split(/\s+/).filter(Boolean);
  if (tokens.length > 1 && tokens.every((tok) => haystack.includes(tok))) {
    return 30;
  }

  // Tight fuzzy match on label only for short single-word queries (e.g. "tg" -> "Telegram").
  if (tokens.length === 1 && q.length <= 4) {
    let li = 0;
    for (let qi = 0; qi < q.length; qi += 1) {
      const found = label.indexOf(q[qi], li);
      if (found === -1) {
        return 0;
      }
      li = found + 1;
    }
    return 10;
  }

  return 0;
}

function formatModelLabel(model: ModelProfileSummary): string {
  return model.short_label || model.display_name || model.name;
}

export function CommandPalette({
  open,
  onClose,
  onNewChat,
  onSelectSession,
  activeSessionId,
  selectedProfile,
  onSelectProfile,
  codingMode,
  onChangeCodingMode,
  permissionMode,
  onChangePermissionMode,
  autoApplyEdits,
  onChangeAutoApplyEdits,
  onCompactSession,
  onAttachFolder,
  chatBusy = false,
}: CommandPaletteProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const sessions = useAppStore((s) => s.sessions);
  const models = useAppStore((s) => s.models);

  const [query, setQuery] = useState("");
  const [highlightedIndex, setHighlightedIndex] = useState(0);

  const inputRef = useRef<HTMLInputElement | null>(null);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const previouslyFocusedRef = useRef<HTMLElement | null>(null);

  const isOnChatRoute = location.pathname === "/" || location.pathname.startsWith("/chat");

  // Save/restore focus cleanly and reset search when opening.
  useEffect(() => {
    if (open) {
      previouslyFocusedRef.current =
        document.activeElement instanceof HTMLElement ? document.activeElement : null;
      setQuery("");
      setHighlightedIndex(0);
      inputRef.current?.focus();
      return;
    }
    previouslyFocusedRef.current?.focus?.();
    previouslyFocusedRef.current = null;
  }, [open]);

  const commands = useMemo<CommandItem[]>(() => {
    const items: CommandItem[] = [];

    if (isOnChatRoute) {
      items.push(
        {
          id: "chat:attach-folder",
          group: "Active Chat",
          label: "Attach Folder",
          subtitle: "Pin an allowed local workspace folder to this chat",
          keywords: "workspace directory project path pin",
          icon: <FolderPlus size={15} aria-hidden="true" />,
          onExecute: () => {
            void onAttachFolder();
          },
        },
        {
          id: "chat:compact",
          group: "Active Chat",
          label: "Compact Context",
          subtitle: activeSessionId
            ? "Summarize older messages to free context window"
            : "Open a chat session to compact context",
          keywords: "condense tokens memory window summarize",
          icon: <Minimize2 size={15} aria-hidden="true" />,
          disabled: !activeSessionId || chatBusy,
          onExecute: () => {
            void onCompactSession();
          },
        },
        {
          id: "chat:auto-apply",
          group: "Active Chat",
          label: autoApplyEdits ? "Disable Auto-apply file edits" : "Enable Auto-apply file edits",
          subtitle: "Toggle checkpointed automatic writes inside the workspace",
          badge: autoApplyEdits ? "On" : "Off",
          active: autoApplyEdits,
          keywords: "toggle auto apply edits write checkpoint",
          icon: autoApplyEdits ? (
            <ToggleRight size={15} aria-hidden="true" />
          ) : (
            <ToggleLeft size={15} aria-hidden="true" />
          ),
          disabled: chatBusy,
          onExecute: () => {
            void onChangeAutoApplyEdits(!autoApplyEdits);
          },
        },
      );

      const codingModes: Array<{ mode: CodingMode; label: string; desc: string }> = [
        { mode: "ask", label: "Mode: Ask", desc: "Approve file writes and commands" },
        { mode: "plan", label: "Mode: Plan", desc: "Read-only exploration & planning" },
        { mode: "code", label: "Mode: Code", desc: "Edit files directly in active workspace" },
      ];
      for (const cm of codingModes) {
        items.push({
          id: `coding-mode:${cm.mode}`,
          group: "Active Chat",
          label: cm.label,
          subtitle: cm.desc,
          active: codingMode === cm.mode,
          keywords: `coding mode ${cm.mode} switch`,
          icon: <Code2 size={15} aria-hidden="true" />,
          disabled: chatBusy,
          onExecute: () => {
            void onChangeCodingMode(cm.mode);
          },
        });
      }

      const permModes: Array<{ mode: PermissionMode; label: string; desc: string }> = [
        {
          mode: "request_review",
          label: "Permissions: Request Review",
          desc: "Prompt before writes and unknown commands",
        },
        {
          mode: "auto",
          label: "Permissions: Auto",
          desc: "Auto-allow safe workspace edits with checkpoint undo",
        },
        {
          mode: "turbo",
          label: "Permissions: Turbo",
          desc: "Fast sandboxed execution with fewer prompts",
        },
      ];
      for (const pm of permModes) {
        items.push({
          id: `permission-mode:${pm.mode}`,
          group: "Active Chat",
          label: pm.label,
          subtitle: pm.desc,
          active: permissionMode === pm.mode,
          keywords: `permission mode ${pm.mode.replace("_", " ")} security review`,
          icon: <ShieldCheck size={15} aria-hidden="true" />,
          disabled: chatBusy,
          onExecute: () => {
            void onChangePermissionMode(pm.mode);
          },
        });
      }

      const visibleModels = models.filter((m) => !m.hidden_in_selector);
      for (const model of visibleModels) {
        items.push({
          id: `model:${model.name}`,
          group: "Active Chat",
          label: `Switch model: ${formatModelLabel(model)}`,
          subtitle: model.is_cloud ? `Cloud · ${model.provider_id ?? "API"}` : "Local llama-swap",
          badge: model.is_cloud ? "Cloud" : "Local",
          active: selectedProfile === model.name,
          keywords: `model switch ${model.name} ${model.display_name ?? ""} ${model.provider_id ?? ""}`,
          icon: <Cpu size={15} aria-hidden="true" />,
          onExecute: () => {
            onSelectProfile(model.name);
          },
        });
      }
    }

    // Chats group
    items.push({
      id: "chat:new",
      group: "Chats",
      label: "New Chat",
      subtitle: "Start a fresh conversation",
      keywords: "create fresh conversation start",
      icon: <Plus size={15} aria-hidden="true" />,
      onExecute: () => {
        onNewChat();
      },
    });

    for (const session of sessions.slice(0, 20)) {
      const sourceBadge =
        session.client_source === "ide"
          ? "IDE"
          : session.client_source === "telegram"
            ? "Telegram"
            : session.mode === "orchestrator"
              ? "Orch"
              : undefined;
      items.push({
        id: `session:${session.id}`,
        group: "Chats",
        label: session.title,
        subtitle: session.last_model_id || session.model_profile,
        badge: sourceBadge,
        active: activeSessionId === session.id && isOnChatRoute,
        keywords: `chat session open jump ${session.client_source ?? ""} ${session.model_profile}`,
        icon: <MessageSquare size={15} aria-hidden="true" />,
        onExecute: () => {
          onSelectSession(session.id);
          navigate(`/chat/${encodeURIComponent(session.id)}`);
        },
      });
    }

    // Navigation group (real routes only)
    const navItems: Array<{
      id: string;
      label: string;
      subtitle: string;
      to: string;
      keywords: string;
      icon: ReactNode;
    }> = [
      {
        id: "nav:activity",
        label: "Activity",
        subtitle: "Audit log, pending approvals & run history",
        to: "/activity",
        keywords: "audit log approvals history ledger",
        icon: <Activity size={15} aria-hidden="true" />,
      },
      {
        id: "nav:settings-models",
        label: "Settings — Models & Providers",
        subtitle: "Local llama-swap profiles, Cloud APIs, @web_llm & Orchestrator",
        to: "/settings/models",
        keywords: "models providers local cloud api web llm orchestrator",
        icon: <Cpu size={15} aria-hidden="true" />,
      },
      {
        id: "nav:settings-prompts",
        label: "Settings — System Prompts",
        subtitle: "Prompt library, Full/Compact tiers & live composed preview",
        to: "/settings/prompts",
        keywords: "prompts system core modes workers namespaces compact full xml markdown flat preview",
        icon: <FileText size={15} aria-hidden="true" />,
      },
      {
        id: "nav:settings-workspace",
        label: "Settings — Workspace & Sandbox",
        subtitle: "Active workspace, bwrap isolation & command rules",
        to: "/settings/workspace",
        keywords: "workspace sandbox bwrap commands policy doctor",
        icon: <FolderGit2 size={15} aria-hidden="true" />,
      },
      {
        id: "nav:settings-connectors",
        label: "Settings — Connectors & MCPs",
        subtitle: "Built-in MCP servers, Google, GitHub & custom MCPs",
        to: "/settings/connectors",
        keywords: "connectors mcp google github servers",
        icon: <Plug size={15} aria-hidden="true" />,
      },
      {
        id: "nav:settings-browser",
        label: "Settings — Browser Governance",
        subtitle: "agent-browser profile, domain allow/blocklists & guardrails",
        to: "/settings/browser",
        keywords: "browser chrome domain allowlist blocklist web llm",
        icon: <Globe size={15} aria-hidden="true" />,
      },
      {
        id: "nav:settings-telegram",
        label: "Settings — Telegram Remote",
        subtitle: "Outbound long-polling bot & numeric whitelist",
        to: "/settings/telegram",
        keywords: "telegram bot remote mobile",
        icon: <Send size={15} aria-hidden="true" />,
      },
      {
        id: "nav:settings-general",
        label: "Settings — General & Data",
        subtitle: "Defaults, Send PIN, Memory, Skills, Data Vault & diagnostics",
        to: "/settings/general",
        keywords: "general data defaults pin memory skills vault backup diagnostics",
        icon: <SlidersHorizontal size={15} aria-hidden="true" />,
      },
    ];

    for (const nav of navItems) {
      items.push({
        id: nav.id,
        group: "Navigation",
        label: nav.label,
        subtitle: nav.subtitle,
        active: location.pathname === nav.to,
        keywords: nav.keywords,
        icon: nav.icon,
        onExecute: () => {
          navigate(nav.to);
        },
      });
    }

    return items;
  }, [
    activeSessionId,
    autoApplyEdits,
    chatBusy,
    codingMode,
    isOnChatRoute,
    location.pathname,
    models,
    navigate,
    onAttachFolder,
    onChangeAutoApplyEdits,
    onChangeCodingMode,
    onChangePermissionMode,
    onCompactSession,
    onNewChat,
    onSelectProfile,
    onSelectSession,
    permissionMode,
    selectedProfile,
    sessions,
  ]);

  const { filtered, grouped } = useMemo(() => {
    const scored = commands
      .map((item) => ({ item, score: scoreCommand(item, query) }))
      .filter((entry) => entry.score > 0);
    if (query.trim()) {
      scored.sort((a, b) => b.score - a.score);
    }
    const order: CommandGroupId[] = ["Active Chat", "Chats", "Navigation"];
    const map = new Map<CommandGroupId, CommandItem[]>();
    for (const { item } of scored) {
      const list = map.get(item.group) ?? [];
      list.push(item);
      map.set(item.group, list);
    }
    const flat: CommandItem[] = [];
    const groups: Array<{ group: CommandGroupId; entries: Array<{ item: CommandItem; flatIndex: number }> }> = [];
    for (const group of order) {
      const list = map.get(group);
      if (!list || list.length === 0) continue;
      const entries = list.map((item) => {
        const flatIndex = flat.length;
        flat.push(item);
        return { item, flatIndex };
      });
      groups.push({ group, entries });
    }
    return { filtered: flat, grouped: groups };
  }, [commands, query]);

  useEffect(() => {
    setHighlightedIndex(0);
  }, [query]);

  useEffect(() => {
    if (!open) return;
    const node = itemRefs.current[highlightedIndex];
    node?.scrollIntoView?.({ block: "nearest" });
  }, [highlightedIndex, open]);

  if (!open) {
    return null;
  }

  const runItem = (item: CommandItem | undefined) => {
    if (!item || item.disabled) {
      return;
    }
    onClose();
    void item.onExecute();
  };

  const handleDialogKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      onClose();
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (filtered.length > 0) {
        setHighlightedIndex((prev) => (prev + 1) % filtered.length);
      }
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      if (filtered.length > 0) {
        setHighlightedIndex((prev) => (prev - 1 + filtered.length) % filtered.length);
      }
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      runItem(filtered[highlightedIndex]);
      return;
    }
    // Simple focus trap inside the dialog
    if (event.key === "Tab" && dialogRef.current) {
      const focusable = Array.from(
        dialogRef.current.querySelectorAll<HTMLElement>(
          'input:not([disabled]), button:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      );
      if (focusable.length === 0) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  };

  itemRefs.current = [];

  return (
    <div
      className="cmdk-backdrop"
      role="presentation"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        ref={dialogRef}
        className="cmdk-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="Command palette"
        onKeyDown={handleDialogKeyDown}
      >
        <div className="cmdk-search-row">
          <Search size={16} className="cmdk-search-icon" aria-hidden="true" />
          <input
            ref={inputRef}
            id="command-palette-input"
            name="command_palette_query"
            type="text"
            className="cmdk-search-input"
            placeholder="Jump to chat, switch model, or open settings..."
            aria-label="Filter commands"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            autoComplete="off"
            autoFocus
          />
          <kbd className="cmdk-kbd">Esc</kbd>
        </div>

        <div className="cmdk-results" role="listbox" aria-label="Command results">
          {grouped.length === 0 ? (
            <div className="cmdk-empty">
              <Sparkles size={16} aria-hidden="true" />
              <span>No commands match &ldquo;{query}&rdquo;</span>
            </div>
          ) : (
            grouped.map(({ group, entries }) => (
              <div key={group} className="cmdk-group">
                <div className="cmdk-group-label">{group}</div>
                {entries.map(({ item, flatIndex }) => {
                  const isSelected = flatIndex === highlightedIndex;
                  return (
                    <button
                      key={item.id}
                      ref={(el) => {
                        itemRefs.current[flatIndex] = el;
                      }}
                      type="button"
                      role="option"
                      aria-selected={isSelected}
                      disabled={item.disabled}
                      className={`cmdk-item${isSelected ? " is-selected" : ""}${item.active ? " is-active" : ""}`}
                      onMouseEnter={() => setHighlightedIndex(flatIndex)}
                      onClick={() => runItem(item)}
                    >
                      <span className="cmdk-item-icon">{item.icon}</span>
                      <span className="cmdk-item-text">
                        <span className="cmdk-item-label">{item.label}</span>
                        {item.subtitle && (
                          <span className="cmdk-item-subtitle">{item.subtitle}</span>
                        )}
                      </span>
                      <span className="cmdk-item-right">
                        {item.badge && (
                          <span
                            className={`rail-mini-badge${item.badge === "Orch" ? " orch" : ""}`}
                          >
                            {item.badge}
                          </span>
                        )}
                        {item.active && (
                          <Check size={14} className="cmdk-item-check" aria-hidden="true" />
                        )}
                      </span>
                    </button>
                  );
                })}
              </div>
            ))
          )}
        </div>

        <div className="cmdk-footer">
          <span className="cmdk-hint">
            <kbd className="cmdk-kbd">↑↓</kbd> navigate
          </span>
          <span className="cmdk-hint">
            <kbd className="cmdk-kbd">↵</kbd> select
          </span>
          <span className="cmdk-hint">
            <kbd className="cmdk-kbd">Esc</kbd> close
          </span>
        </div>
      </div>
    </div>
  );
}
