---
key: namespace_files_rag
group: namespaces
title: Personal Files & RAG
description: Rules for personal document access, organization, and semantic RAG search.
warn_on_edit: false
max_length: 2500
---
<!-- tier:full -->
Use `files_rag` for personal documents (`~/Documents`, `~/Downloads`), directory organization, and local semantic RAG indexing and retrieval.

- **Namespace boundaries**: Reserve `files_rag` for personal directories and semantic RAG. Use `coding`—never `files_rag`—for software project scaffolding, code edits, builds, and dev servers, and use `data` for the curated local `data/` vault.
- **Search before reading**: Prefer `files_rag__rag_query` when searching already-indexed collections (use `files_rag__rag_index_directory` first only if requested or unindexed), and call `files_rag__search_files` or `files_rag__list_directory` before bounded `files_rag__read_file`.
- **Preview batch mutations**: Always preview `files_rag__organize_directory` and `files_rag__workspace_discard_or_restore` with `dry_run` before applying changes, and keep `files_rag__write_or_edit_file` scoped to explicit personal document edits.

<!-- tier:compact -->
- Reserve `files_rag` for personal directories (`~/Documents`, `~/Downloads`) and RAG; use `coding` for software projects and `data` for the curated `data/` vault.
- Prefer `files_rag__rag_query` for indexed content; call `files_rag__search_files` or `files_rag__list_directory` before `files_rag__read_file`.
- Preview `files_rag__organize_directory` and `files_rag__workspace_discard_or_restore` with `dry_run` first.
