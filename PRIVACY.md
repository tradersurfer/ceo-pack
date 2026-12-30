# Privacy — deliberately excluded from the public CEO Pack

This build was made for a public Hermes plugin catalog submission. The following were NOT copied into `ceo-pack/`, even though they exist on the author's local machine or in private Drive folders:

- Any private business information, data, or client data
- Business prices, offers, or service lists from any private site source
- Business locations, segments, or client lists
- Personal names, personal portraits, or personal animations from any local pack
- Any `.env` file, credential, API key, token, or login
- Any log, screenshot, or file from a private Hermes profile or local cache
- Any connected-account data (books, Drive, email, or similar)
- The full original web app (app, CLI, desktop, website, tests) — only generic engine concepts, department prompts, and docs were adapted, in Python, for Hermes

What IS included, and why it is safe to publish:

- Generic CEO/C-suite role sheets with placeholder owners
- Department prompts that already use `{{AGENT_NAME}}`, `{{BUSINESS_CONTEXT}}`, and `{{PRINCIPAL_NAME}}` placeholders
- Sanitized docs, with company names replaced with `[Your Company]`
- New Python tools with no network access, no file writes, and no credential reads
- A config schema that asks the installer for their own business name and owner name — nothing is pre-filled

Before pushing this to a public repo or catalog PR, run the local privacy check kept outside this folder and review the diff by hand. If a private value ever appears, remove it before committing — a catalog pin is a full commit SHA, and reviewers read exactly that commit.

## Added in 0.3.0

- Tool arguments are scanned for credential-like keys and values. Detected values are never echoed in errors or logs, only their path.
- The test suite and demo use only fictional inputs and obviously fake strings (for example `sb_secret_FAKE123`).

## What the installed plugin stores and touches (corrected in 0.6.2)

Earlier versions of this file said "no network, no file writes, no credential reads". That was true of 0.3.0. It is not true of the current plugin:

- **Files written** in `<hermes home>/plugins/ceo-pack/` (the root Hermes home in "one profile per seat" mode, shared by every profile there): a SQLite task registry (`ceo_pack_tasks.db`), `ceo_pack_org.json`, `ceo_pack_seat_profiles.json`, `ceo_pack_roster.json`, and a random ticket-signing key (`ticket.key`, mode 0600; or wherever `CEO_PACK_TICKET_KEY_FILE` points).
- **Decisions (v0.8):** what was decided, the choice, the options and the reason, with secret-looking text masked, kept in the same registry.
- **Your spreadsheet (v0.8):** only when you type a file after `/ceo-review`, or pick one on the dashboard. It is read once, on your computer, for that one answer. Neither the file, its name nor its numbers go in the registry or a log, and no model is called. The answer itself appears in your chat, so it is as private as that chat is.
- **Safety log (v0.8):** entries older than one year are deleted.
- **Hermes Kanban links (v0.7):** for cards created for CEO Pack tasks, the registry keeps the card id, board, assignee profile and a status word, plus the card's finishing summary (redacted, trimmed) as a history note.
- **What the registry holds, in plain text:** task titles and descriptions, run goals, history notes, and **the owner's chat-bar messages** (the first message of a chat becomes the task title). A task that records an exact action also holds a **redacted preview** of its arguments (secret-looking text masked), so the owner can see what they approve. Gate audit rows hold only SHA-256 hashes of tool arguments, unless the owner turns on `gate_audit_previews`, which adds a redacted preview.
- **Profiles:** when the owner picks "create" for a seat, a new Hermes profile is created through Hermes' own `provision_profile`. Only if the owner ticks "share my API keys" are API keys and the model setting copied into it. OAuth logins are never copied.
- **Reads:** the plugin's own `.git/config` and refs (to show install commands pinned to the same commit), and Hermes config for delegation settings.
- **Network:** the plugin makes no network calls. The dashboard shows a seat avatar only when install config sets it to an inline image (`data:image/png|jpeg|gif|webp;base64,…`, up to 64 KB), so the viewer's browser never contacts a third-party host for it; any other avatar value is stored but shown as initials. Delegation routes (owner-configured) send subagent model traffic to the configured provider or `base_url`.
- **Credential handling:** tool arguments are scanned (including base64, URL-encoded and split values). Task and chat text is stored with secret-looking parts replaced by `[redacted]`. Registry files are owner-only (0600). It is still a pattern denylist, so don't paste secrets into chat. See `docs/SECURITY.md`.
