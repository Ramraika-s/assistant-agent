"""Per-session workspace file/image attachments and safe GitHub repo cloning."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from assistant_agent.documents import parse_document
from assistant_agent.storage.db import Database, SessionAttachmentRecord, WorkspaceRepoRecord

MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
MAX_EXTRACTED_TEXT_CHARS = 60_000
MAX_CLONE_BYTES = 500 * 1024 * 1024
CLONE_TIMEOUT_SECONDS = 120
DEFAULT_MAX_TREE_ENTRIES = 450

TREE_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        ".next",
        ".cache",
        "target",
    }
)

OWNER_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,120}$")
_SSH_GITHUB_RE = re.compile(r"^git@github\.com:([^/]+)/([^/]+)$")
_SHELL_META_CHARS = frozenset("?#;&|$`\n\r\t")
_PRIVATE_AUTH_MARKERS = (
    "could not read username",
    "authentication failed",
    "repository not found",
    "permission denied",
    "terminal prompts disabled",
    "could not read password",
    "the requested url returned error: 403",
    "the requested url returned error: 401",
    "host key verification failed",
)


class WorkspaceValidationError(ValueError):
    """Raised when a workspace filename, URL, branch, or path fails validation."""


class WorkspaceNotFoundError(KeyError):
    """Raised when a session, attachment, or cloned repository does not exist."""


class PrivateRepoAuthRequiredError(PermissionError):
    """Raised when cloning a repo requires explicit user permission for local auth."""

    code: str = "private_repo_auth_required"

    def __init__(
        self,
        message: str = (
            "Repository may be private or require authentication. "
            "Explicit permission is required to use local gh/SSH credentials."
        ),
    ) -> None:
        super().__init__(message)


class WorkspaceOperationError(RuntimeError):
    """Raised when a git clone/fetch operation fails, times out, or exceeds safety limits."""


@dataclass(frozen=True, slots=True)
class ParsedGitHubUrl:
    """Validated GitHub repository coordinates."""

    owner: str
    repo: str
    slug: str
    normalized_https_url: str
    clone_url: str
    is_ssh: bool


@dataclass(frozen=True, slots=True)
class RepoTreeResult:
    """Bounded .gitignore-aware recursive directory tree and stats."""

    tree_text: str
    truncated: bool
    file_count: int
    dir_count: int
    size_bytes: int


def _validate_owner_or_repo(part: str, label: str) -> str:
    if not part or part in {".", ".."} or ".." in part:
        raise WorkspaceValidationError(f"Invalid GitHub {label}: {part!r}")
    if OWNER_REPO_RE.fullmatch(part) is None:
        raise WorkspaceValidationError(
            f"Invalid GitHub {label} {part!r}; only [A-Za-z0-9._-] (1..100) is allowed"
        )
    return part


def parse_github_repo_url(repo_url: str, *, allow_private_auth: bool = False) -> ParsedGitHubUrl:
    """Strictly validate and normalize a GitHub HTTPS or SSH repository URL."""
    if not isinstance(repo_url, str) or not repo_url.strip():
        raise WorkspaceValidationError("repo_url must be a non-empty GitHub repository URL")
    cleaned = repo_url.strip()
    if "\x00" in cleaned or any(ch in _SHELL_META_CHARS for ch in cleaned):
        raise WorkspaceValidationError("repo_url contains disallowed characters")
    if any(ch.isspace() for ch in cleaned):
        raise WorkspaceValidationError("repo_url must not contain whitespace")
    if cleaned.startswith("-"):
        raise WorkspaceValidationError("repo_url must not start with '-'")

    ssh_match = _SSH_GITHUB_RE.fullmatch(cleaned)
    if ssh_match is not None:
        if not allow_private_auth:
            raise WorkspaceValidationError(
                "SSH GitHub URLs require explicit private-repo auth permission "
                "(set allow_private_auth=true or use an https://github.com/... URL)."
            )
        owner = _validate_owner_or_repo(ssh_match.group(1), "owner")
        raw_repo = ssh_match.group(2)
        if raw_repo.endswith(".git"):
            raw_repo = raw_repo[:-4]
        repo = _validate_owner_or_repo(raw_repo, "repo")
        return ParsedGitHubUrl(
            owner=owner,
            repo=repo,
            slug=f"{owner}__{repo}",
            normalized_https_url=f"https://github.com/{owner}/{repo}.git",
            clone_url=f"git@github.com:{owner}/{repo}.git",
            is_ssh=True,
        )

    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() != "github.com":
        raise WorkspaceValidationError(
            "Only https://github.com/<owner>/<repo> (or git@github.com:... with private auth) "
            "URLs are supported"
        )
    if parsed.username is not None or parsed.password is not None or parsed.port is not None:
        raise WorkspaceValidationError("repo_url must not contain embedded credentials or ports")
    if parsed.query or parsed.fragment:
        raise WorkspaceValidationError("repo_url must not contain query strings or fragments")

    segments = [seg for seg in parsed.path.split("/") if seg]
    if len(segments) != 2:
        raise WorkspaceValidationError(
            "repo_url must point to a repository root: https://github.com/<owner>/<repo>"
        )
    owner = _validate_owner_or_repo(segments[0], "owner")
    raw_repo = segments[1]
    if raw_repo.endswith(".git"):
        raw_repo = raw_repo[:-4]
    repo = _validate_owner_or_repo(raw_repo, "repo")
    https_url = f"https://github.com/{owner}/{repo}.git"
    return ParsedGitHubUrl(
        owner=owner,
        repo=repo,
        slug=f"{owner}__{repo}",
        normalized_https_url=https_url,
        clone_url=https_url,
        is_ssh=False,
    )


def validate_branch_name(branch: str) -> str:
    """Validate an optional git branch/tag ref against option-injection and traversal."""
    if not isinstance(branch, str) or not branch.strip():
        raise WorkspaceValidationError("branch must be a non-empty string")
    cleaned = branch.strip()
    if (
        cleaned.startswith("-")
        or cleaned.startswith("/")
        or cleaned.endswith("/")
        or ".." in cleaned
        or "@{" in cleaned
        or any(ch.isspace() for ch in cleaned)
        or BRANCH_RE.fullmatch(cleaned) is None
    ):
        raise WorkspaceValidationError(f"Invalid branch name: {branch!r}")
    return cleaned


def _sanitize_attachment_filename(filename: str) -> str:
    base = Path(str(filename or "").replace("\\", "/")).name.strip()
    if not base or base in {".", ".."} or base.startswith("."):
        raise WorkspaceValidationError(f"Invalid attachment filename: {filename!r}")
    sanitized = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    if not sanitized:
        return "attachment.bin"
    return sanitized[:160]


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        root_path = Path(root)
        for fname in files:
            fpath = root_path / fname
            if fpath.is_symlink():
                continue
            try:
                total += fpath.stat().st_size
            except OSError:
                continue
    return total


def _collect_repo_rel_files(repo_dir: Path) -> list[str]:
    if (repo_dir / ".git").exists():
        try:
            proc = subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo_dir),
                    "ls-files",
                    "--cached",
                    "--others",
                    "--exclude-standard",
                    "-z",
                ],
                capture_output=True,
                timeout=15,
                check=False,
            )
            if proc.returncode == 0:
                raw_items = proc.stdout.decode("utf-8", errors="replace").split("\x00")
                filtered: list[str] = []
                for item in raw_items:
                    if not item:
                        continue
                    parts = Path(item).parts
                    if any(part in TREE_SKIP_DIRS for part in parts):
                        continue
                    filtered.append(item)
                return sorted(set(filtered))
        except (OSError, subprocess.TimeoutExpired):
            pass

    files_out: list[str] = []
    for root, dirs, files in os.walk(repo_dir, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in TREE_SKIP_DIRS)
        root_path = Path(root)
        for fname in sorted(files):
            fpath = root_path / fname
            if fpath.is_symlink():
                continue
            rel = fpath.relative_to(repo_dir).as_posix()
            if any(part in TREE_SKIP_DIRS for part in Path(rel).parts):
                continue
            files_out.append(rel)
    return sorted(set(files_out))


def build_repo_tree(
    repo_dir: Path,
    *,
    max_entries: int = DEFAULT_MAX_TREE_ENTRIES,
) -> RepoTreeResult:
    """Build a bounded .gitignore-aware recursive directory tree for a cloned repo."""
    rel_files = _collect_repo_rel_files(repo_dir)
    root_node: dict[str, Any] = {}
    dir_paths: set[str] = set()

    for rel in rel_files:
        parts = [p for p in rel.split("/") if p]
        if not parts:
            continue
        cursor = root_node
        for idx, part in enumerate(parts[:-1]):
            dir_paths.add("/".join(parts[: idx + 1]))
            child = cursor.get(part)
            if not isinstance(child, dict):
                child = {}
                cursor[part] = child
            cursor = child
        cursor.setdefault(parts[-1], None)

    lines: list[str] = []

    def _walk_tree(node: dict[str, Any], depth: int) -> None:
        dirs = sorted((k for k, v in node.items() if isinstance(v, dict)), key=str.lower)
        files = sorted((k for k, v in node.items() if v is None), key=str.lower)
        indent = "  " * depth
        for dname in dirs:
            lines.append(f"{indent}{dname}/")
            _walk_tree(node[dname], depth + 1)
        for fname in files:
            lines.append(f"{indent}{fname}")

    _walk_tree(root_node, 0)
    total_entries = len(lines)
    truncated = total_entries > max_entries
    if truncated:
        rendered = lines[:max_entries]
        rendered.append(f"... ({total_entries - max_entries} more entries omitted)")
    else:
        rendered = lines

    return RepoTreeResult(
        tree_text="\n".join(rendered),
        truncated=truncated,
        file_count=len(rel_files),
        dir_count=len(dir_paths),
        size_bytes=_dir_size_bytes(repo_dir),
    )


def _is_private_auth_error(stderr: str) -> bool:
    low = stderr.lower()
    return any(marker in low for marker in _PRIVATE_AUTH_MARKERS)


def _default_subprocess_runner(
    cmd: list[str],
    *,
    env: dict[str, str],
    timeout: int,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
        check=False,
    )


class WorkspaceAssetsService:
    """Manages per-session workspace file uploads and safely cloned GitHub repositories."""

    def __init__(
        self,
        db: Database,
        runtime_dir: Path | str = Path("runtime"),
        *,
        repo_root: Path | None = None,
        subprocess_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    ) -> None:
        raw_runtime = Path(runtime_dir)
        if not raw_runtime.is_absolute() and repo_root is not None:
            raw_runtime = repo_root / raw_runtime
        self.db = db
        self.runtime_dir = raw_runtime.resolve(strict=False)
        self.repo_root = repo_root.resolve(strict=False) if repo_root is not None else None
        self.workspace_dir = (self.runtime_dir / "workspace").resolve(strict=False)
        self.attachments_dir = (self.workspace_dir / "attachments").resolve(strict=False)
        self.repos_dir = (self.workspace_dir / "repos").resolve(strict=False)
        self._subprocess_runner = subprocess_runner or _default_subprocess_runner

    def _ensure_dirs(self) -> None:
        for directory in (
            self.runtime_dir,
            self.workspace_dir,
            self.attachments_dir,
            self.repos_dir,
        ):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                os.chmod(directory, 0o700)

    def _build_git_env(self, *, allow_private_auth: bool) -> dict[str, str]:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        if not allow_private_auth:
            env["GIT_ASKPASS"] = ""
            env["GCM_INTERACTIVE"] = "never"
            env["GIT_CONFIG_NOSYSTEM"] = "1"
            for secret_var in ("SSH_AUTH_SOCK", "GH_TOKEN", "GITHUB_TOKEN"):
                env.pop(secret_var, None)
        return env

    def _detect_branch(self, repo_dir: Path, fallback: str = "") -> str:
        try:
            proc = self._subprocess_runner(
                ["git", "-C", str(repo_dir), "rev-parse", "--abbrev-ref", "HEAD"],
                env=self._build_git_env(allow_private_auth=False),
                timeout=10,
            )
            if proc.returncode == 0:
                branch = (proc.stdout or "").strip()
                if branch and branch != "HEAD":
                    return branch
        except Exception:
            pass
        return fallback

    def upload_session_attachment(
        self,
        session_id: str,
        filename: str,
        content: bytes,
    ) -> SessionAttachmentRecord:
        """Persist and parse a document or image attachment into the session workspace."""
        if self.db.get_session(session_id) is None:
            raise WorkspaceNotFoundError(f"Session not found: {session_id!r}")
        if not content:
            raise WorkspaceValidationError("Uploaded file is empty")
        if len(content) > MAX_ATTACHMENT_BYTES:
            raise WorkspaceValidationError(
                f"Uploaded file exceeds maximum size of {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MiB"
            )

        safe_name = _sanitize_attachment_filename(filename)
        self._ensure_dirs()
        session_dir = (self.attachments_dir / session_id).resolve(strict=False)
        if session_dir.parent != self.attachments_dir:
            raise WorkspaceValidationError("Invalid session_id for attachment path")
        session_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(session_dir, 0o700)

        stored_name = f"{uuid.uuid4().hex[:10]}_{safe_name}"
        target_path = (session_dir / stored_name).resolve(strict=False)
        if not target_path.is_relative_to(self.attachments_dir):
            raise WorkspaceValidationError("Attachment path escaped workspace directory")

        fd, tmp_name = tempfile.mkstemp(prefix=".att_", dir=str(session_dir))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, target_path)
            os.chmod(target_path, 0o600)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        parsed = parse_document(target_path, max_chars=MAX_EXTRACTED_TEXT_CHARS)
        rel_path = f"{session_id}/{stored_name}"
        return self.db.create_session_attachment(
            session_id=session_id,
            filename=safe_name,
            rel_path=rel_path,
            abs_path=str(target_path),
            file_type=parsed.file_type,
            is_image=parsed.is_image,
            size_bytes=len(content),
            extracted_text=parsed.text,
            char_count=parsed.char_count,
            parse_error=parsed.parse_error,
        )

    def delete_attachment(
        self,
        attachment_id: str,
        *,
        session_id: str | None = None,
    ) -> SessionAttachmentRecord:
        """Delete an attachment file from disk and its SQLite row."""
        rec = self.db.get_session_attachment(attachment_id)
        if rec is None or (session_id is not None and rec.session_id != session_id):
            raise WorkspaceNotFoundError(f"Workspace attachment not found: {attachment_id!r}")

        resolved = Path(rec.abs_path).resolve(strict=False)
        if not resolved.is_relative_to(self.attachments_dir):
            raise WorkspaceValidationError("Refusing to delete attachment outside workspace")
        with contextlib.suppress(FileNotFoundError):
            resolved.unlink()

        self.db.delete_session_attachment(attachment_id, session_id=session_id)
        return rec

    async def clone_github_repo(
        self,
        *,
        repo_url: str,
        session_id: str | None = None,
        full_clone: bool = False,
        allow_private_auth: bool = False,
        branch: str | None = None,
    ) -> WorkspaceRepoRecord:
        """Safely clone a GitHub repo (default shallow) or link/upgrade an existing clone."""
        if session_id is not None and self.db.get_session(session_id) is None:
            raise WorkspaceNotFoundError(f"Session not found: {session_id!r}")

        parsed = parse_github_repo_url(repo_url, allow_private_auth=allow_private_auth)
        clean_branch = validate_branch_name(branch) if branch is not None else None

        existing = self.db.get_workspace_repo_by_slug(parsed.slug)
        if existing is not None and Path(existing.local_path).is_dir():
            if session_id is not None:
                self.db.attach_repo_to_session(session_id, existing.id)
            if full_clone and not existing.is_full_clone:
                return await self.unshallow_repo(
                    existing.id,
                    allow_private_auth=allow_private_auth,
                )
            refreshed = self.db.get_workspace_repo(existing.id)
            assert refreshed is not None
            return refreshed

        self._ensure_dirs()
        target = (self.repos_dir / parsed.slug).resolve(strict=False)
        if target.parent != self.repos_dir:
            raise WorkspaceValidationError(f"Invalid target directory for {parsed.slug!r}")
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)

        cmd = [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "protocol.file.allow=never",
        ]
        if not allow_private_auth:
            cmd.extend(["-c", "credential.helper="])
        cmd.append("clone")
        if not full_clone:
            cmd.extend(["--depth", "1", "--single-branch"])
        if clean_branch is not None:
            cmd.extend(["--branch", clean_branch])
        cmd.extend([parsed.clone_url, str(target)])

        env = self._build_git_env(allow_private_auth=allow_private_auth)
        try:
            proc = await asyncio.to_thread(
                self._subprocess_runner,
                cmd,
                env=env,
                timeout=CLONE_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            shutil.rmtree(target, ignore_errors=True)
            raise WorkspaceOperationError(
                f"git clone timed out after {CLONE_TIMEOUT_SECONDS}s"
            ) from exc

        if proc.returncode != 0:
            shutil.rmtree(target, ignore_errors=True)
            stderr = (proc.stderr or proc.stdout or "").strip()
            if not allow_private_auth and _is_private_auth_error(stderr):
                raise PrivateRepoAuthRequiredError()
            raise WorkspaceOperationError(f"git clone failed: {stderr or 'unknown error'}")

        size_bytes = await asyncio.to_thread(_dir_size_bytes, target)
        if size_bytes > MAX_CLONE_BYTES:
            shutil.rmtree(target, ignore_errors=True)
            raise WorkspaceOperationError(
                f"Cloned repository exceeds {MAX_CLONE_BYTES // (1024 * 1024)} MiB safety cap"
            )

        tree = await asyncio.to_thread(
            build_repo_tree, target, max_entries=DEFAULT_MAX_TREE_ENTRIES
        )
        detected_branch = await asyncio.to_thread(self._detect_branch, target, clean_branch or "")
        record = self.db.upsert_workspace_repo(
            owner=parsed.owner,
            repo=parsed.repo,
            slug=parsed.slug,
            repo_url=parsed.normalized_https_url,
            local_path=str(target),
            branch=detected_branch,
            is_full_clone=full_clone,
            used_private_auth=allow_private_auth,
            file_count=tree.file_count,
            dir_count=tree.dir_count,
            size_bytes=tree.size_bytes,
            tree_text=tree.tree_text,
            tree_truncated=tree.truncated,
        )
        if session_id is not None:
            self.db.attach_repo_to_session(session_id, record.id)
            refreshed = self.db.get_workspace_repo(record.id)
            assert refreshed is not None
            return refreshed
        return record

    async def unshallow_repo(
        self,
        repo_id: str,
        *,
        allow_private_auth: bool | None = None,
    ) -> WorkspaceRepoRecord:
        """Upgrade a shallow repository clone to a full clone and refresh its file tree."""
        existing = self.db.get_workspace_repo(repo_id)
        if existing is None:
            raise WorkspaceNotFoundError(f"Workspace repository not found: {repo_id!r}")

        target = Path(existing.local_path).resolve(strict=False)
        if target.parent != self.repos_dir:
            raise WorkspaceValidationError("Repository path is outside workspace/repos")
        if not target.is_dir():
            raise WorkspaceNotFoundError(f"Repository directory missing on disk: {existing.slug!r}")

        use_auth = (
            existing.used_private_auth if allow_private_auth is None else bool(allow_private_auth)
        )
        if not existing.is_full_clone:
            cmd = [
                "git",
                "-C",
                str(target),
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "protocol.file.allow=never",
            ]
            if not use_auth:
                cmd.extend(["-c", "credential.helper="])
            cmd.extend(["fetch", "--unshallow"])
            env = self._build_git_env(allow_private_auth=use_auth)
            try:
                proc = await asyncio.to_thread(
                    self._subprocess_runner,
                    cmd,
                    env=env,
                    timeout=CLONE_TIMEOUT_SECONDS,
                )
            except subprocess.TimeoutExpired as exc:
                raise WorkspaceOperationError(
                    f"git fetch --unshallow timed out after {CLONE_TIMEOUT_SECONDS}s"
                ) from exc
            if proc.returncode != 0:
                stderr = (proc.stderr or proc.stdout or "").strip()
                if "complete repository" not in stderr.lower():
                    if not use_auth and _is_private_auth_error(stderr):
                        raise PrivateRepoAuthRequiredError()
                    raise WorkspaceOperationError(
                        f"git fetch --unshallow failed: {stderr or 'unknown error'}"
                    )

        size_bytes = await asyncio.to_thread(_dir_size_bytes, target)
        if size_bytes > MAX_CLONE_BYTES:
            raise WorkspaceOperationError(
                f"Repository exceeds {MAX_CLONE_BYTES // (1024 * 1024)} MiB safety cap"
            )

        tree = await asyncio.to_thread(
            build_repo_tree, target, max_entries=DEFAULT_MAX_TREE_ENTRIES
        )
        detected_branch = await asyncio.to_thread(self._detect_branch, target, existing.branch)
        updated = self.db.update_workspace_repo_metadata(
            repo_id,
            branch=detected_branch,
            is_full_clone=True,
            used_private_auth=existing.used_private_auth or use_auth,
            file_count=tree.file_count,
            dir_count=tree.dir_count,
            size_bytes=tree.size_bytes,
            tree_text=tree.tree_text,
            tree_truncated=tree.truncated,
        )
        assert updated is not None
        return updated

    def detach_session_repo(self, session_id: str, repo_id: str) -> bool:
        """Detach a cloned repository from a session without deleting it from disk."""
        if self.db.get_session(session_id) is None:
            raise WorkspaceNotFoundError(f"Session not found: {session_id!r}")
        if self.db.get_workspace_repo(repo_id) is None:
            raise WorkspaceNotFoundError(f"Workspace repository not found: {repo_id!r}")
        return self.db.detach_repo_from_session(session_id, repo_id)

    def delete_repo(self, repo_id: str) -> WorkspaceRepoRecord:
        """Delete a cloned repository from disk and SQLite (including session links)."""
        existing = self.db.get_workspace_repo(repo_id)
        if existing is None:
            raise WorkspaceNotFoundError(f"Workspace repository not found: {repo_id!r}")

        target = Path(existing.local_path).resolve(strict=False)
        if target.parent != self.repos_dir:
            raise WorkspaceValidationError("Refusing to delete repository outside workspace/repos")
        if target.exists():
            shutil.rmtree(target)

        self.db.delete_workspace_repo(repo_id)
        return existing
