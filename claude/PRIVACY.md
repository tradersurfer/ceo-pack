# Privacy: CEO Pack for Claude

Last updated: 2026-12-16

CEO Pack for Claude has two parts. The skills and seat subagents run inside your Claude conversation and collect nothing on their own. The CEO Pack tools connect to the hosted CEO Pack server, which keeps your task board in your own CEO Pack account. This policy explains what that server stores, why, and how to delete it.

## What the server stores

- **Your account:** the email address you sign up with and a scrambled (scrypt) version of your password. Your password is never stored in readable form.
- **Your task board:** what you or Claude put on it through the CEO Pack tools: run goals, task titles and descriptions, seat, owner name, due dates, status history, decision notes and results.
- **Approval records:** when an approval was requested and given, and by which account. For actions waiting on your approval, only the tool name and a one-way fingerprint (SHA-256 hash) of its arguments are stored, never the argument values.
- **Sign-in records:** the app registration Claude creates when you connect, and hashed sign-in codes and refresh tokens. Access tokens expire after one hour.

## What we don't do

- We don't sell, rent or share your data, and we don't use it for advertising.
- We don't read your email, files or other connected accounts. CEO Pack never sends, publishes, pays, files or signs anything by itself.
- We don't ask for, and you should never enter, API keys, bank details or passwords for other services.

## Who can see your board

Only your account. Each board is separated at the database level, so one account can't read or change another account's tasks. The service operator can access the database to run and fix the service.

## Where it's stored

The database is hosted by Supabase in the United States. The server runs on Vercel. Both act as service providers.

## How long we keep it

We keep your account and board until you ask us to delete them. Sign-in codes expire after 5 minutes and refresh tokens after 60 days.

## Deleting your data

Open an issue on the project's GitHub repository titled "Delete my CEO Pack account", with the email you signed up with (never your password). We delete the account and its board.

## Claude

What you type in Claude is handled under Anthropic's own privacy terms. The CEO Pack server only receives what Claude sends to its tools.

## What's excluded from this package (same rule as the Hermes plugin)

- personal names, private business information and client data
- business-specific prices, offers or service lists
- credentials, tokens and keys
- logs, screenshots or cache files from any private setup

## Questions

Open an issue on the project's GitHub repository.
