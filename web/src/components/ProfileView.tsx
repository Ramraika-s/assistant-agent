import { useCallback, useEffect, useState, type FormEvent } from "react";

import { DaemonApiClient, DaemonApiError } from "../lib/api";
import type { MemoryItemResponse, MemoryType, UserProfileResponse } from "../types";
import { BrowserProfilesCard } from "./BrowserProfilesCard";

interface ProfileViewProps {
  client: DaemonApiClient;
  userProfile: UserProfileResponse | null;
  activeSessionId: string | null;
  onProfileUpdated: (profile: UserProfileResponse) => void;
  onOpenSettings: () => void;
  onWebLlmReset?: () => void;
}

const MEMORY_LAYERS: Array<{ key: "" | MemoryType; label: string }> = [
  { key: "", label: "All" },
  { key: "core", label: "Core" },
  { key: "semantic", label: "Semantic" },
  { key: "procedural", label: "Procedural" },
  { key: "episodic", label: "Episodic" },
];

export function ProfileView({
  client,
  userProfile,
  activeSessionId,
  onProfileUpdated,
  onOpenSettings,
  onWebLlmReset,
}: ProfileViewProps) {
  const [displayName, setDisplayName] = useState(userProfile?.display_name ?? "");
  const [savingProfile, setSavingProfile] = useState(false);
  const [profileNotice, setProfileNotice] = useState<string | null>(null);
  const [profileError, setProfileError] = useState<string | null>(null);

  const [memories, setMemories] = useState<MemoryItemResponse[]>([]);
  const [countsByType, setCountsByType] = useState<Record<string, number>>({});
  const [totalMemories, setTotalMemories] = useState(0);
  const [activeLayer, setActiveLayer] = useState<"" | MemoryType>("");
  const [searchQuery, setSearchQuery] = useState("");
  const [loadingMemories, setLoadingMemories] = useState(false);
  const [memoryError, setMemoryError] = useState<string | null>(null);
  const [memoryNotice, setMemoryNotice] = useState<string | null>(null);

  const [addOpen, setAddOpen] = useState(false);
  const [createType, setCreateType] = useState<MemoryType>("semantic");
  const [createContent, setCreateContent] = useState("");
  const [createTags, setCreateTags] = useState("");
  const [createImportance, setCreateImportance] = useState(3);
  const [creatingMemory, setCreatingMemory] = useState(false);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editType, setEditType] = useState<MemoryType>("semantic");
  const [editContent, setEditContent] = useState("");
  const [editTags, setEditTags] = useState("");
  const [editImportance, setEditImportance] = useState(3);
  const [savingEdit, setSavingEdit] = useState(false);

  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [summarizing, setSummarizing] = useState(false);

  useEffect(() => {
    if (userProfile) {
      setDisplayName(userProfile.display_name);
    }
  }, [userProfile]);

  const loadMemories = useCallback(
    async (layer: "" | MemoryType, q: string) => {
      setLoadingMemories(true);
      setMemoryError(null);
      try {
        const res = await client.listMemories({
          memory_type: layer,
          q: q.trim() || undefined,
          limit: 100,
        });
        setMemories(res.memories);
        setCountsByType(res.counts_by_type);
        setTotalMemories(res.total);
      } catch (err) {
        setMemoryError(err instanceof Error ? err.message : String(err));
      } finally {
        setLoadingMemories(false);
      }
    },
    [client],
  );

  useEffect(() => {
    void loadMemories(activeLayer, "");
  }, [activeLayer, loadMemories]);

  const handleSaveProfile = async (event: FormEvent) => {
    event.preventDefault();
    setSavingProfile(true);
    setProfileNotice(null);
    setProfileError(null);
    try {
      const updated = await client.updateProfile({ display_name: displayName.trim() });
      onProfileUpdated(updated);
      setProfileNotice("Profile saved.");
    } catch (err) {
      setProfileError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingProfile(false);
    }
  };

  const handleSummarizeActive = async () => {
    if (!activeSessionId || summarizing) {
      return;
    }
    setSummarizing(true);
    setMemoryError(null);
    setMemoryNotice(null);
    try {
      const res = await client.summarizeSession(activeSessionId);
      setMemoryNotice(`Saved episodic summary: "${res.memory.content}"`);
      await loadMemories(activeLayer, searchQuery);
    } catch (err) {
      setMemoryError(err instanceof Error ? err.message : String(err));
    } finally {
      setSummarizing(false);
    }
  };

  const handleCreateMemory = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = createContent.trim();
    if (!trimmed || creatingMemory) {
      return;
    }
    setCreatingMemory(true);
    setMemoryError(null);
    setMemoryNotice(null);
    try {
      const tags = createTags
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean);
      await client.createMemory({
        memory_type: createType,
        content: trimmed,
        tags,
        importance: createImportance,
      });
      setCreateContent("");
      setCreateTags("");
      setCreateImportance(3);
      setAddOpen(false);
      setMemoryNotice("Memory saved.");
      await loadMemories(activeLayer, searchQuery);
    } catch (err) {
      if (err instanceof DaemonApiError) {
        setMemoryError(err.detail);
      } else {
        setMemoryError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setCreatingMemory(false);
    }
  };

  const startEdit = (item: MemoryItemResponse) => {
    setConfirmDeleteId(null);
    setEditingId(item.id);
    setEditType(item.memory_type);
    setEditContent(item.content);
    setEditTags(item.tags.join(", "));
    setEditImportance(item.importance);
  };

  const handleSaveEdit = async (memoryId: string) => {
    if (!editContent.trim() || savingEdit) {
      return;
    }
    setSavingEdit(true);
    setMemoryError(null);
    setMemoryNotice(null);
    try {
      const tags = editTags
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean);
      await client.updateMemory(memoryId, {
        memory_type: editType,
        content: editContent.trim(),
        tags,
        importance: editImportance,
      });
      setEditingId(null);
      setMemoryNotice("Memory updated.");
      await loadMemories(activeLayer, searchQuery);
    } catch (err) {
      if (err instanceof DaemonApiError) {
        setMemoryError(err.detail);
      } else {
        setMemoryError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setSavingEdit(false);
    }
  };

  const handleDeleteMemory = async (memoryId: string) => {
    setMemoryError(null);
    setMemoryNotice(null);
    try {
      await client.deleteMemory(memoryId);
      setConfirmDeleteId(null);
      setMemoryNotice("Memory deleted.");
      await loadMemories(activeLayer, searchQuery);
    } catch (err) {
      setMemoryError(err instanceof Error ? err.message : String(err));
    }
  };

  const memoryEnabled = userProfile?.memory_enabled ?? true;

  return (
    <div className="settings-stack">
      <div className="settings-section-subhead">
        <div>
          <h2 className="settings-section-subhead-title">Profile &amp; Local Memory</h2>
          <p className="page-subtitle">
            Manage your operator identity and multi-layer local FTS5 + vector memories.
          </p>
        </div>
        <div className="page-header-actions">
          <span className={memoryEnabled ? "pill pill-ok" : "pill pill-warn"}>
            Memory: {memoryEnabled ? "Active" : "Paused"}
          </span>
          <button type="button" className="btn-ghost btn-xs" onClick={onOpenSettings}>
            Memory Settings
          </button>
        </div>
      </div>

      <section className="panel-card" aria-label="Operator Identity">
        <h2 className="panel-title">Operator Identity</h2>
        <form className="inline-profile-form" onSubmit={(e) => void handleSaveProfile(e)}>
          <div className="form-field grow">
            <label className="field-label" htmlFor="profile-display-name">
              Display Name
            </label>
            <input
              id="profile-display-name"
              name="display_name"
              type="text"
              maxLength={80}
              className="text-input"
              placeholder="e.g. Shivam"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              disabled={savingProfile}
            />
          </div>
          <button type="submit" className="btn-primary" disabled={savingProfile}>
            {savingProfile ? "Saving..." : "Save Profile"}
          </button>
          {activeSessionId && (
            <button
              type="button"
              className="btn-ghost"
              disabled={summarizing}
              onClick={() => void handleSummarizeActive()}
            >
              {summarizing ? "Summarizing..." : "Summarize Active Session"}
            </button>
          )}
        </form>
        {profileNotice && (
          <div className="status-banner status-ok" role="status">
            {profileNotice}
          </div>
        )}
        {profileError && (
          <div className="status-banner status-err" role="alert">
            {profileError}
          </div>
        )}
      </section>

      <BrowserProfilesCard client={client} onWebLlmReset={onWebLlmReset} />

      <section className="panel-card" aria-label="Multi-Layer Memory Browser">
        <div className="panel-header-row">
          <h2 className="panel-title">Local Memory Store ({totalMemories})</h2>
          <button
            type="button"
            className={addOpen ? "btn-ghost active-toggle" : "btn-primary"}
            aria-expanded={addOpen}
            onClick={() => setAddOpen((prev) => !prev)}
          >
            {addOpen ? "Close Add Form" : "+ Add Memory"}
          </button>
        </div>

        <div className="layer-tabs" role="tablist" aria-label="Memory layers">
          {MEMORY_LAYERS.map((layer) => {
            const count = layer.key === "" ? totalMemories : (countsByType[layer.key] ?? 0);
            const selected = activeLayer === layer.key;
            return (
              <button
                key={layer.key || "all"}
                type="button"
                role="tab"
                aria-selected={selected}
                className={selected ? "layer-tab active" : "layer-tab"}
                onClick={() => setActiveLayer(layer.key)}
              >
                {layer.label} ({count})
              </button>
            );
          })}
        </div>

        <form
          className="memory-search-bar"
          onSubmit={(e) => {
            e.preventDefault();
            void loadMemories(activeLayer, searchQuery);
          }}
        >
          <label className="sr-only" htmlFor="memory-search-input">
            Search memories
          </label>
          <input
            id="memory-search-input"
            name="memory_search"
            type="search"
            className="text-input grow"
            placeholder="Hybrid search memories (keyword + semantic vector)..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
          <button type="submit" className="btn-ghost" disabled={loadingMemories}>
            Search
          </button>
          {searchQuery && (
            <button
              type="button"
              className="btn-ghost"
              onClick={() => {
                setSearchQuery("");
                void loadMemories(activeLayer, "");
              }}
            >
              Clear
            </button>
          )}
        </form>

        {addOpen && (
          <form className="memory-create-form" onSubmit={(e) => void handleCreateMemory(e)}>
            <div className="form-grid-2">
              <div className="form-field">
                <label className="field-label" htmlFor="memory-create-type">
                  Layer
                </label>
                <select
                  id="memory-create-type"
                  name="memory_create_type"
                  className="select-input"
                  value={createType}
                  onChange={(e) => setCreateType(e.target.value as MemoryType)}
                >
                  <option value="core">Core (always in context)</option>
                  <option value="semantic">Semantic (facts &amp; projects)</option>
                  <option value="procedural">Procedural (rules &amp; preferences)</option>
                  <option value="episodic">Episodic (session takeaways)</option>
                </select>
              </div>
              <div className="form-field">
                <label className="field-label" htmlFor="memory-create-importance">
                  Importance
                </label>
                <select
                  id="memory-create-importance"
                  name="memory_create_importance"
                  className="select-input"
                  value={createImportance}
                  onChange={(e) => setCreateImportance(Number(e.target.value))}
                >
                  {[1, 2, 3, 4, 5].map((n) => (
                    <option key={n} value={n}>
                      {n} / 5
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="memory-create-content">
                Content (3–600 chars, secrets blocked by DLP)
              </label>
              <textarea
                id="memory-create-content"
                name="memory_create_content"
                className="composer-input"
                rows={2}
                maxLength={600}
                placeholder="e.g. Always use uv instead of pip on Fedora 45."
                value={createContent}
                onChange={(e) => setCreateContent(e.target.value)}
              />
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="memory-create-tags">
                Tags (comma-separated)
              </label>
              <input
                id="memory-create-tags"
                name="memory_create_tags"
                type="text"
                className="text-input"
                placeholder="python, fedora, workflow"
                value={createTags}
                onChange={(e) => setCreateTags(e.target.value)}
              />
            </div>

            <div className="form-actions">
              <button
                type="submit"
                className="btn-primary"
                disabled={creatingMemory || createContent.trim().length < 3}
              >
                {creatingMemory ? "Saving..." : "Save Memory"}
              </button>
            </div>
          </form>
        )}

        {memoryNotice && (
          <div className="status-banner status-ok" role="status">
            {memoryNotice}
          </div>
        )}
        {memoryError && (
          <div className="status-banner status-err" role="alert">
            {memoryError}
          </div>
        )}

        {loadingMemories ? (
          <p className="muted-note">Loading memories...</p>
        ) : memories.length === 0 ? (
          <p className="muted-note">No memories match the current filter.</p>
        ) : (
          <div className="memory-list">
            {memories.map((item) => {
              const isEditing = editingId === item.id;
              const isConfirming = confirmDeleteId === item.id;

              return (
                <article key={item.id} className="memory-card">
                  {isEditing ? (
                    <div className="memory-edit-box">
                      <div className="form-grid-2">
                        <div className="form-field">
                          <label className="field-label" htmlFor={`memory-edit-type-${item.id}`}>
                            Layer
                          </label>
                          <select
                            id={`memory-edit-type-${item.id}`}
                            name={`memory_edit_type_${item.id}`}
                            className="select-input"
                            value={editType}
                            onChange={(e) => setEditType(e.target.value as MemoryType)}
                          >
                            <option value="core">core</option>
                            <option value="semantic">semantic</option>
                            <option value="procedural">procedural</option>
                            <option value="episodic">episodic</option>
                          </select>
                        </div>
                        <div className="form-field">
                          <label
                            className="field-label"
                            htmlFor={`memory-edit-importance-${item.id}`}
                          >
                            Importance
                          </label>
                          <select
                            id={`memory-edit-importance-${item.id}`}
                            name={`memory_edit_importance_${item.id}`}
                            className="select-input"
                            value={editImportance}
                            onChange={(e) => setEditImportance(Number(e.target.value))}
                          >
                            {[1, 2, 3, 4, 5].map((n) => (
                              <option key={n} value={n}>
                                {n} / 5
                              </option>
                            ))}
                          </select>
                        </div>
                      </div>
                      <div className="form-field">
                        <label className="field-label" htmlFor={`memory-edit-content-${item.id}`}>
                          Content
                        </label>
                        <textarea
                          id={`memory-edit-content-${item.id}`}
                          name={`memory_edit_content_${item.id}`}
                          className="composer-input"
                          rows={2}
                          maxLength={600}
                          value={editContent}
                          onChange={(e) => setEditContent(e.target.value)}
                        />
                      </div>
                      <div className="form-field">
                        <label className="field-label" htmlFor={`memory-edit-tags-${item.id}`}>
                          Tags
                        </label>
                        <input
                          id={`memory-edit-tags-${item.id}`}
                          name={`memory_edit_tags_${item.id}`}
                          type="text"
                          className="text-input"
                          value={editTags}
                          onChange={(e) => setEditTags(e.target.value)}
                        />
                      </div>
                      <div className="form-actions">
                        <button
                          type="button"
                          className="btn-primary btn-xs"
                          disabled={savingEdit}
                          onClick={() => void handleSaveEdit(item.id)}
                        >
                          Save
                        </button>
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          onClick={() => setEditingId(null)}
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  ) : (
                    <>
                      <div className="memory-card-top">
                        <div className="memory-badges">
                          <span className={`pill pill-layer-${item.memory_type}`}>
                            {item.memory_type}
                          </span>
                          <span className="pill pill-neutral">
                            Importance {item.importance}/5
                          </span>
                          <span className="pill pill-neutral">{item.source}</span>
                          {item.has_embedding && (
                            <span className="pill pill-ok">vector</span>
                          )}
                          {item.retrieval_mode && (
                            <span className="pill pill-mcp">
                              {item.retrieval_mode}
                              {item.score !== null ? ` (${item.score.toFixed(2)})` : ""}
                            </span>
                          )}
                        </div>
                        <div className="memory-card-actions">
                          {isConfirming ? (
                            <>
                              <button
                                type="button"
                                className="btn-deny btn-xs"
                                onClick={() => void handleDeleteMemory(item.id)}
                              >
                                Confirm
                              </button>
                              <button
                                type="button"
                                className="btn-ghost btn-xs"
                                onClick={() => setConfirmDeleteId(null)}
                              >
                                Cancel
                              </button>
                            </>
                          ) : (
                            <>
                              <button
                                type="button"
                                className="btn-ghost btn-xs"
                                onClick={() => startEdit(item)}
                              >
                                Edit
                              </button>
                              <button
                                type="button"
                                className="btn-ghost btn-xs"
                                onClick={() => {
                                  setEditingId(null);
                                  setConfirmDeleteId(item.id);
                                }}
                              >
                                Delete
                              </button>
                            </>
                          )}
                        </div>
                      </div>
                      <div className="memory-content">{item.content}</div>
                      {item.tags.length > 0 && (
                        <div className="memory-tags">
                          {item.tags.map((tag) => (
                            <span key={tag} className="tag-chip">
                              #{tag}
                            </span>
                          ))}
                        </div>
                      )}
                      <div className="memory-meta">
                        Updated {new Date(item.updated_at).toLocaleString()}
                      </div>
                    </>
                  )}
                </article>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
