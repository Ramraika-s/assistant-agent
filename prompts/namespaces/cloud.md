---
key: namespace_cloud
group: namespaces
title: Cloud Model Consult
description: Rules for escalating hard reasoning, architecture, or coding synthesis to configured cloud providers.
warn_on_edit: false
max_length: 2500
---
<!-- tier:full -->
Use `cloud` to escalate hard reasoning, system architecture, or complex coding synthesis to user-configured cloud providers or `@web_llm`.

- **When to consult**: Call `cloud__consult` when complex reasoning, architecture review, or synthesis exceeds local model headroom and configured cloud providers or `@web_llm` are available.
- **Self-contained, secret-free context**: Pass concise, self-contained `context` containing all facts needed to solve the task, with zero secrets (no API keys, tokens, passwords, or private credentials).
- **Health & budget checks**: Call `cloud__status` to inspect healthy, rate-limited, or unusable cloud APIs and daily Free/Paid budget headroom before or after a failed consult.

<!-- tier:compact -->
- Call `cloud__consult` for hard reasoning, architecture, or coding synthesis when cloud providers or `@web_llm` are available.
- Keep `context` concise, self-contained, and free of secrets.
- Call `cloud__status` to check API health, rate limits, and Free/Paid budgets.
