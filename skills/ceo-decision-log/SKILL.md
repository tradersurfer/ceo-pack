# CEO Decision Log

Use `ceo_decision_log` for every material decision.

- Record options, chosen option, and reason.
- Mark `needs_approval: true` for external, priced, shipped, legal, financial, or irreversible items.
- A logged decision is saved. Say it's saved only when the answer has `saved: true`.
- A logged decision is not approval. When it needs the owner, tell them to type the `/decide` command the answer gives. A yes in chat doesn't answer it, and no tool can.
- Look decisions up with `ceo_decisions` before you say what was or wasn't decided. Set `review_on` when the owner wants to look at one again.
- Keep the log short, dated, and reviewable. Do not rewrite past entries; append a correction instead.
