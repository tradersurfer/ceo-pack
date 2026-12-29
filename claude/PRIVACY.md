# Privacy policy: CEO Pack for Claude

Last updated: 2026-12-28

CEO Pack for Claude has two parts.

- **The skills and seat subagents** are instructions that run inside your Claude conversation. On their own they send nothing to CEO Pack. When the CEO Pack tools are connected, some skills tell Claude to use those tools.
- **The CEO Pack tools** connect to the hosted CEO Pack server at `ceo-pack-mcp.vercel.app`, which keeps your task board in your own CEO Pack account.

If you never connect the tools, CEO Pack receives and stores nothing about you. This policy explains what the server receives and stores when you do, why, and how to delete it.

## What the server stores

- **Your account:** the email address you sign up with and a scrambled (scrypt) version of your password. Your password is never stored in readable form.
- **Your task board:** what you or Claude put on it through the CEO Pack tools: run goals, task titles and descriptions, seat, owner name, due dates, priority, risk flags, status history, who changed a status, notes, the evidence given when a task is verified, results, and any extra details Claude adds to a task.
- **Approval records:** when an approval was requested and given, and the account email that gave it. For actions waiting on your approval, only the tool name and a one-way fingerprint (SHA-256 hash) of its arguments are stored. The argument values are sent to the server to make the fingerprint and are not stored.
- **Sign-in records:** the app registration Claude creates when you connect, and hashed sign-in codes and refresh tokens. Access tokens expire after one hour.
- **Sign-in attempts:** to limit password guessing, a one-way fingerprint of the email address and internet (IP) address behind failed sign-ins and new sign-ups, with the time. The addresses themselves are not stored in these records.

## What the server uses and doesn't store

The drafting and checking tools (briefs, routing, assignments, work plans, decision entries, checklists, performance templates and result checks) use what Claude sends to work out an answer. They don't save it.

## Why we use it

To run your account and task board, to show you what needs your approval and record your answer, and to keep sign-in secure. Nothing else.

## What we don't do

- We don't sell, rent or share your data, and we don't use it for advertising.
- We don't read your email, files or other connected accounts. CEO Pack never sends, publishes, pays, files or signs anything by itself.
- We don't ask for, and you should never enter, API keys, bank details or passwords for other services.

## Other people's information

A task can hold whatever you put in it, including a customer's or employee's name. Leave out personal details the task doesn't need.

## Who can see your board

Only your account. Each board is separated at the database level, so one account can't read or change another account's tasks. The service operator can access the database to run and fix the service.

## Where it's stored

The database is hosted by Supabase in the United States. The server runs on Vercel. Both act as service providers, and handle connection details such as your IP address to run the service.

## Cookies

The approval page uses one sign-in cookie, which lasts 12 hours. The plugin itself uses none.

## How long we keep it

We keep your account and board until you ask us to delete them. Sign-in codes stop working after 5 minutes and refresh tokens after 60 days; their hashed records stay until the account is deleted. Sign-in attempt records older than 24 hours are removed the next time a new attempt is recorded.

## Deleting your data

- **One task:** ask Claude to delete it. The task and its history are removed from your board, and this can't be undone. If the task had an approval ticket, the ticket's record (tool name, fingerprint, account email and times) stays until the account is deleted. So does the run the task was grouped under, and a run's goal can be the same words as the task's title.
- **Your whole account:** [open an issue](https://github.com/tradersurfer/ceo-pack/issues) titled "Delete my CEO Pack account", with the email you signed up with (never your password). We delete the account and its board. Issues are public, so if you'd rather not post your email there, leave it out and say so in the issue.

## Claude

What you type in Claude is handled under Anthropic's own privacy terms. The CEO Pack server only receives what Claude sends to its tools.

## What's not in the plugin's own files

The files you install contain no personal names, private business information, client data, business-specific prices, credentials, tokens, keys, logs or screenshots.

## Changes and questions

Changes to this policy are published on this page. For questions, [open an issue](https://github.com/tradersurfer/ceo-pack/issues).
