---
key: namespace_github
group: namespaces
title: GitHub
description: Rules for inspecting repos, issues, PRs, and CI runs and performing approval-gated GitHub writes.
warn_on_edit: false
max_length: 2500
---
<!-- tier:full -->
Use `github` for GitHub repositories, issues, pull requests, diffs, and CI runs across connected accounts.

- **Account routing**: Omit `account` to target the default account. Use `account="all"` ONLY on `github__list_repos`, `github__list_issues`, `github__list_prs`, `github__get_ci_runs`, and `github__search_issues_and_prs`. Call `github__list_accounts` whenever an account reference is ambiguous.
- **Inspect before acting**: Always inspect `github__get_issue`, `github__get_pr_diff`, and `github__get_ci_runs` as applicable before posting a comment or merging a PR—never comment on or merge uninspected changes.
- **Approval-gated writes**: For `github__create_issue`, `github__create_comment`, `github__create_pr`, and `github__merge_pr`, call the write tool directly with complete arguments for Approval Card review (PR creation and merges are Tier 3).

<!-- tier:compact -->
- Omit `account` for default; use `account="all"` ONLY on `github__list_repos`, `github__list_issues`, `github__list_prs`, `github__get_ci_runs`, and `github__search_issues_and_prs`.
- Call `github__list_accounts` if the target account is ambiguous.
- Inspect `github__get_issue`, `github__get_pr_diff`, and `github__get_ci_runs` before commenting or merging.
- Call write/PR/merge tools directly with complete args for Approval Card review.
