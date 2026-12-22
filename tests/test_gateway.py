"""HTTP gateway: REST API auth, platform signature checks and tracker webhooks."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import httpx
import pytest

from scrumbot.channels.slack import SlackClient, verify_signature
from scrumbot.channels.teams import verify_hmac
from scrumbot.channels.telegram import TelegramClient
from scrumbot.gateway import create_gateway, format_tracker_event


class Recorder:
    """An httpx MockTransport that records outbound calls to chat APIs."""

    def __init__(self, responder=None) -> None:
        self.requests: list = []
        self.responder = responder or (lambda request: httpx.Response(200, json={"ok": True, "result": {}}))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responder(request)

    def bodies(self):
        return [json.loads(r.content) for r in self.requests if r.content]


def _client(gateway) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway), base_url="http://test")


AUTH = {"Authorization": "Bearer test-token"}


async def test_health_and_api_auth(demo_app) -> None:
    async with _client(create_gateway(demo_app)) as http:
        assert (await http.get("/health")).json()["status"] == "ok"
        assert (await http.get("/v1/info")).status_code == 401
        assert (await http.get("/v1/info", headers={"Authorization": "Bearer wrong"})).status_code == 401
        info = (await http.get("/v1/info", headers=AUTH)).json()
        assert info["tracker"] == "local" and "standup" in info["commands"]


async def test_api_is_disabled_without_a_token(demo_app) -> None:
    demo_app.settings.api_token = None
    async with _client(create_gateway(demo_app)) as http:
        assert (await http.get("/v1/info", headers=AUTH)).status_code == 503


async def test_rest_api_endpoints(demo_app) -> None:
    async with _client(create_gateway(demo_app)) as http:
        health = (await http.get("/v1/sprint/health", headers=AUTH)).json()
        assert health["snapshot"]["sprint"]["name"] == "Sprint 7" and health["risks"]
        markdown = (await http.get("/v1/sprint/health?format=markdown", headers=AUTH)).json()["markdown"]
        assert markdown.startswith("**Test Team")
        assert (await http.post("/v1/commands/risks", headers=AUTH, json={})).json()["reply"].startswith("- [HIGH]")
        assert (await http.post("/v1/commands/nope", headers=AUTH, json={})).status_code == 404

        posted = await http.post("/v1/standups", headers=AUTH, json={"person": "bob", "yesterday": "a", "today": "b"})
        assert posted.status_code == 200
        updates = (await http.get("/v1/standups", headers=AUTH)).json()["updates"]
        assert updates[0]["person"] == "Bob Martin"

        await http.post("/v1/action-items", headers=AUTH, json={"description": "Fix CI", "owner": "Chen"})
        assert (await http.get("/v1/action-items", headers=AUTH)).json()["action_items"][0]["owner"] == "Chen"
        chat = (await http.post("/v1/chat", headers=AUTH, json={"message": "risks"})).json()
        assert "[HIGH]" in chat["reply"]
        assert (await http.get("/v1/workload", headers=AUTH)).json()["members"][0]["name"] == "Bob Martin"
        assert "velocity" in (await http.get("/v1/flow", headers=AUTH)).json()


def _slack_headers(secret: str, body: bytes, ts: int | None = None) -> dict:
    ts = ts or int(time.time())
    sig = "v0=" + hmac.new(secret.encode(), f"v0:{ts}:{body.decode()}".encode(), hashlib.sha256).hexdigest()
    return {"X-Slack-Request-Timestamp": str(ts), "X-Slack-Signature": sig, "Content-Type": "application/json"}


def test_slack_signature_rejects_replays() -> None:
    body = b'{"a":1}'
    headers = _slack_headers("s3cret", body, ts=1_700_000_000)
    assert verify_signature("s3cret", headers["X-Slack-Request-Timestamp"], body, headers["X-Slack-Signature"], now=1_700_000_010)
    assert not verify_signature("s3cret", headers["X-Slack-Request-Timestamp"], body, headers["X-Slack-Signature"], now=1_700_001_000)
    assert not verify_signature("other", headers["X-Slack-Request-Timestamp"], body, headers["X-Slack-Signature"], now=1_700_000_010)


async def test_slack_events_and_commands(demo_app) -> None:
    secret = "slack-secret"
    demo_app.settings.slack_signing_secret = secret

    def slack_api(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/users.info"):
            return httpx.Response(200, json={"ok": True, "user": {"profile": {"display_name": "alice"}}})
        return httpx.Response(200, json={"ok": True})

    recorder = Recorder(slack_api)
    slack = SlackClient("xoxb-test", client=httpx.AsyncClient(base_url="https://slack.com/api", transport=httpx.MockTransport(recorder)))
    async with _client(create_gateway(demo_app, slack=slack)) as http:
        challenge = json.dumps({"type": "url_verification", "challenge": "abc"}).encode()
        assert (await http.post("/slack/events", content=challenge, headers=_slack_headers(secret, challenge))).json() == {"challenge": "abc"}
        assert (await http.post("/slack/events", content=challenge, headers=_slack_headers("wrong", challenge))).status_code == 401

        event = json.dumps({"type": "event_callback", "event": {
            "type": "app_mention", "text": "<@UBOT> health", "user": "UALICE", "channel": "C1", "ts": "1.0"}}).encode()
        assert (await http.post("/slack/events", content=event, headers=_slack_headers(secret, event))).status_code == 200

        form = urlencode({"command": "/scrum", "text": "risks", "channel_id": "C1", "user_id": "UALICE",
                          "user_name": "alice", "response_url": "https://hooks.slack.com/commands/1"}).encode()
        headers = {**_slack_headers(secret, form), "Content-Type": "application/x-www-form-urlencoded"}
        assert (await http.post("/slack/commands", content=form, headers=headers)).json()["text"] == "On it..."
    await demo_app.queue.queue.join()

    posted = [b for b in recorder.bodies() if b.get("channel") == "C1"]
    assert posted and "*Test Team" in posted[0]["text"] and posted[0]["thread_ts"] == "1.0"  # mrkdwn, threaded
    responded = [b for b in recorder.bodies() if b.get("response_type") == "in_channel"]
    assert responded and "[HIGH]" in responded[0]["text"]


async def test_telegram_webhook_requires_secret(demo_app) -> None:
    demo_app.settings.telegram_webhook_secret = "tg-secret"

    def telegram_api(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getMe"):
            return httpx.Response(200, json={"ok": True, "result": {"id": 42, "username": "scrum_bot"}})
        return httpx.Response(200, json={"ok": True, "result": {}})

    recorder = Recorder(telegram_api)
    telegram = TelegramClient("123:abc", client=httpx.AsyncClient(base_url="https://api.telegram.org/bot123:abc",
                                                                  transport=httpx.MockTransport(recorder)))
    update = {"update_id": 1, "message": {"message_id": 7, "date": 0, "text": "/health@scrum_bot",
                                          "chat": {"id": -100, "type": "group"}, "from": {"id": 5, "username": "dana"}}}
    async with _client(create_gateway(demo_app, telegram=telegram)) as http:
        assert (await http.post("/telegram/webhook", json=update)).status_code == 401
        ok = await http.post("/telegram/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": "tg-secret"})
        assert ok.status_code == 200
    await demo_app.queue.queue.join()
    sent = [b for b in recorder.bodies() if "text" in b]
    assert sent and sent[0]["chat_id"] == "-100" and "Sprint 7" in sent[0]["text"] and "**" not in sent[0]["text"]


async def test_teams_outgoing_webhook(demo_app) -> None:
    secret = base64.b64encode(b"teams-key").decode()
    demo_app.settings.teams_hmac_secret = secret
    activity = json.dumps({"type": "message", "text": "<at>ScrumBot</at> risks", "from": {"name": "Chen Wei"},
                           "conversation": {"id": "19:abc;messageid=1"}}).encode()
    signature = "HMAC " + base64.b64encode(hmac.new(b"teams-key", activity, hashlib.sha256).digest()).decode()
    assert verify_hmac(secret, activity, signature)
    async with _client(create_gateway(demo_app)) as http:
        bad = await http.post("/teams/messages", content=activity, headers={"Authorization": "HMAC bad"})
        assert bad.status_code == 401
        good = await http.post("/teams/messages", content=activity,
                               headers={"Authorization": signature, "Content-Type": "application/json"})
        assert good.json()["type"] == "message" and "[HIGH]" in good.json()["text"]


async def test_tracker_webhooks(demo_app) -> None:
    sent: list = []

    async def sender(channel, text):
        sent.append(text)

    demo_app.notifications.register("test", sender)
    demo_app.team.notify = ["test:room"]
    jira = {"webhookEvent": "jira:issue_updated", "user": {"displayName": "Alice"},
            "issue": {"key": "PAY-7", "fields": {"summary": "Refunds"}},
            "changelog": {"items": [{"field": "status", "fromString": "To Do", "toString": "In Progress"}]}}
    body = json.dumps(jira).encode()
    github_sig = "sha256=" + hmac.new(b"hook-secret", body, hashlib.sha256).hexdigest()
    async with _client(create_gateway(demo_app)) as http:
        assert (await http.post("/webhooks/tracker", content=body)).status_code == 401
        resp = await http.post("/webhooks/tracker", content=body,
                               headers={"X-Hub-Signature-256": github_sig, "Content-Type": "application/json"})
        assert resp.json() == {"ok": True, "announced": True}
        legacy = await http.post("/webhooks/devops", json={"event": "task.updated", "node": {"title": "Deploy", "status": "done"}},
                                 headers={"X-Webhook-Secret": "hook-secret"})
        assert legacy.status_code == 200
    await demo_app.queue.queue.join()
    assert sent[0] == "**PAY-7** Refunds - moved To Do -> **In Progress** by Alice"
    assert "Deploy" in sent[1]


@pytest.mark.parametrize(
    ("payload", "headers", "expected"),
    [
        ({"webhookEvent": "jira:issue_updated", "issue": {"key": "A-1", "fields": {}}, "changelog": {"items": [{"field": "summary"}]}}, {}, None),
        ({"action": "opened", "issue": {"number": 4, "title": "Crash"}, "sender": {"login": "bob"}}, {"x-github-event": "issues"}, "**#4** Crash - opened by bob"),
        ({"action": "edited", "issue": {"number": 4}, "sender": {}}, {"x-github-event": "issues"}, None),
        ({"type": "Issue", "action": "update", "data": {"identifier": "ENG-9", "title": "Cache", "state": {"name": "Done"}},
          "updatedFrom": {"stateId": "x"}, "actor": {"name": "Chen"}}, {}, "**ENG-9** Cache - moved to **Done** by Chen"),
        ({"type": "Issue", "action": "update", "data": {"identifier": "ENG-9"}, "updatedFrom": {"title": "x"}}, {}, None),
        ({"eventType": "workitem.updated", "resource": {"workItemId": 12, "fields": {"System.State": {"oldValue": "New", "newValue": "Active"}},
          "revision": {"fields": {"System.Title": "Login"}}}}, {}, "**12** Login - updated -> **Active**"),
    ],
)
def test_format_tracker_event(payload, headers, expected) -> None:
    assert format_tracker_event(payload, headers) == expected
