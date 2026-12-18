"""Visible multi-tab Playwright driver for Gemini & ChatGPT Web-LLM inference."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from .chrome_manager import ChromeManager
from .registry import WebLlmRegistry, WebLlmSiteId

logger = logging.getLogger(__name__)

_PROMPT_PLACEHOLDER_RE = re.compile(r"ask|message|prompt|enter a prompt|anything", re.I)
_PROMPT_ROLE_NAME_RE = re.compile(r"prompt|message|ask|gemini|chatgpt|chat|anything", re.I)
_SEND_BUTTON_RE = re.compile(
    r"^(?:send|submit)(?:\s+(?:message|prompt))?$|send\s+message|submit\s+prompt",
    re.I,
)
_STOP_BUTTON_RE = re.compile(
    r"^stop(?:\s+(?:generating|response|streaming|answering))?$",
    re.I,
)
_LEADING_SPEAKER_LINE_RE = re.compile(
    r"^(?:gemini|chatgpt|assistant)\s+said\s*:?$",
    re.I,
)
_TRAILING_CHROME_LINE_RE = re.compile(
    r"^(?:copy(?:\s+(?:code|response))?|good\s+response|bad\s+response|regenerate|"
    r"listen|share|thumbs\s+up|thumbs\s+down|retry|read\s+aloud|opens\s+in\s+a\s+new\s+window)$",
    re.I,
)
_DISCLAIMER_LINE_RE = re.compile(
    r"^(?:"
    r"(?:gemini|chatgpt|assistant)\s+(?:is\s+(?:an?\s+)?ai\s+and\s+)?can\s+make\s+mistakes\b.*"
    r"|check\s+important\s+info\.?"
    r"|see\s+cookie\s+preferences\.?"
    r"|google\s+terms(?:\s+of\s+service)?(?:\s*[·•|/&-]\s*google\s+privacy\s+policy)?\.?"
    r"|google\s+privacy\s+policy\.?"
    r"|temporary\s+chat\.?"
    r"|free\s+research\s+preview\.?"
    r"|get\s+responses\s+tailored\s+to\s+you\.?"
    r")$",
    re.I,
)
_STRICT_MISTAKES_DISCLAIMER_RE = re.compile(
    r"^(?:gemini|chatgpt|assistant)\s+(?:is\s+(?:an?\s+)?ai\s+and\s+)?can\s+make\s+mistakes"
    r"(?:[,.\s]+(?:check\s+important\s+info|consider\s+checking\s+important\s+information|"
    r"so\s+double-?check\s+it|see\s+cookie\s+preferences|double-?check\s+responses)[.!?\s]*)*$",
    re.I,
)
_UI_CHROME_ONLY_LINE_RE = re.compile(
    r"^(?:copy(?:\s+(?:code|response))?|good\s+response|bad\s+response|regenerate|"
    r"listen|share|thumbs\s+up|thumbs\s+down|retry|read\s+aloud|"
    r"new\s+chat|sign\s+in|log\s+in|sign\s+up|get\s+app|ask\s+gemini|ask\s+chatgpt|"
    r"ask\s+anything|stop(?:\s+(?:generating|response|streaming|answering))?|"
    r"opens\s+in\s+a\s+new\s+window|you\s+said|you)$",
    re.I,
)
_PLACEHOLDER_RESPONSE_RE = re.compile(
    r"^(?:"
    r"gemini"
    r"|chatgpt"
    r"|thinking(?:\.{0,3}|…)?"
    r"|just\s+a\s+second(?:\.{0,3}|…)?"
    r"|show\s+thinking"
    r"|hide\s+thinking"
    r"|analyzing(?:\.{0,3}|…)?"
    r"|searching(?:\.{0,3}|…)?"
    r"|loading(?:\.{0,3}|…)?"
    r")$",
    re.I,
)
_TRANSIENT_SITE_ERROR_MAX_CHARS = 280
_TRANSIENT_SITE_ERROR_PHRASES: tuple[str, ...] = (
    "i'm having a hard time fulfilling your request",
    "i encountered an error doing what you asked",
    "i seem to be encountering an error",
    "something went wrong",
    "unable to process your request",
    "reached your limit",
    "try again later",
    "something seems to have gone wrong",
    "there was an error generating a response",
    "too many requests in 1 hour",
    "a network error occurred",
    "you've reached our limit",
)

_HARD_CAPTCHA_BODY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"verify\s+you\s+are\s+human", re.I), "Human verification challenge detected."),
    (re.compile(r"i['’]?m\s+not\s+a\s+robot", re.I), "reCAPTCHA challenge detected."),
    (re.compile(r"unusual\s+traffic\s+from\s+your\s+computer", re.I), "Google anti-bot check."),
)
_TRANSIENT_CLOUDFLARE_BODY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"checking\s+if\s+the\s+site\s+connection\s+is\s+secure", re.I),
        "Cloudflare security check detected.",
    ),
    (re.compile(r"just\s+a\s+moment\.{0,3}", re.I), "Cloudflare Turnstile challenge detected."),
)

_LOGIN_URL_FRAGMENTS: tuple[str, ...] = (
    "accounts.google.com",
    "/auth/login",
    "/login",
    "challenges.cloudflare.com",
)

_STRONG_LOGIN_WALL_TEXT_RE = re.compile(
    r"\b(?:sign\s+in\s+to\s+continue|log\s+in\s+to\s+continue)\b",
    re.I,
)
_LOGIN_WALL_TEXT_RE = re.compile(
    r"\b(?:sign\s+in\s+to\s+continue|log\s+in\s+to\s+continue|log\s+in|sign\s+in|"
    r"sign\s+up\s+for\s+free|get\s+responses\s+tailored\s+to\s+you|"
    r"create\s+an?\s+account|log\s+in\s+or\s+sign\s+up|welcome\s+back)\b",
    re.I,
)
_DISMISSIBLE_NUDGE_RE = re.compile(
    r"\b(?:stay\s+logged\s+out|continue\s+without\s+(?:logging|signing)\s+in|"
    r"continue\s+as\s+guest|no,?\s+thanks|not\s+now|maybe\s+later|"
    r"accept\s+all|reject\s+all)\b",
    re.I,
)
_GUEST_NUDGE_BUTTON_RE = re.compile(
    r"^(?:"
    r"stay\s+logged\s+out"
    r"|continue\s+without\s+(?:logging|signing)\s+in"
    r"|continue\s+as\s+guest"
    r"|no,?\s+thanks"
    r"|not\s+now"
    r"|maybe\s+later"
    r"|accept\s+all"
    r"|reject\s+all"
    r"|dismiss"
    r"|got\s+it"
    r")[.!]*$",
    re.I,
)
_UNSAFE_AUTH_BUTTON_RE = re.compile(
    r"\b(?:sign\s+in|log\s+in|sign\s+up|create\s+(?:an?\s+)?account|verify|human|robot)\b",
    re.I,
)

_RESPONSE_SELECTORS_BY_SITE: dict[WebLlmSiteId, tuple[str, ...]] = {
    "chatgpt": (
        '[data-message-author-role="assistant"]',
        '[data-message-role="assistant"]',
        'article[data-turn="assistant"]',
        '[data-message-author-role="assistant"] .markdown',
        "[data-assistant-markdown]",
    ),
    "gemini": (
        "model-response",
        "message-content",
        "[data-response-id]",
    ),
}

# Prompt discovery only excludes navigation/sidebar/header chrome — NEVER <form> or <footer>,
# because ChatGPT's composer is wrapped in <form> (and in guest mode inside <footer>/<contentinfo>).
_CHROME_ANCESTOR_JS = (
    "el => Boolean(el.closest("
    '\'nav, aside, header, [role="navigation"], [role="complementary"], [role="banner"]\''
    "))"
)
_DOM_TO_MARKDOWN_SERIALIZER_JS = """const serializeNodeToMarkdown = (root) => {
  if (!root) return '';
  const skipTags = new Set([
    'SCRIPT', 'STYLE', 'NOSCRIPT', 'SVG', 'CANVAS',
    'BUTTON', 'TEXTAREA', 'INPUT', 'SELECT', 'NAV', 'FOOTER', 'HEADER',
    'THINKING-OVERLAY', 'SOURCES-LIST', 'SOURCE-FOOTNOTE',
    'MAT-PROGRESS-SPINNER', 'MAT-PROGRESS-BAR',
  ]);
  const skipClassRe = new RegExp(
    '\\\\b(?:' + [
      'sr-only', 'cdk-visually-hidden', 'visually-hidden',
      'katex-html', 'katex-mathml',
      'source-card', 'sources-carousel', 'sources-carousel-inline',
      'source-footnote', 'link-card', 'media-card', 'citation-container',
      'response-container-footer', 'response-footer', 'response-container-header',
      'thinking-overlay', 'model-thoughts', 'message-actions',
    ].join('|') + ')\\\\b',
    'i'
  );

  const isVisuallyHidden = (el) => {
    if (!el || el.nodeType !== 1) return false;
    if (skipTags.has(el.tagName)) return true;
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (role === 'status' || role === 'progressbar') return true;
    if (el.getAttribute('aria-hidden') === 'true') return true;
    const cls = typeof el.className === 'string' ? el.className : '';
    if (cls && skipClassRe.test(cls)) return true;
    const testId = (
      el.getAttribute('data-testid') || el.getAttribute('data-test-id') || ''
    ).toLowerCase();
    if (
      testId &&
      (testId.includes('source') || testId.includes('citation') || testId.includes('webpage'))
    ) {
      return true;
    }
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return true;
    const rect = el.getBoundingClientRect();
    if (
      style.position === 'absolute' &&
      style.overflow === 'hidden' &&
      rect.width <= 2 &&
      rect.height <= 2
    ) {
      return true;
    }
    return false;
  };

  const isPreviewCard = (el) => {
    if (!el || el.nodeType !== 1) return false;
    const tag = el.tagName;
    const previewTags = [
      'A', 'DIV', 'SECTION', 'ARTICLE', 'FIGURE', 'SOURCE-CARD', 'SOURCES-CAROUSEL',
    ];
    if (!previewTags.includes(tag)) {
      return false;
    }
    const txt = (el.textContent || '').trim();
    const aria = el.getAttribute('aria-label') || '';
    if (!txt.includes('Opens in a new window') && !aria.includes('Opens in a new window')) {
      return false;
    }
    if (tag === 'FIGURE' || tag === 'SOURCE-CARD' || tag === 'SOURCES-CAROUSEL') return true;
    if (
      tag === 'A'
      && (txt === 'Opens in a new window' || aria.includes('Opens in a new window'))
    ) {
      return true;
    }
    if (
      ['DIV', 'SECTION', 'ARTICLE'].includes(tag)
      && el.querySelector('p, pre, table, ul, ol, h1, h2, h3')
    ) {
      return false;
    }
    const cls = typeof el.className === 'string' ? el.className : '';
    return Boolean(
      el.querySelector('img, svg')
      || /\\bSource:\\s*\\S+/i.test(txt)
      || /card|source|preview|carousel/i.test(cls)
    );
  };

  const extractTex = (el) => {
    const dm = (el.getAttribute('data-math') || '').trim();
    if (dm) return dm;
    const ann = el.querySelector('annotation[encoding="application/x-tex"], annotation');
    if (ann && (ann.textContent || '').trim()) {
      return (ann.textContent || '').trim();
    }
    return '';
  };

  const isMathNode = (el) => {
    if (!el || el.nodeType !== 1) return false;
    if (el.tagName === 'MATH' || el.hasAttribute('data-math')) return true;
    const cls = typeof el.className === 'string' ? el.className : '';
    return /\\b(?:katex-display|katex|math-inline|math-block|MathJax)\\b/.test(cls);
  };

  const isDisplayMath = (el) => {
    if (el.tagName === 'MATH' && el.getAttribute('display') === 'block') return true;
    if (el.tagName === 'MATH-BLOCK' || el.getAttribute('data-math-display') === 'true') return true;
    const cls = typeof el.className === 'string' ? el.className : '';
    if (/\\b(?:katex-display|math-block)\\b/.test(cls)) return true;
    return Boolean(el.querySelector('math[display="block"]'));
  };

  const wrapInline = (raw, marker) => {
    const trimmed = raw.trim();
    if (!trimmed) return '';
    const lead = /^\\s/.test(raw) ? ' ' : '';
    const trail = /\\s$/.test(raw) ? ' ' : '';
    return `${lead}${marker}${trimmed}${marker}${trail}`;
  };

  const serializeChildren = (el, ctx) => {
    let out = '';
    for (const child of el.childNodes) {
      out += serialize(child, ctx);
    }
    return out;
  };

  const serializeList = (listEl, ordered, depth) => {
    const items = Array.from(listEl.children).filter(
      (c) => c.tagName === 'LI' && !isVisuallyHidden(c)
    );
    if (!items.length) return '';
    const lines = [];
    let num = parseInt(listEl.getAttribute('start') || '1', 10);
    if (Number.isNaN(num)) num = 1;
    const indent = '  '.repeat(depth);
    for (const li of items) {
      const marker = ordered ? `${num}. ` : '- ';
      num += 1;
      let inlineBuf = '';
      const subParts = [];
      for (const ch of li.childNodes) {
        if (ch.nodeType === 1 && (ch.tagName === 'UL' || ch.tagName === 'OL')) {
          if (inlineBuf.trim()) {
            subParts.push(indent + marker + inlineBuf.trim().replace(/\\n+/g, ' '));
            inlineBuf = '';
          }
          const nested = serializeList(ch, ch.tagName === 'OL', depth + 1);
          if (nested.trim()) subParts.push(nested.replace(/^\\n+|\\n+$/g, ''));
        } else {
          inlineBuf += serialize(ch, { listDepth: depth, inPre: false });
        }
      }
      if (inlineBuf.trim()) {
        const cleanedLine = inlineBuf.trim().replace(/\\n{2,}/g, '\\n' + indent + '  ');
        lines.push(indent + marker + cleanedLine);
        if (subParts.length > 0) lines.push(...subParts);
      } else if (subParts.length > 0) {
        lines.push(indent + marker.trimEnd());
        lines.push(...subParts);
      }
    }
    return '\\n\\n' + lines.join('\\n') + '\\n\\n';
  };

  const serializeTable = (tableEl) => {
    const rows = Array.from(tableEl.querySelectorAll('tr'));
    if (!rows.length) return '';
    const parsedRows = rows.map((tr) =>
      Array.from(tr.children)
        .filter((c) => c.tagName === 'TH' || c.tagName === 'TD')
        .map((cell) =>
          serializeChildren(cell, { listDepth: 0, inPre: false })
            .replace(/\\s+/g, ' ')
            .trim()
            .replace(/\\|/g, '\\\\|')
        )
    ).filter((r) => r.length > 0);
    if (!parsedRows.length) return '';
    const colCount = Math.max(...parsedRows.map((r) => r.length));
    const pad = (r) => {
      const copy = r.slice();
      while (copy.length < colCount) copy.push('');
      return '| ' + copy.join(' | ') + ' |';
    };
    const header = pad(parsedRows[0]);
    const sep = '| ' + Array(colCount).fill('---').join(' | ') + ' |';
    const body = parsedRows.slice(1).map(pad);
    return '\\n\\n' + [header, sep, ...body].join('\\n') + '\\n\\n';
  };

  const serialize = (node, ctx) => {
    if (!node) return '';
    if (node.nodeType === 3) {
      const raw = (node.nodeValue || '').replace(/\\u200b/g, '');
      if (ctx.inPre) return raw;
      return raw.replace(/[\\r\\n\\t]+/g, ' ').replace(/ {2,}/g, ' ');
    }
    if (node.nodeType !== 1) return '';
    if (isVisuallyHidden(node) || isPreviewCard(node)) return '';

    if (isMathNode(node)) {
      const tex = extractTex(node);
      if (tex) {
        return isDisplayMath(node) ? `\\n\\n$$\\n${tex}\\n$$\\n\\n` : `$${tex}$`;
      }
      const katexHtml = node.querySelector('.katex-html');
      if (katexHtml) {
        return (katexHtml.textContent || '').replace(/\\u200b/g, '').trim();
      }
      return '';
    }

    const tag = node.tagName;
    if (/^H[1-6]$/.test(tag)) {
      const level = parseInt(tag.slice(1), 10);
      const inner = serializeChildren(node, ctx).trim();
      return inner ? `\\n\\n${'#'.repeat(level)} ${inner}\\n\\n` : '';
    }
    if (tag === 'PRE') {
      const codeEl = node.querySelector('code');
      let lang = '';
      let codeText = '';
      if (codeEl) {
        const m = (codeEl.className || '').match(/(?:language|lang)-([a-zA-Z0-9_+-]+)/i);
        if (m) lang = m[1];
        codeText = (codeEl.textContent || '').replace(/\\u200b/g, '');
      } else {
        codeText = (node.textContent || '').replace(/\\u200b/g, '');
      }
      codeText = codeText.replace(/^\\n+|\\n+$/g, '');
      const fence = codeText.includes('```') ? '````' : '```';
      return `\\n\\n${fence}${lang}\\n${codeText}\\n${fence}\\n\\n`;
    }
    if (tag === 'CODE') {
      const inner = (node.textContent || '').replace(/\\u200b/g, '').trim();
      if (!inner) return '';
      return inner.includes('`') ? `\\`\\` ${inner} \\`\\`` : `\\`${inner}\\``;
    }
    if (tag === 'STRONG' || tag === 'B') {
      return wrapInline(serializeChildren(node, ctx), '**');
    }
    if (tag === 'EM' || tag === 'I') {
      return wrapInline(serializeChildren(node, ctx), '*');
    }
    if (tag === 'BR') return '\\n';
    if (tag === 'HR') return '\\n\\n---\\n\\n';
    if (tag === 'P') {
      const inner = serializeChildren(node, ctx).trim();
      return inner ? `\\n\\n${inner}\\n\\n` : '';
    }
    if (tag === 'BLOCKQUOTE') {
      const inner = serializeChildren(node, ctx).trim();
      if (!inner) return '';
      const quoted = inner.split('\\n').map((l) => (l.trim() ? `> ${l}` : '>')).join('\\n');
      return `\\n\\n${quoted}\\n\\n`;
    }
    if (tag === 'UL') return serializeList(node, false, ctx.listDepth);
    if (tag === 'OL') return serializeList(node, true, ctx.listDepth);
    if (tag === 'TABLE') return serializeTable(node);
    if (tag === 'A') {
      const inner = serializeChildren(node, ctx).trim();
      if (!inner) return '';
      const href = (node.getAttribute('href') || '').trim();
      if (/^https?:\\/\\//i.test(href) && inner !== href) {
        return `[${inner}](${href})`;
      }
      return inner;
    }
    const inner = serializeChildren(node, ctx);
    const blockTags = new Set(['DIV', 'SECTION', 'ARTICLE', 'MESSAGE-CONTENT', 'MODEL-RESPONSE']);
    if (blockTags.has(tag) && inner.trim()) {
      return `\\n\\n${inner.trim()}\\n\\n`;
    }
    return inner;
  };

  return serialize(root, { listDepth: 0, inPre: false })
    .replace(/\\u200b/g, '')
    .replace(/[ \\t]+\\n/g, '\\n')
    .replace(/\\n{3,}/g, '\\n\\n')
    .trim();
};"""

_EXTRACT_RESPONSE_MARKDOWN_JS = (
    "el => {\n" + _DOM_TO_MARKDOWN_SERIALIZER_JS + "\n  return serializeNodeToMarkdown(el);\n}"
)

_EXTRACT_MAIN_BLOCKS_JS = (
    """() => {
  const root = document.querySelector('main, [role="main"]') || document.body;
  if (!root) return [];
"""
    + _DOM_TO_MARKDOWN_SERIALIZER_JS
    + """
  const chromeSel = (
    'nav, aside, header, footer, form, '
    + '[role="navigation"], [role="complementary"], [role="banner"], [role="contentinfo"]'
  );
  const composerSel = (
    'textarea, [contenteditable="true"], [role="textbox"], [role="combobox"]'
  );
  const skipSel = composerSel + ', button, script, style, svg';
  const isExcluded = (el) => {
    if (!el || el.nodeType !== 1) return true;
    if (el.closest(chromeSel)) return true;
    if (el.matches(skipSel)) return true;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
      return true;
    }
    if (style.display === 'contents') return false;
    const rect = el.getBoundingClientRect();
    return rect.width <= 0 || rect.height <= 0;
  };
  const hasComposer = (el) => Boolean(el.querySelector(composerSel + ', form'));
  const extractBlockText = (el) => {
    const md = serializeNodeToMarkdown(el);
    if (md) return md;
    return (el.innerText || '').trim();
  };
  function collect(node, depth) {
    if (!node || isExcluded(node)) return [];
    const rawText = (node.innerText || '').trim();
    if (!rawText) return [];
    if (hasComposer(node)) {
      const out = [];
      for (const child of node.children) {
        out.push(...collect(child, depth + 1));
      }
      return out;
    }
    const visibleChildren = Array.from(node.children).filter(
      (c) => !isExcluded(c) && (c.innerText || '').trim()
    );
    if (visibleChildren.length === 1 && depth < 12) {
      return collect(visibleChildren[0], depth + 1);
    }
    if (depth <= 10 && visibleChildren.length >= 2) {
      const blockTags = new Set(['DIV', 'SECTION', 'ARTICLE', 'OL', 'UL', 'LI']);
      if (visibleChildren.every((c) => blockTags.has(c.tagName))) {
        const out = [];
        for (const child of visibleChildren) {
          out.push(...collect(child, depth + 1));
        }
        if (out.length > 0) return out;
      }
    }
    const text = extractBlockText(node);
    return text ? [text] : [];
  }
  return collect(root, 0);
}"""
)

_LANDMARK_ROLES: frozenset[str] = frozenset(
    {"main", "navigation", "complementary", "banner", "contentinfo"}
)
_CHROME_LANDMARKS: frozenset[str] = frozenset({"navigation", "complementary", "banner"})
_TIER3_ARIA_MAX_CHARS = 6000
_DEFAULT_BLOCK_DIFF_GRACE_SECONDS = 3.0

LlmAriaTask = Literal["locate_prompt", "extract_response"]
LlmAriaResolver = Callable[[LlmAriaTask, str, str], Awaitable[dict[str, Any] | None]]


class WebLlmDriverError(RuntimeError):
    """Base error raised by the Playwright Web-LLM driver."""


class WebLlmChromeMissingError(WebLlmDriverError):
    """Raised when branded Google Chrome is not installed."""


class WebLlmNotInitializedError(WebLlmDriverError):
    """Raised when Chrome first-run initialization handshake has not completed."""


class WebLlmNeedsHumanError(WebLlmDriverError):
    """Raised when a site presents a CAPTCHA or mandatory login wall."""

    def __init__(self, site: WebLlmSiteId, reason: str) -> None:
        self.site: WebLlmSiteId = site
        self.reason = reason
        super().__init__(f"{site}: {reason}")


class WebLlmUnavailableError(WebLlmDriverError):
    """Raised when no enabled Web-LLM site can complete a query."""


class WebLlmBrowserClosedError(WebLlmDriverError):
    """Raised when the Chrome context/target closes unexpectedly during a query."""


class WebLlmTransientError(WebLlmDriverError):
    """Raised when a Web-LLM site emits a short generic error reply instead of a response."""


def _is_closed_target_error(exc: BaseException) -> bool:
    """Return True if exc indicates a closed Playwright page, context, or browser."""
    if any(cls.__name__ == "TargetClosedError" for cls in type(exc).__mro__):
        return True
    msg = str(exc).lower()
    return any(
        needle in msg
        for needle in (
            "target page, context or browser has been closed",
            "browser has been closed",
            "context closed",
            "context has been closed",
            "target.createtarget",
            "failed to open a new tab",
            "target closed",
        )
    )


@dataclass(frozen=True, slots=True)
class WebLlmQueryResult:
    """Completed Web-LLM response payload from a single isolated tab."""

    site: WebLlmSiteId
    content: str
    latency_ms: int
    url: str
    failover_attempts: tuple[str, ...] = ()


def _is_disclaimer_line(line: str) -> bool:
    """Return True if a single line matches known UI disclaimer / legal footer boilerplate."""
    stripped = (line or "").strip()
    if not stripped or len(stripped) > 220:
        return False
    if not _DISCLAIMER_LINE_RE.fullmatch(stripped):
        return False
    if re.search(r"can\s+make\s+mistakes", stripped, re.I) and len(stripped) > 140:
        return bool(_STRICT_MISTAKES_DISCLAIMER_RE.fullmatch(stripped))
    return True


def _is_placeholder_response(text: str) -> bool:
    """Return True if text is empty or only bare brand/thinking/loading placeholder text."""
    lines = [
        line.strip() for line in (text or "").replace("\r\n", "\n").splitlines() if line.strip()
    ]
    if not lines:
        return True
    return all(
        _PLACEHOLDER_RESPONSE_RE.fullmatch(line)
        or _LEADING_SPEAKER_LINE_RE.fullmatch(line)
        or _UI_CHROME_ONLY_LINE_RE.fullmatch(line)
        or _is_disclaimer_line(line)
        for line in lines
    )


def _detect_transient_site_error(text: str) -> str | None:
    """Return an error reason if cleaned text is a short generic platform failure reply."""
    stripped = (text or "").strip()
    if not stripped or len(stripped) > _TRANSIENT_SITE_ERROR_MAX_CHARS:
        return None
    normalized = " ".join(stripped.split()).lower().replace("\u2019", "'").replace("\u2018", "'")
    for phrase in _TRANSIENT_SITE_ERROR_PHRASES:
        if phrase in normalized:
            return f"transient site error reply ({stripped})"
    return None


def clean_extracted_response(raw_text: str) -> str:
    """Strip leading speaker headings and trailing UI chrome/disclaimers while preserving prose."""
    if not raw_text:
        return ""
    lines = raw_text.replace("\r\n", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and (
        _LEADING_SPEAKER_LINE_RE.fullmatch(lines[0].strip())
        or _PLACEHOLDER_RESPONSE_RE.fullmatch(lines[0].strip())
        or lines[0].strip().lower() == "opens in a new window"
    ):
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    while lines and (
        _TRAILING_CHROME_LINE_RE.fullmatch(lines[-1].strip())
        or _is_disclaimer_line(lines[-1].strip())
    ):
        lines.pop()
        while lines and not lines[-1].strip():
            lines.pop()
    return "\n".join(lines).strip()


def _extract_quoted_name(rest: str) -> tuple[str, str]:
    """Extract an optional leading quoted accessible name and trailing metadata."""
    stripped = rest.lstrip()
    if not stripped or stripped[0] not in {'"', "'"}:
        return "", stripped
    quote = stripped[0]
    chars: list[str] = []
    escaped = False
    idx = 1
    while idx < len(stripped):
        ch = stripped[idx]
        if escaped:
            chars.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == quote:
            return "".join(chars).strip(), stripped[idx + 1 :].strip()
        else:
            chars.append(ch)
        idx += 1
    return "", stripped


def _parse_aria_snapshot_candidates(snapshot_yaml: str) -> list[tuple[str, str, str]]:
    """Parse Playwright YAML aria_snapshot text for editable (role, name, ref) candidates."""
    if not snapshot_yaml:
        return []
    stack: list[tuple[int, str]] = []
    main_entries: list[tuple[str, str, str]] = []
    other_entries: list[tuple[str, str, str]] = []

    for raw_line in snapshot_yaml.splitlines():
        if not raw_line.strip():
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        stripped = raw_line.strip()
        if not stripped.startswith("- "):
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()

        body = stripped[2:].strip()
        match = re.match(r"^([a-zA-Z0-9_-]+)(.*)$", body)
        if not match:
            continue
        role = match.group(1).lower()
        rest = match.group(2).strip()

        if role in _LANDMARK_ROLES:
            stack.append((indent, role))
            continue

        if role in {"textbox", "combobox"}:
            name, tail = _extract_quoted_name(rest)
            if "[disabled]" in tail.lower():
                continue
            in_chrome = any(r in _CHROME_LANDMARKS for _, r in stack)
            if in_chrome:
                continue
            ref_match = re.search(r"\[ref=([a-zA-Z0-9_-]+)\]", tail)
            ref = ref_match.group(1) if ref_match else ""
            in_main = any(r == "main" for _, r in stack)
            if in_main:
                main_entries.append((role, name, ref))
            else:
                other_entries.append((role, name, ref))

    ordered = main_entries if main_entries else other_entries

    def _priority(item: tuple[str, str, str]) -> tuple[int, int]:
        _role, name, _ref = item
        if name and _PROMPT_ROLE_NAME_RE.search(name):
            return (0, 0)
        if name:
            return (1, 0)
        return (2, 0)

    return sorted(ordered, key=_priority)


def _parse_aria_snapshot_editables(snapshot_yaml: str) -> list[tuple[str, str]]:
    """Parse Playwright YAML aria_snapshot text for editable (role, name) candidates."""
    return [(role, name) for role, name, _ref in _parse_aria_snapshot_candidates(snapshot_yaml)]


def _parse_strict_json_object(raw_text: str) -> dict[str, Any] | None:
    """Parse a JSON object from LLM text, tolerating optional markdown fences."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None
    return None


def create_fast_llm_aria_resolver(
    llm_client: Any,
    profile: Any,
    *,
    timeout_seconds: float = 10.0,
) -> LlmAriaResolver:
    """Build a bounded Tier 3 local-LLM aria_snapshot resolver using the fast profile."""

    async def _resolve(
        task: LlmAriaTask,
        aria_snapshot_ai: str,
        context: str,
    ) -> dict[str, Any] | None:
        bounded_aria = (aria_snapshot_ai or "")[:_TIER3_ARIA_MAX_CHARS]
        if not bounded_aria.strip():
            return None
        bounded_ctx = (context or "")[:400]
        if task == "locate_prompt":
            system_msg = (
                "You inspect a Playwright AI ARIA snapshot and locate the primary chat prompt "
                "input box. Reply ONLY with a strict JSON object: "
                '{"role": "textbox" | "combobox" | null, '
                '"name": "<accessible name or empty string>" | null, '
                '"ref": "<ref id like e12 if present>" | null}.'
            )
            user_msg = f"Site: {bounded_ctx}\nARIA snapshot:\n{bounded_aria}"
        else:
            system_msg = (
                "You inspect a Playwright AI ARIA snapshot and extract ONLY the latest assistant "
                "reply to the user prompt, excluding chrome, buttons, and echoed user text. "
                'Reply ONLY with a strict JSON object: {"response": "<text>" | null}.'
            )
            user_msg = f"User prompt: {bounded_ctx}\nARIA snapshot:\n{bounded_aria}"

        try:
            resp = await asyncio.wait_for(
                llm_client.chat_completion(
                    profile,
                    [
                        {"role": "system", "content": system_msg},
                        {"role": "user", "content": user_msg},
                    ],
                    tools=None,
                    max_tokens=400,
                ),
                timeout=timeout_seconds,
            )
        except Exception as exc:
            logger.warning("web_llm Tier 3 local LLM aria resolver failed (%s): %s", task, exc)
            return None
        return _parse_strict_json_object(str(getattr(resp, "content", "") or ""))

    return _resolve


def _norm_block_text(text: str) -> str:
    return " ".join((text or "").split())


def _is_ui_disclaimer_or_chrome(text: str) -> bool:
    """Return True if text is empty or consists solely of UI chrome or disclaimer lines."""
    lines = [
        line.strip() for line in (text or "").replace("\r\n", "\n").splitlines() if line.strip()
    ]
    if not lines:
        return True
    return all(
        _UI_CHROME_ONLY_LINE_RE.fullmatch(line)
        or _PLACEHOLDER_RESPONSE_RE.fullmatch(line)
        or _LEADING_SPEAKER_LINE_RE.fullmatch(line)
        or _is_disclaimer_line(line)
        for line in lines
    )


def _strip_echoed_prompt(block_text: str, prompt: str) -> str:
    """Exclude echoed user prompts or strip leading echoed prompt lines from a block."""
    raw = (block_text or "").strip()
    if not raw:
        return ""
    norm_cand = _norm_block_text(raw)
    norm_prompt = _norm_block_text(prompt)
    if not norm_prompt:
        return raw
    if norm_cand == norm_prompt:
        return ""
    without_speaker = re.sub(r"^(?:you\s+said|you)\s*:?\s*", "", norm_cand, flags=re.I).strip()
    if without_speaker == norm_prompt:
        return ""

    # If a container wrapped both the echoed user turn and the reply on separate lines
    lines = [line for line in raw.replace("\r\n", "\n").split("\n")]
    if lines and re.fullmatch(r"(?:you\s+said|you)\s*:?", lines[0].strip(), flags=re.I):
        lines = lines[1:]
    joined = "\n".join(lines).strip()
    clean_prompt = prompt.strip()
    if clean_prompt and joined.startswith(clean_prompt):
        remainder = joined[len(clean_prompt) :].lstrip(" \t\r\n:")
        if remainder:
            return remainder
        return ""
    return raw


def _diff_main_blocks(
    before_blocks: list[str],
    current_blocks: list[str],
    prompt: str,
) -> str | None:
    """Return the bottom-most new non-echo, non-chrome block added after prompt submit."""
    baseline_counts = Counter(_norm_block_text(b) for b in before_blocks if _norm_block_text(b))
    surviving: list[str] = []
    for block in current_blocks:
        norm = _norm_block_text(block)
        if not norm:
            continue
        if baseline_counts.get(norm, 0) > 0:
            baseline_counts[norm] -= 1
            continue
        stripped = _strip_echoed_prompt(block, prompt)
        if not stripped or _is_ui_disclaimer_or_chrome(stripped):
            continue
        if not clean_extracted_response(stripped):
            continue
        surviving.append(stripped)
    return surviving[-1] if surviving else None


async def _default_playwright_factory() -> Any:
    from playwright.async_api import async_playwright

    return await async_playwright().start()


async def _locator_is_visible(locator: Any) -> bool:
    try:
        count = await locator.count()
        if count <= 0:
            return False
        first = locator.first
        return bool(await first.is_visible())
    except Exception:
        return False


async def _extract_element_response_text(element: Any) -> str:
    """Extract Markdown/LaTeX from a response element via DOM serializer, falling back to text."""
    eval_fn = getattr(element, "evaluate", None)
    if callable(eval_fn):
        with contextlib.suppress(Exception):
            md = await eval_fn(_EXTRACT_RESPONSE_MARKDOWN_JS)
            if isinstance(md, str) and md.strip():
                return md
    try:
        return str(await element.inner_text() or "")
    except Exception:
        with contextlib.suppress(Exception):
            return str(await element.text_content() or "")
    return ""


async def _safe_page_url(page: Any) -> str:
    try:
        url = page.url
        return str(url or "")
    except Exception:
        return ""


async def _safe_page_title(page: Any) -> str:
    try:
        title = await page.title()
        return str(title or "")
    except Exception:
        return ""


async def _safe_body_text(page: Any) -> str:
    try:
        loc = page.locator("body")
        if await loc.count() > 0:
            txt = await loc.first.inner_text()
            return str(txt or "")
    except Exception:
        pass
    try:
        txt = await page.evaluate("() => document.body ? document.body.innerText : ''")
        return str(txt or "")
    except Exception:
        return ""


class WebLlmDriver:
    """Manages a persistent visible Google Chrome context with bounded parallel query tabs."""

    def __init__(
        self,
        *,
        runtime_dir: Path,
        registry: WebLlmRegistry,
        chrome_manager: ChromeManager,
        playwright_factory: Callable[[], Any] | None = None,
        clock: Callable[[], float] | None = None,
        idle_check_interval_seconds: float = 15.0,
        poll_interval_seconds: float = 0.25,
        stability_seconds: float = 1.5,
        max_wait_seconds: float = 120.0,
        block_diff_grace_seconds: float = _DEFAULT_BLOCK_DIFF_GRACE_SECONDS,
        llm_aria_resolver: LlmAriaResolver | None = None,
    ) -> None:
        self.runtime_dir = runtime_dir.resolve(strict=False)
        self.registry = registry
        self.chrome_manager = chrome_manager
        self._playwright_factory = playwright_factory or _default_playwright_factory
        self._clock = clock or time.monotonic
        self._idle_check_interval_seconds = max(0.05, float(idle_check_interval_seconds))
        self._poll_interval_seconds = max(0.01, float(poll_interval_seconds))
        self._stability_seconds = max(0.05, float(stability_seconds))
        self._max_wait_seconds = max(1.0, float(max_wait_seconds))
        self._block_diff_grace_seconds = max(0.0, float(block_diff_grace_seconds))
        self._llm_aria_resolver = llm_aria_resolver

        self._context_lock = asyncio.Lock()
        self._playwright: Any = None
        self._context: Any = None
        self._anchor_page: Any = None
        self._handoff_pages: dict[WebLlmSiteId, Any] = {}
        self._stale_handoff_pages: dict[WebLlmSiteId, list[Any]] = {}
        self._init_pages: dict[WebLlmSiteId, Any] = {}
        self._active_queries = 0
        self._last_activity = self._clock()
        self._watchdog_task: asyncio.Task[None] | None = None
        self._semaphore_limit = max(1, self.registry.get_config().max_concurrent_tabs)
        self._tab_semaphore = asyncio.Semaphore(self._semaphore_limit)

    @property
    def profile_dir(self) -> Path:
        """Return resolved persistent Chrome user-data directory for Web-LLM."""
        return (self.runtime_dir / "browser-profiles" / "web_llm").resolve(strict=False)

    @property
    def is_browser_open(self) -> bool:
        """Return True if the persistent Chrome browser context is currently open."""
        return self._context is not None and self._is_context_alive(self._context)

    @property
    def active_tabs(self) -> int:
        """Return number of currently running query tabs plus open handoff/setup tabs."""
        if self._context is None or not self._is_context_alive(self._context):
            return self._active_queries
        open_extra: set[int] = set()
        for p in (*self._handoff_pages.values(), *self._init_pages.values()):
            if p is not None and not self._is_page_closed(p):
                open_extra.add(id(p))
        return self._active_queries + len(open_extra)

    @staticmethod
    def _is_page_closed(page: Any) -> bool:
        try:
            fn = getattr(page, "is_closed", None)
            return bool(fn()) if callable(fn) else False
        except Exception:
            return True

    def _is_context_alive(self, ctx: Any) -> bool:
        if ctx is None:
            return False
        if bool(getattr(ctx, "closed", False)):
            return False
        is_closed_fn = getattr(ctx, "is_closed", None)
        if callable(is_closed_fn):
            try:
                if is_closed_fn():
                    return False
            except Exception:
                return False
        browser = getattr(ctx, "browser", None)
        if browser is not None:
            is_conn_fn = getattr(browser, "is_connected", None)
            if callable(is_conn_fn):
                try:
                    if not bool(is_conn_fn()):
                        return False
                except Exception:
                    return False
        try:
            pages = list(getattr(ctx, "pages", []) or [])
        except Exception:
            return False
        return any(not self._is_page_closed(page) for page in pages)

    @staticmethod
    async def _stop_playwright_quietly(pw: Any) -> None:
        with contextlib.suppress(Exception):
            await pw.stop()

    def _handle_context_closed(self, closed_ctx: Any) -> None:
        if self._context is not closed_ctx:
            return
        pw = self._playwright
        self._context = None
        self._playwright = None
        self._anchor_page = None
        self._init_pages.clear()
        self._handoff_pages.clear()
        self._stale_handoff_pages.clear()
        if pw is not None:
            with contextlib.suppress(RuntimeError):
                loop = asyncio.get_running_loop()
                loop.create_task(self._stop_playwright_quietly(pw))

    async def _reset_dead_context_locked(self, *, expected_ctx: Any = None) -> None:
        if (
            expected_ctx is not None
            and self._context is not None
            and self._context is not expected_ctx
        ):
            return
        self._handoff_pages.clear()
        self._stale_handoff_pages.clear()
        self._init_pages.clear()
        self._anchor_page = None
        ctx = self._context
        pw = self._playwright
        self._context = None
        self._playwright = None
        if ctx is not None:
            with contextlib.suppress(Exception):
                await ctx.close()
        if pw is not None:
            with contextlib.suppress(Exception):
                await pw.stop()

    async def _reset_dead_context(self, *, expected_ctx: Any = None) -> None:
        async with self._context_lock:
            await self._reset_dead_context_locked(expected_ctx=expected_ctx)

    def _touch_activity(self) -> None:
        self._last_activity = self._clock()

    def _ensure_watchdog_started(self) -> None:
        if self._watchdog_task is not None and not self._watchdog_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._watchdog_task = loop.create_task(
            self._idle_watchdog_loop(),
            name="web-llm-idle-watchdog",
        )

    async def _idle_watchdog_loop(self) -> None:
        try:
            while self._context is not None:
                await asyncio.sleep(self._idle_check_interval_seconds)
                if self._context is None:
                    return
                if not self._is_context_alive(self._context):
                    await self._reset_dead_context(expected_ctx=self._context)
                    return
                cfg = self.registry.get_config()
                if not cfg.needs_chrome_init and self._init_pages:
                    await self._close_init_pages()
                idle_elapsed = self._clock() - self._last_activity
                if (
                    idle_elapsed >= float(cfg.idle_close_seconds)
                    and self._active_queries == 0
                    and not cfg.needs_chrome_init
                    and not self.registry.any_site_needs_human_login()
                ):
                    await self.close_browser()
                    return
        except asyncio.CancelledError:
            raise

    async def _ensure_context(self) -> Any:
        async with self._context_lock:
            if self._context is not None:
                if self._is_context_alive(self._context):
                    self._touch_activity()
                    self._ensure_watchdog_started()
                    return self._context
                await self._reset_dead_context_locked(expected_ctx=self._context)

            chrome_exe = self.chrome_manager.resolve_chrome_executable()
            if chrome_exe is None:
                raise WebLlmChromeMissingError(
                    "Google Chrome is not installed. Install Chrome or click "
                    "'Install Chrome' in APIs -> Web-LLM."
                )

            pdir = self.profile_dir
            pdir.mkdir(parents=True, exist_ok=True)
            os.chmod(pdir, 0o700)

            pw = await self._playwright_factory()
            try:
                ctx = await pw.chromium.launch_persistent_context(
                    user_data_dir=str(pdir),
                    executable_path=str(chrome_exe),
                    headless=False,
                    no_viewport=True,
                    chromium_sandbox=True,
                    ignore_default_args=["--enable-automation"],
                )
            except Exception:
                with contextlib.suppress(Exception):
                    await pw.stop()
                raise

            add_init_fn = getattr(ctx, "add_init_script", None)
            if callable(add_init_fn):
                await add_init_fn(
                    "if (navigator.webdriver === true) {"
                    " Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
                    " }"
                )

            self._playwright = pw
            self._context = ctx
            on_fn = getattr(ctx, "on", None)
            if callable(on_fn):
                on_fn("close", lambda *_args, _ctx=ctx: self._handle_context_closed(_ctx))

            pages = list(getattr(ctx, "pages", []) or [])
            if pages:
                self._anchor_page = pages[0]
            else:
                self._anchor_page = await ctx.new_page()

            anchor_url = await _safe_page_url(self._anchor_page)
            if anchor_url != "about:blank":
                with contextlib.suppress(Exception):
                    await self._anchor_page.goto("about:blank")

            self._touch_activity()
            self._ensure_watchdog_started()
            return self._context

    async def _find_existing_setup_page(
        self,
        ctx: Any,
        site: WebLlmSiteId,
        target_url: str,
    ) -> Any | None:
        existing = self._init_pages.get(site)
        if existing is not None and not self._is_page_closed(existing):
            return existing
        handoff = self._handoff_pages.get(site)
        if handoff is not None and not self._is_page_closed(handoff):
            return handoff
        target_low = target_url.rstrip("/").lower()
        site_host = "gemini.google.com" if site == "gemini" else "chatgpt.com"
        for page in list(getattr(ctx, "pages", []) or []):
            if page is self._anchor_page or self._is_page_closed(page):
                continue
            url = (await _safe_page_url(page)).rstrip("/").lower()
            if url == target_low or url.startswith(f"{target_low}/") or site_host in url:
                return page
        return None

    async def _close_init_pages(self) -> None:
        init_map = dict(self._init_pages)
        self._init_pages.clear()
        if not init_map:
            return

        cfg = self.registry.get_config()
        handoff_ids = {id(p) for p in self._handoff_pages.values()}

        survivor: Any = None
        if (
            self._anchor_page is not None
            and not self._is_page_closed(self._anchor_page)
            and id(self._anchor_page) not in handoff_ids
        ):
            survivor = self._anchor_page
        else:
            other_site: WebLlmSiteId = "chatgpt" if cfg.default_provider == "gemini" else "gemini"
            for site in (cfg.default_provider, other_site):
                candidate = init_map.get(site)
                if (
                    candidate is not None
                    and not self._is_page_closed(candidate)
                    and id(candidate) not in handoff_ids
                ):
                    survivor = candidate
                    break

        if survivor is not None and not self._is_page_closed(survivor):
            if (await _safe_page_url(survivor)) != "about:blank":
                with contextlib.suppress(Exception):
                    await survivor.goto("about:blank")
            self._anchor_page = survivor

        for page in init_map.values():
            if page is None or page is survivor or id(page) in handoff_ids:
                continue
            if not self._is_page_closed(page):
                with contextlib.suppress(Exception):
                    await page.close()

    async def open_init_window(self) -> Path:
        """Launch visible Chrome on the web_llm profile and open Gemini & ChatGPT setup tabs."""
        chrome_exe = self.chrome_manager.resolve_chrome_executable()
        if chrome_exe is None:
            raise WebLlmChromeMissingError(
                "Google Chrome is not installed. Install Chrome before running first-run setup."
            )
        self.registry.mark_open_init()
        ctx = await self._ensure_context()
        cfg = self.registry.get_config()
        default_site: WebLlmSiteId = cfg.default_provider
        other_site: WebLlmSiteId = "chatgpt" if default_site == "gemini" else "gemini"
        url_by_site: dict[WebLlmSiteId, str] = {
            "gemini": (
                cfg.providers["gemini"].url
                if "gemini" in cfg.providers
                else "https://gemini.google.com/app"
            ),
            "chatgpt": (
                cfg.providers["chatgpt"].url
                if "chatgpt" in cfg.providers
                else "https://chatgpt.com"
            ),
        }

        for site in (default_site, other_site):
            target_url = url_by_site[site]
            existing = await self._find_existing_setup_page(ctx, site, target_url)
            if existing is not None:
                self._init_pages[site] = existing
                continue

            if (
                site == default_site
                and self._anchor_page is not None
                and not self._is_page_closed(self._anchor_page)
                and (await _safe_page_url(self._anchor_page)) == "about:blank"
            ):
                page = self._anchor_page
            else:
                page = await ctx.new_page()

            self._init_pages[site] = page
            with contextlib.suppress(Exception):
                await page.goto(target_url, wait_until="domcontentloaded")

        default_page = self._init_pages.get(default_site)
        if default_page is not None and not self._is_page_closed(default_page):
            with contextlib.suppress(Exception):
                await default_page.bring_to_front()
        elif self._anchor_page is not None and not self._is_page_closed(self._anchor_page):
            with contextlib.suppress(Exception):
                await self._anchor_page.bring_to_front()

        self._touch_activity()
        return self.profile_dir

    async def complete_init(self) -> None:
        """Mark first-run setup complete and close leftover setup tabs."""
        self.registry.mark_complete_init()
        await self._close_init_pages()
        self._touch_activity()

    async def focus_window(self) -> bool:
        """Bring the visible Chrome window (preferring any human-handoff tab) to front."""
        if self._context is None or not self._is_context_alive(self._context):
            return False
        for site in ("gemini", "chatgpt"):
            page = self._handoff_pages.get(site)  # type: ignore[arg-type]
            if page is not None and not self._is_page_closed(page):
                with contextlib.suppress(Exception):
                    await page.bring_to_front()
                self._touch_activity()
                return True
        cfg = self.registry.get_config()
        other_site: WebLlmSiteId = "chatgpt" if cfg.default_provider == "gemini" else "gemini"
        for site in (cfg.default_provider, other_site):
            page = self._init_pages.get(site)
            if page is not None and not self._is_page_closed(page):
                with contextlib.suppress(Exception):
                    await page.bring_to_front()
                self._touch_activity()
                return True
        if self._anchor_page is not None and not self._is_page_closed(self._anchor_page):
            with contextlib.suppress(Exception):
                await self._anchor_page.bring_to_front()
            self._touch_activity()
            return True
        return False

    async def close_browser(self) -> bool:
        """Close the visible Chrome context and Playwright instance cleanly."""
        async with self._context_lock:
            was_open = self.is_browser_open
            self._handoff_pages.clear()
            self._stale_handoff_pages.clear()
            self._init_pages.clear()
            self._anchor_page = None
            ctx = self._context
            pw = self._playwright
            self._context = None
            self._playwright = None
            if ctx is not None:
                with contextlib.suppress(Exception):
                    await ctx.close()
            if pw is not None:
                with contextlib.suppress(Exception):
                    await pw.stop()
        task = self._watchdog_task
        if task is not None and task is not asyncio.current_task():
            self._watchdog_task = None
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        return was_open

    async def aclose(self) -> None:
        """Cancel idle watchdog and shut down any open Chrome context cleanly."""
        task = self._watchdog_task
        self._watchdog_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self.close_browser()

    @staticmethod
    async def _close_page_quietly(page: Any) -> None:
        with contextlib.suppress(Exception):
            await page.close()

    async def _close_stale_handoff_pages(self, site: WebLlmSiteId) -> None:
        """Close any stale prior handoff tabs for a site before opening a fresh tab."""
        pages_to_close = list(self._stale_handoff_pages.pop(site, ()))
        prev = self._handoff_pages.pop(site, None)
        if prev is not None:
            pages_to_close.append(prev)
        for old_page in pages_to_close:
            if old_page is not None and not self._is_page_closed(old_page):
                await self._close_page_quietly(old_page)

    async def _set_handoff_page(self, site: WebLlmSiteId, page: Any) -> None:
        """Store the active handoff tab for site, closing any stale prior handoff tabs."""
        stale = list(self._stale_handoff_pages.pop(site, ()))
        prev = self._handoff_pages.get(site)
        self._handoff_pages[site] = page
        if prev is not None and prev is not page:
            stale.append(prev)
        for old_page in stale:
            if old_page is not None and old_page is not page and not self._is_page_closed(old_page):
                await self._close_page_quietly(old_page)

    def resume_site(self, site: str) -> dict[str, Any]:
        """Clear human-handoff state for a provider after user intervention."""
        clean = site.strip().lower()
        if clean in {"gemini", "chatgpt"}:
            site_id: WebLlmSiteId = "chatgpt" if clean == "chatgpt" else "gemini"
            prev = self._handoff_pages.pop(site_id, None)
            if prev is not None and not self._is_page_closed(prev):
                self._stale_handoff_pages.setdefault(site_id, []).append(prev)
                with contextlib.suppress(RuntimeError):
                    loop = asyncio.get_running_loop()
                    loop.create_task(self._close_page_quietly(prev))
        return self.registry.resume_site(site)

    async def _try_click_nudge_locator(self, locator: Any) -> bool:
        """Click the first visible, enabled, non-auth guest-mode nudge button or link."""
        try:
            count = int(await locator.count())
        except Exception:
            return False
        for idx in range(min(count, 5)):
            item = locator.nth(idx)
            try:
                if not await item.is_visible():
                    continue
            except Exception:
                continue
            is_disabled_fn = getattr(item, "is_disabled", None)
            if callable(is_disabled_fn):
                with contextlib.suppress(Exception):
                    if await is_disabled_fn():
                        continue
            label_parts: list[str] = []
            inner_fn = getattr(item, "inner_text", None)
            if callable(inner_fn):
                with contextlib.suppress(Exception):
                    txt = str(await inner_fn() or "").strip()
                    if txt:
                        label_parts.append(txt)
            attr_fn = getattr(item, "get_attribute", None)
            if callable(attr_fn):
                with contextlib.suppress(Exception):
                    aria = str(await attr_fn("aria-label") or "").strip()
                    if aria:
                        label_parts.append(aria)
            combined_label = " ".join(label_parts).strip()
            if combined_label and _UNSAFE_AUTH_BUTTON_RE.search(combined_label):
                continue
            if combined_label and not _GUEST_NUDGE_BUTTON_RE.fullmatch(combined_label):
                continue
            eval_fn = getattr(item, "evaluate", None)
            if callable(eval_fn):
                with contextlib.suppress(Exception):
                    in_reply = await eval_fn(
                        "el => Boolean(el.closest("
                        '\'model-response, [data-message-role="assistant"], '
                        '[data-message-author-role="assistant"]\''
                        "))"
                    )
                    if in_reply:
                        continue
            try:
                await item.click()
                await asyncio.sleep(min(0.25, self._poll_interval_seconds * 2))
                return True
            except Exception:
                continue
        return False

    async def _dismiss_guest_nudges(self, page: Any) -> bool:
        """Auto-dismiss soft guest-mode nudges and cookie banners without touching auth/CAPTCHAs."""
        url = (await _safe_page_url(page)).lower()
        if any(frag in url for frag in _LOGIN_URL_FRAGMENTS):
            return False

        for selector in (
            'iframe[src*="turnstile"]',
            'iframe[src*="recaptcha"]',
            ".cf-turnstile",
            ".g-recaptcha",
        ):
            try:
                if await page.locator(selector).count() > 0:
                    return False
            except Exception:
                pass

        title = await _safe_page_title(page)
        body = await _safe_body_text(page)
        combined = f"{title}\n{body}"
        if any(pat.search(combined) for pat, _ in _HARD_CAPTCHA_BODY_PATTERNS):
            return False

        dismissed = False
        try:
            dialogs = page.locator('[role="dialog"], [aria-modal="true"], dialog')
            d_count = int(await dialogs.count())
            for idx in range(min(d_count, 5)):
                dialog = dialogs.nth(idx)
                if not await dialog.is_visible():
                    continue
                dialog_text = str(await dialog.inner_text() or "")
                if any(pat.search(dialog_text) for pat, _ in _HARD_CAPTCHA_BODY_PATTERNS):
                    continue
                if callable(getattr(dialog, "get_by_role", None)):
                    for role_name in ("button", "link"):
                        if await self._try_click_nudge_locator(
                            dialog.get_by_role(role_name, name=_GUEST_NUDGE_BUTTON_RE)
                        ):
                            dismissed = True
                            break
                if dismissed:
                    break
        except Exception:
            pass

        if not dismissed:
            for role_name in ("button", "link"):
                with contextlib.suppress(Exception):
                    if await self._try_click_nudge_locator(
                        page.get_by_role(role_name, name=_GUEST_NUDGE_BUTTON_RE)
                    ):
                        dismissed = True
                        break

        return dismissed

    async def _detect_captcha_or_login_wall(
        self,
        page: Any,
        *,
        textbox_present: bool,
        check_weak_login: bool = True,
        defer_transient: bool = False,
    ) -> str | None:
        """Return a human-action reason string if CAPTCHA or login wall blocks the tab."""
        url = (await _safe_page_url(page)).lower()
        for frag in _LOGIN_URL_FRAGMENTS:
            if frag in url:
                return f"Authentication or challenge redirect detected ({frag})."

        for selector, msg in (
            ('iframe[src*="turnstile"]', "Cloudflare Turnstile challenge detected."),
            ('iframe[src*="recaptcha"]', "Google reCAPTCHA challenge detected."),
            (".cf-turnstile", "Cloudflare Turnstile challenge detected."),
            (".g-recaptcha", "Google reCAPTCHA challenge detected."),
        ):
            try:
                if await page.locator(selector).count() > 0:
                    return msg
            except Exception:
                pass

        title = await _safe_page_title(page)
        body = await _safe_body_text(page)
        combined = f"{title}\n{body}"
        for pat, reason in _HARD_CAPTCHA_BODY_PATTERNS:
            if pat.search(combined):
                return reason

        if not defer_transient:
            for pat, reason in _TRANSIENT_CLOUDFLARE_BODY_PATTERNS:
                if "just\\s+a\\s+moment" in pat.pattern and textbox_present:
                    if re.match(r"^\s*just\s+a\s+moment", title, re.I):
                        return reason
                    continue
                if pat.search(combined):
                    return reason

        if _STRONG_LOGIN_WALL_TEXT_RE.search(combined):
            return "Sign-in / login wall detected; please sign in inside the visible Chrome tab."

        try:
            dialogs = page.locator('[role="dialog"], [aria-modal="true"]')
            d_count = int(await dialogs.count())
            for idx in range(min(d_count, 5)):
                dialog = dialogs.nth(idx)
                if not await dialog.is_visible():
                    continue
                dialog_text = str(await dialog.inner_text() or "")
                if textbox_present and _DISMISSIBLE_NUDGE_RE.search(dialog_text):
                    continue
                if _LOGIN_WALL_TEXT_RE.search(dialog_text):
                    return (
                        "Sign-in / login modal detected; please sign in inside the "
                        "visible Chrome tab."
                    )
        except Exception:
            pass

        if check_weak_login and not textbox_present and _LOGIN_WALL_TEXT_RE.search(combined):
            return "Sign-in / login wall detected; please sign in inside the visible Chrome tab."

        return None

    async def _has_transient_interstitial(self, page: Any) -> bool:
        """Return True when a brief Cloudflare JS check interstitial is currently visible."""
        title = await _safe_page_title(page)
        body = await _safe_body_text(page)
        combined = f"{title}\n{body}"
        return any(pat.search(combined) for pat, _ in _TRANSIENT_CLOUDFLARE_BODY_PATTERNS)

    @staticmethod
    async def _is_in_chrome(item: Any) -> bool:
        eval_fn = getattr(item, "evaluate", None)
        if not callable(eval_fn):
            return False
        try:
            return bool(await eval_fn(_CHROME_ANCESTOR_JS))
        except Exception:
            return False

    async def _pick_visible_non_chrome(
        self,
        locator: Any,
        *,
        prefer_bottom: bool = False,
        require_size: bool = False,
    ) -> Any | None:
        try:
            count = int(await locator.count())
        except Exception:
            return None
        if count <= 0:
            return None

        candidates: list[tuple[float, float, Any]] = []
        for idx in range(min(count, 30)):
            item = locator.nth(idx)
            try:
                if not await item.is_visible():
                    continue
            except Exception:
                continue
            if await self._is_in_chrome(item):
                continue
            is_disabled_fn = getattr(item, "is_disabled", None)
            if callable(is_disabled_fn):
                with contextlib.suppress(Exception):
                    if await is_disabled_fn():
                        continue

            bbox_fn = getattr(item, "bounding_box", None)
            box: dict[str, Any] | None = None
            if callable(bbox_fn):
                with contextlib.suppress(Exception):
                    box = await bbox_fn()

            if box is not None:
                width = float(box.get("width", 0.0) or 0.0)
                height = float(box.get("height", 0.0) or 0.0)
                if width < 80.0 or height < 20.0:
                    continue
                bottom = float(box.get("y", 0.0) or 0.0) + height
                candidates.append((bottom, width * height, item))
            elif require_size:
                continue
            else:
                candidates.append((0.0, 0.0, item))

            if not prefer_bottom:
                return item

        if not candidates:
            return None
        return max(candidates, key=lambda entry: (entry[0], entry[1]))[2]

    @staticmethod
    async def _capture_aria_snapshot(
        page: Any,
        *,
        depth: int | None = None,
        mode: str | None = None,
        boxes: bool = False,
    ) -> str:
        kwargs: dict[str, Any] = {}
        if depth is not None:
            kwargs["depth"] = depth
        if mode is not None:
            kwargs["mode"] = mode
        if boxes:
            kwargs["boxes"] = True

        async def _call_aria(target: Any) -> str:
            aria_fn = getattr(target, "aria_snapshot", None)
            if not callable(aria_fn):
                return ""
            try:
                if kwargs:
                    return str(await aria_fn(**kwargs) or "")
                return str(await aria_fn() or "")
            except TypeError:
                if "boxes" in kwargs:
                    fallback_kwargs = {k: v for k, v in kwargs.items() if k != "boxes"}
                    with contextlib.suppress(Exception):
                        if fallback_kwargs:
                            return str(await aria_fn(**fallback_kwargs) or "")
                        return str(await aria_fn() or "")
                with contextlib.suppress(Exception):
                    return str(await aria_fn() or "")
                return ""
            except Exception:
                return ""

        snap = await _call_aria(page)
        if snap:
            return snap
        try:
            return await _call_aria(page.locator("body"))
        except Exception:
            return ""

    async def _resolve_ref_locator(self, page: Any, ref: str) -> Any | None:
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return None
        get_by_ref_fn = getattr(page, "get_by_ref", None)
        if not callable(get_by_ref_fn):
            return None
        try:
            return await self._pick_visible_non_chrome(get_by_ref_fn(clean_ref), prefer_bottom=True)
        except Exception:
            return None

    async def _resolve_role_name_locator(
        self,
        page: Any,
        role: str,
        name: str,
        ref: str = "",
    ) -> Any | None:
        if ref:
            by_ref = await self._resolve_ref_locator(page, ref)
            if by_ref is not None:
                return by_ref
        if name:
            by_role = page.get_by_role(role, name=name)
            hit = await self._pick_visible_non_chrome(by_role, prefer_bottom=True)
            if hit is not None:
                return hit
            by_label = page.get_by_label(name)
            hit = await self._pick_visible_non_chrome(by_label, prefer_bottom=True)
            if hit is not None:
                return hit
        by_role_plain = page.get_by_role(role)
        return await self._pick_visible_non_chrome(by_role_plain, prefer_bottom=True)

    async def _locate_prompt_textbox(self, page: Any) -> Any | None:
        """Locate the prompt textbox via Tier 1 main-biased ARIA, Tier 2A YAML, and Tier 2B rect."""
        # Tier 1: Main-biased semantic ARIA locators (excluding nav/aside/header chrome)
        try:
            main_loc = page.locator("main")
            if await main_loc.count() > 0 and callable(getattr(main_loc, "get_by_role", None)):
                main_candidates = (
                    (main_loc.get_by_role("textbox", name=_PROMPT_ROLE_NAME_RE), False),
                    (main_loc.get_by_placeholder(_PROMPT_PLACEHOLDER_RE), False),
                    (main_loc.get_by_role("textbox"), True),
                    (
                        main_loc.locator(
                            '[contenteditable="true"][role="textbox"], [contenteditable="true"]'
                        ),
                        True,
                    ),
                )
                for loc, prefer_bottom in main_candidates:
                    hit = await self._pick_visible_non_chrome(loc, prefer_bottom=prefer_bottom)
                    if hit is not None:
                        return hit
        except Exception:
            pass

        page_candidates = (
            (page.get_by_role("textbox", name=_PROMPT_ROLE_NAME_RE), False),
            (page.get_by_placeholder(_PROMPT_PLACEHOLDER_RE), False),
            (page.get_by_role("textbox"), True),
            (
                page.locator('[contenteditable="true"][role="textbox"], [contenteditable="true"]'),
                True,
            ),
        )
        for loc, prefer_bottom in page_candidates:
            hit = await self._pick_visible_non_chrome(loc, prefer_bottom=prefer_bottom)
            if hit is not None:
                return hit

        # Tier 2A: Playwright aria_snapshot() YAML parser (with optional ref targeting)
        snapshot_yaml = await self._capture_aria_snapshot(page)
        for role, name, ref in _parse_aria_snapshot_candidates(snapshot_yaml):
            hit = await self._resolve_role_name_locator(page, role, name, ref=ref)
            if hit is not None:
                return hit

        # Tier 2B: Structural bottom-most editable box outside nav/aside/header
        structural = page.locator(
            'textarea, [contenteditable="true"], [role="textbox"], [role="combobox"]'
        )
        return await self._pick_visible_non_chrome(
            structural,
            prefer_bottom=True,
            require_size=True,
        )

    async def _locate_prompt_textbox_tier3(
        self,
        page: Any,
        site: WebLlmSiteId,
    ) -> Any | None:
        """Tier 3 self-healing prompt locator via bounded aria_snapshot(depth=6, mode='ai')."""
        if self._llm_aria_resolver is None:
            return None
        snapshot_ai = (await self._capture_aria_snapshot(page, depth=6, mode="ai", boxes=True))[
            :_TIER3_ARIA_MAX_CHARS
        ]
        if not snapshot_ai.strip():
            return None
        logger.warning("web_llm Tier 3 self-healing triggered for %s (locate_prompt)", site)
        result = await self._llm_aria_resolver("locate_prompt", snapshot_ai, site)
        if not isinstance(result, dict):
            return None
        role = str(result.get("role") or "").strip().lower()
        name = str(result.get("name") or "").strip()
        ref = str(result.get("ref") or "").strip()
        if ref:
            by_ref = await self._resolve_ref_locator(page, ref)
            if by_ref is not None:
                return by_ref
        if role not in {"textbox", "combobox"}:
            return None
        return await self._resolve_role_name_locator(page, role, name, ref=ref)

    async def _submit_prompt(self, page: Any, textbox: Any, prompt: str) -> None:
        """Insert prompt atomically into textbox/rich-editor and submit once via Send or Enter."""
        clean_prompt = (prompt or "").replace("\r\n", "\n").replace("\r", "\n")
        with contextlib.suppress(Exception):
            await textbox.click()

        is_contenteditable = False
        eval_fn = getattr(textbox, "evaluate", None)
        if callable(eval_fn):
            with contextlib.suppress(Exception):
                is_contenteditable = bool(await eval_fn("el => Boolean(el.isContentEditable)"))

        if is_contenteditable or "\n" in clean_prompt:
            if is_contenteditable:
                existing = ""
                inner_fn = getattr(textbox, "inner_text", None)
                if callable(inner_fn):
                    with contextlib.suppress(Exception):
                        existing = str(await inner_fn() or "").strip()
                if existing:
                    keyboard = getattr(page, "keyboard", None)
                    press_fn = getattr(keyboard, "press", None)
                    if callable(press_fn):
                        with contextlib.suppress(Exception):
                            await press_fn("Control+a")
                            await press_fn("Backspace")
                    else:
                        with contextlib.suppress(Exception):
                            await textbox.fill("")
                try:
                    await page.keyboard.insert_text(clean_prompt)
                except Exception:
                    await textbox.fill(clean_prompt)
            else:
                try:
                    await page.keyboard.insert_text(clean_prompt)
                except Exception:
                    await textbox.fill(clean_prompt)
        else:
            try:
                await textbox.fill(clean_prompt)
            except Exception:
                await page.keyboard.insert_text(clean_prompt)

        send_btn = page.get_by_role("button", name=_SEND_BUTTON_RE)
        try:
            if await _locator_is_visible(send_btn):
                btn = send_btn.first
                is_disabled = False
                is_disabled_fn = getattr(btn, "is_disabled", None)
                if callable(is_disabled_fn):
                    is_disabled = bool(await is_disabled_fn())
                if not is_disabled:
                    await btn.click()
                    return
        except Exception:
            pass
        await textbox.press("Enter")

    async def _scroll_newest_response(self, page: Any, newest: Any) -> None:
        with contextlib.suppress(Exception):
            fn = getattr(newest, "scroll_into_view_if_needed", None)
            if callable(fn):
                await fn()
        with contextlib.suppress(Exception):
            eval_fn = getattr(page, "evaluate", None)
            if callable(eval_fn):
                await eval_fn(
                    "() => { window.scrollTo(0, document.body ? document.body.scrollHeight : 0); }"
                )

    async def _capture_main_blocks(self, page: Any) -> list[str]:
        eval_fn = getattr(page, "evaluate", None)
        if callable(eval_fn):
            with contextlib.suppress(Exception):
                res = await eval_fn(_EXTRACT_MAIN_BLOCKS_JS)
                if isinstance(res, list):
                    return [str(item) for item in res if str(item or "").strip()]
        return []

    async def _extract_response_tier3(
        self,
        *,
        page: Any,
        site: WebLlmSiteId,
        prompt: str,
    ) -> str | None:
        if self._llm_aria_resolver is None:
            return None
        snapshot_ai = (await self._capture_aria_snapshot(page, depth=6, mode="ai", boxes=True))[
            :_TIER3_ARIA_MAX_CHARS
        ]
        if not snapshot_ai.strip():
            return None
        logger.warning("web_llm Tier 3 self-healing triggered for %s (extract_response)", site)
        result = await self._llm_aria_resolver("extract_response", snapshot_ai, prompt[:400])
        if not isinstance(result, dict):
            return None
        raw = result.get("response")
        if not isinstance(raw, str) or not raw.strip():
            return None
        cleaned = clean_extracted_response(raw)
        if not cleaned or _is_placeholder_response(cleaned):
            return None
        return cleaned

    async def _wait_for_response(
        self,
        *,
        site: WebLlmSiteId,
        page: Any,
        before_counts: dict[str, int],
        before_blocks: list[str],
        prompt: str,
    ) -> str:
        """Wait for a new assistant response via ordered selectors, <main> diff, or Tier 3."""
        start = self._clock()
        last_sig: tuple[str, int, str] | None = None
        stable_since: float | None = None
        active_selector: str | None = None
        tier3_mid_attempted = False
        selectors = _RESPONSE_SELECTORS_BY_SITE[site]

        while True:
            now = self._clock()
            elapsed = now - start
            if elapsed > self._max_wait_seconds:
                await self._dismiss_guest_nudges(page)
                challenge = await self._detect_captcha_or_login_wall(page, textbox_present=True)
                if challenge is not None:
                    raise WebLlmNeedsHumanError(site, challenge)
                tier3_text = await self._extract_response_tier3(page=page, site=site, prompt=prompt)
                if (
                    tier3_text
                    and not _is_ui_disclaimer_or_chrome(tier3_text)
                    and not _is_placeholder_response(tier3_text)
                ):
                    return tier3_text
                raise WebLlmDriverError(
                    f"{site}: timed out waiting {self._max_wait_seconds:.0f}s for completion."
                )

            raw_text = ""
            cleaned_candidate = ""
            found_response = False
            candidate_tier = ""

            # Tier 1: Always check ordered single-level site selectors on every poll iteration
            check_selectors = (active_selector,) if active_selector is not None else selectors
            for sel in check_selectors:
                loc = page.locator(sel)
                cur = int(await loc.count())
                if cur > before_counts.get(sel, 0):
                    newest = loc.nth(cur - 1)
                    await self._scroll_newest_response(page, newest)
                    cand_raw = await _extract_element_response_text(newest)
                    cand_cleaned = clean_extracted_response(cand_raw)
                    if (
                        cand_cleaned
                        and not _is_ui_disclaimer_or_chrome(cand_cleaned)
                        and not _is_placeholder_response(cand_cleaned)
                    ):
                        active_selector = sel
                        raw_text = cand_raw
                        cleaned_candidate = cand_cleaned
                        found_response = True
                        candidate_tier = "tier1"
                        break

            # Tier 2: Layout-agnostic <main> before/after block-diff fallback
            if not found_response and elapsed >= self._block_diff_grace_seconds:
                current_blocks = await self._capture_main_blocks(page)
                diff_text = _diff_main_blocks(before_blocks, current_blocks, prompt)
                if diff_text is not None:
                    diff_cleaned = clean_extracted_response(diff_text)
                    if (
                        diff_cleaned
                        and not _is_ui_disclaimer_or_chrome(diff_cleaned)
                        and not _is_placeholder_response(diff_cleaned)
                    ):
                        await self._scroll_newest_response(page, None)
                        raw_text = diff_text
                        cleaned_candidate = diff_cleaned
                        found_response = True
                        candidate_tier = "tier2"

            stop_btn = page.get_by_role("button", name=_STOP_BUTTON_RE)
            is_generating = await _locator_is_visible(stop_btn)

            if not found_response:
                last_sig = None
                stable_since = None
                challenge = await self._detect_captcha_or_login_wall(page, textbox_present=True)
                if challenge is not None:
                    if await self._dismiss_guest_nudges(page):
                        challenge = await self._detect_captcha_or_login_wall(
                            page, textbox_present=True
                        )
                    if challenge is not None:
                        raise WebLlmNeedsHumanError(site, challenge)

                tier3_mid_delay = min(12.0, self._max_wait_seconds * 0.5)
                if (
                    self._llm_aria_resolver is not None
                    and not tier3_mid_attempted
                    and not is_generating
                    and elapsed >= max(self._block_diff_grace_seconds, tier3_mid_delay)
                ):
                    tier3_mid_attempted = True
                    tier3_text = await self._extract_response_tier3(
                        page=page, site=site, prompt=prompt
                    )
                    if (
                        tier3_text
                        and not _is_ui_disclaimer_or_chrome(tier3_text)
                        and not _is_placeholder_response(tier3_text)
                    ):
                        return tier3_text

                await asyncio.sleep(self._poll_interval_seconds)
                continue

            digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
            sig = (candidate_tier, len(raw_text), digest)

            if not is_generating and cleaned_candidate:
                if sig == last_sig and stable_since is not None:
                    if (now - stable_since) >= self._stability_seconds:
                        return cleaned_candidate
                else:
                    last_sig = sig
                    stable_since = now
            else:
                last_sig = sig
                stable_since = now

            await asyncio.sleep(self._poll_interval_seconds)

    async def _run_single_tab_query(
        self,
        *,
        site: WebLlmSiteId,
        target_url: str,
        prompt: str,
    ) -> WebLlmQueryResult:
        """Execute a single isolated-tab query on one Web-LLM provider."""
        for attempt in range(2):
            ctx = await self._ensure_context()
            try:
                page = await ctx.new_page()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if attempt == 0 and _is_closed_target_error(exc):
                    logger.warning(
                        "web_llm context closed on new_page for %s; relaunching Chrome once",
                        site,
                    )
                    await self._reset_dead_context(expected_ctx=ctx)
                    continue
                if _is_closed_target_error(exc):
                    raise WebLlmBrowserClosedError(f"{site}: {exc}") from exc
                raise

            keep_tab_open = False
            retry_closed = False
            self._active_queries += 1
            t0 = self._clock()

            try:
                await self._close_stale_handoff_pages(site)
                with contextlib.suppress(Exception):
                    await page.bring_to_front()
                await page.goto(target_url, wait_until="domcontentloaded")

                grace_seconds = min(4.5, max(0.25, self._max_wait_seconds * 0.25))
                max_grace_polls = max(
                    1, min(18, int(round(grace_seconds / self._poll_interval_seconds)))
                )
                grace_t0 = self._clock()
                textbox: Any = None
                for poll_idx in range(max_grace_polls + 1):
                    await self._dismiss_guest_nudges(page)
                    textbox = await self._locate_prompt_textbox(page)
                    hard_challenge = await self._detect_captcha_or_login_wall(
                        page,
                        textbox_present=textbox is not None,
                        check_weak_login=False,
                        defer_transient=True,
                    )
                    if hard_challenge is not None:
                        keep_tab_open = True
                        self.registry.mark_site_needs_human_login(site, error=hard_challenge)
                        await self._set_handoff_page(site, page)
                        with contextlib.suppress(Exception):
                            await page.bring_to_front()
                        raise WebLlmNeedsHumanError(site, hard_challenge)

                    transient_active = await self._has_transient_interstitial(page)
                    if textbox is not None and not transient_active:
                        break
                    if poll_idx >= max_grace_polls or (self._clock() - grace_t0) >= grace_seconds:
                        break
                    await asyncio.sleep(self._poll_interval_seconds)

                if await self._dismiss_guest_nudges(page) and textbox is None:
                    textbox = await self._locate_prompt_textbox(page)
                challenge = await self._detect_captcha_or_login_wall(
                    page,
                    textbox_present=textbox is not None,
                    check_weak_login=(textbox is None),
                    defer_transient=False,
                )
                if challenge is not None:
                    keep_tab_open = True
                    self.registry.mark_site_needs_human_login(site, error=challenge)
                    await self._set_handoff_page(site, page)
                    with contextlib.suppress(Exception):
                        await page.bring_to_front()
                    raise WebLlmNeedsHumanError(site, challenge)

                if textbox is None:
                    textbox = await self._locate_prompt_textbox_tier3(page, site)

                if textbox is None:
                    raise WebLlmDriverError(f"{site}: prompt textbox not found on {target_url}")

                before_counts: dict[str, int] = {}
                for sel in _RESPONSE_SELECTORS_BY_SITE[site]:
                    before_counts[sel] = int(await page.locator(sel).count())
                before_blocks = await self._capture_main_blocks(page)

                await self._submit_prompt(page, textbox, prompt)
                try:
                    content = await self._wait_for_response(
                        site=site,
                        page=page,
                        before_counts=before_counts,
                        before_blocks=before_blocks,
                        prompt=prompt,
                    )
                except WebLlmNeedsHumanError as exc:
                    keep_tab_open = True
                    self.registry.mark_site_needs_human_login(site, error=exc.reason)
                    await self._set_handoff_page(site, page)
                    with contextlib.suppress(Exception):
                        await page.bring_to_front()
                    raise

                elapsed_ms = max(0, int((self._clock() - t0) * 1000))
                transient_err = _detect_transient_site_error(content)
                if transient_err is not None:
                    raise WebLlmTransientError(f"{site}: {transient_err}")
                self.registry.mark_site_healthy(site)
                return WebLlmQueryResult(
                    site=site,
                    content=content,
                    latency_ms=elapsed_ms,
                    url=target_url,
                )
            except asyncio.CancelledError:
                raise
            except WebLlmNeedsHumanError:
                raise
            except Exception as exc:
                if attempt == 0 and _is_closed_target_error(exc):
                    retry_closed = True
                    logger.warning(
                        "web_llm target closed during query on %s; relaunching Chrome once",
                        site,
                    )
                elif _is_closed_target_error(exc):
                    raise WebLlmBrowserClosedError(f"{site}: {exc}") from exc
                else:
                    raise
            finally:
                self._active_queries = max(0, self._active_queries - 1)
                self._touch_activity()
                if not keep_tab_open:
                    with contextlib.suppress(Exception):
                        await page.close()

            if retry_closed:
                await self._reset_dead_context(expected_ctx=ctx)
                continue

        raise WebLlmBrowserClosedError(f"{site}: Chrome context closed before query completed.")

    def _candidate_sites(
        self, preferred_site: WebLlmSiteId | None = None
    ) -> list[tuple[WebLlmSiteId, str]]:
        cfg = self.registry.get_config()
        first: WebLlmSiteId = preferred_site or cfg.default_provider
        second: WebLlmSiteId = "chatgpt" if first == "gemini" else "gemini"
        ordered: list[tuple[WebLlmSiteId, str]] = []
        for site in (first, second):
            if site not in cfg.providers:
                continue
            p_cfg = cfg.providers[site]
            if not p_cfg.enabled:
                continue
            if not self.registry.is_site_healthy(site):
                continue
            ordered.append((site, p_cfg.url))
        return ordered

    def is_ready(self) -> tuple[bool, str | None]:
        """Return (ready, reason_if_not_ready) for automatic or @web_llm routing."""
        cfg = self.registry.get_config()
        if not cfg.enabled:
            return False, "Web-LLM is disabled in APIs settings."
        if not self.chrome_manager.is_chrome_installed():
            return False, "Google Chrome is not installed."
        if not cfg.chrome_initialized or cfg.needs_chrome_init:
            return False, "Chrome first-run initialization has not been completed."
        if not self._candidate_sites():
            return False, "No Web-LLM providers are enabled and healthy."
        return True, None

    async def query(
        self,
        prompt: str,
        *,
        preferred_site: WebLlmSiteId | None = None,
    ) -> WebLlmQueryResult:
        """Query an enabled, healthy Web-LLM site in an isolated tab with automatic failover."""
        clean_prompt = (prompt or "").strip()
        if not clean_prompt:
            raise ValueError("Web-LLM query requires a non-empty prompt.")

        cfg = self.registry.get_config()
        if not cfg.enabled:
            raise WebLlmUnavailableError("Web-LLM is disabled in APIs settings.")
        if not self.chrome_manager.is_chrome_installed():
            raise WebLlmChromeMissingError("Google Chrome is not installed.")
        if not cfg.chrome_initialized or cfg.needs_chrome_init:
            raise WebLlmNotInitializedError(
                "Google Chrome first-run initialization has not been completed."
            )
        if self._init_pages:
            await self._close_init_pages()

        candidates = self._candidate_sites(preferred_site=preferred_site)
        if not candidates:
            raise WebLlmUnavailableError("No Web-LLM providers are currently enabled and healthy.")

        if cfg.max_concurrent_tabs != self._semaphore_limit and self._active_queries == 0:
            self._semaphore_limit = max(1, cfg.max_concurrent_tabs)
            self._tab_semaphore = asyncio.Semaphore(self._semaphore_limit)

        errors: list[str] = []
        last_human_err: WebLlmNeedsHumanError | None = None
        for site, url in candidates:
            try:
                async with self._tab_semaphore:
                    res = await self._run_single_tab_query(
                        site=site,
                        target_url=url,
                        prompt=clean_prompt,
                    )
                if errors:
                    return replace(res, failover_attempts=tuple(errors))
                return res
            except asyncio.CancelledError:
                raise
            except WebLlmNeedsHumanError as exc:
                last_human_err = exc
                errors.append(str(exc))
                continue
            except WebLlmBrowserClosedError as exc:
                errors.append(str(exc))
                continue
            except WebLlmDriverError as exc:
                logger.warning(
                    "web_llm provider %s failed; failing over if available: %s", site, exc
                )
                self.registry.mark_site_cooling_down(site, error=str(exc))
                errors.append(str(exc))
                continue
            except Exception as exc:
                msg = f"{site}: {exc}"
                self.registry.mark_site_cooling_down(site, error=msg)
                errors.append(msg)
                continue

        if last_human_err is not None and len(errors) == 1:
            raise last_human_err
        raise WebLlmUnavailableError("All enabled Web-LLM providers failed: " + "; ".join(errors))
