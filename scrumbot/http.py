"""Shared async HTTP plumbing for integrations.

One pooled :class:`httpx.AsyncClient` per integration, with timeouts and
exponential-backoff retries on transport errors, 429s and transient 5xx. Every
tracker adapter and chat notifier builds on this, so resilience behaviour is
identical everywhere.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Mapping, Optional

import httpx
from tenacity import (
    AsyncRetrying,
    before_sleep_log,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)

RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


class _RetryableStatus(Exception):
    def __init__(self, response: httpx.Response) -> None:
        super().__init__(f"retryable status {response.status_code}")
        self.response = response


class IntegrationError(RuntimeError):
    """A remote API call failed; the message is safe to show to users."""


class HttpApi:
    """A small resilient JSON client bound to one base URL."""

    def __init__(
        self,
        base_url: str = "",
        *,
        headers: Optional[Mapping[str, str]] = None,
        auth: Optional[httpx.Auth | tuple] = None,
        timeout: float = 15.0,
        max_retries: int = 3,
        max_connections: int = 20,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        name: str = "api",
    ) -> None:
        self.name = name
        self._max_retries = max(1, max_retries)
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=dict(headers or {}),
            auth=auth,
            timeout=httpx.Timeout(timeout),
            limits=httpx.Limits(
                max_connections=max_connections,
                max_keepalive_connections=max(1, max_connections // 2),
            ),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Optional[Dict[str, Any]] = None,
        data: Any = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Any:
        """Send a request with retry/backoff; return decoded JSON (or ``None``)."""
        retryer = AsyncRetrying(
            reraise=True,
            stop=stop_after_attempt(self._max_retries),
            wait=wait_exponential(multiplier=0.5, max=8),
            retry=retry_if_exception_type((httpx.TransportError, _RetryableStatus)),
            before_sleep=before_sleep_log(logger, logging.WARNING),
        )
        try:
            async for attempt in retryer:
                with attempt:
                    response = await self._client.request(
                        method, path, json=json, params=params, content=data, headers=headers
                    )
                    if response.status_code in RETRYABLE_STATUSES:
                        raise _RetryableStatus(response)
                    if response.is_error:
                        raise IntegrationError(_describe(self.name, response))
                    if not response.content:
                        return None
                    try:
                        return response.json()
                    except ValueError:
                        return response.text
        except _RetryableStatus as exc:
            raise IntegrationError(_describe(self.name, exc.response)) from None
        except httpx.TransportError as exc:
            raise IntegrationError(f"{self.name}: cannot reach the server ({exc.__class__.__name__})") from exc
        raise IntegrationError(f"{self.name}: request failed")  # pragma: no cover

    async def get(self, path: str, **kwargs: Any) -> Any:
        return await self.request("GET", path, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> Any:
        return await self.request("POST", path, **kwargs)

    async def put(self, path: str, **kwargs: Any) -> Any:
        return await self.request("PUT", path, **kwargs)

    async def patch(self, path: str, **kwargs: Any) -> Any:
        return await self.request("PATCH", path, **kwargs)

    async def delete(self, path: str, **kwargs: Any) -> Any:
        return await self.request("DELETE", path, **kwargs)


def _describe(name: str, response: httpx.Response) -> str:
    detail = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            detail = (
                body.get("message")
                or body.get("error")
                or "; ".join(body.get("errorMessages", []) or [])
                or str(body.get("errors") or "")
            )
    except ValueError:
        detail = response.text[:200]
    hint = {
        401: "authentication failed - check the API token",
        403: "permission denied for this token",
        404: "not found",
    }.get(response.status_code, "")
    parts = [p for p in (hint, str(detail).strip()) if p]
    return f"{name}: HTTP {response.status_code}" + (f" ({'; '.join(parts)})" if parts else "")
