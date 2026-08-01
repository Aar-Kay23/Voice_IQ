from __future__ import annotations

import json
from contextlib import AsyncExitStack
from datetime import timedelta
from typing import Any
import asyncio
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


class PluggyMcpInvoker:
    def __init__(self, server_url: str, timeout_seconds: float = 30.0) -> None:
        self.server_url = server_url
        self.timeout = timedelta(seconds=timeout_seconds)
        self._lock = asyncio.Lock()
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None

    async def __aenter__(self) -> PluggyMcpInvoker:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def _ensure_connected(self) -> ClientSession:
        if self._session is not None:
            return self._session
        stack = AsyncExitStack()
        try:
            read, write, _ = await stack.enter_async_context(streamable_http_client(self.server_url))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            self._stack = stack
            self._session = session
            return session
        except Exception:
            await stack.aclose()
            raise

    async def close(self) -> None:
        async with self._lock:
            if self._stack is not None:
                try:
                    await self._stack.aclose()
                except Exception:
                    pass
            self._stack = None
            self._session = None

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            try:
                session = await self._ensure_connected()
                result = await session.call_tool(name, arguments, read_timeout_seconds=self.timeout)
                return coerce_tool_result(result)
            except Exception:
                # If persistent session failed or disconnected, close and retry once with fresh session
                await self.close()
                session = await self._ensure_connected()
                result = await session.call_tool(name, arguments, read_timeout_seconds=self.timeout)
                return coerce_tool_result(result)


def coerce_tool_result(result: Any) -> dict[str, Any]:
    if getattr(result, "isError", False):
        raise RuntimeError(f"MCP tool call failed: {result}")

    content = getattr(result, "content", None) or []
    if not content:
        return {}
    if len(content) == 1:
        return coerce_content_item(content[0])
    return {"items": [coerce_content_item(item) for item in content]}


def coerce_content_item(item: Any) -> dict[str, Any]:
    if hasattr(item, "model_dump"):
        dumped = item.model_dump()
        if "text" in dumped:
            return parse_text_payload(str(dumped["text"]))
        return dumped
    if isinstance(item, dict):
        if "text" in item:
            return parse_text_payload(str(item["text"]))
        return item
    return parse_text_payload(str(item))


def parse_text_payload(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if not stripped:
        return {}
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return {"result": stripped}
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, list):
        return {"data": payload}
    return {"result": payload}
