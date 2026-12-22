"""Settings, team profile and LLM routing."""
from __future__ import annotations

import pytest

from scrumbot.config import Settings
from scrumbot.llm import get_llm, resolve_model
from scrumbot.team import load_team_profile


def test_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.scrum_agent_model == "auto"
    assert settings.autonomy == "confirm"
    assert settings.mcp_transport == "stdio"
    assert settings.resolved_tracker() == "local"


def test_legacy_env_names_still_work(monkeypatch) -> None:
    monkeypatch.setenv("WEBHOOK_PORT", "9999")
    monkeypatch.setenv("DEVOPS_API_URL", "https://api.example.com/api")
    monkeypatch.setenv("BOT_API_KEY", "k")
    settings = Settings(_env_file=None)
    assert settings.gateway_port == 9999
    assert settings.resolved_tracker() == "devops"


def test_tracker_auto_detection(monkeypatch) -> None:
    monkeypatch.setenv("LINEAR_API_KEY", "lin_api_x")
    assert Settings(_env_file=None).resolved_tracker() == "local"  # incomplete config is ignored
    monkeypatch.setenv("LINEAR_TEAM_KEY", "ENG")
    assert Settings(_env_file=None).resolved_tracker() == "linear"
    monkeypatch.setenv("TRACKER", "local")
    assert Settings(_env_file=None).resolved_tracker() == "local"


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("anthropic:claude-sonnet-5-5", ("anthropic", "claude-sonnet-5-5")),
        ("openai:gpt-5.6-sol", ("openai", "gpt-5.6-sol")),
        ("ollama:llama3.1", ("ollama", "llama3.1")),
        ("claude-sonnet-5-5", ("anthropic", "claude-sonnet-5-5")),  # v3-style bare names
        ("gemini-flash-latest", ("google", "gemini-flash-latest")),
        ("gpt-4o", ("openai", "gpt-4o")),
        ("us.anthropic.claude-sonnet-5-5-v1:0", ("bedrock", "us.anthropic.claude-sonnet-5-5-v1:0")),
        ("meta/llama-3.1-70b-instruct", ("nvidia", "meta/llama-3.1-70b-instruct")),
    ],
)
def test_resolve_model(spec, expected) -> None:
    assert resolve_model(spec, Settings(_env_file=None)) == expected


def test_auto_picks_configured_provider(monkeypatch) -> None:
    with pytest.raises(RuntimeError, match="No LLM configured"):
        resolve_model("auto", Settings(_env_file=None))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert resolve_model("auto", Settings(_env_file=None))[0] == "openai"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    assert resolve_model("auto", Settings(_env_file=None))[0] == "anthropic"


@pytest.mark.parametrize(
    ("base_url", "override", "expected"),
    [
        (None, None, True),  # real OpenAI: left to the library, which needs Responses for this model
        ("http://localhost:1234/v1", None, False),  # compatible servers speak Chat Completions
        ("http://proxy.internal/v1", True, True),  # explicit opt-in still wins
    ],
)
def test_openai_compatible_endpoints_use_chat_completions(base_url, override, expected) -> None:
    pytest.importorskip("langchain_openai")
    settings = Settings(
        _env_file=None, openai_api_key="sk-test", openai_base_url=base_url, openai_use_responses_api=override
    )
    assert get_llm("openai:gpt-5.6-sol", settings).use_responses_api is expected


def test_unknown_model_raises() -> None:
    with pytest.raises(ValueError):
        resolve_model("mystery-model-9000", Settings(_env_file=None))


def test_team_profile_yaml(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CHAT_HOOK", "https://hooks.example.com/abc")
    path = tmp_path / "team.yaml"
    path.write_text(
        """
name: Payments
wip_limit_per_person: 2
members:
  - name: Alice Kim
    handles: { slack: UALICE }
  - name: Priya Shah
    role: Product Owner
status_map:
  "Ready for QA": in_review
notify:
  - webhook:${CHAT_HOOK}
schedule:
  timezone: Europe/Berlin
  standup_prompt: "09:00"
working_agreements:
""",
        encoding="utf-8",
    )
    team = load_team_profile(str(path))
    assert team.name == "Payments" and team.wip_limit_per_person == 2
    assert team.notify == ["webhook:https://hooks.example.com/abc"]
    assert team.resolve_speaker("slack", "UALICE", "whoever").name == "Alice Kim"
    assert team.canonical_name("alice") == "Alice Kim"
    assert team.find_member("Priya").delivers is False
    assert team.schedule.timezone == "Europe/Berlin"
    assert team.working_agreements == []  # empty YAML key is treated as unset


def test_missing_team_profile_uses_defaults(tmp_path) -> None:
    team = load_team_profile(str(tmp_path / "nope.yaml"))
    assert team.members == [] and team.sprint_length_days == 14
