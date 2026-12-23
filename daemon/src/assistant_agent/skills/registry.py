"""Hot-reloadable root skills/ registry compatible with agentskills.io SKILL.md."""

from __future__ import annotations

import logging
import os
import re
import shutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from assistant_agent.utils import atomic_write_text

from .workspace_context import (
    MAX_SKILL_RESOURCE_BYTES,
    MergedSkillsView,
    SkillSource,
    WorkspaceSkillsResolver,
    discover_safe_skill_resources,
    read_safe_skill_resource,
)

logger = logging.getLogger(__name__)

SKILL_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
MAX_DESCRIPTION_CHARS = 1024
MAX_BODY_CHARS = 65_536
MAX_REFERENCE_BYTES = MAX_SKILL_RESOURCE_BYTES
MAX_TAGS = 16
MAX_ARGUMENT_HINT_CHARS = 200
_KNOWN_FRONTMATTER_KEYS = frozenset(
    {
        "name",
        "description",
        "tags",
        "enabled",
        "argument_hint",
        "license",
        "compatibility",
        "metadata",
    }
)
_SKIPPED_RESOURCE_DIRS: frozenset[str] = frozenset({"__pycache__", "node_modules"})


class SkillValidationError(ValueError):
    """Raised when a skill slug, frontmatter field, or resource path is invalid."""


class SkillNotFoundError(KeyError):
    """Raised when a requested skill or reference file does not exist."""


class SkillAlreadyExistsError(FileExistsError):
    """Raised when creating a skill whose slug directory already exists."""


class SkillDisabledError(ValueError):
    """Raised when attempting to load a disabled skill."""


@dataclass(frozen=True, slots=True)
class SkillSummary:
    """Compact metadata summary for a discovered skill."""

    slug: str
    name: str
    description: str
    tags: tuple[str, ...]
    enabled: bool
    path: str
    references: tuple[str, ...]
    updated_at: str
    line_count: int
    char_count: int
    argument_hint: str = ""
    license: str = ""
    compatibility: str = ""
    parse_error: str | None = None
    revision: int = 0
    source: SkillSource = "system"
    resources: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SkillDetail:
    """Full skill detail including Markdown body and frontmatter."""

    summary: SkillSummary
    body: str
    frontmatter: dict[str, Any] = field(default_factory=dict)


def validate_skill_slug(slug: str) -> str:
    """Validate and return a safe kebab-case skill slug."""
    if not isinstance(slug, str):
        raise SkillValidationError("Skill slug must be a string")
    cleaned = slug.strip()
    if not cleaned or "--" in cleaned or not SKILL_SLUG_RE.fullmatch(cleaned):
        raise SkillValidationError(
            f"Invalid skill slug {slug!r}; must match lowercase kebab-case "
            "(a-z, 0-9, single hyphens, 1..64 chars, no leading/trailing/double hyphens)"
        )
    return cleaned


def _normalize_tags(tags: Iterable[str] | None) -> tuple[str, ...]:
    if tags is None:
        return ()
    seen: set[str] = set()
    out: list[str] = []
    for raw in tags:
        if not isinstance(raw, str):
            continue
        tag = raw.strip().lower()[:40]
        if not tag or tag in seen:
            continue
        seen.add(tag)
        out.append(tag)
        if len(out) >= MAX_TAGS:
            break
    return tuple(out)


def _unquote_yaml_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"') and len(val) >= 2) or (
        val.startswith("'") and val.endswith("'") and len(val) >= 2
    ):
        inner = val[1:-1]
        if val.startswith('"'):
            return (
                inner.replace('\\"', '"')
                .replace("\\n", "\n")
                .replace("\\t", "\t")
                .replace("\\\\", "\\")
            )
        return inner.replace("''", "'")
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in {"null", "~"}:
        return None
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        items: list[Any] = []
        current: list[str] = []
        quote_char: str | None = None
        for ch in inner:
            if quote_char is not None:
                current.append(ch)
                if ch == quote_char:
                    quote_char = None
            elif ch in {'"', "'"}:
                quote_char = ch
                current.append(ch)
            elif ch == ",":
                token = "".join(current).strip()
                if token:
                    items.append(_unquote_yaml_scalar(token))
                current = []
            else:
                current.append(ch)
        last = "".join(current).strip()
        if last:
            items.append(_unquote_yaml_scalar(last))
        return items
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    if re.fullmatch(r"-?\d+\.\d+", val):
        return float(val)
    return val


def _format_yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    needs_quote = (
        text == ""
        or text != text.strip()
        or text.lower() in {"true", "false", "null", "~"}
        or any(ch in text for ch in (":", "#", "\n", "\r", '"', "'", "[", "]", "{", "}", "&", "*"))
        or text[0] in {"-", "?", "!", "%", "@", "`", "|", ">"}
    )
    if not needs_quote:
        return text
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def _parse_simple_yaml(yaml_text: str) -> dict[str, Any]:
    """Parse a clean subset of YAML frontmatter (scalars, lists, block scalars, nested maps)."""
    lines = yaml_text.splitlines()
    data: dict[str, Any] = {}
    idx = 0
    n = len(lines)

    while idx < n:
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        if raw_line.startswith((" ", "\t")):
            raise SkillValidationError(f"Unexpected indentation in frontmatter at line {idx + 1}")
        if ":" not in raw_line:
            raise SkillValidationError(f"Malformed frontmatter line {idx + 1}: {raw_line!r}")

        key_raw, _, rest = raw_line.partition(":")
        key = key_raw.strip()
        if not key:
            raise SkillValidationError(f"Empty key in frontmatter at line {idx + 1}")
        val_str = rest.strip()
        idx += 1

        if val_str in {"|", "|-", ">", ">-"}:
            block_lines: list[str] = []
            block_indent: int | None = None
            while idx < n:
                nxt = lines[idx]
                if not nxt.strip():
                    block_lines.append("")
                    idx += 1
                    continue
                indent = len(nxt) - len(nxt.lstrip(" "))
                if indent == 0:
                    break
                if block_indent is None:
                    block_indent = indent
                block_lines.append(nxt[min(indent, block_indent) :])
                idx += 1
            joined = (
                "\n".join(block_lines)
                if val_str.startswith("|")
                else " ".join(line.strip() for line in block_lines if line.strip())
            )
            data[key] = joined.strip()
            continue

        if val_str:
            data[key] = _unquote_yaml_scalar(val_str)
            continue

        # Empty inline value: peek ahead for indented list or nested mapping
        list_items: list[Any] = []
        map_items: dict[str, Any] = {}
        mode: str | None = None
        while idx < n:
            nxt = lines[idx]
            nxt_stripped = nxt.strip()
            if not nxt_stripped or nxt_stripped.startswith("#"):
                idx += 1
                continue
            if not nxt.startswith((" ", "\t")):
                break
            if nxt_stripped.startswith("- "):
                if mode == "map":
                    raise SkillValidationError(
                        f"Mixed list/mapping under key {key!r} at line {idx + 1}"
                    )
                mode = "list"
                list_items.append(_unquote_yaml_scalar(nxt_stripped[2:].strip()))
                idx += 1
            elif ":" in nxt_stripped:
                if mode == "list":
                    raise SkillValidationError(
                        f"Mixed mapping/list under key {key!r} at line {idx + 1}"
                    )
                mode = "map"
                sub_k, _, sub_v = nxt_stripped.partition(":")
                map_items[sub_k.strip()] = _unquote_yaml_scalar(sub_v.strip())
                idx += 1
            else:
                raise SkillValidationError(
                    f"Unsupported indented YAML line {idx + 1} under {key!r}: {nxt!r}"
                )

        if mode == "list":
            data[key] = list_items
        elif mode == "map":
            data[key] = map_items
        else:
            data[key] = ""

    return data


def parse_skill_markdown(
    raw_text: str, *, fallback_slug: str | None = None
) -> tuple[dict[str, Any], str]:
    """Parse YAML frontmatter + Markdown body from a SKILL.md document."""
    text = raw_text.lstrip("\ufeff").replace("\r\n", "\n")
    if not text.startswith("---\n") and text.strip() != "---":
        raise SkillValidationError("SKILL.md must begin with YAML frontmatter delimited by '---'")

    lines = text.split("\n")
    end_idx: int | None = None
    for i in range(1, len(lines)):
        if lines[i].strip() in {"---", "..."}:
            end_idx = i
            break
    if end_idx is None:
        raise SkillValidationError("SKILL.md frontmatter is missing a closing '---' delimiter")

    yaml_text = "\n".join(lines[1:end_idx])
    body = "\n".join(lines[end_idx + 1 :]).strip()
    frontmatter = _parse_simple_yaml(yaml_text)

    raw_name = frontmatter.get("name")
    if raw_name is None or (isinstance(raw_name, str) and not raw_name.strip()):
        if fallback_slug is None:
            raise SkillValidationError("SKILL.md frontmatter requires 'name'")
        frontmatter["name"] = validate_skill_slug(fallback_slug)
    else:
        frontmatter["name"] = validate_skill_slug(str(raw_name))

    raw_desc = frontmatter.get("description")
    if not isinstance(raw_desc, str) or not raw_desc.strip():
        raise SkillValidationError("SKILL.md frontmatter requires a non-empty 'description'")
    desc = raw_desc.strip()
    if len(desc) > MAX_DESCRIPTION_CHARS:
        raise SkillValidationError(
            f"Skill description exceeds {MAX_DESCRIPTION_CHARS} characters (got {len(desc)})"
        )
    frontmatter["description"] = desc

    raw_tags = frontmatter.get("tags")
    if raw_tags is None:
        frontmatter["tags"] = []
    elif isinstance(raw_tags, list):
        frontmatter["tags"] = list(_normalize_tags(str(t) for t in raw_tags))
    elif isinstance(raw_tags, str):
        frontmatter["tags"] = list(_normalize_tags(raw_tags.split(",")))
    else:
        raise SkillValidationError("Skill 'tags' must be a list of strings")

    raw_enabled = frontmatter.get("enabled", True)
    if not isinstance(raw_enabled, bool):
        raise SkillValidationError("Skill 'enabled' must be a boolean (true or false)")
    frontmatter["enabled"] = raw_enabled

    raw_hint = frontmatter.get("argument_hint", "")
    if raw_hint is None:
        raw_hint = ""
    if not isinstance(raw_hint, str):
        raise SkillValidationError("Skill 'argument_hint' must be a string")
    if len(raw_hint.strip()) > MAX_ARGUMENT_HINT_CHARS:
        raise SkillValidationError(
            f"Skill 'argument_hint' exceeds {MAX_ARGUMENT_HINT_CHARS} characters"
        )
    frontmatter["argument_hint"] = raw_hint.strip()

    if len(body) > MAX_BODY_CHARS:
        raise SkillValidationError(f"Skill body exceeds {MAX_BODY_CHARS} characters")

    return frontmatter, body


def serialize_skill_markdown(frontmatter: Mapping[str, Any], body: str) -> str:
    """Serialize frontmatter and Markdown body into clean SKILL.md format."""
    lines: list[str] = ["---"]
    ordered_keys = [
        "name",
        "description",
        "tags",
        "enabled",
        "argument_hint",
        "license",
        "compatibility",
        "metadata",
    ]
    extra_keys = [k for k in frontmatter if k not in _KNOWN_FRONTMATTER_KEYS]
    for key in [*ordered_keys, *extra_keys]:
        if key not in frontmatter:
            continue
        val = frontmatter[key]
        if key in {"argument_hint", "license", "compatibility"} and (val is None or str(val) == ""):
            continue
        if key == "tags":
            tags_list = list(_normalize_tags(val if isinstance(val, list) else []))
            if not tags_list:
                continue
            lines.append("tags:")
            for tag in tags_list:
                lines.append(f"  - {_format_yaml_scalar(tag)}")
            continue
        if isinstance(val, list):
            if not val:
                lines.append(f"{key}: []")
            else:
                lines.append(f"{key}:")
                for item in val:
                    lines.append(f"  - {_format_yaml_scalar(item)}")
            continue
        if isinstance(val, dict):
            if not val:
                continue
            lines.append(f"{key}:")
            for sub_k, sub_v in val.items():
                lines.append(f"  {sub_k}: {_format_yaml_scalar(sub_v)}")
            continue
        lines.append(f"{key}: {_format_yaml_scalar(val)}")

    lines.append("---")
    cleaned_body = body.replace("\r\n", "\n").strip()
    if cleaned_body:
        return "\n".join(lines) + "\n\n" + cleaned_body + "\n"
    return "\n".join(lines) + "\n"


def _atomic_write_text(target: Path, content: str) -> None:
    atomic_write_text(target, content)


def _mtime_iso(path: Path) -> str:
    try:
        ts = path.stat().st_mtime
        return datetime.fromtimestamp(ts, tz=UTC).isoformat()
    except OSError:
        return datetime.now(UTC).isoformat()


class SkillRegistry:
    """Hot-reloadable manager for root-level skills/<slug>/SKILL.md packages."""

    def __init__(self, skills_dir: Path | str, *, repo_root: Path | None = None) -> None:
        raw_dir = Path(skills_dir)
        if not raw_dir.is_absolute() and repo_root is not None:
            raw_dir = repo_root / raw_dir
        self.skills_dir = raw_dir.resolve(strict=False)
        self.repo_root = repo_root.resolve(strict=False) if repo_root is not None else None
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self._revision: int = 0
        self._last_fingerprint: tuple[tuple[str, int, int], ...] | None = None
        self._skills: dict[str, SkillDetail] = {}
        self._workspace_resolver = WorkspaceSkillsResolver()

    @property
    def revision(self) -> int:
        return self._revision

    def display_skills_dir(self) -> str:
        if self.repo_root is not None:
            try:
                return self.skills_dir.relative_to(self.repo_root).as_posix()
            except ValueError:
                pass
        return str(self.skills_dir)

    def _compute_fingerprint(self) -> tuple[tuple[str, int, int], ...]:
        if not self.skills_dir.is_dir():
            return ()
        entries: list[tuple[str, int, int]] = []
        try:
            children = sorted(self.skills_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            return ()
        for child in children:
            if child.name.startswith(".") or not child.is_dir():
                continue
            try:
                st = os.lstat(child)
                entries.append((f"{child.name}/", st.st_mtime_ns, st.st_size))
            except OSError:
                continue
            for root, dirs, files in os.walk(child, followlinks=False):
                root_path = Path(root)
                next_dirs: list[str] = []
                for dname in sorted(dirs):
                    if dname.startswith(".") or dname in _SKIPPED_RESOURCE_DIRS:
                        continue
                    dpath = root_path / dname
                    if os.path.islink(dpath):
                        try:
                            dst = os.lstat(dpath)
                            rel = dpath.relative_to(self.skills_dir).as_posix()
                            entries.append((rel, dst.st_mtime_ns, dst.st_size))
                        except OSError:
                            continue
                        continue
                    next_dirs.append(dname)
                dirs[:] = next_dirs
                for fname in sorted(files):
                    if fname.startswith("."):
                        continue
                    fpath = root_path / fname
                    try:
                        st = os.lstat(fpath)
                        rel = fpath.relative_to(self.skills_dir).as_posix()
                        entries.append((rel, st.st_mtime_ns, st.st_size))
                    except OSError:
                        continue
        return tuple(entries)

    def _discover_resources(self, skill_folder: Path, skill_name: str = "") -> tuple[str, ...]:
        name = skill_name or skill_folder.name
        found, warnings = discover_safe_skill_resources(
            skill_folder,
            skill_name=name,
            workspace_root=None,
        )
        for warning in warnings:
            logger.warning("%s", warning.message)
        return found

    def _display_skill_path(self, skill_file: Path) -> str:
        if self.repo_root is not None:
            try:
                return skill_file.relative_to(self.repo_root).as_posix()
            except ValueError:
                pass
        return str(skill_file)

    def _scan(self, *, force: bool = False) -> bool:
        """Check filesystem fingerprint and rescan skills if changed. Returns True if rescanned."""
        fingerprint = self._compute_fingerprint()
        if not force and self._last_fingerprint == fingerprint:
            return False

        next_rev = self._revision + 1
        parsed: dict[str, SkillDetail] = {}
        if self.skills_dir.is_dir():
            for child in sorted(self.skills_dir.iterdir(), key=lambda p: p.name):
                if child.name.startswith(".") or not child.is_dir():
                    continue
                slug = child.name
                skill_file = child / "SKILL.md"
                resources = self._discover_resources(child, slug)

                try:
                    validate_skill_slug(slug)
                except SkillValidationError as exc:
                    logger.warning("Ignoring invalid skill folder %r: %s", slug, exc)
                    summary = SkillSummary(
                        slug=slug,
                        name=slug,
                        description="",
                        tags=(),
                        enabled=False,
                        path=self._display_skill_path(skill_file),
                        references=resources,
                        updated_at=_mtime_iso(child),
                        line_count=0,
                        char_count=0,
                        parse_error=str(exc),
                        revision=next_rev,
                        source="system",
                        resources=resources,
                    )
                    parsed[slug] = SkillDetail(summary=summary, body="", frontmatter={})
                    continue

                if not skill_file.is_file():
                    err = f"Missing SKILL.md in skills/{slug}/"
                    logger.warning("%s", err)
                    summary = SkillSummary(
                        slug=slug,
                        name=slug,
                        description="",
                        tags=(),
                        enabled=False,
                        path=self._display_skill_path(skill_file),
                        references=resources,
                        updated_at=_mtime_iso(child),
                        line_count=0,
                        char_count=0,
                        parse_error=err,
                        revision=next_rev,
                        source="system",
                        resources=resources,
                    )
                    parsed[slug] = SkillDetail(summary=summary, body="", frontmatter={})
                    continue

                try:
                    raw = skill_file.read_text(encoding="utf-8")
                    fm, body = parse_skill_markdown(raw, fallback_slug=slug)
                    summary = SkillSummary(
                        slug=slug,
                        name=str(fm.get("name") or slug),
                        description=str(fm.get("description") or ""),
                        tags=tuple(fm.get("tags") or ()),
                        enabled=bool(fm.get("enabled", True)),
                        path=self._display_skill_path(skill_file),
                        references=resources,
                        updated_at=_mtime_iso(skill_file),
                        line_count=len(raw.splitlines()),
                        char_count=len(raw),
                        argument_hint=str(fm.get("argument_hint") or ""),
                        license=str(fm.get("license") or ""),
                        compatibility=str(fm.get("compatibility") or ""),
                        parse_error=None,
                        revision=next_rev,
                        source="system",
                        resources=resources,
                    )
                    parsed[slug] = SkillDetail(summary=summary, body=body, frontmatter=fm)
                except (OSError, UnicodeDecodeError, SkillValidationError) as exc:
                    logger.warning("Failed to parse skills/%s/SKILL.md: %s", slug, exc)
                    summary = SkillSummary(
                        slug=slug,
                        name=slug,
                        description="",
                        tags=(),
                        enabled=False,
                        path=self._display_skill_path(skill_file),
                        references=resources,
                        updated_at=_mtime_iso(skill_file),
                        line_count=0,
                        char_count=0,
                        parse_error=str(exc),
                        revision=next_rev,
                        source="system",
                        resources=resources,
                    )
                    parsed[slug] = SkillDetail(summary=summary, body="", frontmatter={})

        self._skills = parsed
        self._last_fingerprint = fingerprint
        self._revision = next_rev
        return True

    def reload(self) -> list[SkillSummary]:
        """Force a full rescan of skills_dir and clear workspace cache."""
        self._scan(force=True)
        self._workspace_resolver.clear_cache()
        return [d.summary for d in self._skills.values()]

    def resolve_for_workspace(
        self,
        workspace_path: str | Path | None,
        *,
        workspace_trusted: bool = True,
        protected_dirs: Iterable[Path | str] = (),
        home_dir: Path | None = None,
        repo_root: Path | None = None,
        force_reload: bool = False,
    ) -> MergedSkillsView:
        """Return an immutable merged view of system skills + trusted workspace skills/AGENTS.md."""
        self._scan(force=force_reload)
        return self._workspace_resolver.resolve(
            system_skills=self._skills,
            system_skills_dir=self.skills_dir,
            workspace_path=workspace_path,
            workspace_trusted=workspace_trusted,
            protected_dirs=protected_dirs,
            home_dir=home_dir,
            repo_root=repo_root if repo_root is not None else self.repo_root,
            force_reload=force_reload,
        )

    def list_skills(self, *, include_disabled: bool = True) -> list[SkillSummary]:
        """Hot-reload if needed and return sorted skill summaries."""
        self._scan(force=False)
        items = [d.summary for d in self._skills.values()]
        if not include_disabled:
            items = [s for s in items if s.enabled and s.parse_error is None]
        return sorted(items, key=lambda s: s.slug)

    def get_skill(self, slug: str) -> SkillDetail:
        """Hot-reload if needed and return full detail for a skill slug."""
        clean_slug = validate_skill_slug(slug)
        self._scan(force=False)
        detail = self._skills.get(clean_slug)
        if detail is None:
            raise SkillNotFoundError(f"Skill not found: {clean_slug!r}")
        return detail

    def load_skill(self, slug: str) -> SkillDetail:
        """Load an enabled, valid skill's full instructions for agent execution."""
        detail = self.get_skill(slug)
        if detail.summary.parse_error is not None:
            raise SkillValidationError(
                f"Skill {detail.summary.slug!r} has a parse error: {detail.summary.parse_error}"
            )
        if not detail.summary.enabled:
            raise SkillDisabledError(f"Skill {detail.summary.slug!r} is disabled")
        return detail

    def build_skills_index(self) -> list[tuple[str, str]]:
        """Return [(slug, description), ...] for all valid enabled skills."""
        return [
            (s.slug, s.description)
            for s in self.list_skills(include_disabled=False)
            if s.description
        ]

    def format_skills_index_block(self) -> str:
        """Render a compact 1-line-per-skill index for system prompt progressive disclosure."""
        entries = self.build_skills_index()
        if not entries:
            return ""
        lines = ["Available Skills (call skills__load with a slug to read full instructions):"]
        for slug, desc in entries:
            lines.append(f"- /{slug}: {desc}")
        return "\n".join(lines)

    def create_skill(
        self,
        *,
        slug: str,
        description: str,
        body: str,
        tags: Iterable[str] = (),
        enabled: bool = True,
        argument_hint: str = "",
    ) -> SkillDetail:
        """Create a new skills/<slug>/SKILL.md atomically and hot-reload."""
        clean_slug = validate_skill_slug(slug)
        clean_desc = description.strip()
        if not clean_desc or len(clean_desc) > MAX_DESCRIPTION_CHARS:
            raise SkillValidationError(
                f"Skill description must be 1..{MAX_DESCRIPTION_CHARS} characters"
            )
        clean_body = body.strip()
        if len(clean_body) > MAX_BODY_CHARS:
            raise SkillValidationError(f"Skill body exceeds {MAX_BODY_CHARS} characters")
        clean_hint = argument_hint.strip()
        if len(clean_hint) > MAX_ARGUMENT_HINT_CHARS:
            raise SkillValidationError(
                f"Skill argument_hint exceeds {MAX_ARGUMENT_HINT_CHARS} characters"
            )

        folder = (self.skills_dir / clean_slug).resolve(strict=False)
        if folder.parent != self.skills_dir:
            raise SkillValidationError("Skill folder escapes skills_dir")
        if folder.exists():
            raise SkillAlreadyExistsError(f"Skill {clean_slug!r} already exists")

        frontmatter: dict[str, Any] = {
            "name": clean_slug,
            "description": clean_desc,
            "tags": list(_normalize_tags(tags)),
            "enabled": bool(enabled),
            "argument_hint": clean_hint,
        }
        content = serialize_skill_markdown(frontmatter, clean_body)
        folder.mkdir(parents=True, exist_ok=False)
        _atomic_write_text(folder / "SKILL.md", content)
        self._scan(force=True)
        return self.get_skill(clean_slug)

    def update_skill(
        self,
        slug: str,
        *,
        description: str | None = None,
        body: str | None = None,
        tags: Iterable[str] | None = None,
        enabled: bool | None = None,
        argument_hint: str | None = None,
    ) -> SkillDetail:
        """Update an existing SKILL.md preserving unknown third-party frontmatter keys."""
        clean_slug = validate_skill_slug(slug)
        existing = self.get_skill(clean_slug)
        fm = dict(existing.frontmatter) if existing.frontmatter else {"name": clean_slug}
        fm["name"] = fm.get("name") or clean_slug

        if description is not None:
            clean_desc = description.strip()
            if not clean_desc or len(clean_desc) > MAX_DESCRIPTION_CHARS:
                raise SkillValidationError(
                    f"Skill description must be 1..{MAX_DESCRIPTION_CHARS} characters"
                )
            fm["description"] = clean_desc
        elif not fm.get("description"):
            raise SkillValidationError("Skill description cannot be empty")

        if tags is not None:
            fm["tags"] = list(_normalize_tags(tags))
        if enabled is not None:
            fm["enabled"] = bool(enabled)
        if argument_hint is not None:
            clean_hint = argument_hint.strip()
            if len(clean_hint) > MAX_ARGUMENT_HINT_CHARS:
                raise SkillValidationError(
                    f"Skill argument_hint exceeds {MAX_ARGUMENT_HINT_CHARS} characters"
                )
            fm["argument_hint"] = clean_hint

        next_body = existing.body if body is None else body.strip()
        if len(next_body) > MAX_BODY_CHARS:
            raise SkillValidationError(f"Skill body exceeds {MAX_BODY_CHARS} characters")

        folder = (self.skills_dir / clean_slug).resolve(strict=False)
        if folder.parent != self.skills_dir or not folder.is_dir():
            raise SkillNotFoundError(f"Skill not found: {clean_slug!r}")

        content = serialize_skill_markdown(fm, next_body)
        _atomic_write_text(folder / "SKILL.md", content)
        self._scan(force=True)
        return self.get_skill(clean_slug)

    def delete_skill(self, slug: str) -> bool:
        """Delete skills/<slug>/ strictly inside skills_dir and hot-reload."""
        clean_slug = validate_skill_slug(slug)
        folder = (self.skills_dir / clean_slug).resolve(strict=False)
        if folder.parent != self.skills_dir:
            raise SkillValidationError("Skill folder escapes skills_dir")
        if not folder.exists() or not folder.is_dir():
            raise SkillNotFoundError(f"Skill not found: {clean_slug!r}")
        shutil.rmtree(folder)
        self._scan(force=True)
        return True

    def read_resource(
        self,
        slug: str,
        rel_path: str,
        *,
        protected_dirs: Iterable[Path | str] = (),
        home_dir: Path | None = None,
        repo_root: Path | None = None,
    ) -> dict[str, Any]:
        """Read a safe UTF-8 text resource strictly inside skills/<slug>/."""
        detail = self.load_skill(slug)
        skill_folder = self.skills_dir / detail.summary.slug
        return read_safe_skill_resource(
            skill_folder,
            slug=detail.summary.slug,
            source=detail.summary.source,
            rel_path=rel_path,
            workspace_root=None,
            protected_dirs=protected_dirs,
            home_dir=home_dir,
            repo_root=repo_root if repo_root is not None else self.repo_root,
        )

    def read_reference(self, slug: str, rel_path: str) -> dict[str, Any]:
        """Read a UTF-8 resource file inside skills/<slug>/ (backward-compat alias)."""
        return self.read_resource(slug, rel_path)
