"""LLM factory: any provider, one setting.

``SCRUM_AGENT_MODEL`` accepts:

* ``auto`` (default) -- the first provider whose key is configured
  (Anthropic, OpenAI, Google, Azure OpenAI), else local Ollama.
* ``provider:model`` -- explicit and unambiguous:
  ``anthropic:claude-sonnet-5-5``, ``openai:gpt-5.6-sol``,
  ``google:gemini-flash-latest``, ``ollama:llama3.1``,
  ``nvidia:meta/llama-3.1-70b-instruct``, ``azure:<deployment>``,
  ``bedrock:<model-id>``.
* bare names, routed by shape for backwards compatibility: ``claude-*``,
  ``gpt-*``/``o3``..., ``gemini-*``, ``ollama/<model>``, ``vendor/model`` (NIM).

``OPENAI_BASE_URL`` turns the OpenAI route into any OpenAI-compatible endpoint
(Groq, Together, OpenRouter, vLLM, LM Studio, LiteLLM...). Provider packages are
imported lazily, so you install only the one you use.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from scrumbot.config import Settings, get_settings

DEFAULT_MODELS = {
    "anthropic": "claude-sonnet-5-5",
    "openai": "gpt-5.6-sol",
    "google": "gemini-flash-latest",
    "ollama": "llama3.1",
}
PROVIDERS = ("anthropic", "openai", "google", "ollama", "nvidia", "azure", "bedrock")
_INSTALL_HINT = {
    "anthropic": "langchain-anthropic (pip install 'scrumbot[anthropic]')",
    "openai": "langchain-openai (pip install 'scrumbot[openai]')",
    "nvidia": "langchain-openai (pip install 'scrumbot[openai]')",
    "azure": "langchain-openai (pip install 'scrumbot[openai]')",
    "google": "langchain-google-genai (pip install 'scrumbot[google]')",
    "ollama": "langchain-ollama (pip install 'scrumbot[ollama]')",
    "bedrock": "langchain-aws (pip install 'scrumbot[bedrock]')",
}


def _maybe(name: str, value: Optional[Any]) -> Dict[str, Any]:
    """Include ``{name: value}`` only when set (so libraries keep their env fallbacks)."""
    return {name: value} if value not in (None, "") else {}


def resolve_model(model: Optional[str] = None, settings: Optional[Settings] = None) -> Tuple[str, str]:
    """Return ``(provider, model)`` for a model spec without building anything."""
    settings = settings or get_settings()
    spec = (model or settings.scrum_agent_model or "auto").strip()

    if spec.lower() == "auto":
        if settings.anthropic_api_key:
            return "anthropic", DEFAULT_MODELS["anthropic"]
        if settings.openai_api_key:
            return "openai", DEFAULT_MODELS["openai"]
        if settings.google_api_key:
            return "google", DEFAULT_MODELS["google"]
        if settings.ollama_base_url:
            return "ollama", DEFAULT_MODELS["ollama"]
        raise RuntimeError(
            "No LLM configured. Set one of ANTHROPIC_API_KEY, OPENAI_API_KEY, GOOGLE_API_KEY or "
            "OLLAMA_BASE_URL (or SCRUM_AGENT_MODEL=provider:model for Azure, Bedrock, NVIDIA)."
        )

    if ":" in spec:
        provider, _, name = spec.partition(":")
        if provider.lower() in PROVIDERS and name:
            return provider.lower(), name

    lowered = spec.lower()
    if lowered.startswith("ollama/"):
        return "ollama", spec.split("/", 1)[1]
    if lowered.startswith(("anthropic.", "us.anthropic.", "eu.anthropic.", "amazon.", "meta.", "mistral.")):
        return "bedrock", spec
    if "claude" in lowered:
        return "anthropic", spec
    if "gemini" in lowered:
        return "google", spec
    if lowered.startswith(("gpt", "o1", "o3", "o4", "chatgpt")) or "openai" in lowered:
        return "openai", spec
    if "/" in spec:
        return "nvidia", spec
    raise ValueError(
        f"Unsupported model {spec!r}. Use 'auto' or 'provider:model', e.g. "
        "'anthropic:claude-sonnet-5-5', 'openai:gpt-5.6-sol', 'ollama:llama3.1'."
    )


def get_llm(model_name: Optional[str] = None, settings: Optional[Settings] = None):
    """Build a LangChain chat model for ``model_name`` (or the configured one)."""
    settings = settings or get_settings()
    provider, model = resolve_model(model_name, settings)
    common = _maybe("temperature", settings.scrum_agent_temperature)
    try:
        return _build(provider, model, settings, common)
    except ImportError as exc:
        raise RuntimeError(f"Model provider '{provider}' needs {_INSTALL_HINT[provider]}.") from exc


def _build(provider: str, model: str, settings: Settings, common: Dict[str, Any]):
    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(
            model=model, max_tokens=4096, **common, **_maybe("api_key", settings.anthropic_api_key)
        )
    if provider == "openai":
        from langchain_openai import ChatOpenAI

        responses = settings.openai_use_responses_api
        if responses is None and settings.openai_base_url:
            responses = False  # compatible servers implement /chat/completions, rarely /responses
        return ChatOpenAI(
            model=model,
            **common,
            **_maybe("api_key", settings.openai_api_key),
            **_maybe("base_url", settings.openai_base_url),
            **_maybe("use_responses_api", responses),
        )
    if provider == "google":
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=model, **common, **_maybe("google_api_key", settings.google_api_key)
        )
    if provider == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(model=model, base_url=settings.ollama_base_url or "http://localhost:11434", **common)
    if provider == "nvidia":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=model,
            base_url="https://integrate.api.nvidia.com/v1",
            use_responses_api=False,
            **common,
            **_maybe("api_key", settings.nvidia_api_key),
        )
    if provider == "azure":
        from langchain_openai import AzureChatOpenAI

        return AzureChatOpenAI(
            azure_deployment=model,
            api_version=settings.azure_openai_api_version,
            **common,
            **_maybe("azure_endpoint", settings.azure_openai_endpoint),
            **_maybe("api_key", settings.azure_openai_api_key),
        )
    if provider == "bedrock":
        from langchain_aws import ChatBedrockConverse

        return ChatBedrockConverse(model=model, **common, **_maybe("region_name", settings.aws_region))
    raise ValueError(f"unknown provider {provider!r}")
