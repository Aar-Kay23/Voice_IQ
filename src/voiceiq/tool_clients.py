from __future__ import annotations

import asyncio
from typing import Any, Protocol

from voiceiq.filler import FillerAudioController


class SalesTools(Protocol):
    async def log_lead(self, contact_info: str) -> dict[str, str]: ...

    async def log_open_question(self, question: str) -> dict[str, str]: ...

    async def log_call_outcome(self, outcome: str) -> dict[str, str]: ...


class ToolBroker:
    FILLER_HINTS = {
        "log_lead": "generic",
        "log_open_question": "generic",
        "log_call_outcome": "generic",
    }

    def __init__(self, sales: SalesTools, filler: FillerAudioController) -> None:
        self.sales = sales
        self.filler = filler

    async def call(self, tool_name: str, *args: Any, **kwargs: Any) -> Any:
        if not hasattr(self.sales, tool_name):
            raise ValueError(f"Unknown tool: {tool_name}")
        
        target = getattr(self.sales, tool_name)
        hint = self.FILLER_HINTS.get(tool_name, "generic")
        async with self.filler.while_tool_runs(hint):
            return await target(*args, **kwargs)


class MockSalesTools:
    async def log_lead(self, contact_info: str) -> dict[str, str]:
        await asyncio.sleep(0.5)
        # TODO: FUTURE MCP WRITE POINT
        print(f"\n[SYSTEM LOG] Lead Captured! Contact Info: {contact_info}")
        return {"status": "success", "message": "Lead logged successfully."}

    async def log_open_question(self, question: str) -> dict[str, str]:
        await asyncio.sleep(0.5)
        # TODO: FUTURE MCP WRITE POINT
        print(f"\n[SYSTEM LOG] Open Question Logged: {question}")
        return {"status": "success", "message": "Question logged successfully."}

    async def log_call_outcome(self, outcome: str) -> dict[str, str]:
        await asyncio.sleep(0.5)
        # TODO: FUTURE MCP WRITE POINT
        print(f"\n[SYSTEM LOG] Call Outcome Logged: {outcome}")
        return {"status": "success", "message": "Outcome logged successfully."}

