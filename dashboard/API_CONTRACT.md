# CEO Pack Dashboard — API Contract (v0.5.0)

Base: `/api/plugins/ceo-pack/` — mounted by the Hermes dashboard host from
`dashboard/plugin_api.py` (`router`). **Reads are GET; writes are the
POST routes** (below) that call the same `tasks.py` functions the chat
tools call. The host authenticates every `/api/` call, so the dashboard
caller is an authenticated Hermes user (the owner).

## Truth rules (apply to every endpoint)

- Every value is a read of the persistent task registry (`tasks.py`,
  SQLite) or the roster (`orchestration.get_roster_view`, seeded from the
  roster snapshot the agent process writes at registration). Nothing is
  computed from thin air; nothing is invented.
- A task's status is returned exactly as the registry holds it. Assigned
  is not "in progress"; completed is not "verified".
- Timestamps come from the registry (`created_at`, `updated_at`,
  `started_at`, `completed_at`, `approved_at`, history `at`). A missing
  timestamp is `null`; the UI renders "unknown".
- Zero counts are real counts of an empty registry. Responses carry
  `"empty": true` (summary) when the registry holds no tasks, and lists
  are `[]` — never fabricated rows.
- No secrets, no business content: task `result`/`error` payloads and
  free-form `metadata` are stripped from every task object. The API never
  reads customer lists, books, or any business data (there is no opt-in
  tool exposed in v0.5.0).
- Errors are visible, not silent: bad input → 400 with a `detail`
  string; unknown task/run → 404; registry unavailable → 503. No
  traceback is ever returned.
- Live model: the frontend polls every endpoint every 30s; there is no
  push channel (the plugin API is GET-only by design). "Live" therefore
  means "within the last poll". A seat whose `last_activity` is under 2
  minutes old renders a live dot; a task whose status changed, a seat
  whose activity moved, or a feed line that just arrived flashes once
  for 5s after the poll that sees it. The first load never flashes —
  everything is new then.
- `rejected` is a terminal lifecycle status, reachable only from
  `proposed` (owner declines a task from the dashboard). Nothing exits
  `rejected`; `completed_at` is set like the other terminal statuses.

## Write routes (POST) — the dashboard acting for the owner

Each route calls the same `tasks.py` function the matching chat tool
calls, with the same validation the chat handler runs. Responses are the
sanitized task object (same shape as the GET routes — no result/error
payloads, no metadata). Error mapping, everywhere: unknown task → 404;
wrong state / not Type 1 → 409 with a plain `detail` string; bad input →
400; registry locked or unavailable → 503 (retryable). No traceback is
ever returned. A `POST`/`PUT`/`PATCH`/`DELETE` to any other path returns
405 (no such route).

| Route | Backend | Rules |
|---|---|---|
| `POST /tasks` | `tasks.create_task` | Body `{seat, title, run_id?, due_date?, description?, task_key?, owner?, model_route?, approval_required?, risk_flags?, parent_task_id?, metadata?}`. Missing/invalid required text → 400; unknown seat → 400; unknown `run_id` → 400; no `run_id` → a run is opened for the task (goal = title); bad `due_date` → 400. `task_key` is idempotent per run: a repeat returns the existing task. Seat is canonicalized (`cfo` → `CFO`). |
| `POST /tasks/{id}/approve` | `tasks.approve_task` | Task must exist → 404. Must be Type 1 (`approval_required`) → 409. Must be `proposed` → 409. `approved_by` is `"owner"`; the history note records the dashboard origin. Stage 2: optional `passkey: {challenge_id, credential}` (the WebAuthn assertion for `POST /tasks/{id}/approve/passkey`); a bad or reused answer → 409 and nothing is approved. The response adds `passkey_signed`. |
| `POST /tasks/{id}/approve/passkey` | `tasks.begin_passkey_approval` | Stage 2. Body `{origin, confirm, shown}`; `shown` is the `action_preview` the page had on screen, and a different one on the task by now → 409. Same confirm-code check as `/approve` → 409. Task must be a proposed Type 1 task with a recorded action, and a passkey must exist for this origin's host → 409. Returns `{challenge_id, options}` (WebAuthn request options; challenge = SHA-256 of the signed payload). Challenges are single use and expire in 5 minutes. |
| `POST /passkeys/register/begin` | `tasks.begin_passkey_registration` | Stage 2. Body `{origin, label?}`. The origin must be https, or http on localhost (no IP addresses) → 409. Returns `{challenge_id, needs_endorsement, options}` (WebAuthn creation options, ES256, user verification required). |
| `POST /passkeys/register/finish` | `tasks.finish_passkey_registration` | Body `{challenge_id, credential}`. The first passkey → `{status: "enrolled", passkey}`. Later ones → `{status: "needs_endorsement", challenge_id, options}`: an existing passkey must sign off. |
| `POST /passkeys/register/endorse` | `tasks.endorse_passkey_registration` | Body `{challenge_id, credential}` (an assertion by an existing passkey over the new key) → `{status: "enrolled", passkey}`. |
| `POST /passkeys/remove/begin` | `tasks.begin_passkey_removal` | Body `{credential_id, origin}` → `{challenge_id, options}`. |
| `POST /passkeys/remove/finish` | `tasks.finish_passkey_removal` | Body `{challenge_id, credential}` (an assertion by any of the owner's passkeys) → `{status: "removed", id}`. |
| `POST /gate/settings/begin` | `tasks.begin_gate_setting` | Stage 2 part 2. Body `{kind: "allow", value: [tool names], origin}`; any other `kind` → 400. `value` is the full list of shell / file-write tools that may run without a ticket (at most 20; `[]` = none). A bad list, or no passkey for this origin's host → 409. Returns `{challenge_id, options}`. |
| `POST /gate/settings/finish` | `tasks.finish_gate_setting` | Body `{challenge_id, credential}` → `{status: "saved", kind, value, seq}`. A bad or reused answer, or settings that changed meanwhile → 409 and nothing changes. |
| `POST /tasks/{id}/reject` | `tasks.update_task_status(…, "rejected")` | Task must exist → 404. Must be `proposed` → 409. Optional body `{note?}`. History actor `"owner (dashboard)"`. Terminal — nothing exits `rejected`. |
| `POST /tasks/{id}/assign` | `tasks.try_assign_task` | Body `{owner, model_route?}`. Owner is required text → 400 (mirrors the chat tool, which takes any owner text; the UI offers seats). Task must exist → 404. Status must be `approved`/`proposed` → 409; a task already `assigned` to the SAME owner returns 200 unchanged (idempotent re-assign); assigned to a DIFFERENT owner → 409, owner unchanged, no overwrite. History actor `"owner (dashboard)"`. |
| `POST /runs/{id}/confirm` | `tasks.confirm_goal` | Goal intake (v0.7). Body `{confirm}`: the draft's confirm code (from `GET /approvals` → `goal_drafts[].confirm_code`). Unknown run → 404. Not a draft (already confirmed or discarded) → 409. Wrong code (the draft changed, or a typo) → 409. Creates every drafted task and its dependencies in one transaction; ordinary tasks are assigned to their seat's owner, Type 1 tasks stay `proposed` for approval. Returns `{run_id, task_ids, assigned, awaiting_approval}`. History actor `"owner (dashboard)"`. |
| `POST /runs/{id}/discard` | `tasks.discard_goal` | Unknown run → 404. Not a draft → 409. Marks the draft `discarded`; no tasks are created. |
| `POST /runs/{id}/board-confirm` | `kanban_bridge.confirm_cards` | v0.8. Body `{confirm, board?}`: the `confirm_code` from `GET /runs/{id}/board-cards`. The same act as `/board-confirm <run_id> <code>`. Unknown run → 404. Wrong code (a card changed since the page loaded, or a typo) → 409 and nothing is confirmed. Returns `{status, run_id, confirmed}`, where `confirmed` counts the cards including the brief card. It confirms who does the work; it mints no ticket and approves no action. It doesn't start the run: the owner or the agent starts it as before. |
| `POST /decisions/{id}/answer` | `decision_log.answer` | v0.8. Body `{answer: "yes" \| "no"}`; anything else → 400. Unknown decision → 404. Not waiting for an answer (already answered, or never needed one) → 409. Returns the decision. It records the owner's call; it approves no task and mints no ticket. |
| `POST /tasks/{id}/ask-again` | `tasks.ask_again` | v0.8. A failed Type 1 task goes back to `proposed` and waits for approval again; its old approval and ticket are gone. Show it as "Ask me again" on failed Type 1 tasks, then the usual approve screen. Unknown task → 404. Not failed, not Type 1, or Hermes is about to retry it → 409 with a plain reason. Approves nothing. |
| `POST /business-review` | `business_review.add_money` | v0.8. Body `{file_name, content_base64, days?}`: a spreadsheet the owner picked in the browser (.xlsx, .csv, .tsv; up to 10 MB). Returns the same as `GET /business-review` plus `money`. Read in memory, not kept: send it again for another look. A file it can't use → 400 with words to show as they are; too big → 413. |
| `POST /tasks/{id}/complete` | `tasks.complete_task` | Task must exist → 404. Must be `running` → 409 otherwise (proposed/approved/assigned has not started; blocked/failed goes back through running; completed/verified/rejected is already terminal). History actor `"owner (dashboard)"`. Completed is NOT verified — verification is a separate step with no tool yet. |

Concurrency: the agent process and the web-server process both write the
registry now. `_connect` sets `PRAGMA journal_mode=WAL` + a 10s busy
timeout; a still-contended write surfaces as 503, never a hang or a 500.

## Org setup (v0.6.x)

`GET /org` — `{status, mode, ceo_on, mode_labels}` (in `seats` mode also
`seat_profiles` and `install: {powershell, bash, source}`, Hermes' own
commands for the owner to run once); `mode` is `single`,
`seats` or null (not chosen). `POST /org/mode` `{mode}` — records the choice
only (`single` creates/installs nothing). `POST /org/on` `{on: bool}` — the
org-wide CEO switch, same as `/ceo on|off`. 400 on bad input.

`GET /seats/install` — read-only. `{status, profiles, installed: {profile: true|false|null}, commands: {powershell, bash, source}, versions: {profile: "0.6.2"|null}, current_version, outdated: [profile], update_commands: {powershell, bash, ...}|null}`. `versions` is read from the same manifest; `outdated` lists profiles on an older CEO Pack than this copy (unknown versions are left out), and `update_commands` are the same Hermes commands with `--force` for just those profiles. `installed` comes from each seat profile's `plugins/*/plugin.yaml` (through Hermes' public `get_profile_dir`); `null` means Hermes couldn't say. `commands` are Hermes' own commands for the owner to run (install at the pinned commit with `--enable`, then `config set plugins.entries.ceo-pack.allow_gateway_injection true`). CEO Pack never installs itself into another profile or writes its config; there is no install route.

## Seat agents (v0.6.x)

`GET /seats/profiles` — per seat: `{seat, profile, suggested, exists, bound}`.
`POST /seats/{seat}/profile` — one of three bodies:
- `{}` links an agent the owner already has (a profile that clearly is this
  seat by name or description, or the main agent for COO). It never creates
  one: with no match it returns `outcome: needs_choice` and the seat stays
  unbound.
- `{create: true, share_keys: bool}` creates the seat's profile through
  Hermes' own `provision_profile` (seat SOUL.md, no PATH alias) and binds it.
  Nothing is copied unless `share_keys` is exactly `true`, which copies API
  keys and model only (`mirror_credentials`), only from the root profile, and
  never logins (`share_auth=True`, so `auth.json` is never copied). Refused
  when a profile with that name already exists.
- `{profile}` binds that existing profile.

Returns `{status, seat, outcome, profile, ...}`; `outcome` is `created`,
`bound_existing`, `bound_main_agent`, `already_bound`, `bound` or
`needs_choice`. 409 unless the org mode is `seats`. It never installs CEO Pack
into the profile; see `GET /seats/install` for the owner's commands. 400
unknown seat or bad name, 502 when Hermes refused the create (reason in
`detail`).

## Chat turns into the registry (v0.6.0)

`POST /chat/turn` — body `{seat, session_id, text, phase}`; `phase` is
`submit` (owner sent a message; `text` required) or `done` (the agent's
reply finished). The first `submit` for a session opens a task for the seat
(own run, assigned, then running, `task_key` = `chat:<session_id>`); later
turns are history events on it, which is what the Live dot reads. Returns
`{status, task}` (`task` is null for a `done` with no opening message).
400 on an unknown seat, bad phase, empty submit text, or a `session_id`
that is not 1–128 characters of letters, digits and `._:@-` (starting with
a letter or digit). 409 when the session already belongs to another seat:
a chat session stays with the seat it opened with. The chat itself
still uses the host endpoints below; this route only mirrors turns.

`POST /tasks` — `run_id` is optional since v0.6.0; with none, a run is
opened for the task (goal = title).

## Chat bin (web v1) — no new plugin routes

The chat bin is a docked panel beside the tab content on all 4 tabs. It
adds **zero** routes to this API: the dashboard JS calls the host's own
session/chat endpoints directly through the sanctioned SDK — `SDK.fetchJSON`
for `GET /api/sessions`, `GET /api/sessions/{id}/messages`,
`GET /api/chat/workspaces`, and `SDK.buildWsUrl` for `/api/ws` (which
mints a fresh single-use ticket per connect; the bin never hand-rolls a WS
URL and never reads `window.__HERMES_SESSION_TOKEN__`). The one existing
plugin route the bin leans on is `GET /roster` (seat → profile mapping).
The vendored NDJSON JSON-RPC client (`CeoChatWire` in `dashboard/dist/index.js`)
speaks the host's session methods (`session.create` with `source:
'ceo-pack'`, a UUID `idempotency_key`, `close_on_disconnect: false`;
`session.resume`; `prompt.submit`; `session.interrupt`;
`session.events.since` for gap replay) and renders `message.delta`
streams, compact tool rows, and collapsed subagent lines. One active
session per seat + a Recent list of 5; resume renders the latest 50
messages with "Load earlier" paging via REST. The gate indicator in the
panel header reads `session.info`'s tool map at runtime (ceo_* tools
present = Gate on; absent = Gate off in this profile); warn mode is never
described as enforcement. Desktop is web-only in v1: the Desktop page
links out to the web Sessions page (`http://localhost:9119/sessions`,
default gateway port) via `ctx.os.openExternal` — no composer, no second
chat client.

## Endpoints

### `GET /` — health
| | |
|---|---|
| Output | `{"plugin": "ceo-pack", "version": "0.8.0", "status": "ok"}` |
| Source | Static. |

### `GET /summary` — headline counts
| Field | Source |
|---|---|
| `generated_at` | Server time (UTC ISO) at read. |
| `empty` | `true` when the registry holds zero tasks. |
| `tasks_total` | `sum(tasks.get_status_counts().values())`. |
| `tasks_by_status` | `tasks.get_status_counts()` — `{status: count}`. |
| `total_runs` | `tasks.get_run_count()`. |
| `pending_approvals` | `len(tasks.get_pending_approvals())`. |
| `running` | `len(tasks.get_running_tasks())`. |
| `stuck` | `len(tasks.get_stuck_tasks())`: blocked with no retries left, or failed with nothing about to retry it (v0.8; before, a failed task was missing here). |
| `blocked_or_failed` | v0.8. Every task in `blocked` or `failed`, for a "Blocked / failed" card. |
| `verified` | v0.8. Tasks the owner verified. |
| `decisions_waiting` | v0.8. Logged decisions waiting for the owner's yes or no. |

### `GET /roster` — org chart data
| Field | Source |
|---|---|
| `head_seat` | `orchestration.get_roster_view()["head_seat"]`. |
| `seats[]` | One node per seat from `get_roster_view()["seats"]`. |
| `org` | Tree built from the seats: root = head seat, `children` = the other seats (plugin accountability model — see note). `departments: []` (none exist yet). |
| `departments` | `[]` — reserved for future departments. |
| `snapshot_loaded` | `true` when a roster snapshot file existed and applied; `false` on a fresh install (default roster shown). |
| `display_text_is_untrusted` | Always `true` — names/avatars/soul are owner-typed display text. |
| `note` | Explains the accountability model + that departments plug in later. |

Seat node fields: `kind` (`"seat"`), `seat` (canonical), `display_name`,
`display` (`"Alias (Canonical)"` or canonical), `avatar_url` (the
configured avatar **only** when it is an inline
`data:image/(png|jpeg|gif|webp);base64,…` image of at most 64 KB, else
`null`; remote URLs are never passed to the browser),
`initials` (derived from the display name), `soul` (owner-typed text or
`null`), `profile` (bound Hermes profile or `null`), `bound`, `binding`
(`"full"` / `"name-only"` / `"reference"`), `capabilities`,
`provided`, `missing`, `last_activity` (ISO timestamp of the seat's
latest registry activity — newest of the seat's task `updated_at` values
and history events on its tasks — or `null` when the seat has no recorded
activity; the UI shows "unknown"), `children: []`, `members: []`
(reserved for departments / subordinate agents).

### `GET /tasks` — task board list
Query params: `status`, `seat`, `run_id` (text filters), `limit`
(integer 0–200, default 50). Non-text filters or an out-of-range limit
→ 400.

| Field | Source |
|---|---|
| `tasks[]` | `tasks.list_tasks(...)`, newest first, sanitized (see truth rules). |
| `count` | `len(tasks)`. |
| `filters` | Echo of the applied filters. |

Each listed task also carries `kanban`: `{card, board, assignee, status, updated_at}` for the Hermes Kanban card it runs as (v0.7; `status` is `created | running | blocked | done`), or `null`. `GET /tasks/{task_id}` carries it too, and `GET /runs/{run_id}` adds `kanban_brief` for the run's brief card.

Task object fields: `task_id` (= `id`), `run_id`, `task_key`, `seat`,
`title`, `description`, `status`, `priority`, `owner`, `model_route`,
`due_date`, `overdue` (derived at read time, never stored: non-terminal
and due before today), `created_at`, `updated_at`, `started_at`, `completed_at`,
`approved_at`, `approved_by`, `approval_required`, `risk_flags`,
`retry_count`, `max_retries`, `parent_task_id`, `execution` (see below).

`execution` — the validated delegated-execution record for the task's
delegate run (Phase 3), or `null` when nothing was recorded. Source:
`tasks.get_execution` / `tasks.execution_from_metadata`; the raw
`metadata` column stays stripped. Fields are exactly what the Hermes
host reports on a delegate result entry — nothing is estimated or
invented:

| Field | Meaning |
|---|---|
| `route` | Ran-on route: `backend`, `label`, `provider`, `model`, `reasoning_effort`, `service_tier`, `fallback_activated`, `refused`. `refused: true` means the host refused the task. Compare with `model_route`, the *requested* route. |
| `tokens.input` / `tokens.output` | Host-reported token counts; absent when the host did not supply them. |
| `cost_usd` | Host-reported cost; absent when unknown. Never estimated. |
| `cost_status` | `"unknown"` when the host could not compute a cost; otherwise the host's status value. |
| `api_calls` / `duration_seconds` | Host-reported call count and run duration. |
| `exit_reason` / `failure_reason` / `status` | Host-reported outcome strings. |
| `recorded_at` | When the record was written to the registry. |

### `GET /tasks/{task_id}` — task detail
404 when the id is unknown. Returns the sanitized task object plus:
`history[]` (`tasks.get_task_history` — `from_status`, `to_status`,
`actor`, `note`, `at`), `dependencies[]`, `dependents[]`,
`dependencies_met` (`tasks.are_dependencies_met`).

### `GET /runs` — orchestration runs
Query param: `limit` (integer 0–100, default 20). Returns recent runs
with per-run `task_count` and `status_counts` (computed from
`tasks.get_tasks_by_run`). v0.8 adds `run_status`, `percent_done` and
`completed_at`, worked out from the run's tasks: `planned`, `running`,
`blocked`, `completed` (every task completed or verified, rejected ones left out),
`closed` (all rejected), `draft`, `discarded`. The stored `status` column
stays as it was; show `run_status`.

### `GET /runs/{run_id}` — run detail
404 when the id is unknown. Run row plus its tasks (sanitized),
`status_counts`, and the same `run_status`, `percent_done` and
`completed_at` as the list.

### `GET /runs/{run_id}/board-cards` — what would go on Hermes Kanban (v0.8)
Query param: `board` (optional). Unknown run → 404. The cards that wait for
the owner's OK, for a "read it, then confirm" screen:

| Field | Meaning |
|---|---|
| `cards[]` | Each unconfirmed card: `title`, `seat`, `runs_as`, `runs_as_fallback`, `runs_as_note`, `comes_after`, `not_yet` (why it can't go on yet), and `worker_instructions`. |
| `brief_card` | The run's CEO brief card, with its own `worker_instructions`; it is confirmed too. Show it. |
| `every_card_ends_with` | The lines every card ends with. `worker_instructions`, a blank line, then this is the card's whole body: **show all of it, never cut**. |
| `confirm_code` | Send it back to `POST /runs/{id}/board-confirm`. It covers everything above. |

### `GET /business-review` — how the work is going (v0.8)
Query param: `days` (1 to 366, default 30); anything else → 400. Read-only,
built by `business_review.review`, the same data as `/ceo-review` and
`ceo_business_review`. No model call.

| Field | Meaning |
|---|---|
| `empty`, `days`, `from`, `to` | `empty` is `true` when there is no planned work to review. |
| `findings[]` | `{kind, text, task_ids[]}`, most urgent first. Plain sentences, ready to show. |
| `now_period`, `before` | `delivered`, `with_due_date`, `on_time`, `on_time_percent`, `typical_days`, `few` for the period and the same length before it. |
| `compare` | `false` when the board is too young to compare: hide the "before" numbers. |
| `where_time_went[]` | Days per stage (waiting to be started, working, blocked, …) and the share of the total. |
| `seats[]` | Per seat: `seat_label`, `open`, `late`, `delivered`, `on_time`, `with_due_date`, `typical_days`, `failures`, `blocked_days`, `few`. |
| `at_risk[]` | Open work that is late or likely to slip, worst first, each with `why`. |
| `goals[]` | Per run: done of total, status, days since it last moved. |
| `owner`, `stuck[]`, `decisions`, `spend` | What waits for the owner and how long answers take; stuck work; the decision log; cost Hermes reported (`tasks_with_unknown_cost` counts the rest, never estimated). |
| `text` | The same review in plain words. |

When `few` is `true` a percentage would rest on a handful of tasks: show the
counts, not the percent. The review is about work on the CEO board. It holds
no sales, cash or customer figures.

`money`, only in the `POST` answer: `file`, `sheet`, `how` (how the columns
were read), `sides` (`both`, `in`, `out`, or `unknown` when money in can't be
told from money out: then show `now_period.in` as one total), `currency`,
`from`, `to`, `covers`, `now_period` and `before` (`in`, `out`, `left`, `rows`,
`top_in[]`, `top_out[]`), `compare`, `balance`, `left_out` (`no_date`,
`no_amount`, `later`). Always show `how` and `left_out`, so the owner can judge
the numbers. `text` has it all in plain words.

### `GET /decisions` — the decision log (v0.8)
Query params: `state` (`recorded` | `awaiting_owner` | `confirmed` |
`declined`), `search`, `limit` (1 to 200, default 50). Returns `decisions[]`
(`decision_id`, `seat`, `run_id`, `decision`, `chosen`, `options`, `reason`,
`why_owner`, `state`, `review_on`, `review_due`, `created_at`, `answered_at`),
`count`, and `waiting`: how many wait for the owner. Text is stored redacted.

### `GET /activity` — live activity center
| Field | Source |
|---|---|
| `status_counts` | `tasks.get_status_counts()`. |
| `running[]` | `tasks.get_running_tasks()` (sanitized). |
| `stuck[]` | `tasks.get_stuck_tasks()` (sanitized). |
| `recent_history[]` | `tasks.get_recent_history(50)` — history events with task title + seat. |

### `GET /brief/daily` — the owner's daily brief (v0.7)
Query param: `date` (optional, `YYYY-MM-DD`; default today on this machine). A bad date → 400. Read-only; built by `tasks.daily_brief`, the same data as `/daily-brief` and `ceo_daily_check`.

| Field | Source |
|---|---|
| `date`, `generated_at`, `source` | The day read, when, and `"registry"`. |
| `counts` | `shipped`, `running`, `stuck`, `blocked`, `overdue`, `due_today`, `waiting_approval`, `goal_drafts`, `to_verify`, `decided`. Full counts, even when a list is cut. |
| `top3[]` | Up to 3 `{kind, task_id, seat, seat_label, text}`, most urgent first: `stuck`, `overdue`, `approval`, `goal_draft`, `due_today`, `blocked`, `verify`, `quiet`. |
| `quiet[]` | v0.8. Work that sits still though nothing holds it: running with no change for a day, or assigned and not started for 3 days. Each has `idle_days`. `counts.quiet`. |
| `decisions_waiting[]`, `decisions_to_revisit[]` | v0.8. Logged decisions waiting for the owner's yes or no; decisions whose `review_on` date has come. Both are in `counts`. |
| `is_today`, `open_work_as_of` | v0.8. For a past date, what shipped and what was decided are that day's; everything still open is as of `open_work_as_of`. Say so on the page. |
| `shipped[]` | Tasks that moved to completed or verified on that day (`shipped_as`). |
| `running[]`, `stuck[]`, `blocked[]` | Running now; stuck is the same rule as `/activity` (`tasks.get_stuck_tasks`); blocked is blocked with retries left. |
| `overdue[]`, `due_today[]` | Open tasks due before / on that day (same overdue rule as the task board). |
| `waiting_approval[]`, `to_verify[]` | Type 1 tasks still `proposed`; `completed` tasks not yet verified. |
| `goal_drafts[]` | Goal drafts waiting for the owner to confirm: `{run_id, goal, head_seat, items}` (`items` is a count). Owner view only. A top-3 entry for a draft has `kind: "goal_draft"`, `task_id: null` and `run_id`. |
| `decided[]` | The owner's approve / reject calls on Type 1 tasks that day. |
| `text` | The same brief in plain words (`tasks.render_daily_brief`). |

Each list holds at most 25 entries `{task_id, title, seat, seat_label, status, due_date, run_id, approval_required}`; `seat_label` is the roster name ("myFinance (CFO)", or the owner's alias). Titles are stored redacted, so the brief can't show a secret the board didn't keep. History times are UTC and are counted on this machine's local day.

### `GET /approvals` — approval center
| Field | Source |
|---|---|
| `pending[]` / `pending_count` | `tasks.get_pending_approvals()` (Type 1 tasks in `proposed`). |
| `history[]` | `tasks.get_approval_history(50)` — history events where a task moved to `approved` or `rejected` (`to_status`, actor, timestamp). |
| `pending[].action_summary` | `action_kinds.summary()` of the redacted preview: `{kind: "purchase" \| "payment" \| "financial_data", title, rows: [[label, value]], warn}`, or `null`. Every task row has it. A detail the call doesn't give is `"not given"`. |
| `goal_drafts[]` / `goal_draft_count` | `tasks.get_goal_drafts()` (v0.7 goal intake). Each draft: `run_id`, `goal`, `head_seat`, `created_at`, `items[]` (`item`, `seat`, `title`, `description`, `due_date`, `depends_on`, `approval_required`, `runs_as`, `runs_as_fallback`, `runs_as_note`, `worker_instructions`; text stored redacted), `every_card_ends_with`, `brief_card` (`title`, `worker_instructions`, `runs_as`, `runs_as_fallback`, `runs_as_note`), `assignment_only` and `confirm_code`. `worker_instructions` + a blank line + `every_card_ends_with` is exactly the Kanban card's body; show all of it. The code covers all of this, so relinking a seat changes it (v0.7.2). Confirm with `POST /runs/{id}/confirm`. |
| `board_confirms[]` / `board_confirm_count` | v0.8. Runs somebody asked to put on Hermes Kanban that wait for the owner to read and confirm their cards. Open one with `GET /runs/{id}/board-cards`. |
| `decisions_note` | Plain words: this list is approvals and rejections; decisions logged in chat are in `GET /decisions`. |

Pending tasks carry `action_tool` / `action_args_hash` when the task
names the exact action it will execute (hash only, never argument
values). The approve route accepts optional `tool_name` + `arguments`
in the body and returns `token_minted` / `token_id` for the ticket it
minted (Stage 1 gate, warn mode — see `GET /gate-decisions`).

### `GET /passkeys` — the owner's approval passkeys (Stage 2)

| Field | Meaning |
|---|---|
| `passkeys[]` | `{id, label, site, created_at, last_used_at}` for each trusted, active passkey. No key material. |
| `count` | Number of trusted passkeys. |
| `untrusted_count` | Passkey rows not on the trust chain (added without an existing passkey's sign-off). They are ignored; the page warns about them. |

### `GET /gate/settings` — safety settings the owner signed (Stage 2 part 2)

| Field | Meaning |
|---|---|
| `policy` | `narrow` or `strict`, from the agent's install config (display only). |
| `signed_mode` | `null`, `warn` or `block`: the last mode signed with a passkey. |
| `blocking` | `true` while block mode is on. |
| `blockers[]` | Plain sentences: what stops block mode from being switched on. Empty while it's on. |
| `seat_agents[]` | Linked seat profiles, for the reminder to restart them. |
| `signed_allow[]` | Every tool the owner signed to run without a ticket: low-risk ones and shell / file-write ones. Signing replaces the whole list. |
| `signed_risky[]` | The shell / file-write tools in `signed_allow`. |
| `low_risk[]` | `{tools[], label, note, on}`: what the low-risk list offers. Hermes' own low-risk tools, connector lookups paused in the last 7 days, and what's already signed. |
| `risky_tools[]` | `{tool, signed}` for each such tool in the install config's `gate_allow_tools`. |
| `invalid_count` | Rows with no valid passkey signature. They are ignored; the page warns about them. |

`POST /gate/settings/begin` takes `{kind: "mode" | "allow", value, origin}` and `POST /gate/settings/finish`
takes `{kind, challenge_id, credential}`. Switching to `block` is refused (409) while there are blockers, and so is an `allow` list with a tool that is neither low-risk nor a shell / file-write tool.
While blocking is on, `POST /tasks/{id}/approve` refuses (409) an exact action without a `passkey`.

### `GET /gate/dry-run` — what blocking would have paused
`{days: 7, total, tools: [{tool, count, last_at}]}` from the last 7 days of `would_block` rows, most first.
CEO Pack's own tools are left out, because block mode never pauses them.

### `GET /gate-decisions` — Type 1 gate audit log
Query param: `limit` (integer 0–100, default 50). Returns the newest
`gate_audit` rows first: `at`, `decision` (`would_allow` | `would_block` |
`allowed` | `blocked` | `token_minted` | `token_revoked` | `hook_error` |
`gate_setting` | `gate_mode_refused` | `gate_mode_mismatch` |
`settings_rolled_back`), `tool_name`,
`args_hash` (SHA-256 of the canonical arguments — never the values),
`task_id`, `token_id`, `approved_by`, `actor`, `session_id`, `reason`
(`token_match` | `no_token` | `token_expired` | `token_used` |
`token_revoked` | `modified_arguments` | `registry_unavailable` |
`hook_error` | `uncertain_classification` | `strict_policy` | `financial_record` | `money` |
`protected_path` | `passkey_required` | `allow_list_unsigned` | `settings_unverifiable` | `preview_mismatch`), `mode` (`"warn"` or `"block"`).
Warn mode is NOT enforcement: `would_block` means block mode would have
stopped the call; nothing was actually blocked and no ticket was consumed.
`allowed` and `blocked` rows come from block mode and did happen.

## Known limitations

- **Roster snapshot freshness:** the snapshot is written when the plugin
  registers (install/enable/reload). A config change applies to the
  dashboard on the next plugin load, not instantly.
- **Profile avatars:** the dashboard shows a seat's configured avatar
  only when it is an inline `data:image/…;base64` image (so viewing the
  dashboard never makes the browser contact another host); otherwise
  initials. Hermes profile
  assets (`profile_dir/assets/avatar.png`) are host-internal and not
  reachable from the plugin API — resolving them is a host question, not
  something to fake.
- **Decision log:** saved since v0.8 (`GET /decisions`). A decision is a
  record: its yes or no approves no task.
- **Completed is not verified:** `ceo_task_complete` / `POST
  /tasks/{id}/complete` moves a running task to `completed` only. There
  is no verify tool yet — the `completed -> verified` step has no caller,
  so a task stays `completed` until one exists.
- **Profiles share one registry:** the task DB path is not
  profile-aware (pre-existing v0.5.0 behavior) — the dashboard shows the
  same registry the tools write, across profiles.
