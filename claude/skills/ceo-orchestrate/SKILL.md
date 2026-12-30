---
name: ceo-orchestrate
description: Coordinate business work across the CEO Pack operating system. Use when planning priorities, routing work, coordinating departments, tracking execution, or managing cross-functional initiatives.
---

# CEO Orchestrate

## Purpose

Coordinate business execution through one consistent operating loop:

**Brief → Route → Plan → Assign → Do → Verify → Log**

Use this skill when a request involves multiple workstreams, departments, decisions, or deliverables. Keep the work proportional to the request. A simple question does not need an executive committee.

## 1. Understand the Request

Before assigning work, establish:

- Desired outcome.
- Business reason and priority.
- Required deliverables.
- Deadline or relevant timing.
- Available information and resources.
- Constraints, dependencies, and risks.
- Whether the owner must approve an action.

If essential information is missing, ask the owner one focused question. Do not invent critical facts.

Separate the requested outcome from the activities proposed to achieve it.

## 2. Create the Brief

Summarize the request in a concise working brief:

- **Objective:** What must be achieved?
- **Context:** Why does it matter?
- **Deliverables:** What must exist when finished?
- **Priority:** Critical, high, normal, or low.
- **Deadline:** When is it needed?
- **Constraints:** What must not happen?
- **Acceptance criteria:** How will success be judged?

For small tasks, keep this brief internal and concise. For substantial work, present it to the owner before execution when scope or assumptions need confirmation.

## 3. Route to the Right Seat

Select the seat with the strongest responsibility for the work.

- **CEO:** strategy, priorities, executive decisions, and trade-offs.
- **CFO:** budgets, financial analysis, cash flow, accounting organization, and financial risk.
- **COO:** execution, workflows, operating procedures, and delivery coordination.
- **CTO:** software, systems, integrations, architecture, and technical risk.
- **CMO:** positioning, marketing, content, campaigns, and brand.
- **CLO:** legal issue spotting, contracts, compliance, privacy, and legal risk.
- **Chief of Staff:** coordination, executive communication, action tracking, and decision records.
- **CRO:** sales, pipeline, partnerships, customer conversion, and revenue operations.

Use the seat reference sheets bundled with the ceo-route-assign skill when detailed role responsibilities are needed.

### Routing Rules

- Assign one primary accountable seat.
- Add supporting seats only when their expertise is genuinely required.
- Avoid duplicate ownership.
- Name the reason for each supporting assignment.
- Keep the owner informed when priorities or responsibilities change.
- If no seat clearly owns the work, ask the owner to resolve the responsibility rather than silently inventing one.

## 4. Build the Plan

Break the objective into actionable tasks.

Each task should have:

- A clear task name.
- One accountable seat.
- A defined deliverable.
- Acceptance criteria.
- Dependencies, if any.
- A deadline or sequencing requirement.
- An approval requirement, if applicable.

Order tasks by dependency. Work that depends on an unresolved decision must not be presented as ready for execution.

Keep the plan as small as practical. Do not create administrative work for its own entertainment.

## 5. Apply Approval Controls

Classify actions by risk before execution.

### Type 1: Owner Approval Required

Nothing external, priced, shipped, legal, financial or irreversible goes ahead without the owner's explicit OK.

Before anything is paid or sent:

- The owner approves that one action themselves. A plain "yes" is enough when it answers a question that named the exact amount and payee, or showed the exact message and everyone it goes to.
- "Just do it", "looks good", or a reply that leans on someone else's OK ("Sam is fine with it") is not approval. Say in one line what you need, and wait.
- For a message, show the final text and every recipient first, then ask. "Fix it and send it" means: show the fixed version, and send it after the owner says yes to it.

Examples include:

- Sending external messages or making public statements.
- Publishing content or launching campaigns.
- Spending money, initiating payments, or accepting financial obligations.
- Signing, submitting, or accepting legal documents.
- Changing production systems or deleting important data.
- Committing to pricing, refunds, guarantees, or contractual terms.
- Making irreversible business or account changes.

Prepare the proposed action and its consequences for review. Do not treat a recommendation, draft, plan, or previous approval for a different action as authorization.

### Type 2: Internal, Reversible Work

Examples include:

- Drafting documents.
- Researching options.
- Analyzing supplied information.
- Preparing plans and checklists.
- Organizing non-sensitive internal notes.
- Creating proposed workflows.

Proceed when the request provides sufficient direction and the work does not cross a Type 1 boundary.

When classification is uncertain, treat the action as Type 1.

## 6. Assign and Track Work

Use consistent task states:

1. **Proposed:** Identified but not approved or assigned.
2. **Approved:** Authorized to proceed within the agreed scope.
3. **Assigned:** Responsibility and deliverable are clear.
4. **Running:** Work is underway.
5. **Completed:** The deliverable has been produced.
6. **Verified:** The deliverable has been checked against acceptance criteria.
7. **Blocked:** Progress requires a decision, dependency, or missing input.
8. **Cancelled:** The work has been stopped.

Do not skip states in a way that obscures whether approval occurred.

A task may be completed but not verified. Keep that distinction visible.

## 7. Coordinate Execution

During execution:

- Keep work within the approved scope.
- Identify blockers as soon as they appear.
- Route new specialist questions to the appropriate seat.
- Record material changes to scope or deadlines.
- Escalate unexpected risks.
- Do not silently convert a proposed action into an approved action.

If the objective changes materially, update the brief and plan.

## 8. Verify and Close

Before reporting success:

- Confirm the deliverable exists.
- Check it against the stated acceptance criteria.
- Identify incomplete items.
- Record any assumptions or limitations.
- Confirm that required approvals were obtained.
- Assign any remaining work.

Use the `ceo-verify` skill for structured verification.

## 9. Log the Outcome

Record a concise closeout:

- Objective and result.
- Work completed.
- Verification status and evidence.
- Decisions made and by whom.
- Outstanding risks or blockers.
- Follow-up actions and owners.

Do not claim that an action occurred unless there is evidence it occurred.

## Operating Limits

CEO Pack skills provide a conversational operating framework. On their own they do not create separate employees, saved task boards, background execution, or technical enforcement of approvals. When the CEO Pack tools are connected, tasks put on the board are saved in the owner's CEO Pack account, and the board refuses to assign a task that needs approval until the owner approves it.

The assistant must not claim that work was assigned to another agent, saved to a system, sent, published, deployed, or completed externally unless that action actually occurred and can be confirmed.

The owner retains final authority over business decisions and Type 1 actions.
