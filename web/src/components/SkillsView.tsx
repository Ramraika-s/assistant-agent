import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { SkillSourceBadge, WorkspaceWarningsBanner } from "@assistant-agent/ui";

import { DaemonApiClient } from "../lib/api";
import type { SkillListResponse, SkillSummaryResponse } from "../types";

interface SkillsViewProps {
  client: DaemonApiClient;
  workspacePath?: string | null;
  workspaceTrusted?: boolean;
}

const STARTER_TEMPLATE_BODY = `# Skill Workflow

## When to Use
Describe the exact task, framework, or domain where the assistant should apply this skill.

## Step-by-Step Guidelines
1. Start with read-only inspection tools first.
2. Follow the repository's local conventions and security guardrails.
3. Verify changes with targeted tests before finishing.

## Safety
All local writes and privileged actions remain governed by PolicyEngine approvals.
`;

export function SkillsView({
  client,
  workspacePath = null,
  workspaceTrusted,
}: SkillsViewProps) {
  const [data, setData] = useState<SkillListResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [rescanning, setRescanning] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [searchText, setSearchText] = useState("");
  const [statusFilter, setStatusFilter] = useState<"all" | "enabled" | "disabled">("all");

  const [editorMode, setEditorMode] = useState<"closed" | "create" | "edit">("closed");
  const [slugDraft, setSlugDraft] = useState("");
  const [descDraft, setDescDraft] = useState("");
  const [tagsDraft, setTagsDraft] = useState("");
  const [hintDraft, setHintDraft] = useState("");
  const [enabledDraft, setEnabledDraft] = useState(true);
  const [bodyDraft, setBodyDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [busySlug, setBusySlug] = useState<string | null>(null);
  const [confirmDeleteSlug, setConfirmDeleteSlug] = useState<string | null>(null);

  const loadSkills = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await client.listSkills(
        workspacePath ? { workspacePath, workspaceTrusted } : undefined,
      );
      setData(res);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [client, workspacePath, workspaceTrusted]);

  useEffect(() => {
    void loadSkills();
  }, [loadSkills]);

  const handleRescan = async () => {
    setRescanning(true);
    setErrorMsg(null);
    setNotice(null);
    try {
      const res = await client.reloadSkills();
      setData(res);
      setNotice(`Rescanned ${res.skills_dir}/ (revision ${res.revision}, ${res.total} skill(s)).`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setRescanning(false);
    }
  };

  const openCreateEditor = () => {
    setNotice(null);
    setErrorMsg(null);
    setConfirmDeleteSlug(null);
    setSlugDraft("");
    setDescDraft("");
    setTagsDraft("");
    setHintDraft("");
    setEnabledDraft(true);
    setBodyDraft("");
    setEditorMode("create");
  };

  const openEditEditor = async (skill: SkillSummaryResponse) => {
    setNotice(null);
    setErrorMsg(null);
    setConfirmDeleteSlug(null);
    setBusySlug(skill.slug);
    try {
      const detail = await client.getSkill(skill.slug);
      setSlugDraft(detail.slug);
      setDescDraft(detail.description);
      setTagsDraft(detail.tags.join(", "));
      setHintDraft(detail.argument_hint);
      setEnabledDraft(detail.enabled);
      setBodyDraft(detail.body);
      setEditorMode("edit");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusySlug(null);
    }
  };

  const handleSaveSkill = async (event: FormEvent) => {
    event.preventDefault();
    setSaving(true);
    setNotice(null);
    setErrorMsg(null);
    const parsedTags = tagsDraft
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean);
    try {
      if (editorMode === "create") {
        const created = await client.createSkill({
          slug: slugDraft.trim(),
          description: descDraft.trim(),
          body: bodyDraft,
          tags: parsedTags,
          enabled: enabledDraft,
          argument_hint: hintDraft.trim(),
        });
        setNotice(`Created skill /${created.slug} at ${created.path}.`);
      } else if (editorMode === "edit") {
        const updated = await client.updateSkill(slugDraft, {
          description: descDraft.trim(),
          body: bodyDraft,
          tags: parsedTags,
          enabled: enabledDraft,
          argument_hint: hintDraft.trim(),
        });
        setNotice(`Updated skill /${updated.slug}.`);
      }
      setEditorMode("closed");
      await loadSkills();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleToggle = async (skill: SkillSummaryResponse, nextEnabled: boolean) => {
    setBusySlug(skill.slug);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.toggleSkill(skill.slug, nextEnabled);
      setNotice(`Skill /${skill.slug} ${nextEnabled ? "enabled" : "disabled"}.`);
      await loadSkills();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusySlug(null);
    }
  };

  const handleConfirmDelete = async (slug: string) => {
    setBusySlug(slug);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.deleteSkill(slug);
      setConfirmDeleteSlug(null);
      if (editorMode === "edit" && slugDraft === slug) {
        setEditorMode("closed");
      }
      setNotice(`Deleted skill /${slug}.`);
      await loadSkills();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusySlug(null);
    }
  };

  const filteredSkills = useMemo(() => {
    const items = data?.skills ?? [];
    const q = searchText.trim().toLowerCase();
    return items.filter((skill) => {
      if (statusFilter === "enabled" && (!skill.enabled || skill.parse_error !== null)) {
        return false;
      }
      if (statusFilter === "disabled" && skill.enabled && skill.parse_error === null) {
        return false;
      }
      if (!q) {
        return true;
      }
      return (
        skill.slug.toLowerCase().includes(q) ||
        skill.name.toLowerCase().includes(q) ||
        skill.description.toLowerCase().includes(q) ||
        skill.tags.some((t) => t.toLowerCase().includes(q))
      );
    });
  }, [data, searchText, statusFilter]);

  return (
    <div className="settings-stack">
      <div className="settings-section-subhead">
        <div>
          <h2 className="settings-section-subhead-title">Local Skills</h2>
          <p className="page-subtitle">
            Hot-reloadable <code>skills/&lt;slug&gt;/SKILL.md</code> packages with progressive
            disclosure via <code>skills.load</code> and <code>skills.read_resource</code>.
          </p>
        </div>
        <div className="page-header-actions">
          <button
            type="button"
            className="btn-ghost"
            onClick={() => void handleRescan()}
            disabled={rescanning || loading}
          >
            {rescanning ? "Rescanning..." : "Rescan Folder"}
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={openCreateEditor}
            disabled={saving}
          >
            + New Skill
          </button>
        </div>
      </div>

      {data && (
        <section className="overview-strip" aria-label="Skills summary">
          <span className="pill pill-mcp">Total Skills: {data.total}</span>
          <span className="pill pill-ok">Enabled: {data.enabled_count}</span>
          <span className="pill pill-neutral">
            Folder: <code>{data.skills_dir}/</code>
          </span>
          <span className="pill pill-neutral">Revision: {data.revision}</span>
        </section>
      )}

      {data?.warnings && data.warnings.length > 0 && (
        <WorkspaceWarningsBanner warnings={data.warnings} />
      )}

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

      {editorMode !== "closed" && (
        <section
          className="panel-card"
          aria-label={editorMode === "create" ? "Create Skill" : "Edit Skill"}
        >
          <div className="panel-header-row">
            <h2 className="panel-title">
              {editorMode === "create" ? "Create Local Skill" : `Edit Skill /${slugDraft}`}
            </h2>
            <div className="form-actions">
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => {
                  if (!bodyDraft.trim()) {
                    setBodyDraft(STARTER_TEMPLATE_BODY);
                  } else {
                    setBodyDraft((prev) => `${prev.trimEnd()}\n\n${STARTER_TEMPLATE_BODY}`);
                  }
                }}
              >
                Load Starter Template
              </button>
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => setEditorMode("closed")}
                disabled={saving}
              >
                Cancel
              </button>
            </div>
          </div>

          <form className="skill-editor-form" onSubmit={(e) => void handleSaveSkill(e)}>
            <div className="form-grid-2">
              <div className="form-field">
                <label className="field-label" htmlFor="skill-editor-slug">
                  Slug (kebab-case)
                </label>
                <input
                  id="skill-editor-slug"
                  name="skill_editor_slug"
                  type="text"
                  className="text-input"
                  placeholder="e.g. supabase-ops"
                  value={slugDraft}
                  onChange={(e) => setSlugDraft(e.target.value)}
                  readOnly={editorMode === "edit"}
                  disabled={saving || editorMode === "edit"}
                  required
                />
              </div>

              <div className="form-field">
                <label className="field-label" htmlFor="skill-editor-hint">
                  Argument Hint (optional)
                </label>
                <input
                  id="skill-editor-hint"
                  name="skill_editor_hint"
                  type="text"
                  className="text-input"
                  placeholder="e.g. <table or migration name>"
                  value={hintDraft}
                  onChange={(e) => setHintDraft(e.target.value)}
                  disabled={saving}
                />
              </div>
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="skill-editor-description">
                Description (shown in Available Skills index)
              </label>
              <input
                id="skill-editor-description"
                name="skill_editor_description"
                type="text"
                className="text-input"
                placeholder="Concise 1-line summary of when the assistant should load this skill."
                value={descDraft}
                onChange={(e) => setDescDraft(e.target.value)}
                disabled={saving}
                required
              />
            </div>

            <div className="form-grid-2">
              <div className="form-field">
                <label className="field-label" htmlFor="skill-editor-tags">
                  Tags (comma-separated)
                </label>
                <input
                  id="skill-editor-tags"
                  name="skill_editor_tags"
                  type="text"
                  className="text-input"
                  placeholder="fedora, devops, frontend"
                  value={tagsDraft}
                  onChange={(e) => setTagsDraft(e.target.value)}
                  disabled={saving}
                />
              </div>

              <div className="form-field">
                <span className="field-label">Status</span>
                <label className="checkbox-row" htmlFor="skill-editor-enabled">
                  <input
                    id="skill-editor-enabled"
                    name="skill_editor_enabled"
                    type="checkbox"
                    checked={enabledDraft}
                    onChange={(e) => setEnabledDraft(e.target.checked)}
                    disabled={saving}
                  />
                  <span>Enabled (visible in Available Skills index)</span>
                </label>
              </div>
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="skill-editor-body">
                Markdown Instructions (<code>SKILL.md</code> body)
              </label>
              <textarea
                id="skill-editor-body"
                name="skill_editor_body"
                className="composer-input skill-body-textarea"
                rows={12}
                placeholder="# Skill Instructions&#10;&#10;Write Markdown instructions loaded on demand..."
                value={bodyDraft}
                onChange={(e) => setBodyDraft(e.target.value)}
                disabled={saving}
              />
            </div>

            <div className="form-actions">
              <button
                type="submit"
                className="btn-primary"
                disabled={saving || !slugDraft.trim() || !descDraft.trim()}
              >
                {saving
                  ? "Saving..."
                  : editorMode === "create"
                    ? "Create Skill"
                    : "Save Skill Changes"}
              </button>
              <button
                type="button"
                className="btn-ghost"
                onClick={() => setEditorMode("closed")}
                disabled={saving}
              >
                Cancel
              </button>
            </div>
          </form>
        </section>
      )}

      <section className="panel-card" aria-label="Installed Skills">
        <div className="system-filters">
          <div className="form-field grow">
            <label className="sr-only" htmlFor="skills-search-input">
              Search skills
            </label>
            <input
              id="skills-search-input"
              name="skills_search"
              type="search"
              className="text-input"
              placeholder="Search skills by slug, description, or tag..."
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
            />
          </div>
          <div className="form-field">
            <label className="sr-only" htmlFor="skills-status-filter">
              Filter skills by status
            </label>
            <select
              id="skills-status-filter"
              name="skills_status_filter"
              className="select-input"
              value={statusFilter}
              onChange={(e) =>
                setStatusFilter(e.target.value as "all" | "enabled" | "disabled")
              }
            >
              <option value="all">All statuses</option>
              <option value="enabled">Enabled</option>
              <option value="disabled">Disabled</option>
            </select>
          </div>
        </div>

        {loading && !data ? (
          <p className="muted-note">Scanning skills folder...</p>
        ) : filteredSkills.length === 0 ? (
          <p className="muted-note">No skills match the current filter.</p>
        ) : (
          <div className="skills-list">
            {filteredSkills.map((skill) => {
              const isBusy = busySlug === skill.slug;
              const isConfirmingDelete = confirmDeleteSlug === skill.slug;
              const isWorkspaceSkill = skill.source === "workspace";
              const resourceFiles = skill.resources ?? skill.references ?? [];

              return (
                <article key={skill.slug} className="skill-card">
                  <div className="skill-card-top">
                    <div className="skill-card-title-group">
                      <code className="tool-name">/{skill.slug}</code>
                      <strong>{skill.name}</strong>
                      <SkillSourceBadge
                        source={skill.source ?? "system"}
                        resources={resourceFiles}
                      />
                      {skill.parse_error ? (
                        <span className="pill pill-err">Parse Error</span>
                      ) : skill.enabled ? (
                        <span className="pill pill-ok">Enabled</span>
                      ) : (
                        <span className="pill pill-neutral">Disabled</span>
                      )}
                    </div>

                    <div className="skill-card-actions">
                      {isWorkspaceSkill ? (
                        <span className="pill pill-neutral">Repo Skill</span>
                      ) : (
                        <>
                          {!skill.parse_error && (
                            <label
                              className="checkbox-row skill-toggle-label"
                              htmlFor={`skill-toggle-${skill.slug}`}
                            >
                              <input
                                id={`skill-toggle-${skill.slug}`}
                                name={`skill_toggle_${skill.slug}`}
                                type="checkbox"
                                checked={skill.enabled}
                                disabled={isBusy}
                                onChange={(e) => void handleToggle(skill, e.target.checked)}
                              />
                              <span>{skill.enabled ? "On" : "Off"}</span>
                            </label>
                          )}
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            disabled={isBusy}
                            onClick={() => void openEditEditor(skill)}
                          >
                            Edit
                          </button>

                          {isConfirmingDelete ? (
                            <>
                              <button
                                type="button"
                                className="btn-deny btn-xs"
                                disabled={isBusy}
                                onClick={() => void handleConfirmDelete(skill.slug)}
                              >
                                Confirm
                              </button>
                              <button
                                type="button"
                                className="btn-ghost btn-xs"
                                disabled={isBusy}
                                onClick={() => setConfirmDeleteSlug(null)}
                              >
                                Cancel
                              </button>
                            </>
                          ) : (
                            <button
                              type="button"
                              className="btn-ghost btn-xs"
                              disabled={isBusy}
                              onClick={() => setConfirmDeleteSlug(skill.slug)}
                            >
                              Delete
                            </button>
                          )}
                        </>
                      )}
                    </div>
                  </div>

                  {skill.parse_error ? (
                    <div className="status-banner status-err" role="status">
                      {skill.parse_error}
                    </div>
                  ) : (
                    <div className="skill-card-desc">{skill.description}</div>
                  )}

                  {skill.tags.length > 0 && (
                    <div className="memory-tags">
                      {skill.tags.map((tag) => (
                        <span key={tag} className="tag-chip">
                          #{tag}
                        </span>
                      ))}
                    </div>
                  )}

                  <div className="skill-card-meta">
                    <span>{skill.line_count} lines</span>
                    <span>{resourceFiles.length} resource(s)</span>
                    <code>{skill.path}</code>
                    {resourceFiles.slice(0, 5).map((resPath) => (
                      <code key={resPath}>{resPath}</code>
                    ))}
                    {resourceFiles.length > 5 && (
                      <span className="pill pill-neutral" title={resourceFiles.join(", ")}>
                        +{resourceFiles.length - 5} more
                      </span>
                    )}
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
