# Privacy policy: CEO Pack for ChatGPT

Last updated: 2026-12-14

CEO Pack for ChatGPT connects to the CEO Pack server at `ceo-pack-mcp.vercel.app`. This policy explains what that server stores, why, and how to delete it.

## What we store

- **Your account:** the email address you sign up with and a scrambled (scrypt) version of your password. We never store your password in readable form.
- **Your task board:** what you or the assistant put on it through CEO Pack tools: run goals, task titles and descriptions, seat, owner name, due dates, status history, decision notes and results.
- **Seat memory:** short notes you or the assistant save to a seat (for example your brand voice or a standing rule), so that seat remembers them in later chats. Notes that look like passwords, keys, card, bank or ID numbers are refused. You can ask for any note to be removed.
- **Decision log:** decisions recorded with CEO Pack: the decision, the options, what was chosen and why.
- **Approval records:** when an approval was requested and given, and by which account. For actions waiting on your approval, we store only the tool name and a one-way fingerprint (SHA-256 hash) of its arguments, never the argument values themselves.
- **Sign-in records:** the app registration ChatGPT creates, and hashed sign-in codes and refresh tokens. Access tokens expire after one hour.

## What we don't do

- We don't sell, rent or share your data, and we don't use it for advertising.
- We don't read your email, files or other connected accounts. CEO Pack never sends, publishes, pays, files or signs anything by itself.
- We don't ask for, and you should never enter, API keys, bank details or passwords for other services.

## Who can see your board

Only your account. Each board is separated at the database level, so one account can't read or change another account's tasks. The service operator can access the database to run and fix the service.

## Where it's stored

The database is hosted by Supabase (United States). The server runs on Vercel. Both act as service providers.

## How long we keep it

We keep your account and board until you ask us to delete them. Sign-in codes expire after 5 minutes and refresh tokens after 60 days.

## Deleting your data

Open an issue at https://github.com/tradersurfer/ceo-pack/issues titled "Delete my CEO Pack account" with the email you signed up with (never your password). We delete the account and its board.

## ChatGPT

What you type in ChatGPT is handled under OpenAI's own privacy policy. CEO Pack only receives what ChatGPT sends to its tools.

## Changes and contact

Updates to this policy are published at https://ceo-pack-mcp.vercel.app/privacy. Questions: https://github.com/tradersurfer/ceo-pack/issues
