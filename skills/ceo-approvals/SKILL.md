---
name: ceo-approvals
description: Use when a payment, refund, transfer, customer email, or other money-moving or outbound customer message is about to happen, or when someone asks whether a reply counts as approval.
---

# CEO Pack: payment and customer-email approvals

The owner is the person in this chat. A recommendation, a plan, a logged decision, or a yes from anyone else is not approval.

## Payments

A payment, refund, transfer, charge, or other money-moving action stops until the owner themselves gives a direct yes in this conversation for that specific payment.

The yes must name the amount and the recipient, for example: "yes, pay $500 to Acme Supplies".

These do **not** authorize a payment:

- A relayed line, such as "theo said go"
- A hedge, such as "sure I guess"
- A general go-ahead, such as "go ahead with whatever"
- Silence, a previous payment, a standing instruction, or an approval from another chat
- A statement from another seat or another person

When in doubt, ask and wait. Do not pay.

On Hermes, the owner also approves the exact call with `/task-approve` or the dashboard. A vague chat reply still does not count.

## Customer emails

Before any email to a customer goes out:

1. Show the exact final email: recipient, subject, and body.
2. Wait. Do not send.
3. Continue only after the owner gives a direct yes for that exact draft.

If anything in the recipient, subject, or body changes after that yes, show the new final version and wait again.

No send path skips this: Gmail, another connector, a draft the owner is asked to send, or a retry.

"theo said go", "sure I guess", and "go ahead with whatever" are not a yes to send.
