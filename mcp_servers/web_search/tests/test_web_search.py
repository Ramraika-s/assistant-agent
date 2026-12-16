"""Unit tests for DLP, SSRF guards, web_search, and fetch_page."""

from __future__ import annotations

import json
import socket
from typing import Any

import httpx
import pytest

from mcp_web_search import tools
from mcp_web_search.dlp import (
    EgressPolicyError,
    validate_outbound_text,
    validate_public_url,
    validate_searxng_base_url,
)


def _public_resolver(host: str, port: int, type: int = 0) -> list[tuple[Any, ...]]:
    """Fake DNS resolver returning a public IP (93.184.216.34) for tests."""
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def _private_resolver(host: str, port: int, type: int = 0) -> list[tuple[Any, ...]]:
    """Fake DNS resolver returning a private LAN IP."""
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.50", port))]


def _loopback_resolver(host: str, port: int, type: int = 0) -> list[tuple[Any, ...]]:
    """Fake DNS resolver returning 127.0.0.1."""
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]


@pytest.mark.parametrize(
    "bad_query",
    [
        "",
        "   ",
        "a" * 301,
        "read /home/shivam/secret.txt",
        "check ~/.ssh/id_rsa",
        "cat /etc/passwd",
        "tail /var/log/syslog",
        "file:///etc/passwd",
        "path %2Fhome%2Fshivam%2Fsecret.txt",
        "contact alice@example.com for details",
        "my token is ghp_1234567890abcdef123456",
        "gho_1234567890abcdef123456",
        "github_pat_1234567890abcdef123456",
        "glpat-abcdef1234567890",
        "sk-proj1234567890abcdef",
        "AKIAIOSFODNN7EXAMPLE",
        "Authorization: Bearer supersecrettoken123",
        "Bearer eyJhbGciOiJIUzI1NiJ9",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "card 4111 1111 1111 1111",
        "password=mysecretpass",
        "secret: topsecret123",
    ],
)
def test_dlp_blocks_sensitive_queries_before_network(bad_query: str) -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"results": []})

    transport = httpx.MockTransport(handler)
    with pytest.raises(EgressPolicyError):
        tools.web_search(bad_query, transport=transport)
    assert called is False


def test_dlp_allows_normal_technical_query() -> None:
    assert validate_outbound_text("fedora 45 podman quadlet selinux") == (
        "fedora 45 podman quadlet selinux"
    )


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "file:///etc/passwd",
        "ftp://example.com/resource",
        "http://user:pass@example.com/",
        "http://127.0.0.1:8787/health",
        "http://localhost:8080/v1/models",
        "http://[::1]:8080/",
        "http://[::ffff:127.0.0.1]:8787/",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.1/",
        "http://10.0.0.1/",
        "http://0.0.0.0:8080/",
        "http://service.internal/admin",
        "https://example.com/?leak=/home/shivam/secret.txt",
        "https://example.com/?token=ghp_1234567890abcdef",
    ],
)
def test_ssrf_blocks_disallowed_urls(bad_url: str) -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, text="should not run")

    transport = httpx.MockTransport(handler)
    with pytest.raises(EgressPolicyError):
        tools.fetch_page(bad_url, transport=transport, resolver=_public_resolver)
    assert called is False


def test_ssrf_blocks_dns_resolving_to_private_or_loopback() -> None:
    with pytest.raises(EgressPolicyError):
        validate_public_url("https://rebind.example.com/", resolver=_private_resolver)
    with pytest.raises(EgressPolicyError):
        validate_public_url("https://rebind.example.com/", resolver=_loopback_resolver)


def test_fetch_page_blocks_redirect_to_loopback() -> None:
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        if str(request.url) == "https://example.com/redir":
            return httpx.Response(
                302,
                headers={"Location": "http://127.0.0.1:8787/health"},
            )
        return httpx.Response(200, text="loopback secret")

    transport = httpx.MockTransport(handler)
    with pytest.raises(EgressPolicyError):
        tools.fetch_page(
            "https://example.com/redir",
            transport=transport,
            resolver=_public_resolver,
        )
    assert requested_urls == ["https://example.com/redir"]


def test_searxng_base_url_must_be_loopback() -> None:
    assert validate_searxng_base_url("http://127.0.0.1:8888/") == "http://127.0.0.1:8888"
    assert validate_searxng_base_url("http://localhost:8888") == "http://localhost:8888"
    with pytest.raises(EgressPolicyError):
        validate_searxng_base_url("http://0.0.0.0:8888")
    with pytest.raises(EgressPolicyError):
        validate_searxng_base_url("https://searx.example.com")


def test_web_search_parses_searxng_json_and_clamps_results() -> None:
    captured_params: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_params.update(dict(request.url.params))
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Fedora Docs",
                        "url": "https://docs.fedoraproject.org/",
                        "content": "Official   Fedora\n documentation.",
                        "engine": "duckduckgo",
                    },
                    {
                        "title": "Podman Quadlet",
                        "url": "https://docs.podman.io/",
                        "content": "Run containers with systemd.",
                        "engine": "brave",
                    },
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    res = tools.web_search(
        "fedora podman quadlet", categories="it", max_results=1, transport=transport
    )
    assert res["ok"] is True
    assert res["count"] == 1
    assert res["categories"] == "it"
    assert res["results"] == [
        {
            "title": "Fedora Docs",
            "url": "https://docs.fedoraproject.org/",
            "snippet": "Official Fedora documentation.",
            "engine": "duckduckgo",
        }
    ]
    assert captured_params == {"q": "fedora podman quadlet", "format": "json", "categories": "it"}


def test_web_search_fails_loudly_when_searxng_down() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    transport = httpx.MockTransport(handler)
    with pytest.raises(RuntimeError, match="unreachable"):
        tools.web_search("fedora linux", transport=transport)


def test_web_search_rejects_invalid_category() -> None:
    with pytest.raises(ValueError, match="Unsupported category"):
        tools.web_search("fedora linux", categories="invalid_cat")


def test_fetch_page_strips_html_and_truncates() -> None:
    html = (
        "<html><head><title>Example Page</title>"
        "<style>body{color:red}</style></head>"
        "<body><script>alert(1)</script>"
        "<noscript>enable js</noscript>"
        "<h1>Hello World</h1><p>" + ("word " * 200) + "</p></body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            text=html,
        )

    transport = httpx.MockTransport(handler)
    res = tools.fetch_page(
        "https://example.com/article",
        max_chars=500,
        transport=transport,
        resolver=_public_resolver,
    )
    assert res["ok"] is True
    assert res["title"] == "Example Page"
    assert res["content_type"] == "text/html"
    assert "alert(1)" not in res["text"]
    assert "color:red" not in res["text"]
    assert "enable js" not in res["text"]
    assert "Hello World" in res["text"]
    assert res["truncated"] is True
    assert res["char_count"] <= 500


def test_fetch_page_supports_json_and_rejects_binary_content_type() -> None:
    def json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            text=json.dumps({"hello": "world"}),
        )

    res = tools.fetch_page(
        "https://example.com/data.json",
        transport=httpx.MockTransport(json_handler),
        resolver=_public_resolver,
    )
    assert res["ok"] is True
    assert res["content_type"] == "application/json"
    assert '"hello": "world"' in res["text"]

    def pdf_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "application/pdf"},
            content=b"%PDF-1.7",
        )

    with pytest.raises(ValueError, match="Unsupported Content-Type"):
        tools.fetch_page(
            "https://example.com/doc.pdf",
            transport=httpx.MockTransport(pdf_handler),
            resolver=_public_resolver,
        )
