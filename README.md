# ScrumBot

**An AI Scrum Master for your team, right inside Slack, Teams, Discord or Telegram.**

ScrumBot runs your daily standup, watches the sprint, warns you about problems
early, and helps with planning and retros. It reads your real board (Jira,
Linear, GitHub Issues, Azure Boards, or its own built-in one), so every answer
is about your actual work.

![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![License](https://img.shields.io/badge/license-MIT-green.svg)
![Self-hosted](https://img.shields.io/badge/self--hosted-no%20telemetry-black.svg)

> **You:** what should we worry about this sprint?
>
> **ScrumBot:** Sprint 7 is at risk: 21% of the points are done and 43% of the time is gone.
> Three things matter today:
> 1. **SB-11** is blocked and sits on the Sprint Goal's critical path. Who owns the escalation?
> 2. **Bob** has 4 items in progress against a limit of 3. Help him finish SB-9 before anything new starts.
> 3. **SB-15** is high priority and nobody owns it. Give it a name at standup.

**Contents:** [What it does](#what-it-does) ·
[Try it](#try-it-in-one-minute) ·
[Set it up](#set-it-up-for-your-team) ·
[Commands](#commands) ·
[Works with](#works-with) ·
[Safe by default](#safe-by-default) ·
[FAQ](#faq)

---

## What it does

**A normal day with ScrumBot** (every time is configurable):

| When | ScrumBot... |
| --- | --- |
| 09:30 | asks the team for standup updates in your channel |
| 10:45 | nudges only the people who haven't posted, with their open tickets |
| 11:00 | posts the standup summary: progress, today's focus, blockers and who can help |
| 16:00 | posts a risk check, but only when something new needs attention |
| Any time | answers questions like *"what's blocking us?"* or *"who has capacity?"* |

When you need it, it also runs **sprint planning**, **backlog refinement**,
**sprint review** and **retrospective** prep, and can weigh a tough call with a
four-viewpoint **decision council**.

It **remembers** standups, decisions and action items, so *"what did we decide
about the API freeze?"* has an answer. And it **coaches** like a senior Scrum
Master: it protects the Sprint Goal, pushes the team to finish work before
starting more, and leaves the *how* to the developers.

## Try it in one minute

You don't need an AI key, a tracker or a chat app. The demo loads a sample
sprint that has real problems in it.

```bash
git clone https://github.com/Raul909/AI-ScrumBot.git && cd AI-ScrumBot
python3 -m venv .venv && source .venv/bin/activate
pip install -U pip && pip install ".[recommended]"
scrumbot demo                      # prints the sprint health report
```

This needs Python 3.10 or newer (check with `python3 --version`). The Python
that ships with macOS is 3.9, so install a newer one with `brew install python`
or from [python.org](https://www.python.org/downloads/).

To chat with it, add any AI key:

```bash
export ANTHROPIC_API_KEY=...       # or OPENAI_API_KEY, GOOGLE_API_KEY, OLLAMA_BASE_URL
scrumbot chat                      # try: "standup", "what's at risk?", "plan the next sprint"
```

## Set it up for your team

**1. Create your config files**

```bash
scrumbot init          # creates .env and config/team.yaml, both with comments
```

**2. Fill them in**

- `config/team.yaml` holds your team: names, roles, chat handles, timezone,
  and the channel to post in.
- `.env` holds your AI key, your tracker and your chat app. For example, Jira and Slack:

```env
ANTHROPIC_API_KEY=...
JIRA_BASE_URL=https://yourcompany.atlassian.net
JIRA_EMAIL=bot@yourcompany.com
JIRA_API_TOKEN=...
JIRA_PROJECT_KEY=PAY
SLACK_BOT_TOKEN=xoxb-...
SLACK_SIGNING_SECRET=...
```

Step-by-step guides:
[Slack](docs/integrations.md#slack) ·
[Teams](docs/integrations.md#microsoft-teams) ·
[Discord](docs/integrations.md#discord) ·
[Telegram](docs/integrations.md#telegram) ·
[Jira](docs/integrations.md#jira-cloud) ·
[Linear](docs/integrations.md#linear) ·
[GitHub](docs/integrations.md#github-issues) ·
[Azure Boards](docs/integrations.md#azure-devops-boards) ·
[AI models](docs/integrations.md#ai-models)

**3. Check it and start it**

```bash
scrumbot doctor        # shows what's connected and what's missing
scrumbot run           # starts everything you configured
```

<details>
<summary><b>Run it with Docker instead</b></summary>

```bash
cp .env.example .env                              # then fill it in
cp config/team.example.yaml config/team.yaml      # then fill it in
docker compose up -d                              # data is kept in a volume
docker compose run --rm scrumbot demo             # optional: load the sample sprint
```

Open port `8080` (over HTTPS) for Slack, Teams, Telegram webhooks and the REST
API. Discord, and Telegram in polling mode, need no inbound access.
`GET /health` is the health probe.
</details>

<details>
<summary><b>All terminal commands</b></summary>

| Command | What it does |
| --- | --- |
| `scrumbot init` | Create `.env`, `config/team.yaml` and `config/mcp_servers.yaml` |
| `scrumbot demo [--reset]` | Load the sample sprint into the built-in board |
| `scrumbot chat [--user NAME]` | Talk to ScrumBot in the terminal |
| `scrumbot health` | Sprint health report (no AI needed) |
| `scrumbot doctor` | Check your configuration and connections |
| `scrumbot run` | Start every chat app, the REST API and the schedule |
| `scrumbot mcp` | Serve ScrumBot to AI tools over MCP |
</details>

## Commands

Mention **@ScrumBot** in a channel or message it directly. Discord also has
slash commands.

| Say | What happens |
| --- | --- |
| `standup` | Summary of today's updates, blockers and who hasn't checked in |
| `update yesterday: API, today: UI, blockers: none` | Saves your standup update |
| `health` or `risks` | Instant sprint health check (works without AI) |
| `plan` | Suggests what fits into the next sprint and what needs work first |
| `refine` | Finds backlog items that aren't ready: unclear, too big, no estimate |
| `review` or `retro` | Prepares the sprint review or the retrospective from real data |
| `workload` or `flow` | Who is overloaded, and how fast work moves |
| `decide <question>` | Four viewpoints debate, then you get one clear recommendation |
| anything else | Just ask: *"what's blocking us?"*, *"move SB-11 to done"* |

## Works with

| | |
| --- | --- |
| **Chat** | Slack, Microsoft Teams, Discord, Telegram, the terminal. Alerts can also go to Google Chat, Mattermost or any webhook |
| **Trackers** | Jira, Linear, GitHub Issues, Azure DevOps Boards, your own API, or the built-in board |
| **AI models** | Claude, OpenAI, Gemini, Azure OpenAI, AWS Bedrock, NVIDIA NIM, Ollama (local), any OpenAI-compatible API |
| **Other apps** | REST API for Zapier, n8n, Make and Power Automate. MCP for Claude Desktop, Cursor and VS Code |

## Safe by default

- **It asks before changing anything.** When the bot wants to change a ticket,
  a person has to confirm in their next message. You can also make it
  read-only (`AUTONOMY=read_only`) or let it act freely (`AUTONOMY=autonomous`).
- **It doesn't make things up.** Progress, forecasts and risks are calculated
  by code, not guessed by the AI. Every ticket number in a reply is checked
  against your board.
- **Your data stays with you.** It's self-hosted, sends no telemetry and keeps
  everything in one SQLite file. Use Ollama to run fully offline.
- **Costs stay capped.** `LLM_DAILY_TOKEN_BUDGET` sets a daily limit. Instant
  commands keep working after the limit is reached.
- **It's locked down.** The REST API stays off until you set a token, and every
  incoming webhook's signature is checked.

## FAQ

**Do I need an AI key?**
Not to start. `demo`, `health`, `risks`, `standup` and `update` work without
one. Conversation and ceremonies like `plan` and `retro` need one.

**Which AI model should I use?**
Any model that supports tool calling works. With `SCRUM_AGENT_MODEL=auto` (the
default), ScrumBot uses the first key it finds: Anthropic, then OpenAI, then
Google.

**Will it nag our Product Owner about standups?**
No. Product Owners, Scrum Masters and managers aren't chased for standups or
counted as spare capacity.

**We use Kanban, not sprints.**
That works. With no active sprint, health and flow cover your open work and
the last two weeks of finished items. Set `methodology: kanban` in
`config/team.yaml` so the AI coaches in Kanban terms.

**Can one ScrumBot serve several teams?**
Run one ScrumBot per team. Each gets its own `config/team.yaml` and database.

**Upgrading from v3?**
Your old settings still work. See [docs/upgrading.md](docs/upgrading.md).

## Learn more

- [Integrations guide](docs/integrations.md): set up every chat app, tracker, AI model, the REST API and MCP
- [How it works](docs/architecture.md): the design and how to extend it
- [Contributing](CONTRIBUTING.md): run the tests and add a tracker or chat platform

## License

[MIT](LICENSE). Use it at work, fork it, ship it to your customers.
