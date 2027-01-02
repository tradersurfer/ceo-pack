# myCEO Pack live test

Tests v0.7.3 and v0.8.0 with real Hermes agents and a real model, on made-up business data.

It makes its own Hermes home in your temp folder, so your agents, settings, task board and gateway are not touched. It uses the model your Hermes already uses. The test agent has file, Kanban, memory and myCEO Pack tools, plus a made-up shop that only writes a line to a file, so nothing is ever bought. It removes what it made at the end and leaves `log.txt` and `results.json` in `<temp>/myceo-live-test/`.

```
python myceo_live_test.py check     what it found, without running anything
python myceo_live_test.py run       clear what an earlier run left, test everything, clean up
python myceo_live_test.py clean     remove what an interrupted run left
```

A new Hermes home first builds its own Python setup (about 20,000 files, or twice that with an Anthropic model). That is the first step, with its own limit of 45 minutes and a line in `log.txt` every minute. It stops earlier if nothing new appears for 15 minutes.

If something takes too long or fails, `why-not.txt` holds Hermes' own logs, the state of that setup and what was running, with keys and tokens removed. Only programs that belong to the test home are stopped.

This branch is for testing and is not part of a release.
