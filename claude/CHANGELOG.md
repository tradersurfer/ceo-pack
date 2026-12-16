# Changelog: CEO Pack for Claude

## 1.0.4

- Connects the hosted CEO Pack tools, so the task board is saved in your own CEO Pack account. Claude asks you to sign in to your CEO Pack account before the tools can be used.
- Adds the eight executive seats as subagents, each carrying its seat sheet.
- Approvals, Get started, Decision log and Verify use the CEO Pack approval page when the tools are connected, and ask in chat otherwise.
- Privacy policy rewritten for the data the hosted server stores.

## 1.0.3

- Four skills now describe the seat sheets in plain words instead of naming their folder. No change to what the skills do. These four lines now differ from the ChatGPT copy.

## 1.0.2

- Documentation cleanup for directory review. No skill changes.

## 1.0.1

- Documentation cleanup for directory review. No skill changes.

## 1.0.0

- First release as a Claude plugin, skills only.
- The skills are copied from the ChatGPT build (1.0.0), which was ported from CEO Pack v0.6.0:
  - get-started
  - ceo-orchestrate
  - ceo-brief
  - ceo-route-assign (with eight seat sheets)
  - ceo-approvals
  - ceo-verify
  - ceo-decision-log
  - ceo-daily-check
  - year-end-closeout
- One change from the ChatGPT copy: the `ceo-orchestrate` description is shortened to fit the 200-character skill description limit. The wording is otherwise identical.
- Owner approval rule: nothing external, priced, shipped, legal, financial or irreversible goes ahead without the owner's explicit OK in chat.
- Support: GitHub Issues.
