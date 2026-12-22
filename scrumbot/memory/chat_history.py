"""Optional semantic memory of team conversations (``pip install scrumbot[memory]``).

Messages from every connected platform are embedded into an in-process Chroma
store -- with a local ONNX model (fastembed) by default, so no API key and no
network hop -- and the agent can recall "what did we say about the payment
retries last week?". Writes are idempotent (keyed by platform + message id) and
run off the event loop.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from scrumbot.config import Settings

logger = logging.getLogger(__name__)

_DEFAULT_OPENAI_EMBED_MODEL = "text-embedding-3-small"


def _build_embeddings(settings: Settings):
    if settings.embedding_provider == "openai":
        from langchain_openai import OpenAIEmbeddings

        model = (
            settings.embedding_model
            if "/" not in settings.embedding_model
            else _DEFAULT_OPENAI_EMBED_MODEL
        )
        kwargs = {"api_key": settings.openai_api_key} if settings.openai_api_key else {}
        return OpenAIEmbeddings(model=model, **kwargs)

    from langchain_community.embeddings import FastEmbedEmbeddings

    return FastEmbedEmbeddings(model_name=settings.embedding_model)


class ChatHistory:
    """Persist and semantically search chat messages from any platform."""

    def __init__(self, settings: Settings) -> None:
        from langchain_chroma import Chroma

        self._store = Chroma(
            collection_name=settings.chroma_collection,
            persist_directory=settings.chroma_db_path,
            embedding_function=_build_embeddings(settings),
        )
        logger.info("Chat history enabled (%s embeddings).", settings.embedding_provider)

    async def save(
        self,
        *,
        message_id: str,
        platform: str,
        channel: str,
        author: str,
        content: str,
        timestamp: str,
    ) -> None:
        if not content or not content.strip():
            return
        from langchain_core.documents import Document

        doc = Document(
            page_content=content,
            metadata={
                "platform": platform,
                "channel": channel,
                "author": author,
                "timestamp": timestamp,
                "message_id": message_id,
            },
        )
        await self._store.aadd_documents([doc], ids=[f"{platform}:{message_id}"])

    async def search(self, query: str, k: int = 5) -> List[Dict[str, Any]]:
        docs = await self._store.asimilarity_search(query, k=k)
        return [{"content": d.page_content, **d.metadata} for d in docs]
