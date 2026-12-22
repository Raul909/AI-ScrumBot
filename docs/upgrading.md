# Upgrading from v3

v4 keeps your v3 setup working. Here's what changed:

- `python main.py --mode discord|mcp|both` still works. It maps to `scrumbot run`
  and `scrumbot mcp`.
- These settings are all still honoured: `DISCORD_TOKEN`, `NOTIFY_CHANNEL_ID`,
  `STANDUP_CHANNEL_ID`, `DEVOPS_*`, `BOT_API_KEY`, `WEBHOOK_SECRET`,
  `WEBHOOK_PORT`. So is the `/webhooks/devops` endpoint.
- The custom DevOps API is used only when `DEVOPS_API_URL` is set. v3 defaulted
  to `http://localhost:8000/api`, so set it explicitly if you relied on that.
- The model now defaults to `auto`, which picks the first provider that has a
  key. Set `SCRUM_AGENT_MODEL` to pin a model.

Then run `scrumbot doctor` to see what's connected.
