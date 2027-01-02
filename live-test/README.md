# myCEO Pack live test

Tests v0.7.3 and v0.8.0 with real Hermes agents and a real model, on made-up business data.

It makes its own Hermes home in your temp folder, so your agents, settings, task board and gateway are not touched. It uses the model your Hermes already uses. The test agent has file, Kanban, memory and myCEO Pack tools, plus a made-up shop that only writes a line to a file, so nothing is ever bought. It removes what it made at the end and leaves `log.txt` and `results.json` in `<temp>/myceo-live-test/`.

```
python myceo_live_test.py look      see whether a ChatGPT sign-in can start here; nobody signs in, nothing is sent
python myceo_live_test.py check     ask the model one small question, build nothing
python myceo_live_test.py run       clear what an earlier run left, test everything, clean up
python myceo_live_test.py clean     remove what an interrupted run left
```

`check` asks the model one small question, straight away, and ends with `READY` or `NOT READY` and the reason: `NO SIGN-IN`, `SIGN-IN ENDED`, `PLAN REFUSED`, `LIMIT REACHED`, `WRONG KEY`, `NO CREDIT LEFT`, `WRONG MODEL`, `NO CONNECTION`. `run` does the same first, and builds nothing if the model isn't ready.

Keys: it reads the one key that belongs to the provider it uses, checks that it looks like that provider's key, and sends it only to that provider's own address. Otherwise nothing is sent. It never moves on to another key, sign-in or provider by itself. The test home gets no other key, token or sign-in. To use another model than the one Hermes is set to, add one of these to `check` and `run`:

- `--use chatgpt`: a ChatGPT plan, on `gpt-6-luna`. The test makes a sign-in of its own, first thing, in the browser page that opens (or with a code on any device: add `--code`). It is kept only in the test home and removed with it. Hermes' own sign-ins and a Codex sign-in on this computer are not read. `run` signs in once and needs nothing more after that, so `check` isn't needed first. It logs how much of the plan is used after each part, and starts no further part once 80% of a limit is used. OpenAI may end an older ChatGPT sign-in of the same account in Hermes, so sign your own Hermes in after the test, not before.
- `--use xai`: xAI, with the key Hermes already holds.
- `--use xai-sign-in`: a Grok plan (SuperGrok or X Premium+), on `grok-4.6`, through Hermes' own local proxy. Hermes keeps the sign-in and renews it as usual, and no key is used. The proxy is stopped at the end. To sign in first: `hermes auth add xai-oauth`.

`run --only short` tests the main points of v0.8.0 alone.

`python test_keys.py` tests the key handling with made-up keys.

A new Hermes home first builds its own Python setup (about 20,000 files, or twice that with an Anthropic model). That is the first step, with its own limit of 45 minutes and a line in `log.txt` every minute. It stops earlier if nothing new appears for 15 minutes.

If something takes too long or fails, `why-not.txt` holds Hermes' own logs, the state of that setup and what was running, with keys and tokens removed. Only programs that belong to the test home are stopped.

This branch is for testing and is not part of a release.
