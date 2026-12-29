# CEO Pack for Claude

CEO Pack gives a business owner an AI C-suite inside Claude. It turns what you need into a plan, gives each job to the right executive seat, checks the work before calling it done, and stops for your OK before anything external, priced, legal, financial or irreversible.

It has three parts: the C-suite method as skills, the eight executive seats as subagents, and the hosted CEO Pack tools for a task board that is saved in your own CEO Pack account.

**Privacy policy:** [CEO Pack for Claude privacy policy](https://github.com/tradersurfer/ceo-pack/blob/main/claude/PRIVACY.md)

## What's inside

Nine skills:

- Get started (onboarding)
- Orchestrate
- Brief
- Route and assign, with eight executive seat sheets
- Approvals
- Verify
- Decision log
- Daily check
- Year-end closeout

Eight seat subagents: CEO, CFO, COO, CTO, CMO, CLO, Chief of Staff and CRO.

The CEO Pack tools, on the hosted CEO Pack server:

- **The task board:** create, assign, start, complete, verify, list and delete tasks, group them into runs, and get an approval link for tasks that need your OK. This is saved in your CEO Pack account.
- **Drafting and checking tools:** briefs, routing, assignments, work plans, decision entries, checklists and result checks. These work out an answer and save nothing.

Before the tools can be used, Claude asks you to sign in to (or create) your CEO Pack account.

## Try it

- "Get me started with CEO Pack. I run a two-person cleaning company."
- "Plan our spring promotion, give each job to the right seat, and tell me what needs my approval."
- "Put a task on my board to renew the business license by March 1, then run my daily check."

## What the plugin runs and connects to

- **Skills and seat subagents:** instructions only. They run inside your Claude conversation. On their own they send nothing to CEO Pack. When the CEO Pack tools are connected, some skills tell Claude to use them, for example to record a task that needs your approval.
- **The CEO Pack tools:** one remote connection to the hosted CEO Pack server, named in the plugin's MCP settings. It receives only what Claude puts into a tool call.
- **Nothing local:** no hooks, commands, scripts, local programs or package installs.

## Your data

- **Without the CEO Pack tools:** CEO Pack receives and stores nothing. Your conversation stays with Claude, under Anthropic's own privacy terms.
- **With the CEO Pack tools:** the server stores your account email, a scrambled version of your password, your task board, your approvals and your sign-in records. If you put a customer's or employee's name in a task, it is saved with that task, so leave out personal details the task doesn't need.
- **Deleting it:** Claude can delete a task from your board when you ask. To delete the whole account, follow the steps in the privacy policy.

The [privacy policy](https://github.com/tradersurfer/ceo-pack/blob/main/claude/PRIVACY.md) lists everything the server stores, how long it is kept and how to delete it.

## The rule that never changes

Nothing external, priced, shipped, legal, financial or irreversible goes ahead without the owner's explicit OK.

## Limits

- Without the CEO Pack tools connected, tasks and decisions live in the conversation and aren't saved across chats.
- With the tools connected, tasks are saved on your board. A decision entry is written up in the chat and isn't saved unless it is put on the board as a task.
- With the tools connected, approvals for external, priced, legal, financial or irreversible work happen on the CEO Pack approval page, signed in to your account.
- CEO Pack doesn't send, publish, pay, file or sign anything by itself.
- CEO Pack doesn't write or ask for fake reviews, ratings or testimonials.
- It isn't a substitute for a licensed accountant, tax professional or attorney.

## If something doesn't work

- **The tools aren't available:** connect CEO Pack in Claude's connector settings and sign in. The skills still work without them.
- **"Too many sign-in attempts":** wait 15 minutes and try again.
- **An approval link says it isn't valid:** links work once and expire after 10 minutes. Ask Claude to assign the task again to get a new one.

## Support

[Open an issue](https://github.com/tradersurfer/ceo-pack/issues) on the project's GitHub repository.
