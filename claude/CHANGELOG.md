# Changelog: CEO Pack for Claude

## 1.0.5

- Directory policy fixes only. No change to what the skills, seat subagents or CEO Pack tools do.
- The plugin settings file keeps only name, display name, version, description, author name, license, the documentation, support and privacy links, and the network host. Removed: the author web address, homepage, repository and keywords.
- Removed the bundled logo image, which the directory's review could not check. The listing shows no logo until it can be added back.
- The README now lists everything the plugin connects to.

### What changed since 1.0.2

1.0.2 was skills only. Since then the plugin added:

- One remote connection: the hosted CEO Pack server, declared in the plugin's MCP settings and in the network host list. It is the only place the plugin sends data.
- Eight seat subagents (CEO, CFO, COO, CTO, CMO, CLO, Chief of Staff, CRO). They are instructions only and run inside Claude.
- Approval steps in four skills that use the CEO Pack approval page when the tools are connected.

The plugin has no hooks, no commands, no scripts, no local programs and no package installs.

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
