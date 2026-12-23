"""Workspace AGENTS.md resolver, .assistant-agent/skills/ loader, and safe resource helpers."""

from __future__ import annotations

import codecs
import logging
import os
import re
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from assistant_agent.coding.policy_store import is_path_within_protected_dirs
from assistant_agent.config import PromptTier

if TYPE_CHECKING:
    from .registry import SkillDetail, SkillSummary

logger = logging.getLogger(__name__)

AGENTS_MD_BUDGET_COMPACT = 6_000
AGENTS_MD_BUDGET_FULL = 20_000
MAX_SKILL_RESOURCE_BYTES = 64 * 1024
_BINARY_SAMPLE_BYTES = 8_192
_SKIPPED_RESOURCE_DIRS = frozenset({"__pycache__", "node_modules"})

AgentsMdStatus = Literal[
    "loaded",
    "missing",
    "skipped_untrusted",
    "blocked_symlink",
    "blocked_protected",
    "invalid_encoding",
]
AgentsMdMode = Literal["full", "heading_map"]
SkillSource = Literal["system", "workspace"]

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


@dataclass(frozen=True, slots=True)
class WorkspaceSkillWarning:
    """Structured warning produced during workspace AGENTS.md or skill resolution."""

    code: str
    message: str
    skill_name: str | None = None
    path: str | None = None


@dataclass(frozen=True, slots=True)
class HeadingRange:
    """1-indexed inclusive Markdown heading section range (level=0 for Preamble)."""

    level: int
    title: str
    start_line: int
    end_line: int


@dataclass(frozen=True, slots=True)
class AgentsMdSnapshot:
    """Resolved snapshot of <workspace>/AGENTS.md with heading map metadata."""

    exists: bool
    path: str
    status: AgentsMdStatus
    mode: AgentsMdMode | None = None
    content: str | None = None
    headings: tuple[HeadingRange, ...] = ()
    headings_count: int = 0
    chars: int = 0
    lines: int = 0
    est_tokens: int = 0
    budget_compact: int = AGENTS_MD_BUDGET_COMPACT
    budget_full: int = AGENTS_MD_BUDGET_FULL
    warning: WorkspaceSkillWarning | None = None


@dataclass(frozen=True, slots=True)
class MergedSkillsView:
    """Immutable per-session/per-turn merged view of system and trusted workspace skills."""

    skills: Mapping[str, SkillDetail]
    skill_dirs: Mapping[str, Path]
    workspace_root: Path | None
    workspace_trusted: bool
    warnings: tuple[WorkspaceSkillWarning, ...]
    agents_md: AgentsMdSnapshot | None
    protected_dirs: tuple[str, ...] = ()
    home_dir: Path | None = None
    repo_root: Path | None = None

    def list_skills(self, *, include_disabled: bool = True) -> list[SkillSummary]:
        """Return sorted skill summaries from this immutable merged view."""
        items = [detail.summary for detail in self.skills.values()]
        if not include_disabled:
            items = [s for s in items if s.enabled and s.parse_error is None]
        return sorted(items, key=lambda s: s.slug)

    def get_skill(self, slug: str) -> SkillDetail:
        """Return full detail for a skill slug in this merged view."""
        from .registry import SkillNotFoundError, validate_skill_slug

        clean_slug = validate_skill_slug(slug)
        detail = self.skills.get(clean_slug)
        if detail is None:
            raise SkillNotFoundError(f"Skill not found: {clean_slug!r}")
        return detail

    def load_skill(self, slug: str) -> SkillDetail:
        """Load an enabled, valid skill's full instructions from this merged view."""
        from .registry import SkillDisabledError, SkillValidationError

        detail = self.get_skill(slug)
        if detail.summary.parse_error is not None:
            raise SkillValidationError(
                f"Skill {detail.summary.slug!r} has a parse error: {detail.summary.parse_error}"
            )
        if not detail.summary.enabled:
            raise SkillDisabledError(f"Skill {detail.summary.slug!r} is disabled")
        return detail

    def build_skills_index(self) -> list[SkillSummary]:
        """Return sorted valid enabled skill summaries for system prompt indexing."""
        return [s for s in self.list_skills(include_disabled=False) if s.description]

    def read_resource(self, slug: str, rel_path: str) -> dict[str, Any]:
        """Read a safe UTF-8 text resource inside the resolved skill directory."""
        detail = self.load_skill(slug)
        skill_folder = self.skill_dirs[detail.summary.slug]
        ws_root = self.workspace_root if detail.summary.source == "workspace" else None
        return read_safe_skill_resource(
            skill_folder,
            slug=detail.summary.slug,
            source=detail.summary.source,
            rel_path=rel_path,
            workspace_root=ws_root,
            protected_dirs=self.protected_dirs,
            home_dir=self.home_dir,
            repo_root=self.repo_root,
        )


def _mtime_iso(path: Path) -> str:
    try:
        ts = path.stat().st_mtime
        return datetime.fromtimestamp(ts, tz=UTC).isoformat()
    except OSError:
        return datetime.now(UTC).isoformat()


def _is_contained_and_unprotected(
    candidate: Path,
    *,
    container_roots: Sequence[Path],
    protected_dirs: Iterable[Path | str] = (),
    home_dir: Path | None = None,
    repo_root: Path | None = None,
    allow_equal: bool = False,
) -> tuple[bool, Path]:
    """Verify candidate and its realpath stay inside container_roots and off Protected Blocklist."""
    resolved = Path(os.path.realpath(candidate))
    if is_path_within_protected_dirs(
        candidate,
        protected_dirs,
        home_dir=home_dir,
        repo_root=repo_root,
    ) or is_path_within_protected_dirs(
        resolved,
        protected_dirs,
        home_dir=home_dir,
        repo_root=repo_root,
    ):
        return False, resolved

    for root in container_roots:
        canonical_root = Path(os.path.realpath(root))
        if not resolved.is_relative_to(canonical_root):
            return False, resolved
        if not allow_equal and resolved == canonical_root:
            return False, resolved
    return True, resolved


def _is_utf8_text_file(path: Path) -> bool:
    """Return True if path appears to be valid UTF-8 text without NUL bytes.

    Files larger than MAX_SKILL_RESOURCE_BYTES are checked on an 8 KiB prefix so
    skills__read_resource can surface an explicit size-limit error instead of hiding them.
    """
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size <= MAX_SKILL_RESOURCE_BYTES:
                raw = fh.read()
                if b"\x00" in raw:
                    return False
                raw.decode("utf-8")
                return True
            sample = fh.read(_BINARY_SAMPLE_BYTES)
            if b"\x00" in sample:
                return False
            decoder = codecs.getincrementaldecoder("utf-8")()
            decoder.decode(sample, final=False)
            return True
    except (OSError, UnicodeDecodeError):
        return False


def discover_safe_skill_resources(
    skill_folder: Path,
    *,
    skill_name: str,
    workspace_root: Path | None = None,
    protected_dirs: Iterable[Path | str] = (),
    home_dir: Path | None = None,
    repo_root: Path | None = None,
) -> tuple[tuple[str, ...], list[WorkspaceSkillWarning]]:
    """Recursively discover safe UTF-8 text resources inside a skill directory."""
    resolved_skill_dir = Path(os.path.realpath(skill_folder))
    container_roots: list[Path] = [resolved_skill_dir]
    if workspace_root is not None:
        container_roots.append(Path(os.path.realpath(workspace_root)))

    found: list[str] = []
    warnings: list[WorkspaceSkillWarning] = []

    for root, dirs, files in os.walk(skill_folder, followlinks=False):
        root_path = Path(root)
        next_dirs: list[str] = []
        for dname in sorted(dirs):
            if dname.startswith(".") or dname in _SKIPPED_RESOURCE_DIRS:
                continue
            subpath = root_path / dname
            if subpath.is_symlink():
                ok, _ = _is_contained_and_unprotected(
                    subpath,
                    container_roots=container_roots,
                    protected_dirs=protected_dirs,
                    home_dir=home_dir,
                    repo_root=repo_root,
                )
                if not ok:
                    warnings.append(
                        WorkspaceSkillWarning(
                            code="skill_blocked_symlink",
                            skill_name=skill_name,
                            path=str(subpath),
                            message=(
                                f"Skipped symlinked directory '{dname}' in skill '{skill_name}' "
                                "because it escapes containment or targets a protected path."
                            ),
                        )
                    )
                # Never follow symlinked directories to avoid traversal cycles.
                continue
            next_dirs.append(dname)
        dirs[:] = next_dirs

        for fname in sorted(files):
            if fname.startswith("."):
                continue
            fpath = root_path / fname
            rel = fpath.relative_to(skill_folder).as_posix()
            if rel == "SKILL.md":
                continue
            ok, resolved = _is_contained_and_unprotected(
                fpath,
                container_roots=container_roots,
                protected_dirs=protected_dirs,
                home_dir=home_dir,
                repo_root=repo_root,
            )
            if not ok:
                warnings.append(
                    WorkspaceSkillWarning(
                        code="skill_blocked_symlink",
                        skill_name=skill_name,
                        path=str(fpath),
                        message=(
                            f"Skipped resource '{rel}' in skill '{skill_name}' because its "
                            "resolved path escapes containment or targets a protected path."
                        ),
                    )
                )
                continue
            if not resolved.is_file():
                continue
            if not _is_utf8_text_file(resolved):
                continue
            found.append(rel)

    return tuple(sorted(found)), warnings


def read_safe_skill_resource(
    skill_folder: Path,
    *,
    slug: str,
    source: SkillSource,
    rel_path: str,
    workspace_root: Path | None = None,
    protected_dirs: Iterable[Path | str] = (),
    home_dir: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Read a safe UTF-8 text resource strictly contained within skill_folder."""
    from .registry import SkillNotFoundError, SkillValidationError

    if not isinstance(rel_path, str) or not rel_path.strip():
        raise SkillValidationError("Resource path must be a non-empty relative path")
    if "\x00" in rel_path:
        raise SkillValidationError("Resource path must not contain null bytes")

    cleaned = rel_path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned.startswith("/") or ".." in Path(cleaned).parts:
        raise SkillValidationError("Resource path traversal is forbidden")

    direct = skill_folder / cleaned
    if os.path.lexists(direct):
        candidate = direct
    elif not cleaned.startswith("references/") and os.path.lexists(
        skill_folder / "references" / cleaned
    ):
        candidate = skill_folder / "references" / cleaned
    else:
        raise SkillNotFoundError(f"Resource file not found for skill {slug!r}: {rel_path!r}")

    resolved_skill_dir = Path(os.path.realpath(skill_folder))
    container_roots: list[Path] = [resolved_skill_dir]
    if workspace_root is not None:
        container_roots.append(Path(os.path.realpath(workspace_root)))

    ok, resolved = _is_contained_and_unprotected(
        candidate,
        container_roots=container_roots,
        protected_dirs=protected_dirs,
        home_dir=home_dir,
        repo_root=repo_root,
    )
    if not ok:
        raise SkillValidationError(
            "Resource path escapes skill directory or targets a protected path"
        )
    if not resolved.is_file():
        raise SkillNotFoundError(f"Resource file not found for skill {slug!r}: {rel_path!r}")

    size = resolved.stat().st_size
    if size > MAX_SKILL_RESOURCE_BYTES:
        raise SkillValidationError(
            f"Resource file exceeds {MAX_SKILL_RESOURCE_BYTES} byte limit ({size} bytes)"
        )
    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        raise SkillNotFoundError(
            f"Resource file not found for skill {slug!r}: {rel_path!r}"
        ) from exc
    if b"\x00" in raw:
        raise SkillValidationError("Resource file must be valid UTF-8 text (binary files rejected)")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SkillValidationError("Resource file must be valid UTF-8 text") from exc

    return {
        "ok": True,
        "slug": slug,
        "source": source,
        "path": resolved.relative_to(resolved_skill_dir).as_posix(),
        "size_bytes": size,
        "content": text,
    }


def parse_markdown_heading_ranges(text: str) -> tuple[tuple[HeadingRange, ...], int]:
    """Parse #/##/### headings (ignoring fenced code blocks) with 1-indexed inclusive ranges."""
    lines = text.splitlines()
    total = len(lines)
    if total == 0:
        return (), 0

    raw_headings: list[tuple[int, str, int]] = []
    fence_char: str | None = None
    fence_len = 0

    for idx, line in enumerate(lines, start=1):
        if fence_char is not None:
            stripped = line.lstrip(" ")
            leading_spaces = len(line) - len(stripped)
            if leading_spaces <= 3 and stripped.startswith(fence_char * fence_len):
                rest = stripped.lstrip(fence_char)
                if not rest.strip():
                    fence_char = None
                    fence_len = 0
            continue

        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match is not None:
            marker = fence_match.group(1)
            fence_char = marker[0]
            fence_len = len(marker)
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match is not None:
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            raw_headings.append((level, title, idx))

    if not raw_headings:
        return (), 0

    ranges: list[HeadingRange] = []
    first_line = raw_headings[0][2]
    if first_line > 1 and any(line.strip() for line in lines[: first_line - 1]):
        ranges.append(
            HeadingRange(level=0, title="Preamble", start_line=1, end_line=first_line - 1)
        )

    for i, (level, title, start_line) in enumerate(raw_headings):
        end_line = raw_headings[i + 1][2] - 1 if i + 1 < len(raw_headings) else total
        ranges.append(
            HeadingRange(level=level, title=title, start_line=start_line, end_line=end_line)
        )

    return tuple(ranges), len(raw_headings)


def render_agents_md_block(snapshot: AgentsMdSnapshot | None, *, tier: PromptTier) -> str:
    """Render <workspace>/AGENTS.md verbatim when under tier budget, else full heading map."""
    if snapshot is None or snapshot.status != "loaded" or snapshot.content is None:
        return ""

    budget = AGENTS_MD_BUDGET_COMPACT if tier == "compact" else AGENTS_MD_BUDGET_FULL
    frame = (
        "Repository-scoped project instructions from AGENTS.md "
        "(subordinate to Operational Security Rules and daemon policy):"
    )
    if snapshot.chars <= budget:
        return f"{frame}\n\n{snapshot.content}"

    header = (
        f"AGENTS.md ({snapshot.lines} lines, {snapshot.chars:,} chars, "
        f"~{snapshot.est_tokens:,} tokens) exceeds the {budget:,}-char inline budget "
        f"for this model tier ({tier}); do not guess omitted rules. Read relevant sections "
        'via coding__code_read("AGENTS.md", start_line=..., end_line=...) before editing.'
    )
    map_lines: list[str] = []
    if snapshot.headings:
        for h in snapshot.headings:
            if h.level == 0:
                map_lines.append(f"- Preamble (L{h.start_line}-L{h.end_line})")
            else:
                indent = "  " * (h.level - 1)
                hashes = "#" * h.level
                map_lines.append(f"{indent}- {hashes} {h.title} (L{h.start_line}-L{h.end_line})")
    else:
        map_lines.append(
            f"- Full file (L1-L{max(1, snapshot.lines)}) — no Markdown headings detected."
        )
    return "\n\n".join([frame, header, "\n".join(map_lines)])


def _compute_workspace_skills_fingerprint(
    skills_root: Path,
) -> tuple[tuple[str, int, int, bool], ...]:
    """Compute a symlink-safe mtime/size fingerprint for <workspace>/.assistant-agent/skills/."""
    entries: list[tuple[str, int, int, bool]] = []
    try:
        st_root = os.lstat(skills_root)
        entries.append((".", st_root.st_mtime_ns, st_root.st_size, os.path.islink(skills_root)))
    except OSError:
        return ()

    if not skills_root.is_dir():
        return tuple(entries)

    try:
        children = sorted(skills_root.iterdir(), key=lambda p: p.name)
    except OSError:
        return tuple(entries)

    for child in children:
        if child.name.startswith("."):
            continue
        try:
            st = os.lstat(child)
            is_link = os.path.islink(child)
            entries.append((child.name, st.st_mtime_ns, st.st_size, is_link))
        except OSError:
            continue
        if is_link or not child.is_dir():
            continue
        for root, dirs, files in os.walk(child, followlinks=False):
            root_path = Path(root)
            kept_dirs: list[str] = []
            for dname in sorted(dirs):
                if dname.startswith(".") or dname in _SKIPPED_RESOURCE_DIRS:
                    continue
                dpath = root_path / dname
                try:
                    dst = os.lstat(dpath)
                    dlink = os.path.islink(dpath)
                    rel = dpath.relative_to(skills_root).as_posix()
                    entries.append((rel, dst.st_mtime_ns, dst.st_size, dlink))
                    if not dlink:
                        kept_dirs.append(dname)
                except OSError:
                    continue
            dirs[:] = kept_dirs
            for fname in sorted(files):
                if fname.startswith("."):
                    continue
                fpath = root_path / fname
                try:
                    fst = os.lstat(fpath)
                    rel = fpath.relative_to(skills_root).as_posix()
                    entries.append((rel, fst.st_mtime_ns, fst.st_size, os.path.islink(fpath)))
                except OSError:
                    continue
    return tuple(entries)


@dataclass(frozen=True, slots=True)
class _CachedAgentsMd:
    mtime_ns: int
    size: int
    snapshot: AgentsMdSnapshot


@dataclass(frozen=True, slots=True)
class _CachedWorkspaceSkills:
    fingerprint: tuple[tuple[str, int, int, bool], ...]
    system_keys: tuple[str, ...]
    skills: dict[str, SkillDetail]
    skill_dirs: dict[str, Path]
    warnings: tuple[WorkspaceSkillWarning, ...]


class WorkspaceSkillsResolver:
    """Thread-safe, mtime-cached resolver for <workspace>/AGENTS.md and .assistant-agent/skills/."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._agents_cache: dict[str, _CachedAgentsMd] = {}
        self._skills_cache: dict[str, _CachedWorkspaceSkills] = {}

    def clear_cache(self) -> None:
        """Clear cached workspace AGENTS.md and skills entries."""
        with self._lock:
            self._agents_cache.clear()
            self._skills_cache.clear()

    def _resolve_agents_md(
        self,
        resolved_ws: Path,
        *,
        protected_dirs: Iterable[Path | str],
        home_dir: Path | None,
        repo_root: Path | None,
        force_reload: bool = False,
    ) -> AgentsMdSnapshot:
        candidate = resolved_ws / "AGENTS.md"
        display_path = str(candidate)
        if not os.path.lexists(candidate):
            with self._lock:
                self._agents_cache.pop(str(resolved_ws), None)
            return AgentsMdSnapshot(exists=False, path=display_path, status="missing")

        ok, resolved_file = _is_contained_and_unprotected(
            candidate,
            container_roots=(resolved_ws,),
            protected_dirs=protected_dirs,
            home_dir=home_dir,
            repo_root=repo_root,
        )
        if not ok:
            warning = WorkspaceSkillWarning(
                code="agents_md_blocked_symlink",
                path=display_path,
                message=(
                    "AGENTS.md was blocked because its resolved path escapes the workspace "
                    "or targets a protected path."
                ),
            )
            with self._lock:
                self._agents_cache.pop(str(resolved_ws), None)
            return AgentsMdSnapshot(
                exists=True,
                path=display_path,
                status="blocked_symlink",
                warning=warning,
            )

        if not resolved_file.is_file():
            with self._lock:
                self._agents_cache.pop(str(resolved_ws), None)
            return AgentsMdSnapshot(exists=False, path=display_path, status="missing")

        try:
            st = resolved_file.stat()
        except OSError:
            return AgentsMdSnapshot(exists=False, path=display_path, status="missing")

        cache_key = str(resolved_ws)
        with self._lock:
            cached = self._agents_cache.get(cache_key)
            if (
                not force_reload
                and cached is not None
                and cached.mtime_ns == st.st_mtime_ns
                and cached.size == st.st_size
            ):
                return cached.snapshot

        try:
            raw_bytes = resolved_file.read_bytes()
        except OSError:
            return AgentsMdSnapshot(exists=False, path=display_path, status="missing")

        if b"\x00" in raw_bytes:
            warning = WorkspaceSkillWarning(
                code="invalid_encoding",
                path=display_path,
                message="AGENTS.md was skipped because it contains binary NUL bytes.",
            )
            snap = AgentsMdSnapshot(
                exists=True,
                path=display_path,
                status="invalid_encoding",
                warning=warning,
            )
        else:
            try:
                content = raw_bytes.decode("utf-8").lstrip("\ufeff").replace("\r\n", "\n")
            except UnicodeDecodeError:
                warning = WorkspaceSkillWarning(
                    code="invalid_encoding",
                    path=display_path,
                    message="AGENTS.md was skipped because it is not valid UTF-8 text.",
                )
                snap = AgentsMdSnapshot(
                    exists=True,
                    path=display_path,
                    status="invalid_encoding",
                    warning=warning,
                )
            else:
                chars = len(content)
                lines_count = len(content.splitlines())
                est_tokens = (chars + 3) // 4 if chars > 0 else 0
                headings, headings_count = parse_markdown_heading_ranges(content)
                mode: AgentsMdMode = "full" if chars <= AGENTS_MD_BUDGET_FULL else "heading_map"
                snap = AgentsMdSnapshot(
                    exists=True,
                    path=display_path,
                    status="loaded",
                    mode=mode,
                    content=content,
                    headings=headings,
                    headings_count=headings_count,
                    chars=chars,
                    lines=lines_count,
                    est_tokens=est_tokens,
                )

        with self._lock:
            self._agents_cache[cache_key] = _CachedAgentsMd(
                mtime_ns=st.st_mtime_ns,
                size=st.st_size,
                snapshot=snap,
            )
        return snap

    def _resolve_workspace_skills(
        self,
        resolved_ws: Path,
        *,
        system_skills: Mapping[str, SkillDetail],
        protected_dirs: Iterable[Path | str],
        home_dir: Path | None,
        repo_root: Path | None,
        force_reload: bool = False,
    ) -> tuple[dict[str, SkillDetail], dict[str, Path], tuple[WorkspaceSkillWarning, ...]]:
        from .registry import (
            SkillDetail,
            SkillSummary,
            SkillValidationError,
            parse_skill_markdown,
            validate_skill_slug,
        )

        dot_dir = resolved_ws / ".assistant-agent"
        skills_root = dot_dir / "skills"
        cache_key = str(resolved_ws)

        if not os.path.lexists(dot_dir):
            with self._lock:
                self._skills_cache.pop(cache_key, None)
            return {}, {}, ()

        ok_dot, resolved_dot = _is_contained_and_unprotected(
            dot_dir,
            container_roots=(resolved_ws,),
            protected_dirs=protected_dirs,
            home_dir=home_dir,
            repo_root=repo_root,
        )
        if not ok_dot:
            warning = WorkspaceSkillWarning(
                code="skill_blocked_symlink",
                path=str(dot_dir),
                message=(
                    ".assistant-agent/ was blocked because its resolved path escapes "
                    "the workspace or targets a protected path."
                ),
            )
            with self._lock:
                self._skills_cache.pop(cache_key, None)
            return {}, {}, (warning,)

        if not resolved_dot.is_dir() or not os.path.lexists(skills_root):
            with self._lock:
                self._skills_cache.pop(cache_key, None)
            return {}, {}, ()

        ok_root, resolved_skills_root = _is_contained_and_unprotected(
            skills_root,
            container_roots=(resolved_ws,),
            protected_dirs=protected_dirs,
            home_dir=home_dir,
            repo_root=repo_root,
        )
        if not ok_root:
            warning = WorkspaceSkillWarning(
                code="skill_blocked_symlink",
                path=str(skills_root),
                message=(
                    ".assistant-agent/skills/ was blocked because its resolved path escapes "
                    "the workspace or targets a protected path."
                ),
            )
            with self._lock:
                self._skills_cache.pop(cache_key, None)
            return {}, {}, (warning,)

        if not resolved_skills_root.is_dir():
            with self._lock:
                self._skills_cache.pop(cache_key, None)
            return {}, {}, ()

        system_names: set[str] = set()
        for slug, detail in system_skills.items():
            system_names.add(slug)
            if detail.summary.name:
                system_names.add(detail.summary.name)
        system_keys = tuple(sorted(system_names))
        fingerprint = _compute_workspace_skills_fingerprint(skills_root)

        with self._lock:
            cached = self._skills_cache.get(cache_key)
            if (
                not force_reload
                and cached is not None
                and cached.fingerprint == fingerprint
                and cached.system_keys == system_keys
            ):
                return cached.skills, cached.skill_dirs, cached.warnings

        ws_skills: dict[str, SkillDetail] = {}
        ws_skill_dirs: dict[str, Path] = {}
        warnings: list[WorkspaceSkillWarning] = []

        try:
            children = sorted(skills_root.iterdir(), key=lambda p: p.name)
        except OSError:
            return {}, {}, ()

        for child in children:
            if child.name.startswith("."):
                continue
            ok_child, resolved_child = _is_contained_and_unprotected(
                child,
                container_roots=(resolved_ws,),
                protected_dirs=protected_dirs,
                home_dir=home_dir,
                repo_root=repo_root,
            )
            if not ok_child:
                warnings.append(
                    WorkspaceSkillWarning(
                        code="skill_blocked_symlink",
                        skill_name=child.name,
                        path=str(child),
                        message=(
                            f"Workspace skill directory '{child.name}' was blocked because its "
                            "resolved path escapes the workspace or targets a protected path."
                        ),
                    )
                )
                continue

            if not resolved_child.is_dir():
                continue

            skill_file = child / "SKILL.md"
            if not os.path.lexists(skill_file):
                continue

            ok_skill_file, resolved_skill_file = _is_contained_and_unprotected(
                skill_file,
                container_roots=(resolved_child, resolved_ws),
                protected_dirs=protected_dirs,
                home_dir=home_dir,
                repo_root=repo_root,
            )
            if not ok_skill_file:
                warnings.append(
                    WorkspaceSkillWarning(
                        code="skill_blocked_symlink",
                        skill_name=child.name,
                        path=str(skill_file),
                        message=(
                            f"Workspace skill '{child.name}' SKILL.md was blocked because its "
                            "resolved path escapes containment or targets a protected path."
                        ),
                    )
                )
                continue

            if not resolved_skill_file.is_file():
                continue

            try:
                slug = validate_skill_slug(child.name)
            except SkillValidationError as exc:
                logger.warning("Ignoring invalid workspace skill folder %r: %s", child.name, exc)
                continue

            try:
                raw_bytes = resolved_skill_file.read_bytes()
            except OSError as exc:
                logger.warning("Failed to read workspace skill %r: %s", slug, exc)
                continue

            if b"\x00" in raw_bytes:
                warnings.append(
                    WorkspaceSkillWarning(
                        code="invalid_encoding",
                        skill_name=slug,
                        path=str(skill_file),
                        message=(
                            f"Workspace skill '{slug}' SKILL.md was skipped because it "
                            "contains binary NUL bytes."
                        ),
                    )
                )
                continue

            try:
                raw = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                warnings.append(
                    WorkspaceSkillWarning(
                        code="invalid_encoding",
                        skill_name=slug,
                        path=str(skill_file),
                        message=(
                            f"Workspace skill '{slug}' SKILL.md was skipped because it "
                            "is not valid UTF-8 text."
                        ),
                    )
                )
                continue

            try:
                fm, body = parse_skill_markdown(raw, fallback_slug=slug)
            except SkillValidationError as exc:
                logger.warning("Failed to parse workspace skill %r: %s", slug, exc)
                continue

            canonical_name = str(fm.get("name") or slug)
            collision_name: str | None = None
            if slug in system_skills or slug in system_names:
                collision_name = slug
            elif canonical_name in system_skills or canonical_name in system_names:
                collision_name = canonical_name

            if collision_name is not None:
                msg = (
                    f"Workspace skill '{collision_name}' was ignored because a system skill "
                    "with the same name already exists."
                )
                warnings.append(
                    WorkspaceSkillWarning(
                        code="skill_name_collision",
                        skill_name=collision_name,
                        path=str(skill_file),
                        message=msg,
                    )
                )
                logger.warning("%s (workspace=%s)", msg, resolved_ws)
                continue

            resources, res_warnings = discover_safe_skill_resources(
                resolved_child,
                skill_name=slug,
                workspace_root=resolved_ws,
                protected_dirs=protected_dirs,
                home_dir=home_dir,
                repo_root=repo_root,
            )
            warnings.extend(res_warnings)

            summary = SkillSummary(
                slug=slug,
                name=canonical_name,
                description=str(fm.get("description") or ""),
                tags=tuple(fm.get("tags") or ()),
                enabled=bool(fm.get("enabled", True)),
                path=str(skill_file),
                references=resources,
                resources=resources,
                updated_at=_mtime_iso(resolved_skill_file),
                line_count=len(raw.splitlines()),
                char_count=len(raw),
                argument_hint=str(fm.get("argument_hint") or ""),
                license=str(fm.get("license") or ""),
                compatibility=str(fm.get("compatibility") or ""),
                parse_error=None,
                revision=0,
                source="workspace",
            )
            ws_skills[slug] = SkillDetail(summary=summary, body=body, frontmatter=fm)
            ws_skill_dirs[slug] = resolved_child

        warnings_tuple = tuple(warnings)
        with self._lock:
            self._skills_cache[cache_key] = _CachedWorkspaceSkills(
                fingerprint=fingerprint,
                system_keys=system_keys,
                skills=ws_skills,
                skill_dirs=ws_skill_dirs,
                warnings=warnings_tuple,
            )
        return ws_skills, ws_skill_dirs, warnings_tuple

    def resolve(
        self,
        *,
        system_skills: Mapping[str, SkillDetail],
        system_skills_dir: Path,
        workspace_path: str | Path | None,
        workspace_trusted: bool = True,
        protected_dirs: Iterable[Path | str] = (),
        home_dir: Path | None = None,
        repo_root: Path | None = None,
        force_reload: bool = False,
    ) -> MergedSkillsView:
        """Resolve an immutable MergedSkillsView for a session/request workspace."""
        prot_tuple = tuple(str(p) for p in protected_dirs)
        merged_skills: dict[str, SkillDetail] = dict(system_skills)
        merged_dirs: dict[str, Path] = {slug: system_skills_dir / slug for slug in system_skills}

        raw_ws = str(workspace_path).strip() if workspace_path is not None else ""
        if not raw_ws:
            return MergedSkillsView(
                skills=merged_skills,
                skill_dirs=merged_dirs,
                workspace_root=None,
                workspace_trusted=bool(workspace_trusted),
                warnings=(),
                agents_md=None,
                protected_dirs=prot_tuple,
                home_dir=home_dir,
                repo_root=repo_root,
            )

        home = (home_dir if home_dir is not None else Path.home()).resolve(strict=False)
        expanded = Path(raw_ws)
        if raw_ws == "~":
            expanded = home
        elif raw_ws.startswith("~/"):
            expanded = home / raw_ws[2:]
        else:
            expanded = expanded.expanduser()

        if is_path_within_protected_dirs(
            expanded,
            prot_tuple,
            home_dir=home,
            repo_root=repo_root,
        ):
            warning = WorkspaceSkillWarning(
                code="workspace_protected",
                path=raw_ws,
                message=(
                    "Workspace context was blocked because workspace_path is inside a "
                    "protected directory."
                ),
            )
            return MergedSkillsView(
                skills=merged_skills,
                skill_dirs=merged_dirs,
                workspace_root=None,
                workspace_trusted=False,
                warnings=(warning,),
                agents_md=AgentsMdSnapshot(
                    exists=False,
                    path=str(expanded / "AGENTS.md"),
                    status="blocked_protected",
                    warning=warning,
                ),
                protected_dirs=prot_tuple,
                home_dir=home,
                repo_root=repo_root,
            )

        resolved_ws = Path(os.path.realpath(expanded))
        if not resolved_ws.exists() or not resolved_ws.is_dir():
            return MergedSkillsView(
                skills=merged_skills,
                skill_dirs=merged_dirs,
                workspace_root=None,
                workspace_trusted=bool(workspace_trusted),
                warnings=(),
                agents_md=AgentsMdSnapshot(
                    exists=False,
                    path=str(resolved_ws / "AGENTS.md"),
                    status="missing",
                ),
                protected_dirs=prot_tuple,
                home_dir=home,
                repo_root=repo_root,
            )

        if not workspace_trusted:
            warnings_list: list[WorkspaceSkillWarning] = []
            agents_warning = WorkspaceSkillWarning(
                code="workspace_untrusted",
                path=str(resolved_ws / "AGENTS.md"),
                message=("Workspace AGENTS.md was skipped because the workspace is not trusted."),
            )
            warnings_list.append(agents_warning)
            ws_skills_dir = resolved_ws / ".assistant-agent" / "skills"
            if os.path.lexists(ws_skills_dir):
                warnings_list.append(
                    WorkspaceSkillWarning(
                        code="workspace_untrusted",
                        path=str(ws_skills_dir),
                        message=(
                            "Workspace .assistant-agent/skills/ was skipped because the "
                            "workspace is not trusted."
                        ),
                    )
                )
            return MergedSkillsView(
                skills=merged_skills,
                skill_dirs=merged_dirs,
                workspace_root=resolved_ws,
                workspace_trusted=False,
                warnings=tuple(warnings_list),
                agents_md=AgentsMdSnapshot(
                    exists=False,
                    path=str(resolved_ws / "AGENTS.md"),
                    status="skipped_untrusted",
                    warning=agents_warning,
                ),
                protected_dirs=prot_tuple,
                home_dir=home,
                repo_root=repo_root,
            )

        agents_snap = self._resolve_agents_md(
            resolved_ws,
            protected_dirs=prot_tuple,
            home_dir=home,
            repo_root=repo_root,
            force_reload=force_reload,
        )
        ws_skills, ws_skill_dirs, ws_warnings = self._resolve_workspace_skills(
            resolved_ws,
            system_skills=system_skills,
            protected_dirs=prot_tuple,
            home_dir=home,
            repo_root=repo_root,
            force_reload=force_reload,
        )

        all_warnings: list[WorkspaceSkillWarning] = []
        if agents_snap.warning is not None:
            all_warnings.append(agents_snap.warning)
        all_warnings.extend(ws_warnings)

        merged_skills.update(ws_skills)
        merged_dirs.update(ws_skill_dirs)

        return MergedSkillsView(
            skills=merged_skills,
            skill_dirs=merged_dirs,
            workspace_root=resolved_ws,
            workspace_trusted=True,
            warnings=tuple(all_warnings),
            agents_md=agents_snap,
            protected_dirs=prot_tuple,
            home_dir=home,
            repo_root=repo_root,
        )
