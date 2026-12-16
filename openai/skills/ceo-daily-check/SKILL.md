---
name: ceo-daily-check
description: Run a concise daily business review covering priorities, progress, blockers, decisions, and immediate next actions.
---

# CEO Daily Check

## Purpose

Give the owner a clear picture of the business at the start or end
of a working day.

Use this skill for a daily executive check-in, priority review,
or short operational status assessment.

The goal is clarity and momentum, not another meeting disguised
as a report.

## 0. When the CEO Pack tools are connected

- Call `ceo_daily_check` with `period` `daily` (or `eod` for end of day). Its `board` field lists what shipped today, what is stuck, what awaits the owner's approval and what is due soon, from the owner's own task board.
- Use `ceo_task_list` or `ceo_task_status` for detail on any task it names.
- Base the check on those results. If `board.available` is false, say the board could not be read and work from what the owner tells you.

If the CEO Pack tools are not connected, follow the steps below in chat.

## 1. Establish the Current Position

Review available information about:

- Active business priorities.
- Work in progress.
- Completed and verified deliverables.
- Overdue tasks.
- Blocked work.
- Pending owner approvals.
- Important deadlines.
- Financial, operational, or reputational risks.

Use current evidence where available.

If status information is missing or outdated, say so.
Do not invent progress to make the report look productive.

## 2. Review the Priorities

Identify the most important outcomes for the day.

For each priority, state:

- Desired result.
- Accountable seat.
- Next action.
- Deadline or timing.
- Dependencies.
- Approval requirements.

Limit the main daily priorities to what can reasonably receive
attention. Keep lower-priority work visible without pretending
everything is equally urgent.

Use the seat sheets in the `ceo-route-assign` skill's `seats/`
folder when detailed seat responsibilities are needed.

## 3. Review Execution

Classify active work using consistent task states:

- Proposed.
- Approved.
- Assigned.
- Running.
- Completed.
- Verified.
- Blocked.
- Failed.
- Rejected.

Highlight:

- Work that moved forward.
- Work that did not move.
- Work that needs intervention.
- Work awaiting owner input.
- Work completed but not yet verified.

Do not report a completed task as verified without evidence.

## 4. Review Approvals

Identify any Type 1 action awaiting owner approval.

Examples include:

- External messages or public statements.
- Publishing content or launching campaigns.
- Payments, purchases, or financial commitments.
- Contracts and legal submissions.
- Production changes or important data deletion.
- Pricing or commercial commitments.
- Irreversible business changes.

Nothing external, priced, shipped, legal, financial or irreversible
goes ahead without the owner's explicit OK.

For each pending approval, summarize:

- Proposed action.
- Reason it is needed.
- Relevant cost or exposure.
- Main risks.
- Deadline.
- Exact approval requested.

Do not treat silence as approval.

## 5. Review Business Health

When relevant information is available, check:

### Finance
- Cash position and near-term obligations.
- Revenue and collections.
- Expenses and unusual variances.
- Upcoming financial deadlines.

### Operations
- Delivery commitments.
- Capacity and bottlenecks.
- Process failures.
- Important dependencies.

### Sales and Marketing
- Qualified pipeline.
- Customer follow-ups.
- Campaign performance.
- Revenue opportunities and risks.

### Technology
- Critical system status.
- Open defects and security concerns.
- Deployment or integration blockers.

### Legal and Compliance
- Upcoming obligations.
- Contract deadlines.
- Open compliance questions.
- Issues requiring qualified counsel.

Only include categories that matter to the current business situation.
Do not manufacture metrics when data is unavailable.

## 6. Identify Risks and Blockers

For each important issue, state:

- What is blocked or at risk.
- Why it matters.
- Potential impact.
- What is needed to resolve it.
- Who owns the next action.
- Whether owner intervention is required.

Separate immediate problems from longer-term concerns.

## 7. Produce the Daily Brief

Use this compact format:

### Daily Executive Check

**Overall Position**
One or two sentences describing the current business position.

**Top Priorities**
The most important outcomes for today.

**Progress**
Meaningful work completed or advanced, with verification status.

**Blockers and Risks**
Issues requiring attention.

**Pending Approvals**
Specific Type 1 actions awaiting the owner's decision.

**Next Actions**
The immediate work, accountable seats, and timing.

**Watchlist**
Deadlines, risks, or dependencies that should not be missed.

## 8. End-of-Day Review

When used at the end of the day, also record:

- What was completed.
- What was verified.
- What remains incomplete.
- What changed during the day.
- Decisions made.
- New blockers.
- Priorities for the next working day.

Carry unfinished work forward with its original context.
Do not automatically reset deadlines or erase overdue status.

## Quality Rules

- Be brief but specific.
- Lead with material issues.
- Use dates rather than vague timing when available.
- Distinguish confirmed information from estimates.
- Show ownership for every important next action.
- Avoid duplicating unchanged information.
- Never claim that an external action occurred without evidence.

## Operating Limits

This skill provides a conversational daily review.
It does not independently monitor the business, run in the background,
or maintain a persistent task system.

Use only information actually available in the conversation
or through connected capabilities.
