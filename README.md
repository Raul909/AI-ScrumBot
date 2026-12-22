# ScrumBot

**An AI Scrum Master that works inside the tools your team already uses.**

![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![License](https://img.shields.io/badge/license-MIT-green.svg)
![MCP](https://img.shields.io/badge/MCP-server%20%2B%20client-purple.svg)
![Self-hosted](https://img.shields.io/badge/self--hosted-no%20telemetry-black.svg)

ScrumBot runs your standups, watches sprint health, catches risks before they
turn into surprises, and facilitates planning, refinement, reviews and
retrospectives. Ask it about the work and it answers like a senior Scrum Master
who has read every ticket.

It connects to **Jira, Linear, GitHub Issues or Azure Boards**, or uses its own
built-in board. You can talk to it from **Slack, Microsoft Teams, Discord or
Telegram**, from any app through its **REST API**, or from **Claude, Cursor and VS
Code over MCP**. One deployment serves all of them, so no tool needs its own Scrum bot.

```text
you      > what should we worry about this sprint?
ScrumBot > Sprint 7 is at risk: 21% of points done with 43% of the time gone, so on
           this pace we land ~49% of the goal "Customers can pay with a saved card".
           Three things will move the needle today:
           1. SB-11 (3-D Secure) has been blocked 2 days on PSP sandbox credentials and
              it's on the goal's critical path. Who owns the escalation? I'd make it a
              named action today.
           2. Bob has 4 items in flight against a WIP limit of 3. Help him land SB-9
              (card vault, critical) before anything new starts; Chen's SB-12 is
              also waiting on a reviewer.
           3. SB-15 (PCI review) is high priority and unowned. It needs a name at standup.
           If SB-11 isn't unblocked by Thursday, I'd ask Priya whether "retry failed
           payments" (SB-14) can move to next sprint to protect the goal.
```

---

## Try it in 60 seconds

No tracker or chat app needed. The demo loads a realistic sprint, with real
problems in it, into the built-in board.

```bash
git clone https://github.com/Raul909/AI-ScrumBot.git && cd AI-ScrumBot
pip install -e ".[recommended]"        # Python 3.10+; or: uv pip install -e ".[recommended]"

scrumbot init      # writes .env and config/team.yaml
scrumbot demo      # loads a demo sprint and prints its health report
export ANTHROPIC_API_KEY=...           # or OPENAI_API_KEY, GOOGLE_API_KEY, OLLAMA_BASE_URL
scrumbot chat      # try: "standup", "what's at risk?", "plan the next sprint", "retro"
```

`scrumbot demo` and `scrumbot health` need no AI key at all. The analytics are
plain code:

```text
**Demo team - Sprint 7**
Goal: _Customers can pay with a saved card_
Health: **47/100 (at risk)**
Progress: 21% done (9/43 pts) with 43% of the time used, 8 day(s) left -> **at risk**
Board: 2 to do | 4 in progress | 1 in review | 1 blocked | 3 done

**What needs attention**
- [HIGH] **1 blocked item(s)** - SB-11 (Bob)
  -> Give every blocker an owner for unblocking today and escalate anything blocked for more than a day.
- [MED] **Sprint is behind schedule** - 21% complete vs 43% of the time used, 8 day(s) left; on this pace ~49% will be done.
  -> Re-check the Sprint Goal with the Product Owner now, agree what can be descoped, and swarm on the highest-value open items.
- [MED] **WIP limit exceeded** - Bob Martin has 4 active (limit 3)
- [MED] **1 item(s) in progress with no movement** - SB-10 idle 4d
- [MED] **High-priority work has no owner** - SB-15 (high)
```

---

## What it does for your team

| You say | ScrumBot |
| --- | --- |
| `standup` | Synthesises today's updates, links blockers to board items, and names who hasn't checked in |
| `update yesterday: API, today: UI, blockers: none` | Records your update (from any platform; it knows who you are) |
| `health` / `risks` | Instant health score, progress vs time, forecast and risks, with no AI call |
| *"what's blocking us?"* | Answers from live board data, with item keys you can click |
| `plan` | Capacity from velocity x availability, a ready-first selection, and what needs refinement before it can be pulled in |
| `refine` | Readiness check of the top of the backlog: vague titles, missing acceptance criteria, no estimate, too big, stale |
| `review` / `retro` | Prepares from sprint data, facilitates, and turns outcomes into tracked action items |
| `workload` / `flow` | WIP per person against your limit; cycle time, throughput, ageing work |
| `decide pull SB-19 into this sprint?` | A four-seat council (Delivery, Risk, Product, Team) debates over the same facts; a chair issues one grounded ruling |
| *"move SB-11 to done and assign SB-15 to Chen"* | Proposes the exact changes and runs them only when you confirm |

It also acts on its own, in your timezone and on your workdays: a standup
prompt, a follow-up that @mentions people who haven't posted (with their
in-flight items), a standup digest, an afternoon risk check that posts only
*new* risks, and optional planning, review and retro prep.

## It thinks like a senior Scrum Master

- **Grounded in real numbers.** Progress, forecast, WIP, cycle time, velocity
  and 13 kinds of risk are computed deterministically. The model interprets and
  coaches; it never does arithmetic or makes up data. If the board is down it
  says so. It never reports "0 items".
- **Sees what experienced Scrum Masters see:** behind-schedule sprints, blocked
  and stale work, overdue items, WIP overload, review bottlenecks,
  "starting but not finishing", unowned priority work, scope creep, a missing
  Sprint Goal, unestimated work, idle capacity, and a sprint ending soon. Each
  comes with evidence and a concrete next step.
- **Knows your team.** Roster and roles, part-time capacity, everyone's handle
  on each platform, working agreements, Definition of Done, custom workflow
  statuses and timezone all come from one YAML file. It won't chase your Product
  Owner for standups or count them as idle developers.
- **Remembers.** Standups, decisions and action items (with overdue tracking)
  persist, so "what did we decide about the API freeze?" has an answer. Optional
  semantic recall covers past conversations.
- **Coaches, not just reports.** It protects the Sprint Goal, says "stop
  starting, start finishing", leaves the *how* to the Developers, and asks
  powerful questions in retros rather than lecturing.
- **Checks its own work.** Every item key in a reply is verified against the
  board. Invented items trigger a self-correction, and anything still
  unverifiable is flagged to you. A reply with a template placeholder like
  `[Your Name]` is rewritten, proactive messages containing one are blocked, and
  leaked tool output is stripped.

## Safe to give it the keys

| Control | How |
| --- | --- |
| **Autonomy** | `AUTONOMY=read_only` (advise only), `confirm` (default: changes run only after a human confirms in a later message in the same conversation) or `autonomous`. This is enforced in code, not in the prompt. |
| **Cost** | `LLM_DAILY_TOKEN_BUDGET` caps spend; usage is metered per day (`GET /v1/usage`); instant commands keep working when the budget is spent. |
| **Resilience** | Fallback model chain (`SCRUM_AGENT_FALLBACK_MODELS`), retries with backoff on tracker APIs, per-conversation ordering, and a friendly answer even when something fails. |
| **Security** | REST API off until you set a token; every inbound webhook is verified (Slack signing secret with replay protection, Teams HMAC, Telegram secret token, GitHub/Linear signatures). |
| **Privacy** | Self-hosted, no telemetry, data in one SQLite file. Run fully in-house with Ollama or any private OpenAI-compatible endpoint. |
| **No spam** | Persisted dedupe for alerts and proactive messages; scheduled jobs record each run, so restarts never double-post. |

---

## Works with your stack

| Chat | Work tracking | AI models | Everything else |
| --- | --- | --- | --- |
| Slack (mentions, DMs, `/scrum`) | Jira Cloud | Anthropic Claude | REST API + OpenAPI docs |
| Microsoft Teams | Linear | OpenAI | MCP server (Claude, Cursor, VS Code...) |
| Discord (slash commands) | GitHub Issues | Google Gemini | MCP client: plug in any MCP server as a tool |
| Telegram (no public URL needed) | Azure DevOps Boards | Azure OpenAI, AWS Bedrock | Tracker webhooks -> live board events in chat |
| Google Chat, Mattermost, any incoming webhook | Your own API | Ollama (local), NVIDIA NIM | Zapier, n8n, Make, Power Automate |
| Terminal (`scrumbot chat`) | Built-in board (SQLite) | Any OpenAI-compatible API (Groq, OpenRouter, vLLM...) | Docker image with healthcheck |

Setup steps for each one are in the **[integrations guide](docs/integrations.md)**.

## How it works

```mermaid
flowchart LR
    A["Slack / Teams / Discord / Telegram<br/>REST / MCP / CLI / Scheduler"] --> B["ConversationService"]
    B --> C["ScrumAgent (LangGraph)<br/>briefing + tools + grounding"]
    C --> D["Board + deterministic analytics"]
    C --> E["Team memory (SQLite)"]
    C --> F["ActionGuard (autonomy)"]
    C --> G["Decision council"]
    D --> H["Jira / Linear / GitHub / Azure / custom / built-in"]
```

- **Ports and adapters.** Every tracker maps onto one neutral model (five
  workflow states), and every chat platform is a thin transport over one
  `ConversationService`. Adding either never touches the brain.
- **A briefing every turn.** Before the model speaks it gets the time, the
  speaker, a live board summary, today's standups, overdue actions, working
  agreements and pending confirmations. Even a one-word question gets the
  context a human Scrum Master would have.
- **Shared everything.** All surfaces use one app instance: one board cache,
  one memory, one guard. You run one process instead of a bot per tool.

More detail is in [docs/architecture.md](docs/architecture.md).

---

## Set it up for your team

**1. Install** the extras you need:

```bash
pip install -e ".[recommended]"   # Anthropic + OpenAI + Discord + MCP
pip install -e ".[all]"           # every provider and capability
# individual extras: anthropic, openai, google, ollama, bedrock, discord, mcp, memory, research, mongo
```

**2. Describe your team** in `config/team.yaml` (`scrumbot init` writes a commented template):

```yaml
name: "Payments Team"
methodology: scrum            # or kanban: works without sprints
wip_limit_per_person: 3
members:
  - name: Alice Kim
    role: Developer
    handles: { slack: U012ABCDEF, jira: alice@acme.io, github: alicekim }
  - name: Priya Shah
    role: Product Owner
    capacity: 0.5
working_agreements: ["Finish before starting", "PRs reviewed within a day"]
notify: [slack:C0123456789]   # where standups and alerts go
schedule:
  timezone: Europe/Berlin
  standup_prompt: "09:30"
  retro_prep: "fri@15:00"
```

**3. Connect your tracker and chat app(s)** in `.env`, for example:

```env
ANTHROPIC_API_KEY=...
JIRA_BASE_URL=https://acme.atlassian.net
JIRA_EMAIL=bot@acme.io
JIRA_API_TOKEN=...
JIRA_PROJECT_KEY=PAY
SLACK_BOT_TOKEN=xoxb-...
SLACK_SIGNING_SECRET=...
```

**4. Check and run:**

```text
$ scrumbot doctor
[ok]   Team profile: config/team.yaml
[ok]   Team: Payments Team (6 members, tz Europe/Berlin)
[ok]   Tracker: jira - 84 items, 3 sprints
[ok]   Brain: anthropic:claude-sonnet-5-5 with 23 tools
[ok]   Autonomy: confirm
[ok]   Surfaces: Slack, REST API, Tracker webhooks
[ok]   Scheduler: standup_prompt, standup_followup, standup_digest, health_check, retro_prep -> slack:C0123456789

$ scrumbot run
```

## Deploy

One container runs every surface: chat platforms, REST API, webhooks, scheduler
and optionally MCP over HTTP.

```bash
cp .env.example .env                              # keys and tokens
cp config/team.example.yaml config/team.yaml      # your team, schedule, rules
docker compose up -d                              # data persists in a volume
docker compose run --rm scrumbot demo             # optional: load a sample sprint
```

- Expose port `8080` (HTTPS through your load balancer or ingress) for Slack,
  Teams, Telegram webhooks, the REST API and tracker webhooks. Discord and
  Telegram polling need no inbound access.
- `GET /health` is the liveness probe (also wired into the image's `HEALTHCHECK`).
- Conversation memory is in-process by default; set `MONGO_DB_URL` to keep it
  across restarts. Team memory (standups, decisions, actions) is always persisted.
- Choose the image's integrations with `--build-arg EXTRAS="openai,mcp"`.

## CLI

| Command | What it does |
| --- | --- |
| `scrumbot init` | Scaffold `.env`, `config/team.yaml`, `config/mcp_servers.yaml` |
| `scrumbot demo [--reset]` | Load a demo sprint into the built-in board |
| `scrumbot chat [--user NAME]` | Talk to ScrumBot in the terminal |
| `scrumbot health` | Instant sprint health report (no AI) |
| `scrumbot doctor` | Check configuration and connectivity |
| `scrumbot run [--no-discord] [--no-gateway] [--no-scheduler] [--mcp]` | Start everything configured |
| `scrumbot mcp [--transport stdio\|http\|sse]` | Serve ScrumBot over MCP |

The REST API is documented interactively at `/docs`. Key settings are listed in
[`.env.example`](.env.example) and explained in the [integrations guide](docs/integrations.md).

## Extend it

- **New tracker:** implement `list_items()` (and optionally writes) on the
  `Tracker` port. That's about 100 lines over the bundled resilient HTTP client.
- **New chat platform:** turn its events into `IncomingMessage` and call
  `app.conversation.handle()`.
- **New brain tools:** add a function in `scrumbot/brain/tools.py`, or connect
  any MCP server in `config/mcp_servers.yaml` with no code.

Walkthroughs are in [docs/architecture.md](docs/architecture.md#extending-scrumbot).

## Upgrading from v3

- `python main.py --mode discord|mcp|both` still works (it maps to `scrumbot run`
  and `scrumbot mcp`).
- `DISCORD_TOKEN`, `NOTIFY_CHANNEL_ID`, `STANDUP_CHANNEL_ID`, `DEVOPS_*`,
  `BOT_API_KEY`, `WEBHOOK_SECRET`/`WEBHOOK_PORT` and `/webhooks/devops` are all
  still honoured.
- The custom DevOps API is used when `DEVOPS_API_URL` is set. v3 defaulted to
  `http://localhost:8000/api`, so set it explicitly if you relied on that default.
- The model now defaults to `auto` (the first provider with a key). Set
  `SCRUM_AGENT_MODEL` to pin one.

## Development

```bash
uv venv && uv pip install -e ".[dev,anthropic,openai,discord,mcp]"
pytest          # offline: trackers, platforms and the LLM are all simulated
ruff check .
```

The suite covers the analytics, every tracker adapter against recorded API
shapes, every platform's signature checks, the agent loop with a scripted model
(tool use, grounding, two-turn confirmations, budgets), the council, the
scheduler, the MCP server and client, and the CLI.

## License

[MIT](LICENSE). Use it at work, fork it, ship it to your customers.
