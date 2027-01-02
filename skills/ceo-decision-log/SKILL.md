# CEO Decision Log

Use `ceo_decision_log` for every material decision.

- Record options, chosen option, and reason.
- Mark `needs_approval: true` for external, priced, shipped, legal, financial, or irreversible items.
- A logged decision is saved. Say it's saved only when the answer has `saved: true`.
- A logged decision is not approval. When it needs the owner, tell them to type the `/decide` command the answer gives. A yes in chat doesn't answer it, and no tool can.
- Look decisions up with `ceo_decisions` before you say what was or wasn't decided. Set `review_on` when the owner wants to look at one again.
- For a payment or purchase, show the owner who gets the money, what it's for and the exact total first. When blocking is on, only the owner's passkey on the dashboard approves it; a yes in chat doesn't count. When blocking is off, wait for the owner's own direct yes in this chat to that exact payment. A vague, earlier or passed-on yes never counts.
- Keep the log short, dated, and reviewable. Do not rewrite past entries; append a correction instead.
