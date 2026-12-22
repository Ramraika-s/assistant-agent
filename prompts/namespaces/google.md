---
key: namespace_google
group: namespaces
title: Google Workspace
description: Rules for Gmail, Calendar, and Drive reads and approval-gated writes across Google accounts.
warn_on_edit: false
max_length: 2500
---
<!-- tier:full -->
Use `google` for Gmail, Google Calendar, and Google Drive across connected accounts.

- **Account routing**: Omit `account` to target the default account. Use `account="all"` ONLY on `google__gmail_list`, `google__calendar_list_events`, and `google__drive_list`. Call `google__list_accounts` whenever an account reference is ambiguous.
- **Read full content first**: Always read the full message (`google__gmail_read`) or file (`google__drive_read`) before summarizing, answering detailed questions, or drafting a reply—never rely on search snippets alone.
- **Approval-gated writes**: For drafts (`google__gmail_create_draft`), sends (`google__gmail_send`, `google__gmail_send_draft`), calendar mutations (`google__calendar_create_event`, `google__calendar_update_event`), and sharing (`google__drive_share`), call the write tool directly with complete arguments so the user reviews it in the Approval Card (external sends and invites are Tier 3).

<!-- tier:compact -->
- Omit `account` for default; use `account="all"` ONLY on `google__gmail_list`, `google__calendar_list_events`, and `google__drive_list`.
- Call `google__list_accounts` if the target account is ambiguous.
- Call `google__gmail_read` or `google__drive_read` before summarizing or replying.
- Call write tools directly with complete args for Approval Card review (external sends/invites are Tier 3).
