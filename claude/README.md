# CEO Pack for Claude

This folder is the Claude plugin version of CEO Pack. It ships as **skills only**: the same C-suite method as the Hermes plugin, rebuilt for a conversation.

The Hermes plugin lives at the root of this repo. Hermes does not load anything from `claude/`. The only Claude file outside this folder is `.claude-plugin/marketplace.json` at the repo root, which points here and nowhere else.

## Install (Claude Code)

Run these in your shell:

```
claude plugin marketplace add tradersurfer/ceo-pack
claude plugin install ceo-pack@tradersurfer-plugins
```

Or from inside a Claude Code session:

```
/plugin marketplace add tradersurfer/ceo-pack
/plugin install ceo-pack@tradersurfer-plugins
```

To try it for one session without installing, clone the repo and run:

```
claude --plugin-dir ./claude
```

The skills appear under the plugin name, for example `/ceo-pack:get-started`. To update later, run `claude plugin update ceo-pack@tradersurfer-plugins`.

## What's inside

- `.claude-plugin/plugin.json`: the plugin manifest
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
- `assets/`: `logo.png` and `composer-icon.png` (512 px, square)

## Keeping it in sync with the ChatGPT copy

The skills here are a hand-kept copy of `openai/skills/`. There is no automation yet. When a skill changes in one folder, make the same change in the other. The one known difference is the shortened `ceo-orchestrate` description (see `CHANGELOG.md`).

## The rule that never changes

Nothing external, priced, shipped, legal, financial or irreversible goes ahead without the owner's explicit OK in chat.

## Limits

- The task board and decision log live in the conversation and aren't saved across chats.
- CEO Pack doesn't send, publish, pay, file or sign anything by itself.
- It isn't a substitute for a licensed accountant, tax professional or attorney.

## Support

https://github.com/tradersurfer/ceo-pack/issues
