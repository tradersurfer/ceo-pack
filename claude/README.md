# CEO Pack for Claude

This folder is the Claude plugin version of CEO Pack. It ships as **skills only**: the same C-suite method as the Hermes plugin, rebuilt for a conversation.

The Hermes plugin lives at the root of this repo. Hermes does not load anything from `claude/`. The only Claude file outside this folder is `.claude-plugin/marketplace.json` at the repo root, which points here and nowhere else.

## What's inside

- `.claude-plugin/`: the plugin manifest and the plugin icon
- `skills/`: nine skills
  - `get-started` (onboarding)
  - `ceo-orchestrate`
  - `ceo-brief`
  - `ceo-route-assign` (with the eight seat sheets in `seats/`)
  - `ceo-approvals`
  - `ceo-verify`
  - `ceo-decision-log`
  - `ceo-daily-check`
  - `year-end-closeout`

## Keeping it in sync with the ChatGPT copy

The skills here are a hand-kept copy of `openai/skills/`. There is no automation yet. When a skill changes in one folder, make the same change in the other. The one known difference is the shortened `ceo-orchestrate` description (see `CHANGELOG.md`).

## The rule that never changes

Nothing external, priced, shipped, legal, financial or irreversible goes ahead without the owner's explicit OK in chat.

## Limits

- The task board and decision log live in the conversation and aren't saved across chats.
- CEO Pack doesn't send, publish, pay, file or sign anything by itself.
- It isn't a substitute for a licensed accountant, tax professional or attorney.

## Support

Open an issue on the project's GitHub repository.
