# Zed Patch Registry

Structured registry of every patch maintained in `/home/shivam/Desktop/zed` on top of the pinned upstream Zed commit recorded in [fork-ledger.md](fork-ledger.md).

## Registry

| ID | Goal | Touched Crates / Files | Rebase Notes | Verification |
| --- | --- | --- | --- | --- |
| *(none yet)* | — | — | — | — |

## Entry Template

When adding a patch, copy and fill in this structure:

```markdown
### ZED-PATCH-XXX — Short Title

- **ID:** `ZED-PATCH-XXX`
- **Goal:** Why this patch exists and what invariant it enforces or feature it enables.
- **Touched Crates / Files:**
  - `crates/...`
- **Rebase Notes:** Upstream conflicts expected, design assumptions, or upstream PR/issue links.
- **Verification:** Exact test/build/smoke commands run after applying or rebasing this patch.
```
