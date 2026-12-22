---
key: namespace_data
group: namespaces
title: Personal Data Vault
description: Rules for searching, listing, and reading documents inside the personal data/ vault.
warn_on_edit: false
max_length: 2000
---
<!-- tier:full -->
Use `data` for curated personal documents stored inside the local `data/` vault.

- **Namespace boundary**: Reserve `data` for the curated local `data/` vault; use `files_rag` for arbitrary personal directories (`~/Documents`, `~/Downloads`) and semantic RAG indexing.
- **Locate then read**: Call `data__search` first to locate relevant documents, `data__list` to browse filenames or verify exact paths, and `data__read` to retrieve full bounded text before answering, quoting, or summarizing.
- **Strict grounding**: Never fabricate or extrapolate document contents not returned by `data__read`.

<!-- tier:compact -->
- Reserve `data` for the curated `data/` vault; use `files_rag` for personal directories and RAG.
- Search first with `data__search`, browse filenames with `data__list`, and read full bounded text with `data__read` before answering.
- Never fabricate contents not returned by `data__read`.
