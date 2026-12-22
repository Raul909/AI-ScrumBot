# Contributing

Thanks for helping make ScrumBot better. Issues and pull requests are welcome.

## Set up

```bash
uv venv && uv pip install -e ".[dev,anthropic,openai,discord,mcp]"
pytest          # runs fully offline
ruff check .
```

The test suite needs no accounts or AI keys. Trackers, chat platforms and the
AI model are all simulated. It covers:

- the analytics
- every tracker adapter, against recorded API shapes
- every platform's signature checks
- the agent loop with a scripted model: tool use, grounding, two-turn confirmations and budgets
- the decision council and the scheduler
- the MCP server and client, and the CLI

## Extend it

- **Add a tracker:** implement `list_items()`, plus writes if you want them, on
  the `Tracker` port. That's about 100 lines on top of the bundled HTTP client.
- **Add a chat platform:** turn its events into an `IncomingMessage` and call
  `app.conversation.handle()`.
- **Add brain tools:** add a function in `scrumbot/brain/tools.py`, or connect
  any MCP server in `config/mcp_servers.yaml` with no code.

Walkthroughs are in [docs/architecture.md](docs/architecture.md#extending-scrumbot).

## Pull requests

- Keep changes focused, and add a test for any behaviour change.
- Keep ScrumBot generic: nothing tied to one company, tracker or chat app in the core.
- Make sure `pytest` and `ruff check .` pass.
