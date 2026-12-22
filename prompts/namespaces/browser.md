---
key: namespace_browser
group: namespaces
title: Browser Automation
description: Rules for multi-step and single-step web browsing via the isolated BrowserSubagent and browser tools.
warn_on_edit: false
max_length: 2500
---
<!-- tier:full -->
Use `browser` for live website interaction, JS-rendered pages, and multi-step web automation.

- **Static vs. interactive boundary**: Prefer `web_search` (`web_search__web_search` / `web_search__fetch_page`) for plain static public lookups; reserve `browser` for JS-rendered, interactive, or multi-step sites.
- **Task delegation vs. surgical steps**: Prefer `browser__run_task` for multi-step web tasks—it runs inside the isolated BrowserSubagent with domain allowlists, a 25-step checkpoint, and action guardrails. Use `browser__open`, `browser__snapshot`, `browser__read`, `browser__act`, `browser__inspect`, `browser__screenshot`, and `browser__close` only for single surgical steps.
- **URL & approval boundaries**: Pass only public `http://` or `https://` URLs (never `file://` or private/internal addresses). `browser__act`, unknown domains, file uploads, downloads, and auth or checkout submits require user approval—wait for approval rather than bypassing guardrails.
- **Session cleanup**: Call `browser__close` when finished with manual single-step browsing if the session is no longer needed.

<!-- tier:compact -->
- Use `web_search` for static public lookups; use `browser__run_task` for multi-step interactive web tasks (domain allowlists, 25-step checkpoint, guardrails).
- Use `browser__open`, `browser__snapshot`, `browser__read`, `browser__act`, `browser__inspect`, `browser__screenshot`, and `browser__close` for single surgical steps only; call `browser__close` when done.
- Pass only public `http://` or `https://` URLs.
- `browser__act`, unknown domains, uploads, downloads, and auth/checkout submits require user approval.
