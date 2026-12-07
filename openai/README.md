# CEO Pack for ChatGPT

This folder is the ChatGPT / Codex plugin directory version of CEO Pack. It ships as the CEO Pack app (remote MCP server at `https://ceo-pack-mcp.vercel.app/mcp`, OAuth sign-in) plus nine skills: the same C-suite method as the Hermes plugin, rebuilt for a conversation.

The Hermes plugin lives at the root of this repo. Hermes does not load anything from `openai/`.

## What's inside

- `plugin.json`: package manifest (Agent Plugins format, OpenAI settings under `extensions.com.openai`)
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

## Build the upload ZIP

The ZIP holds `plugin.json`, `mcp.json`, `skills/` and `assets/`, with `plugin.json` at the root:

```
cd openai
zip -r ../ceo-pack-chatgpt-1.1.0.zip plugin.json mcp.json skills assets
```

Upload it at platform.openai.com/plugins → **Upload new or existing plugin**. Then resolve any findings, submit it for review, and publish it once it's approved.

## The rule that never changes

Nothing external, priced, shipped, legal, financial or irreversible goes ahead without the owner's explicit OK. With the app connected, the owner approves by signing in on the approval page.

## Policies

- Privacy: `PRIVACY.md`
- Terms: `TERMS.md`

## Limits

- With the CEO Pack server connected, the task board and decision log are saved to your own account and carry across chats. Each account's board is private.
- CEO Pack doesn't send, publish, pay, file or sign anything by itself.
- It isn't a substitute for a licensed accountant, tax professional or attorney.

## Support

https://github.com/tradersurfer/ceo-pack/issues
