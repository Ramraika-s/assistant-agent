"""Personal-data egress (DLP) and SSRF guards for outbound web_search calls."""

from __future__ import annotations

import contextlib
import ipaddress
import os
import pwd
import re
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit


class EgressPolicyError(ValueError):
    """Raised when outbound text or URL violates DLP or SSRF policy."""


_LOCAL_PATH_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"file://", re.IGNORECASE), "file:// URI"),
    (re.compile(r"(?:^|[\s'\"(=:])/home/"), "/home/ local path"),
    (re.compile(r"(?:^|[\s'\"(=:])/root/"), "/root/ local path"),
    (re.compile(r"(?:^|[\s'\"(=:])/etc/"), "/etc/ local path"),
    (re.compile(r"(?:^|[\s'\"(=:])/var/"), "/var/ local path"),
    (re.compile(r"(?:^|[\s'\"(=:])~/"), "~/ home path"),
    (re.compile(r"(?:^|[\s'\"(=:])[A-Za-z]:\\"), "Windows drive path"),
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
        "private key header",
    ),
    (
        re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{10,}|gho_[A-Za-z0-9]{10,})"),
        "API key or GitHub token",
    ),
    (
        re.compile(r"\b(?:github_pat_[A-Za-z0-9_]{10,}|glpat-[A-Za-z0-9_-]{10,})"),
        "GitHub/GitLab personal access token",
    ),
    (
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "AWS access key ID",
    ),
    (
        re.compile(r"\bBearer\s+\S+"),
        "Bearer authorization token",
    ),
    (
        re.compile(r"authorization\s*:\s*bearer\s+\S+", re.IGNORECASE),
        "Authorization Bearer header",
    ),
    (
        re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE),
        "bearer token",
    ),
    (
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "email address",
    ),
    (
        re.compile(
            r"\b(?:password|passwd|pwd|token|secret|api[_-]?key|access[_-]?key|private[_-]?key)"
            r"\s*[:=]\s*\S+",
            re.IGNORECASE,
        ),
        "credential assignment",
    ),
)

_CREDIT_CARD_RE = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")

_LOCAL_HOSTNAMES = frozenset(
    {
        "localhost",
        "ip6-localhost",
        "ip6-loopback",
    }
)
_LOCAL_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
_GENERIC_USERNAMES = frozenset({"home", "root", "user", "nobody"})


def _current_usernames() -> set[str]:
    """Collect active local usernames (>=3 chars, non-generic) for context checks."""
    candidates: list[str] = [Path.home().name]
    with contextlib.suppress(OSError):
        candidates.append(os.getlogin())
    with contextlib.suppress(KeyError):
        candidates.append(pwd.getpwuid(os.getuid()).pw_name)
    env_user = os.environ.get("USER")
    if env_user:
        candidates.append(env_user)

    result: set[str] = set()
    for name in candidates:
        cleaned = name.strip()
        if len(cleaned) >= 3 and cleaned.lower() not in _GENERIC_USERNAMES:
            result.add(cleaned)
    return result


def _check_text_payload(candidate: str) -> None:
    """Run all DLP pattern checks against a single decoded/raw text variant."""
    for pattern, label in _LOCAL_PATH_PATTERNS:
        if pattern.search(candidate):
            raise EgressPolicyError(f"Outbound text blocked by DLP guard: {label}.")

    for username in _current_usernames():
        escaped = re.escape(username)
        user_ctx_re = re.compile(
            rf"(?:/{escaped}/|\\{escaped}\\|\b~{escaped}\b|\b{escaped}@"
            rf"|\b(?:user|username|login)\s*[:=]\s*{escaped}\b)",
            re.IGNORECASE,
        )
        if user_ctx_re.search(candidate):
            raise EgressPolicyError(
                "Outbound text blocked by DLP guard: local username in path or credential context."
            )

    for pattern, label in _SECRET_PATTERNS:
        if pattern.search(candidate):
            raise EgressPolicyError(f"Outbound text blocked by DLP guard: {label}.")

    for match in _CREDIT_CARD_RE.finditer(candidate):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19:
            raise EgressPolicyError(
                "Outbound text blocked by DLP guard: credit-card-like digit sequence."
            )


def validate_outbound_text(text: str, max_len: int = 300) -> str:
    """Validate outbound search/URL text against length, local-path, and PII/secret rules."""
    if not isinstance(text, str):
        raise EgressPolicyError("Outbound text must be a string.")
    if "\x00" in text:
        raise EgressPolicyError("Outbound text blocked by DLP guard: null byte.")

    cleaned = text.strip()
    if not cleaned:
        raise EgressPolicyError("Outbound text cannot be empty.")
    if len(cleaned) > max_len:
        raise EgressPolicyError(
            f"Outbound text blocked by DLP guard: exceeds max length ({len(cleaned)} > {max_len})."
        )

    _check_text_payload(cleaned)
    if "%" in cleaned:
        decoded = unquote(cleaned)
        if decoded != cleaned:
            _check_text_payload(decoded)

    return cleaned


def _assert_public_ip(ip_str: str) -> None:
    """Reject any non-public IP address (loopback, private, link-local, etc.)."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise EgressPolicyError(f"Invalid IP address {ip_str!r}: {exc}") from exc

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        _assert_public_ip(str(ip.ipv4_mapped))

    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or not ip.is_global
    ):
        raise EgressPolicyError(
            f"Outbound URL blocked by SSRF guard: non-public IP address {ip_str}."
        )


def validate_public_url(
    url: str,
    *,
    resolver: Callable[..., Any] | None = None,
) -> str:
    """Validate a public http(s) URL against SSRF, embedded credentials, and DLP rules."""
    if not isinstance(url, str):
        raise EgressPolicyError("URL must be a string.")
    cleaned = url.strip()
    if not cleaned:
        raise EgressPolicyError("URL cannot be empty.")
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise EgressPolicyError("URL contains invalid whitespace or control characters.")

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise EgressPolicyError(
            f"Outbound URL blocked by SSRF guard: scheme {parsed.scheme!r} is not http/https."
        )

    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise EgressPolicyError(
            "Outbound URL blocked by SSRF guard: embedded credentials are forbidden."
        )

    hostname = parsed.hostname
    if not hostname:
        raise EgressPolicyError("Outbound URL blocked by SSRF guard: missing hostname.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise EgressPolicyError(f"Outbound URL has invalid port: {exc}") from exc

    lower_host = hostname.lower().rstrip(".")
    if lower_host in _LOCAL_HOSTNAMES or lower_host.endswith(_LOCAL_HOST_SUFFIXES):
        raise EgressPolicyError(
            f"Outbound URL blocked by SSRF guard: local hostname {hostname!r} is forbidden."
        )

    # Guard against exfiltrating personal data or secrets in URL path/query/fragment.
    tail_parts = []
    if parsed.path and parsed.path != "/":
        tail_parts.append(parsed.path)
    if parsed.query:
        tail_parts.append(f"?{parsed.query}")
    if parsed.fragment:
        tail_parts.append(f"#{parsed.fragment}")
    if tail_parts:
        validate_outbound_text("".join(tail_parts), max_len=1024)

    # IP literal check vs DNS resolution check.
    try:
        ipaddress.ip_address(lower_host)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False

    if is_ip_literal:
        _assert_public_ip(lower_host)
        return cleaned

    resolve_fn = resolver or socket.getaddrinfo
    target_port = port or (443 if scheme == "https" else 80)
    try:
        addr_info = resolve_fn(hostname, target_port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise EgressPolicyError(
            f"Outbound URL blocked by SSRF guard: DNS resolution failed for {hostname!r}: {exc}"
        ) from exc

    if not addr_info:
        raise EgressPolicyError(
            f"Outbound URL blocked by SSRF guard: DNS returned no addresses for {hostname!r}."
        )

    for entry in addr_info:
        sockaddr = entry[4]
        if not sockaddr:
            continue
        _assert_public_ip(str(sockaddr[0]))

    return cleaned


def validate_searxng_base_url(url: str) -> str:
    """Validate that SEARXNG_BASE_URL points strictly to a local loopback endpoint."""
    if not isinstance(url, str) or not url.strip():
        raise EgressPolicyError("SEARXNG_BASE_URL cannot be empty.")

    cleaned = url.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise EgressPolicyError("SEARXNG_BASE_URL must use http or https.")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise EgressPolicyError("SEARXNG_BASE_URL must not contain embedded credentials.")

    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise EgressPolicyError("SEARXNG_BASE_URL must include a loopback hostname.")

    if hostname == "localhost":
        return cleaned

    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError as exc:
        raise EgressPolicyError(
            f"SEARXNG_BASE_URL must target loopback (127.0.0.1 / ::1 / localhost), "
            f"got {hostname!r}."
        ) from exc

    if not ip.is_loopback:
        raise EgressPolicyError(
            f"SEARXNG_BASE_URL must target loopback (127.0.0.1 / ::1), got {hostname!r}."
        )
    return cleaned
