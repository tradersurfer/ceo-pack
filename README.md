# myCEO Pack

Your AI C-suite inside Hermes. Say what your business needs in plain words — the pack turns it into a plan, gives each job to the right seat, checks the work before calling it done, and stops for your approval before anything big, priced, or hard to undo.

> Formerly CEO Pack. Only the name changed: it still installs as `ceo-pack`, and every command stays the same.

> Created by **tradersurfer93**. Community plugin for [Hermes Agent](https://github.com/NousResearch/hermes-agent) by [Nous Research](https://nousresearch.com). MIT licensed.

<p align="center">
  <img src="./assets/ceo-pack-cover-v080.webp" alt="myCEO Pack cover — an AI C-suite inside Hermes" width="100%" />
</p>

<p align="center">
  <strong>v0.8.0 · Hermes 1.0+ (Olympus) · Dashboard + chat bin + Desktop page · 29 tools</strong>
</p>

<p align="center">
  <a href="./CHANGELOG.md"><img src="https://img.shields.io/badge/version-0.8.0-orange" alt="Version 0.8.0" /></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT license" /></a>
  <a href="https://github.com/NousResearch/hermes-agent"><img src="https://img.shields.io/badge/built%20for-Hermes%20Agent-yellow" alt="Built for Hermes Agent" /></a>
  <a href="https://github.com/tradersurfer/ceo-pack"><img src="https://img.shields.io/badge/tier-community-blue" alt="Community tier" /></a>
</p>

## What it is

myCEO Pack is not a chat wrapper. It is an orchestration layer for Hermes: you talk like a business owner, and it briefs, routes, plans, assigns, calls tools one at a time, verifies, and logs decisions — with Hermes as COO and you as the boss.

- **Session mode** — say `/ceo` once and CEO mode stays on for the whole chat. It reads your words, works out the goal, says it back in one plain sentence, then runs the flow on every business message until you say `/ceo off`. You never type `/ceo` on every message.
- **Every answer is ELI5** — plain words a busy entrepreneur or business owner can follow. No jargon, short sentences, one idea at a time, and always what happens next.
- **The dashboard tab** — click the myCEO Pack tab (`/ceo-pack`, after Kanban) and watch the C-suite work: the org chart, a live activity feed, the task board, and the approval center. Seats active in the last 2 minutes pulse green with a LIVE label. Create, approve, reject, and assign from the UI — the same registry the chat tools use.
- **The chat bar** — a slim bar along the bottom of the page, tied to the seat you click. Talk to any seat while you watch its work; history opens above it. Slash commands like `/ceo on` run as commands. A small **Safety** light says whether that seat's agent has myCEO Pack watching its actions (it flags risky actions, and blocks them only if you turned blocking on). The bar fades when you're not using it.
- **The Desktop page** — the same page as the web dashboard, chat bar included, running natively in Hermes Desktop (sidebar row + `/ceo-pack`). No iframe, no login wall, and it follows your Hermes theme.
- **A persistent task registry** — every task and run lives in a local SQLite registry with UUID ids, an enforced lifecycle (proposed → approved → assigned → running → blocked/completed → verified), dependencies, and execution history. Unknown is shown as unknown — never a zero or an invented timestamp.
- **Delegation you can configure from chat** — each seat runs on a model route or a Hermes profile route (`/ceo delegation`). The plugin never creates agents.
- **Type 1 stops, Type 2 goes** — anything external, priced, irreversible, legal or financial, security, people, regulatory, reputation, or outside your authority stops and asks you first. Reversible, low-cost, bounded work proceeds.
- **Credential-safe** — tool-call envelopes are validated before dispatch: exact tool name, JSON arguments, no credential keys or values (nested included). Unknown tools and credential content are refused, and secret values are never echoed — only their path is named.
- **The seats are roles, not people** — you do not need seven agents. A seat is a job title. If you made a real Hermes profile for a seat, the work goes there. If you did not, the same main agent does the work wearing that seat's hat — it thinks like a CFO for a money job and like a CLO for a legal job. The roster shows which seats are tied to a real profile and which fall back.

The full list of changes per version lives in the [changelog](./CHANGELOG.md).

## What's new in v0.7: your CEO board on Hermes Kanban

**Just talk.** Typed or by voice, plain words reach the right myCEO Pack tool. "Plan our January launch", "who should own the pricing change?", "what's stuck today?", "we decided to raise prices 5%" and "close out Q3" all work with no slash command, and you never have to say "myCEO Pack". Approvals still happen only with `/task-approve` or in the dashboard.

**Departments, not acronyms.** Seats have plain names: myCEO, myFinance, myOps, myTech, myMarketing, myLegal and mySales (Chief of Staff stays). Say "ask finance to check the budget" or "send this to myOps" and it goes to the right seat.

myCEO Pack plans the work; Hermes Kanban (`hermes kanban`, Hermes' multi-agent work board) runs it.

- **`/ceo-board` (tool `ceo_board_start`)**, or just "put this on the board", turns a run's assigned tasks into Hermes Kanban cards: one per seat task, assigned to that seat's Hermes profile (or your main agent in one-agent mode), plus a **CEO brief** card that waits until every seat is done. It calls Hermes' own `kanban_create` through Hermes' public tool registry, so Hermes' handler writes the board; myCEO Pack never opens Hermes' database. `ceo_board_plan` previews the cards without creating them.
- **You read it before it runs (v0.7.2).** A card goes on the board only after you confirmed exactly that card: everything the agent is told, which agent runs it (and when that's a fallback because no agent is linked to the seat), and what it waits for. Confirming a goal covers its cards. For a run built in chat, type `/board-confirm <run_id>`. Confirming hands out the work; it approves no tool call or risky action.
- **Order holds (v0.7.2).** A card waits on Hermes' board until the work it depends on is done. Work behind a task you haven't approved stays off the board. Start the run again to add what failed or had to wait; cards already there are never made twice.
- **Hermes' dispatcher does the running.** Each card runs as its seat's agent, in parallel where the order allows. The brief goes on once every task has a card (or is done or rejected), and starts the moment the last one finishes.
- **myCEO Pack follows along.** When a card starts, finishes or gets stuck, its task moves to running, completed or blocked on the CEO board, with the card's summary in the history. Task cards show a "Kanban · working / needs input / done" chip.
- **The same rules hold.** Only *assigned* tasks go on the board, so a Type 1 task waits for your approval first. A finished card makes a task *completed*, never *verified*: you still verify.
- You need Hermes' kanban tools turned on where you chat (`hermes tools enable kanban --platform <platform>`) and the gateway running (it hosts the dispatcher).

**New in v0.7.1 — goal intake: one goal in, a checked task list out.** Say "turn our Q1 goal into tasks" (or type `/goal`). The head seat drafts the breakdown: one task per job, each with one seat, an optional due date, the order between them, and which ones are Type 1. Nothing exists yet.

- **You check it before it's real.** `/goal-confirm <run_id>` shows the numbered draft with each agent's full instructions and a confirm code; `/goal-confirm <run_id> <code>` creates exactly those tasks. The dashboard's Approvals tab shows the same draft under "Goals waiting for you" with "Confirm exactly these tasks" and "Discard". The agent never sees the code and has no confirm tool.
- **The rules don't change.** Ordinary tasks are assigned to their seat on confirm, ready for `/ceo-board`. Type 1 tasks wait for `/task-approve` as always. `/goal-discard <run_id>` drops a draft.

**New in v0.7.1 — the daily brief: your morning read of the board.** Say "give me the daily brief" or "what's late?", or type `/daily-brief` (no model call, so it answers instantly). It reads the CEO board only and leads with your top 3: anything stuck or late, Type 1 work waiting for your yes, goal drafts waiting for you to confirm, what's due today, and finished work waiting for you to verify. Below that: what shipped today, what's running, what's blocked, and the Type 1 calls you made today.

- The dashboard's Activity tab opens with the same brief under **Today**; tap a line to open the task.
- `ceo_daily_check` now returns the live brief with its checklist, so the agent leads with real counts and never makes up a number. In seat-profile mode a seat's agent sees only its own seat's work.
- "Today" is your computer's date. `/daily-brief 2026-12-01` shows another day.
- To get it every morning, ask your agent to schedule it with Hermes' own scheduled jobs, if they're on where you chat. myCEO Pack never creates a schedule itself.

**New in v0.8.0: a business review, and work that can't go missing.**

- Say "give me the monthly review" or "what's slowing us down?", or type `/ceo-review` (`week`, `month`, `quarter` or a number of days). It counts what got delivered and how much was on time against the period before, where the time went, which seat is carrying too much, and what is about to be late and why. It makes no model call.
- Add the money when you want it: end the command with a spreadsheet, like `/ceo-review month C:\Books\sales.xlsx`. It reads that one .xlsx or .csv for that review, keeps nothing from it, and says which columns it used and which rows it left out. No agent can hand it a file; only you can. Without a file, the review is about work, not sales or cash.
- A Type 1 task that failed can come back to you. Say "ask me again" or type `/task-approve <id>`: the old approval stops counting and it waits for a new one.
- The safety log keeps one year. Older entries go by themselves; approvals, tasks and decisions stay.
- Decisions are kept. "We decided to raise prices 5%" is saved, `/decisions` finds it again, and one that needs you waits for your `/decide <id> yes` or `no`.
- A failed task now leads your daily brief. If an agent crashes on Hermes Kanban, its task says so instead of staying "running".

**New in v0.7.3: blocking, with your passkey.** On the dashboard's Approvals tab you can set up a passkey (Face ID, Touch ID, Windows Hello or a security key). Approvals you make on the dashboard are then signed by your device, which the agent can't do even though it can read every file. The same tab can then turn **blocking** on (it's off by default). While it's on, anything that changes things outside the chat waits until you approve that exact action with your passkey; each approval works once, for 10 minutes, and typing or voice in chat can't approve. Before you turn it on, the page shows what it would have paused in the last 7 days. It needs the strict gate policy: run `hermes config set plugins.entries.ceo-pack.settings.gate_policy strict`, then restart Hermes. Passkeys work at `localhost`, not at 127.0.0.1: in the sign-in link `hermes dashboard` prints, change `127.0.0.1` to `localhost` before you open it. Open the dashboard at `http://localhost:<port>` (not 127.0.0.1) to use passkeys.

- **Purchases say what they are.** The card leads with the store, the items and the total, and shows "not given" for anything the agent's request leaves out.
- **Financial files ask first.** Opening a bank, tax, payroll or bookkeeping file waits for your OK too. It goes by the file or folder name, so keep them in a folder with a clear one.
- **Low-risk actions don't have to ask.** Tick what can run on its own, like making an image, saving a memory or finishing a card, and sign the list once with your passkey.
- **One rule for payments.** With blocking on, only your passkey approves one. With it off, the agent shows you the exact payment and waits for your direct yes in chat.

The safety check also watches its own files now: a call that names the plugin folder, the task board or Hermes' settings is always flagged, and letting a shell or file-writing tool run without asking takes your passkey, not just a line in the settings.

**Get connected now shows versions.** Each seat's pill shows the myCEO Pack version it runs. When a seat is behind, the card shows Hermes' own update command (`--force`, pinned) for you to run.

## What's new in v0.6.0

### Choose how your C-suite runs

On first setup (the org chart, Settings ⚙, or `/ceo setup` in any chat) you pick one of two modes. Nothing is created, installed or changed in other profiles until you pick.

| | **All-in-one** | **One profile per seat** |
|---|---|---|
| Who answers | One agent plays every seat | Each seat is its own Hermes bot |
| New profiles on your machine | None | Only when you pick **create** for a seat; your existing agent profiles are linked first, and a seat nobody picks for stays unlinked |
| Each seat's own memory, model, skills, chats | No (shared) | Yes |
| myCEO Pack installed in | The profile you installed it in | Also each seat's own agent, by you. Press **Get connected** on the org chart: it shows Hermes' own commands for each seat (install at the exact version you run, enable, and turn on slash-command replies), and checks each seat off as it comes online. myCEO Pack never installs itself into another profile or changes its config |
| Where the task board lives | This profile's Hermes home | Your root Hermes home, shared by every seat. This profile's board is copied there once, when you pick this mode |
| Switch later | `/ceo setup seats` | `/ceo setup single` |

In one-profile-per-seat mode every seat, in any profile and on any gateway (CLI, Desktop, Telegram, Discord…), works off the same task board in your root Hermes home. In all-in-one mode (and before you pick) the board stays in the profile myCEO Pack runs in. **`/ceo on` / `/ceo off`** switch every seat that shares the board: off puts myCEO Pack to sleep (its tools refuse, commands say it's off). The approval gate keeps logging either way, and every switch is written to the gate log.

**Keys and logins.** Creating a seat profile copies nothing by default: no API keys, no model, no logins, so give it a model in Hermes before you chat with it. If you tick **share my API keys** when you create it (from your main profile), Hermes copies your API keys and model into it. **Your logins (OAuth) are never copied.** Many providers use single-use refresh tokens, so a copied login would sign your main profile out; the seat reads your main profile's logins in place instead.

When a seat has no clear match, `/ceo setup` asks you which agent to use, or whether to create one and share keys with it. If no answer comes back, the seat stays unlinked and the dashboard's **Give it an agent** button finishes it. You can also name them: `/ceo setup seats CRO=sales-bot CFO=cfo-agent`.

- **Chat bar** — talk to any seat from the bottom of the page while you watch the work; resume recent chats with earlier history paged in. A seat with no agent of its own falls back to the main agent wearing that seat's hat, and the bar says so in plain words. Messages you send create and update tasks on the board.
- **A compact command center** — six live number cards up top (click one to jump to it; anything running, stuck or waiting on you glows), a slim toolbar (CEO on/off, chat, refresh, open a web page, settings), an org chart with reporting lines, and team setup folded behind one **Get connected** button. Desktop runs the exact same page.
- **Org chart on both surfaces** — the chart renders the full recursive tree from the roster, so new departments plug in without another redesign.
- **Task lifecycle you can trust** — a new `ceo_task_complete` tool moves running tasks to completed through the enforced transition table. Completing a task never marks it verified. Only the owner moves a task to verified (`/task-verify <task_id>` or the dashboard), and only on evidence the host observed: the task's recorded action seen succeeding.
- **Duplicate-safe assignment** — re-assigning the same task to the same owner is a no-op. Assigning it to a different owner is a conflict, and nothing is overwritten silently.
- **Cost mode respected** — a model choice that conflicts with the cost mode is rejected with a clear message, never swapped silently.
- **Type 1 gate, warn by default** — approved tasks that name an exact action mint a one-time ticket for that call, and the host's tool calls are classified and logged for review. **Warn mode blocks nothing.** Block mode is off until you turn it on with your passkey, and it hasn't had a live test on a real Hermes setup yet.

## Visual tour

<!-- Screenshots live in assets/readme/ — drop real shots from the Dashboard tab and the Desktop page there (see "Screenshots" in docs/CATALOG_PR_v050.md). -->

| Org chart — live seats | Task board — approve, assign, create |
| --- | --- |
| <img src="./assets/readme/ceo-pack-dashboard-org.png" alt="myCEO Pack dashboard org chart with live seats" width="300" /> | <img src="./assets/readme/ceo-pack-dashboard-board.png" alt="myCEO Pack task board with pending approvals" width="300" /> |

## Requirements

- Hermes Agent 1.0 (Olympus) or later. The dashboard tab needs the web Dashboard; the Desktop page needs the Hermes Desktop app.
- No extra services, no API keys, no paid models. The plugin is stdlib-only — it never calls a model itself and never touches the network. Your Hermes model does the work; the plugin recommends a pick per job.

## Quick start

### 1. Install

From the Hermes catalog (it may lag behind the latest release):

```bash
hermes plugins install ceo-pack --enable
```

Or install a release straight from GitHub. `--ref` takes the full commit shown on the [release](https://github.com/tradersurfer/ceo-pack/releases):

```bash
hermes plugins install https://github.com/tradersurfer/ceo-pack.git --ref <commit> --enable
hermes gateway restart
```

### 2. Turn CEO mode on

In any chat with the default profile (plugins are per-profile — ceo-pack lives in the default profile, not in a named one unless you install it there):

```
/ceo
```

The reply is short: `CEO ON. Use '/ceo off' to turn it off.` Then ask in plain words:

```
how do I set up my business with you?
```

The pack says the goal back in one plain sentence, briefs it, routes each workstream to a seat, assigns one owner and one due date per job, and logs the decision. Or do it in one go: `/ceo how do I set up my business with you?`

### 3. Watch it work

Open the **myCEO Pack** tab in the Dashboard (after Kanban) or the Desktop sidebar. The org chart lights up as seats work, the task board shows each job move, and anything Type 1 waits in the approval center until you approve it.

### 4. Turn it off

```
/ceo off
```

## The flow

**Brief → Route → Assign → Do → Verify → Log**

1. **Brief** — say the goal in one plain sentence. (`ceo_brief`)
2. **Route** — the pack picks the seat for each job: money (CFO), legal (CLO), marketing (CMO), tech (CTO), running the business day to day (COO / Hermes), or the chief of staff. (`ceo_route`)
3. **Assign** — one owner and one due date per job. (`ceo_assign`)
4. **Do the work** — the tool runs, with the risk flags on top, never buried inside. (`ceo_tool_call`)
5. **Verify** — the pack checks a result has the fields a real result needs (`ceo_verify`, a self-reported check), and the owner marks the task verified on host-observed evidence (`/task-verify`).
6. **Log it** — the decision goes in the log. (`ceo_decision_log`)

One tool at a time, check the JSON result before the next step, retry once with corrected arguments then escalate — never retry a write, send, or payment blindly. See [`docs/ORCHESTRATION.md`](docs/ORCHESTRATION.md).

## The seats

CEO, CFO, COO (Hermes), CTO, CMO, CLO, Chief of Staff, CRO. Canonical seats never change; install config can rename a seat for display (e.g. COO to Poseidon) and bind a Hermes profile to it, with a display name, avatar, and SOUL — display-only, logs show `Alias (Canonical)`.

- **Head CEO** — `head_seat` config (default CEO) picks the seat that holds priorities and the decision log. The human owner is still the final Type 1 gate.
- **Capability check** — each seat has a checklist. `ceo_roster` lists what a bound profile is missing; the pack proposes an owner-gated install plan for the gap. Declining leaves a name-only binding, flagged in plan and log.
- **Opt-in business-data reading** — an ephemeral, chat-scoped opt-in naming exact fields, a purpose, and an expiry. Every read is audited, revoke is instant, and a fresh opt-in is required for any future read.

## The dashboard tab

Path `/ceo-pack`, position after Kanban. Four views, one registry behind them:

- **Org chart** — a generic tree from the roster (departments plug in later). Click a seat to see its assignments. A seat active in the last 2 minutes shows a pulsing green dot and a bold **● LIVE** label; seats with no recorded activity show "Last active: unknown", never an invented time.
- **Activity center** — the feed of what moved, newest first, with task history events. Rows that changed since the last poll flash once.
- **Task board** — tasks grouped by status, with a create form (title, seat, run, Type 1 checkbox), seat/status/search filters, and expandable cards. Create, approve, reject, and assign work from here — the same `tasks.py` functions the chat tools call, with the same lifecycle and permission checks. A contended write surfaces as a 503, not a silent failure.
- **Approval center** — pending Type 1 tasks with Approve / Reject, plus history. Decisions logged in chat are kept in the decision log (`/decisions`).

The tab polls every 30 seconds. The API contract is in [`dashboard/API_CONTRACT.md`](dashboard/API_CONTRACT.md).

## The Desktop page

`desktop/plugin.js` is a native Desktop plugin: a sidebar row and a `/ceo-pack` page over `ctx.rest`, with the same four views, the same writes, and the same live pulse. It replaces the earlier iframe embed, which showed the gateway sign-in screen instead of the pack.

Two things to know on Desktop:

- The shell syncs the unified package's desktop file into `desktop-plugins/` **at app start**, not on reload. After pulling an update, fully quit and relaunch the Desktop app — `Cmd+K → Reload desktop plugins` alone will not pick it up.
- "Last active: unknown" on every seat means the gateway is still running an older `plugin_api.py`. Restart the gateway (Dashboard → Restart Gateway, or relaunch the app) and the times appear.

## Delegation

Each seat runs on a model route or a Hermes profile route, configured with `/ceo delegation` in chat or `hermes ceo delegation` in the terminal. Modes: built-in (the main agent, wearing the seat's hat) or unified (the Advanced Delegation provider). Reconciled against the real Advanced Delegation source — see [`docs/DELEGATION_RECONCILIATION.md`](docs/DELEGATION_RECONCILIATION.md). Execution metadata (route, tokens, cost, duration, exit reason) is recorded on the task and shown in the dashboard; cost is never estimated, unknown stays unknown.

## Tools

29 tools. The chat tools:

| Group | Tools |
|---|---|
| Orchestrate | `ceo_orchestrate`, `ceo_brief`, `ceo_route`, `ceo_assign`, `ceo_tool_call`, `ceo_verify`, `ceo_decision_log`, `ceo_choose_model`, `ceo_roster` |
| Closeout & checks | `q4_closeout_checklist`, `ceo_closeout_checklist`, `ceo_daily_check`, `ceo_performance_check`, `ceo_status_check` |
| Tasks & runs | `ceo_task_create`, `ceo_task_status`, `ceo_task_list`, `ceo_task_assign`, `ceo_task_start`, `ceo_task_block`, `ceo_task_ask_again`, `ceo_task_complete`, `ceo_run_create`, `ceo_run_status` |
| Hermes Kanban (v0.7) | `ceo_board_start`, `ceo_board_plan` |
| Goal intake (v0.7) | `ceo_goal_draft` |
| Review & decisions (next release) | `ceo_business_review`, `ceo_decisions` |

Slash commands: `/ceo`, `/q4`, `/orchestrate`, plus `/brief`, `/assign`, `/verify`, `/log`, `/decision`, `/route`, `/models`, `/weekly-pulse`, `/closeout`, `/q1`, `/q2`, `/q3`, `/monthly-closeout`, `/daily-checks`, `/eod-checks`, `/performance-checks`, `/status-check`, `/roster`, `/task-create`, `/task-status`, `/task-list`, `/task-approve`, `/task-assign`, `/task-complete`, `/run-create`, `/run-status`, `/ceo-board`, `/goal`, `/goal-confirm`, `/board-confirm`, `/goal-discard`, `/daily-brief`, `/ceo-review`, `/decisions`, `/decide`, and `/ceo delegation`.

Every slash command is analyze-first: it reads your words and works out the tool's inputs before calling it, asking ONE short question when something required is missing — never a bare pointer. The `ceo-pack-usage` skill ships in the plugin with the whole flow in plain words.

## Model choice — your Hermes model runs, the plugin recommends

The agent runs on whatever model you already selected in Hermes — the plugin never switches it. `ceo_choose_model` recommends the best pick for the job from the list in [`docs/MODELS.md`](docs/MODELS.md):

| Choice | Use for |
|---|---|
| **Nemotron 3 Ultra free** (`nvidia/nemotron-3-ultra-550b-a55b:free`) | CEO default — 550B, 1M context, orchestration |
| **Nemotron 3.5 Lightning free** (`nvidia/nemotron-3.5-lightning:free`) | Fast, narrow worker jobs — never the CEO seat |
| **Ling 3.2 Flash free** (`inclusionai/ling-3.2-flash:free`) | Second free worker — 1M context, tools work |
| Claude Sonnet 5.5 | Paid value, everyday frontier |
| Claude Opus 5.5 | Paid flagship, high stakes only — override, not default |

Free caveat, up front: OpenRouter free is 20 requests/min and 50 requests/day until $10 of credits, then 1,000/day — and a CEO task is many requests, one per tool round-trip. Free lineups turn over fast, so verify the live provider list before a demo. The NVIDIA free host lists prompts as "May train" / logged — do not send client books through the free route. The plugin returns the recommendation and IDs; it does not call a model itself, so it stays stdlib-only and catalog-safe.

Cost mode constrains the choice: the model picks, the cost mode sets the ceiling. `free` buys only the four free models; `paid_value` buys the value model plus the free ones; `paid_flagship` buys everything. Ask for a model your cost mode does not cover — say `paid_flagship` while on `free` — and the plugin refuses with the permitted list named, instead of quietly swapping in a cheaper model. With no model asked for, the cost mode picks its default: free → Nemotron 3 Ultra free, paid_value → Claude Sonnet 5.5, paid_flagship → Claude Opus 5.5.

## Approval gate

Nothing external, priced, or shipped without owner approval for that item. A decision log entry is not approval. Tools flag approval; the owner approves in chat or from the dashboard approval center.

Known limitations, stated plainly: only the owner can approve a Type 1 task — in the dashboard approval center or with the `/task-approve <task_id>` slash command (typed by you, never routed through the model; the model has no approve tool). The registry refuses to assign an unapproved Type 1 task. That is bookkeeping, not execution control: nothing in the plugin stops the agent from using other Hermes tools. A `pre_tool_call` gate exists in warn/observe mode (Stage 1): it logs what it would have blocked but blocks nothing. It reads risk cues across every argument of a host tool call (email bodies, commands, file contents); the cues are plain-language, so code-shaped calls like `pay_invoice.py` or an API path can slip past — those land as `observed` rows (tool, session, argument hash, never the arguments) so you can review the session and decide whether to widen the net. Blocking ships in Stage 2 behind an explicit switch. An agent with raw terminal access to your account can still write the local registry or the dashboard API directly.

## Security model

myCEO Pack is intentionally conservative:

- Stdlib-only. No network calls, no model calls, no file writes outside the local task registry (and, in one-profile-per-seat mode, the seat profiles you ask it to create), no secrets declared. It never writes another profile's config.
- Credential-safe by construction: keys and values are refused at the envelope, nested included, and secret values are never echoed — only their path is named.
- Type 1 decisions stop for the owner; Type 2 proceeds fast. External actions need owner approval.
- Business data is read only under a session-bound opt-in naming exact fields, a purpose, and an expiry — every read audited, revoke instant.
- No business data, client data, prices, locations, personal names, credentials, or logs from any private machine ship in the plugin. You configure your own business on install. See [`PRIVACY.md`](PRIVACY.md) and [`docs/SECURITY.md`](docs/SECURITY.md).

## Troubleshooting

### The myCEO Pack tab is not in the Dashboard

The server's plugin list is cached — restart the gateway (Dashboard → Restart Gateway), then hard-refresh (`Ctrl+Shift+R`). If the tab still does not appear, check `/api/dashboard/plugins` lists `ceo-pack`; it needs the web Dashboard, not the Desktop app alone.

### The myCEO Pack tab is missing in the Desktop app

Fully quit and relaunch the Desktop app — the shell syncs the desktop file at startup, not on reload. If the plugin page shows `duplicate id "ceo-pack"`, delete the hand-copied standalone folder (`%LOCALAPPDATA%\hermes\desktop-plugins\ceo-pack`) so the unified package copy loads, then relaunch.

### Every seat shows "Last active: unknown"

The gateway is running an older `plugin_api.py`. Restart the gateway and the times appear — the live dot only pulses once the roster carries real activity.

### `/ceo` prints a wall of text, or stalls with "Session noted"

You are on a build before v0.5.0-dev `9df6e4f`. Pull the branch and restart the gateway — `/ceo` now replies with a short state message (`CEO ON`) and the flow lives in the `ceo-pack-usage` skill.

### A tool call is refused for a credential

That is the envelope check working: the call carried a key, token, secret, or password (nested counts). Pass a reference — a file path, a record id — never the value.

### The model fell back to another free model mid-task

The free tier was busy or rate-limited (the reply names the fallback). It is a provider limit, not a plugin failure. Retry, or set a paid model with `ceo_choose_model`.

### `ceo_brief` says "No goal provided"

The goal comes from your words. Say what you are trying to achieve in one sentence, or run `/ceo` first and let the pack work the goal out before it briefs.

## Development

```bash
python -m unittest discover -s tests   # 965 tests
python demo/demo_flow.py                # demo, expect rc=0
```

```text
__init__.py          plugin registration, slash commands, /ceo session mode
orchestration.py     router, verifier, orchestration engine
tasks.py             persistent task/run registry (SQLite, WAL)
business_review.py   the business review, counted from the board's history
decision_log.py      saved decisions and the owner's yes or no
schemas.py           tool schemas
models.py            model recommendations (no model calls)
dashboard/           web Dashboard tab: manifest, API, dist/
desktop/             native Desktop plugin (plugin.js)
skills/              bundled skills incl. ceo-pack-usage
docs/                architecture, delegation reconciliation, catalog PR prep
tests/               suite (incl. dashboard, delegation, command tests)
demo/                end-to-end demo flow
```

## Relationship to Hermes Agent

[Hermes Agent](https://github.com/NousResearch/hermes-agent) is an open-source project by Nous Research. myCEO Pack is a community plugin by tradersurfer93 that runs on the Hermes runtime — it adds orchestration, a dashboard tab, and a Desktop page without touching core files or adding model calls.

Useful links:

- Hermes docs: <https://hermes-agent.nousresearch.com/docs>
- Hermes upstream repo: <https://github.com/NousResearch/hermes-agent>
- myCEO Pack catalog entry: `plugin-catalog/ceo-pack.yaml` in the Hermes repo (see [`docs/CATALOG_PR_v050.md`](docs/CATALOG_PR_v050.md) for the v0.5.0 bump)

## Author

Built by **tradersurfer93**. If this pack runs your business, a star on the repo is the thank-you.

## License

MIT. See [`LICENSE`](LICENSE).
