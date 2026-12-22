# Architecture

ScrumBot is built so that **behaviour lives in one place** and everything else
is an adapter. Adding a chat platform or a work tracker never touches the brain,
and changing the brain never touches an integration.

```mermaid
flowchart LR
    subgraph Surfaces["Surfaces (transport only)"]
        Slack & Teams & Discord & Telegram & REST["REST API"] & MCP["MCP server"] & CLI & Sched["Scheduler"]
    end
    subgraph Core["Brain and services"]
        Conv["ConversationService"]
        Agent["ScrumAgent<br/>(LangGraph)"]
        Council["Decision council"]
        Guard["ActionGuard<br/>(autonomy)"]
        Board["Board<br/>(cache + status map)"]
        Analytics["Analytics<br/>(deterministic)"]
        Memory["TeamMemory<br/>(SQLite)"]
        Hub["NotificationHub"]
    end
    subgraph Trackers["Tracker adapters"]
        Jira & Linear & GitHub & Azure["Azure Boards"] & Custom["Custom API"] & Local["Built-in board"]
    end
    Surfaces --> Conv --> Agent
    Agent --> Board & Memory & Guard & Council
    Board --> Analytics
    Board --> Trackers
    Sched --> Hub --> Surfaces
```

## Layers

| Layer | Package | Responsibility |
| --- | --- | --- |
| Domain | `scrumbot/core/models.py` | One neutral model for every tool: `WorkItem`, `Sprint`, five workflow states |
| Analytics | `scrumbot/core/analytics.py` | Pure functions: progress vs time, forecast, risks, health score, workload/WIP, flow metrics, velocity, readiness, capacity planning |
| Board service | `scrumbot/core/board.py` | Cached snapshot of the tracker, `status_map` overrides, cache invalidation on writes and webhooks |
| Trackers | `scrumbot/trackers/` | Adapters behind a small `Tracker` port |
| Brain | `scrumbot/brain/` | Agent loop, tools, per-turn briefing, write guardrails, grounding, council, insights |
| Memory | `scrumbot/memory/` | Standups, decisions, action items, alert dedupe, usage metering, scheduler runs; optional semantic chat history |
| Channels | `scrumbot/channels/` | `ConversationService` (all behaviour) plus thin transports for each platform; `NotificationHub` for outbound |
| Composition | `scrumbot/app.py`, `runtime.py`, `gateway.py`, `cli.py` | Wiring, lifecycle, the HTTP gateway and the CLI |

## Why the numbers are deterministic

Language models are good at judgement and poor at arithmetic and recall. So
ScrumBot computes everything measurable in plain Python: percent complete,
days left, forecast, WIP per person, idle time, cycle time, velocity and risk
detection. The model receives those results through tools and the per-turn
briefing. Its job is to **interpret and coach**, not to count. The same numbers
back the instant commands (`health`, `risks`), the REST API and the scheduler,
which is why those work with no LLM at all.

## One conversational turn

1. A platform adapter converts its event into an `IncomingMessage` and calls
   `ConversationService.handle()`.
2. Instant commands (`health`, `risks`, `actions`, `update`, `help`) are answered
   right away from analytics and memory. Ceremonies and free-form questions go to
   the agent. `decide` convenes the council.
3. `ScrumAgent.ask()`:
   - enforces the daily token budget;
   - serialises turns per conversation (no interleaved replies) and increments
     the turn counter;
   - sets a `ConversationContext` (platform, channel, speaker, turn) that tools
     read, so attribution and permissions never depend on the model;
   - builds a **briefing**: local time, team, autonomy level, who is speaking,
     a live board summary (or an explicit "board unavailable", never zeros),
     overdue action items, today's standups, roster, working agreements, Definition
     of Done, pending confirmations and platform formatting hints;
   - runs the LangGraph loop (model <-> tools). History is trimmed at whole-turn
     boundaries and older tool results are compacted to keep token use bounded.
     Fallback models take over on provider errors.
4. **Grounding.** Every item key in the reply is checked against the board. If
   the model cites an item that doesn't exist, it is asked once to correct itself.
   Anything still unverifiable is flagged to the reader, not passed off as fact.
5. **Outbound hygiene.** A reply containing template placeholders (`[Your Name]`,
   `{{field}}`) gets one rewrite pass. Leaked tool JSON and citation artefacts
   are stripped, and proactive messages with placeholders are blocked outright.

## Autonomy and write safety

`AUTONOMY` controls what the brain may change on the board:

| Level | Behaviour |
| --- | --- |
| `read_only` | Advises only; write tools refuse. |
| `confirm` (default) | Writes are *proposed* with an action id. They run only when a human confirms **in a later message in the same conversation**, within 30 minutes. The model can't confirm its own proposal, and nobody can confirm from another channel. |
| `autonomous` | Writes run directly and are reported. |

The guard enforces this in code, not in the prompt.

## The decision council

`decide <question>` (or the `deliberate` tool) sends one question to four
seats: Delivery, Risk, Product and Team. Each seat sees the same facts pack,
built from live board numbers, recent decisions and open action items. A chair
then reconciles their positions into a single ruling, and the decision can be
logged to team memory. If a seat fails, it is reported as unavailable rather
than silently dropped.

## Proactive behaviour

`Scheduler` reads `schedule:` from the team profile and runs in the team's
timezone on its workdays:

| Job | What it does |
| --- | --- |
| `standup_prompt` | Asks for updates |
| `standup_followup` | Nudges members who haven't posted, @mentioning them on each platform and listing their in-flight items |
| `standup_digest` | Synthesises the standup |
| `health_check` | Posts new or changed risks only (deduplicated per risk fingerprint) |
| `planning_prep`, `review_prep`, `retro_prep` | Weekly ceremony preparation (`"fri@14:00"`) |

Runs are recorded in SQLite *before* they execute. A restart never double-posts,
and a job missed within 90 minutes catches up. Outbound messages are also
deduplicated, so multiple replicas or a crash loop don't spam a channel.

## Extending ScrumBot

### Adding a tracker

Implement the port in `scrumbot/trackers/base.py`. Only `list_items` is
required; anything you leave out raises `NotSupported`, which the brain explains
to users in plain language.

```python
from scrumbot.core.models import WorkItem, normalize_state, parse_dt
from scrumbot.http import HttpApi
from scrumbot.trackers.base import Tracker


class AcmeTracker(Tracker):
    name = "acme"
    capabilities = frozenset()  # read-only to start

    def __init__(self, api: HttpApi) -> None:
        self.api = api

    async def list_items(self) -> list[WorkItem]:
        rows = await self.api.get("/tickets", params={"updated_within_days": 45})
        return [
            WorkItem(
                id=str(r["id"]), key=r["code"], title=r["title"], status=r["status"],
                state=normalize_state(r["status"]), assignee=r.get("owner"),
                points=r.get("estimate"), updated_at=parse_dt(r["updated_at"]),
            )
            for r in rows
        ]

    async def aclose(self) -> None:
        await self.api.aclose()
```

Then register it in `scrumbot/trackers/__init__.py`. `HttpApi` gives you pooled
connections, retries with backoff on 429/5xx, and readable error messages.
Analytics, risks, the brain, every chat platform, the REST API and MCP work with
the new tracker immediately.

### Adding a chat platform

A platform only needs to turn its events into `IncomingMessage` and send back
the reply:

```python
reply = await app.conversation.handle(
    IncomingMessage(text=text, platform="zulip", channel_id=stream, user_id=uid, user_name=name)
)
```

To receive proactive messages, register a sender:
`app.notifications.register("zulip", send_fn)`. Then `zulip:<stream>` works as a
`notify` target.

### Adding brain tools

Add a function to `build_tools()` in `scrumbot/brain/tools.py`, or connect an
external MCP server in `config/mcp_servers.yaml` with no code at all.

## Data and privacy

- **Stays on your infrastructure:** standups, decisions, action items, usage,
  and the built-in board, all in one SQLite file (`DATABASE_PATH`).
- **Sent to your chosen LLM provider:** the conversation turn, the briefing
  (board summary, roster names) and tool results. Use Ollama or a private
  OpenAI-compatible endpoint to keep everything in-house.
- **Leaves only for your configured endpoints:** your tracker, your chat
  platforms and your webhooks. There is no telemetry.
