# Changelog: CEO Pack for ChatGPT

## 1.2.0 (unreleased)

- Works with the hosted server's new task lifecycle tools: `ceo_task_start`, `ceo_task_verify` and `ceo_task_delete` (24 tools in all).
- Every skill now names the CEO Pack tools it uses, in a "When the CEO Pack tools are connected" section.
- ceo-route-assign: its description now says when to use it.
- Removed "project" wording that suggested project tools (there are none; runs group tasks).
- ceo-daily-check: task states match the board (failed and rejected; no "cancelled").
- Listing URLs point at ceo-pack-mcp.vercel.app (website, support, privacy, terms).

## 1.0.0 (unreleased)

- First release for the ChatGPT / Codex plugin directory, as skills only.
- The skills were ported from CEO Pack v0.6.0 (a06dec6):
  - get-started
  - ceo-orchestrate
  - ceo-brief
  - ceo-route-assign (with eight seat sheets)
  - ceo-approvals
  - ceo-verify
  - ceo-decision-log
  - ceo-daily-check
  - year-end-closeout
- Owner approval rule: nothing external, priced, shipped, legal, financial or irreversible goes ahead without the owner's explicit OK in chat.
- Availability: United States. Support: GitHub Issues.
