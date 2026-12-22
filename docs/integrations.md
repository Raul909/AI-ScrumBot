# Integrations guide

ScrumBot switches an integration on when its settings are present. Everything
here goes in `.env` (secrets, infrastructure) or `config/team.yaml` (how your
team works). Run `scrumbot doctor` after any change: it checks each piece and
tells you what is missing.

- [Chat platforms](#chat-platforms): Slack, Microsoft Teams, Discord, Telegram, Google Chat, Mattermost and others
- [Work trackers](#work-trackers): Jira, Linear, GitHub Issues, Azure Boards, a custom API, or the built-in board
- [AI models](#ai-models)
- [MCP: use ScrumBot from Claude, Cursor, VS Code...](#mcp-use-scrumbot-from-ai-tools)
- [MCP: give ScrumBot more tools](#mcp-give-scrumbot-more-tools)
- [REST API, Zapier, n8n, Power Automate](#rest-api-and-automation-tools)
- [Tracker webhooks (live board events)](#tracker-webhooks)

Most platforms call ScrumBot over HTTPS, so production deployments need a
public URL pointing at the gateway (port `8080` by default). Telegram and
Discord work without one.

---

## Chat platforms

You can enable any combination. They all share one brain, memory and board.

### Slack

1. Create an app at <https://api.slack.com/apps> -> *From scratch*.
2. **OAuth & Permissions** -> bot token scopes: `app_mentions:read`, `chat:write`,
   `im:history`, `users:read`, `commands`. Install it to your workspace.
3. **Event Subscriptions** -> enable, Request URL `https://<host>/slack/events`,
   bot events `app_mention` and `message.im`.
4. **Slash Commands** -> create `/scrum` with Request URL `https://<host>/slack/commands`.
5. **App Home** -> allow users to send messages to the app (enables DMs).

```env
SLACK_BOT_TOKEN=xoxb-...
SLACK_SIGNING_SECRET=...      # Basic Information -> App Credentials
```

Use it with `@ScrumBot what's blocking us?`, a DM, or `/scrum standup`. Replies go
in a thread. Every request is verified with the signing secret, and replays older
than five minutes are rejected.

### Microsoft Teams

Teams works through an outgoing webhook, so you don't need an Azure Bot registration.

1. In the team: **... -> Manage team -> Apps -> Create an outgoing webhook**.
2. Callback URL `https://<host>/teams/messages`; copy the security token it shows.
3. Optional but recommended: in the channel, add an **Incoming Webhook** (or a
   Workflows "post to a channel when a webhook request is received" flow) and copy
   its URL. ScrumBot posts proactive messages there, plus any answer that takes
   longer than Teams' 5-second reply limit.

```env
TEAMS_HMAC_SECRET=<security token>
TEAMS_WEBHOOK_URL=https://...       # optional, see step 3
```

```yaml
# config/team.yaml
notify:
  - teams
```

Mention `@ScrumBot health` in the channel.

### Discord

1. Create an application at <https://discord.com/developers/applications> -> **Bot**.
2. Enable the **Message Content** intent (needed to read @mentions and DMs).
3. Invite it with scopes `bot` and `applications.commands` and permissions to
   read and send messages.

```env
DISCORD_TOKEN=...
```

Install the extra: `pip install "scrumbot[discord]"`. Slash commands are
registered automatically: `/ask`, `/standup`, `/update`, `/health`, `/risks`,
`/board`, `/workload`, `/flow`, `/plan`, `/refine`, `/review`, `/retro`,
`/actions`, `/decide`, `/task create`, `/task update`, `/confirm`.

### Telegram

1. Talk to [@BotFather](https://t.me/BotFather), run `/newbot`, copy the token.
2. That's enough. ScrumBot long-polls Telegram, so it works from a laptop with no
   public URL.
3. In production, switch to a webhook:

```env
TELEGRAM_BOT_TOKEN=123456:ABC...
TELEGRAM_WEBHOOK_SECRET=<random string>   # setting this switches to webhook mode
```

```bash
curl "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/setWebhook" \
  -d url=https://<host>/telegram/webhook -d secret_token=$TELEGRAM_WEBHOOK_SECRET
```

In groups ScrumBot answers commands (`/health`), @mentions and replies to its own messages.

### Google Chat, Mattermost, Rocket.Chat, Zulip and other webhook apps

For proactive messages (standup prompts, digests, risk alerts), add the
channel's incoming-webhook URL as a `notify` target. ScrumBot formats the payload
for the platform it detects: Slack, Discord, Teams/Power Automate, Google Chat,
or a generic `{"text": ...}` body.

```yaml
notify:
  - webhook:${GOOGLE_CHAT_WEBHOOK_URL}
  - webhook:https://mattermost.example.com/hooks/abc123
```

For two-way conversation on any other app, call the [REST API](#rest-api-and-automation-tools).

### Where proactive messages go

```yaml
# config/team.yaml
notify:
  - slack:C0123456789          # channel id
  - discord:112233445566778899
  - telegram:-1001234567890    # chat id
  - teams                      # uses TEAMS_WEBHOOK_URL
  - webhook:https://...        # any incoming webhook
```

---

## Work trackers

`TRACKER=auto` (the default) uses the first fully configured tracker, in this
order: Jira, Linear, Azure Boards, GitHub, custom API, then the built-in board.
Set `TRACKER=<name>` to choose one explicitly.

Each adapter maps its tool's workflow onto five states: to do, in progress, in
review, blocked and done. Custom statuses are mapped heuristically. Pin any of
them in the team profile:

```yaml
status_map:
  "Ready for QA": in_review
  "Waiting on Customer": blocked
```

### Jira Cloud

```env
JIRA_BASE_URL=https://your-company.atlassian.net
JIRA_EMAIL=you@company.com
JIRA_API_TOKEN=...                 # https://id.atlassian.com/manage-profile/security/api-tokens
JIRA_PROJECT_KEY=PROJ
# JIRA_JQL=project = PROJ AND sprint in openSprints()   # optional custom scope
# JIRA_STORY_POINTS_FIELD=customfield_10016             # varies per site
```

Sprints come from the board's sprint field. Flagged issues count as blocked.
Status changes go through Jira transitions, so your workflow rules still apply.
If the story points field differs on your site, find its id under
*Settings -> Issues -> Custom fields*.

### Linear

```env
LINEAR_API_KEY=lin_api_...         # Settings -> Security & access -> Personal API keys
LINEAR_TEAM_KEY=ENG
```

Cycles map to sprints. Issues labelled `Blocked` count as blocked.

### GitHub Issues

```env
GITHUB_TOKEN=...                   # fine-grained: Issues read & write, Metadata read
GITHUB_REPO=owner/repo
# GITHUB_API_URL=https://github.example.com/api/v3   # GitHub Enterprise Server
```

Conventions: milestones are sprints (the open milestone with the nearest due
date is the active one). Labels carry everything else:

| Label | Meaning |
| --- | --- |
| `in progress`, `in review`, `blocked` | workflow state (closed = done) |
| `points: 3` or `3 pts` | estimate |
| `priority: high` or `P1` | priority |
| `bug`, `epic`, `enhancement` | type |

### Azure DevOps Boards

```env
AZURE_DEVOPS_ORG_URL=https://dev.azure.com/your-org
AZURE_DEVOPS_PROJECT=Shop
AZURE_DEVOPS_TEAM=Shop Team        # defaults to "<project> Team"
AZURE_DEVOPS_PAT=...               # scope: Work Items (Read & write)
```

Iterations map to sprints. Works with the Agile, Scrum, CMMI and Basic process
templates. The `Blocked` field or tag marks blocked items.

### Custom DevOps API

Your own API works too. ScrumBot v3's backend is supported as-is:

```env
DEVOPS_API_URL=https://api.your-company.com/api
BOT_API_KEY=...
```

To connect a different in-house system, see
[Adding a tracker](architecture.md#adding-a-tracker). It takes about 100 lines.

### Built-in board

When no tracker is configured, ScrumBot runs its own board in SQLite with
sprints, keys like `SB-12`, and full read/write. It suits small teams and
trials. `scrumbot demo` loads a realistic sprint into it.

---

## AI models

`SCRUM_AGENT_MODEL=auto` picks the first provider whose key is set:
Anthropic, OpenAI, Google, then Ollama. You can also name the model explicitly:

| Provider | Example | Needs |
| --- | --- | --- |
| Anthropic | `anthropic:claude-sonnet-5-5` | `ANTHROPIC_API_KEY`, extra `anthropic` |
| OpenAI | `openai:gpt-5.6-sol` | `OPENAI_API_KEY`, extra `openai` |
| Any OpenAI-compatible API (Groq, OpenRouter, Together, vLLM, LM Studio...) | `openai:<model>` | `OPENAI_BASE_URL` + `OPENAI_API_KEY` |
| Google Gemini | `google:gemini-flash-latest` | `GOOGLE_API_KEY`, extra `google` |
| Azure OpenAI | `azure:<deployment>` | `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY` |
| AWS Bedrock | `bedrock:<model id>` | AWS credentials, `AWS_REGION`, extra `bedrock` |
| Ollama (local, private) | `ollama:llama3.1` | `OLLAMA_BASE_URL`, extra `ollama` |
| NVIDIA NIM | `nvidia:meta/llama-3.1-70b-instruct` | `NVIDIA_API_KEY` |

Resilience and cost controls:

```env
SCRUM_AGENT_FALLBACK_MODELS=openai:gpt-5.6-sol,ollama:llama3.1   # tried in order on errors
LLM_DAILY_TOKEN_BUDGET=2000000      # instant commands keep working when it runs out
```

Token usage is tracked per day: `GET /v1/usage`.

---

## MCP: use ScrumBot from AI tools

Claude Desktop, Claude Code, Cursor, VS Code, Windsurf and any other MCP client
can use ScrumBot's brain and your live sprint data. It exposes 11 tools
(`ask_scrum_master`, `run_ceremony`, `sprint_health`, `list_risks`,
`team_workload`, `list_work_items`, `flow_metrics`, `backlog_readiness`,
standups, action items), plus `search_chat_history` when chat history is on,
and a prompt for each ceremony.

`pip install "scrumbot[mcp]"`, then add to your client's MCP config (for Claude
Desktop, `claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "scrumbot": {
      "command": "scrumbot",
      "args": ["mcp"],
      "env": {
        "TEAM_CONFIG_PATH": "/absolute/path/to/config/team.yaml",
        "DATABASE_PATH": "/absolute/path/to/scrumbot.db",
        "JIRA_BASE_URL": "https://your-company.atlassian.net",
        "JIRA_EMAIL": "you@company.com",
        "JIRA_API_TOKEN": "...",
        "JIRA_PROJECT_KEY": "PROJ",
        "ANTHROPIC_API_KEY": "..."
      }
    }
  }
}
```

To share one server across a team, run it over HTTP: `scrumbot mcp --transport http`
(port `MCP_PORT`, default 8765), or `scrumbot run --mcp` alongside the bot.

## MCP: give ScrumBot more tools

Any MCP server can extend the brain: GitHub, Notion, Confluence, your
calendar, an internal knowledge base. `config/mcp_servers.yaml` uses the same
`mcpServers` format as Claude Desktop, so you can paste existing configs:

```yaml
mcpServers:
  github:
    command: npx
    args: ["-y", "@modelcontextprotocol/server-github"]
    env:
      GITHUB_PERSONAL_ACCESS_TOKEN: "${GITHUB_TOKEN}"
  docs:
    url: "https://mcp.internal.example.com/mcp"
    headers:
      Authorization: "Bearer ${DOCS_MCP_TOKEN}"
```

Set `enabled: false` to keep an entry without loading it. `scrumbot doctor`
lists the tools it loaded.

---

## REST API and automation tools

Set `API_TOKEN` to enable `/v1`. Every call needs
`Authorization: Bearer $API_TOKEN`. Interactive docs are at `https://<host>/docs`.

```bash
# Ask anything (conversation memory is kept per conversation_id)
curl -X POST https://<host>/v1/chat -H "Authorization: Bearer $API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message": "What should we drop to hit the sprint goal?", "conversation_id": "pm-portal", "user": "Priya"}'

# Run a ceremony or command
curl -X POST https://<host>/v1/commands/retro -H "Authorization: Bearer $API_TOKEN" \
  -H "Content-Type: application/json" -d '{"args": "focus on our review delays"}'

# Structured data for dashboards
curl https://<host>/v1/sprint/health -H "Authorization: Bearer $API_TOKEN"
curl "https://<host>/v1/sprint/health?format=markdown" -H "Authorization: Bearer $API_TOKEN"
```

| Endpoint | Purpose |
| --- | --- |
| `POST /v1/chat` | Converse with the Scrum Master |
| `POST /v1/commands/{name}` | `standup`, `plan`, `refine`, `review`, `retro`, `board`, `workload`, `flow`, `health`, `risks`, `actions`, `decide`, `update` |
| `GET /v1/sprint/health` | Health score, progress vs time, risks, workload (JSON or markdown) |
| `GET /v1/risks`, `/v1/workload`, `/v1/flow`, `/v1/backlog/readiness` | Analytics |
| `GET/POST /v1/standups` | Read or submit standup updates (e.g. from a form) |
| `GET/POST /v1/action-items` | Team action items |
| `GET /v1/usage` | AI token usage per day |
| `GET /v1/info` | Version, tracker, enabled platforms, available commands |

This is how you connect **Zapier, Make, n8n, Power Automate, Retool**, an
internal portal, a CI pipeline or another bot. For example, a Zap can post
`/v1/commands/standup` to email every morning, or a Google Form can submit
`/v1/standups`.

## Tracker webhooks

Webhooks give you live board events in chat, and they refresh ScrumBot's view
of the board immediately. Set `WEBHOOK_SECRET`, then point your tracker at
`https://<host>/webhooks/tracker`:

| Tracker | How to authenticate |
| --- | --- |
| GitHub | Webhook *secret* = `WEBHOOK_SECRET` (verified via `X-Hub-Signature-256`) |
| Linear | Signing secret = `WEBHOOK_SECRET` (verified via `Linear-Signature`) |
| Jira | Append `?secret=<WEBHOOK_SECRET>` to the URL |
| Azure DevOps | Service hook -> HTTP headers: `X-Webhook-Secret: <WEBHOOK_SECRET>` |
| Anything else | Header `X-Webhook-Secret` |

ScrumBot announces only events that matter (status changes, new and closed
items) to the team's `notify` targets. Edits like title or label changes are
skipped.
