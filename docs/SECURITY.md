# CEO Pack security model

This document describes what CEO Pack (the Hermes plugin in this repository) enforces, what it only observes, and what it does not protect against yet. It replaces an earlier file that described a different project.

## Trust boundaries

| Party | Trusted for | Not trusted for |
|---|---|---|
| **Owner** (the human) | Approving Type 1 work, switching CEO Pack on/off, picking the org mode | — |
| **Agent / model** (every seat) | Planning, routing, recording tasks | Approving its own Type 1 work, reporting its own work as verified, choosing who the history says acted |
| **Dashboard process** (Hermes web server) | Owner actions, *if* the host authenticates `/api/plugins/ceo-pack/*` | — |
| **Other profiles** on the same machine | Nothing beyond their own seat, in "one profile per seat" mode | Reading or using other seats' tasks or tickets |

## What is enforced today

- **Lifecycle transitions** (`tasks.py`): only legal moves (`proposed → approved → assigned → running → blocked/completed/failed`, `completed → verified`). Every read-decide-write runs in one `BEGIN IMMEDIATE` transaction as a compare-and-set, so concurrent writers cannot double-assign a task or record two terminal states.
- **Type 1 tasks cannot be assigned before approval** by the chat tools or the dashboard.
- **No model-callable approval or confirm tool.** Calls to any `ceo_*` tool name containing `approve` or `confirm` are blocked in `pre_tool_call`.
- **A goal draft becomes tasks only with the owner's code** (v0.7 goal intake). `ceo_goal_draft` stores the breakdown as a `draft` run (text redacted) and creates no tasks; `ceo_task_create` refuses a draft or discarded run. The confirm code is a hash of the goal, the exact stored breakdown and every card it becomes (full worker instructions, the profile it runs as, its order), shown with all of that only to the owner (`/goal-confirm <run_id>`, the dashboard Approvals tab) and never returned to the model. `/goal-confirm <run_id> <code>` and `POST /runs/{id}/confirm` create every task in one transaction; a changed draft or a wrong code creates nothing. Type 1 items stay `proposed` and still need `/task-approve`. In seat-profile mode only the head seat's profile can draft.
- **The owner approves what they can read** (#16). A task that records an exact action stores a redacted rendering of it (keys sorted; secret-looking keys and substrings shown as `[redacted]`; long strings shown head + tail with a `truncated` warning). `/task-approve <id>` shows it and a confirm code, and approves only with `/task-approve <id> <code>`. The dashboard card shows the same thing and sends the code. A recorded action can't be swapped for another one at approval.
- **A recorded action forces approval.** A task that records an exact action (`tool_name` + `arguments`) is Type 1 whenever that action's arguments carry risk cues or the tool can change something.
- **Tickets end with their task.** One-time tickets are revoked when the task is rejected, fails, completes or is verified, and only match while the task is approved, assigned or running.
- **Tickets are single use and session-bound** (#19). The first matched call binds the ticket to its host session. Stage 1 reports a second use as `would_block token_used` and a use from another session as `would_block token_session_mismatch`, without blocking or spending anything. `tasks.consume_token` is the Stage 2 step: one compare-and-set that spends a live, unexpired ticket exactly once, from its bound session, while its task is executable.
- **Tickets are signed** (#14, partial). Each ticket carries an HMAC-SHA256 over its task, tool, argument hash, approver, times and surface, keyed by a 32-byte owner-only `ticket.key`. A row written straight into SQLite, or a signed row edited afterwards (other action, other task, longer expiry), never matches or spends: the gate reports `token_unsigned`, `token_forged`, or `token_unverifiable` when the key is missing. By default the key sits next to the registry, so this only stops an agent that can write the database but not read the key. Set `CEO_PACK_TICKET_KEY_FILE` (for the gateway and dashboard processes) to a path the agent's shell and file tools can't read for it to hold up. Tickets minted before 0.6.2 are unsigned and stop authorizing; approve again.
- **Credential pattern scan** on tool arguments: keys and values, nested, JSON-in-strings, base64-wrapped and URL-encoded values, keys split across sibling fields, short key names (`pass`, `pin`, `otp`, `cvv`, `iban`, …) and generated-looking 32+ character tokens. Errors name the path, never the value. This is a denylist, not a guarantee (see below).
- **Free text is stored redacted.** Task titles, descriptions, run goals and history notes pass through one redaction step in the registry, whatever the write path (chat tools, chat bar, dashboard). Secret-looking substrings are stored as `[redacted]`, and text without one is stored exactly as typed. Registry files are mode 0600 on POSIX.
- **Hermes Kanban cards (v0.7) follow the same lifecycle.** A card is linked only from a `kanban_create` call the host reported with a `ceo-pack:` key, and only Hermes' kanban lifecycle hooks move the linked task. Moves go through the legal transitions only, so a task that was never assigned (an unapproved Type 1 task) does not move. A finished card makes the task *completed*; the card's summary is the worker's own words (redacted, trimmed) and is never evidence for *verified*. The links live in the same registry file, so known limit 4 applies to them too.
- **Only cards the owner confirmed go on the board** (v0.7.2). `ceo_board_start` creates a card only when its title, full worker instructions, profile and prerequisites hash to what the owner confirmed with `/goal-confirm`, the dashboard, or `/board-confirm <run_id> <code>` for runs built in chat. Anything added or changed since comes back in `needs_confirmation`. The `board_confirmations` table holds the hashes; only owner surfaces write it. A model with Hermes' own `kanban_create` can still make its own cards outside CEO Pack, so this is about what the owner sees, not a sandbox.
- **Order is enforced by Hermes** (v0.7.2). A task's unfinished prerequisites are its card's `parents`, read back after creation and added with `kanban_link` when Hermes returned an existing card. If a prerequisite has no card yet (unapproved, unconfirmed, refused), the tasks behind it stay off the board. A card's text names the tasks it comes after, including another seat's.
- **Confirming an assignment authorizes nothing** (v0.7.2). It mints no ticket, sets no approval and doesn't change what the gate decides. Every card, `/goal-confirm`, `/board-confirm` and the dashboard say so.
- **Verified needs observed evidence** (#21). `post_tool_call` stores a status word (never values) when a call is exactly a task's recorded action. Only the owner moves `completed → verified` (`/task-verify`, dashboard `POST /tasks/{id}/verify`): observed success verifies; observed error/blocked or no observation refuses; an unreadable outcome is recorded as `observed_unreadable`; a task with no recorded action is `owner_attested`. `ceo_verify` / `ceo_status_check` label their verdicts `self_reported`, and a bare `success` from a tool with no known fields is `unverifiable`, never `verified`.
- **Profile delegation is bound to a task** (#26). A seat with a `profile_route` runs subagents with that profile's keys, connectors and memory, so `route_task` refuses unless `task_id` names a task owned by that seat and in `assigned` or `running` (an unapproved Type 1 task never gets there). Profile names are validated. Every routing decision writes a `delegation` row to the gate log. Model-only routes are not bound to a task.
- **Seat install commands** (#27) are pinned to this commit (or to the release tag `v<version>` without `.git`), built only from a vetted URL, and don't change any config. Letting `/ceo` commands reply in chat (`allow_gateway_injection`) is a separate, explained, opt-in line.
- **Seat profiles are isolated** (#29). In "one profile per seat" mode, a seat profile's task tools (`ceo_task_status`, `ceo_task_list`, `ceo_task_complete`, `ceo_task_assign`, `ceo_run_status`, and the live brief in `ceo_daily_check`), its gate ticket matching, its observation evidence and its profile delegation cover only tasks of the seat(s) bound to that profile. Another seat's task reads as not found, and another seat's ticket never matches. The head seat's profile sees everything. A profile bound to no seat, or an unreadable seat map, sees nothing. Owner surfaces (dashboard, owner-typed slash commands) are not scoped. Single-profile mode is unchanged.
- **History actors.** Model-driven calls are recorded as `agent` / `agent (for X)`. The `owner …` actor is written only by `/task-approve` and the dashboard routes.

## What is only observed (Stage 1, warn mode)

The Type 1 gate (`gate.py`) **never blocks** in Stage 1. It writes what it would have done to `gate_audit` (argument hashes only):

- `would_allow`: a live ticket matches the exact call;
- `would_block`: Type 1, no usable ticket (`no_token`, `token_used`, `token_session_mismatch`, `token_expired`, `token_revoked`, `token_unsigned`, `token_forged`, `token_unverifiable`, `modified_arguments`, `uncertain_classification`, `strict_policy`, `registry_unavailable`);
- `org_on` / `org_off`: every flip of the org switch, with the surface that made it (`owner (/ceo)`, `owner (dashboard)`, …). The switch sleeps CEO Pack's features but never the gate.
- `observed`: an unflagged call to an effect-capable tool (shell, files, code, browser, cron, `delegate_task`, `skill_manage`, `memory`, `browser_vault`, `manage_connections`, paid generators) or to any connector / unknown tool.

**Gate policy** (`gate_policy` in install config):

- `narrow` (default): host tools are Type 1 only when their arguments carry risk cues.
- `strict`: default-deny. Every effect-capable core tool and every connector / MCP / unknown tool is Type 1 (`would_block`, reason `strict_policy`) unless its exact name is in `gate_allow_tools`. Read-only core tools and CEO Pack's own tools are unaffected; a risk cue still makes an allow-listed tool Type 1. Expect a lot of `would_block` rows in Stage 1 — that is the review data for Stage 2.

**Stage 2 decision (#15).** When the gate moves from warn to block, it blocks only under `gate_policy: strict`. `narrow` stays the default and stays warn-only, because its wording-based net misses real Type 1 calls and a block there would give false confidence. Owners who want enforcement choose `strict` and allow-list the tools they trust.

The scan reads every argument string and key within a budget. A payload past the budget is `uncertain_classification` and counts as Type 1.

## Known limits — read before relying on the gate

These are tracked as GitHub issues and **must be resolved before the gate moves from warn to block** (#15 is settled by the Stage 2 decision above; it stays listed so no one mistakes `narrow` for protection):

1. **Approvals are only partly bound to the owner** (#14). Tickets are now signed, but the key is readable by whatever can read the registry unless the owner moves it (`CEO_PACK_TICKET_KEY_FILE`), and slash-command approvals run in the agent's own process, so they need the key there too. Ticket *state* (used / revoked / bound session) is not signed: an agent that can write the database can reset a spent ticket to live and replay it within its expiry. An agent can also call the dashboard API from localhost if the host allows it. Full binding needs host support (an approval channel the agent can't reach).
2. **`narrow` is advisory only** (#15, settled). Under the default `narrow` policy, Type 1 detection for host tools is wording-based: `rm -rf`, a Stripe API `curl`, or a connector call whose arguments are just IDs and amounts are Type 2 there. That is why Stage 2 blocks only under `gate_policy: strict` (default-deny, capability-based, owner allow-list) and never under `narrow`. Treat `narrow` audit rows as hints, not as a safety net.
3. **Previews are redacted, not complete.** A secret the masks miss shows in the preview, and a very long payload is shown head and tail only (flagged `truncated`). Tasks recorded before 0.6.2 have no preview; reject them and ask for a new one.
4. **Observations live in the same registry file** (#21, #14). Verification now rests on host-observed results, but an agent that can write the SQLite file can forge an observation row, the same as a ticket.
5. **The org on/off switch lives in a file the agent can write** (#22). Fixed in part: it no longer turns off gate observation and every flip is audited, but a direct file write is not audited.
6. **Seat isolation is enforced in CEO Pack's code, not by the OS** (#29). Every seat profile still shares one registry file under the root Hermes home. A seat agent with shell or file tools can read or write that file directly, bypassing the isolation, the same as limit 1. Isolation also relies on the seat map (`ceo_pack_seat_profiles.json`), which lives in the same folder.
7. **The credential scan is still a denylist** (#24). A bare 40-character hex token can't be told apart from a git commit id, so it isn't flagged, and neither is a secret in a format no pattern knows. Don't paste secrets into chat.

## Files CEO Pack writes

Task rows hold the redacted action preview (0.6.2). Gate log rows hold an argument hash and, only when the owner turns on `gate_audit_previews`, a redacted preview. All under `<hermes home>/plugins/ceo-pack/` (the root home in "one profile per seat" mode): `ceo_pack_tasks.db` (SQLite, WAL), `ticket.key` (0600, or at `CEO_PACK_TICKET_KEY_FILE`), `ceo_pack_org.json`, `ceo_pack_seat_profiles.json`, `ceo_pack_roster.json`. When the owner picks "create" for a seat, Hermes' own `provision_profile` creates a profile (SOUL.md) and, only if the owner opts in, copies API keys and model settings (never OAuth logins).

## Reporting a vulnerability

Open a GitHub issue. Do not paste real credentials or customer data. If the report itself would expose a live secret, open an issue that asks for a private channel instead.
