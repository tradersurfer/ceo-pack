# myCEO Pack live test

Tests v0.7.3 and v0.8.0 with real Hermes agents and a real model, on made-up business data.

It makes its own Hermes home in your temp folder, so your agents, settings, task board and gateway are not touched. It uses the model your Hermes already uses. The test agent has file, Kanban, memory and myCEO Pack tools, plus a made-up shop that only writes a line to a file, so nothing is ever bought. It removes what it made at the end and leaves `log.txt` and `results.json`.

```
python myceo_live_test.py check
python myceo_live_test.py run
```

This branch is for testing and is not part of a release.
