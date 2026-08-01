from __future__ import annotations

import asyncio
from typing import Any, Protocol

from voiceiq.filler import FillerAudioController
from voiceiq.models import Customer, Ticket


class NothingTools(Protocol):
    async def identify_customer_by_phone(self, phone_number: str) -> Customer | None: ...

    async def identify_customer_by_name(self, name: str) -> Customer | None: ...

    async def get_customer_history(self, customer_id: str) -> list[dict[str, Any]]: ...


class JiraTools(Protocol):
    async def user_exist_or_not(self, name: str) -> bool: ...

    async def get_accountid_by_name(self, name: str) -> str | None: ...

    async def pending_task_by_person(self, person_name: str) -> list[Ticket]: ...

    async def fetch_issues_by_person(self, person_name: str) -> list[Ticket]: ...

    async def get_priority(self, category: str, repeat: bool) -> str: ...

    async def create_issue(
        self, account_id: str | None, summary: str, description: str, priority: str
    ) -> Ticket: ...

    async def post_comment(self, issue_key: str, body: str) -> None: ...

    async def set_priority(self, issue_key: str, priority: str) -> None: ...


class ToolBroker:
    FILLER_HINTS = {
        "identify_customer_by_phone": "lookup",
        "identify_customer_by_name": "lookup",
        "get_customer_history": "history",
        "user_exist_or_not": "lookup",
        "get_accountid_by_name": "lookup",
        "pending_task_by_person": "ticket",
        "fetch_issues_by_person": "ticket",
        "create_issue": "ticket",
        "post_comment": "ticket",
        "set_priority": "priority",
        "get_priority": "priority",
    }

    def __init__(
        self,
        nothing: NothingTools,
        jira: JiraTools,
        filler: FillerAudioController,
    ) -> None:
        self.nothing = nothing
        self.jira = jira
        self.filler = filler

    async def call(self, tool_name: str, *args: Any, **kwargs: Any) -> Any:
        target = self._resolve(tool_name)
        hint = self.FILLER_HINTS.get(tool_name, "generic")
        async with self.filler.while_tool_runs(hint):
            return await target(*args, **kwargs)

    def _resolve(self, tool_name: str) -> Any:
        if hasattr(self.nothing, tool_name):
            return getattr(self.nothing, tool_name)
        if hasattr(self.jira, tool_name):
            return getattr(self.jira, tool_name)
        raise ValueError(f"Unknown tool: {tool_name}")


class MockNothingTools:
    async def identify_customer_by_phone(self, phone_number: str) -> Customer | None:
        await asyncio.sleep(0.2)
        if phone_number.strip().endswith("0000"):
            return None
        return Customer(
            customer_id="CUST-1001",
            name="Aarav Sharma",
            product_info={"spoken_product": "Nothing Phone 2a", "imei": "356789000000001"},
            jira_account_id="mock-account-1001",
        )

    async def identify_customer_by_name(self, name: str) -> Customer | None:
        await asyncio.sleep(0.2)
        if not name.strip():
            return None
        return Customer(
            customer_id="CUST-1001",
            name=name.strip().title(),
            product_info={"spoken_product": "Nothing Phone 2a", "imei": "356789000000001"},
            jira_account_id="mock-account-1001",
        )

    async def get_customer_history(self, customer_id: str) -> list[dict[str, Any]]:
        await asyncio.sleep(0.2)
        return [
            {
                "job_no": "JS-7831",
                "open_date": "2026-06-18",
                "model": "Nothing Phone 2a",
                "cust_problem": "Battery draining quickly",
                "repair_status": "closed",
            },
            {
                "job_no": "JS-7710",
                "open_date": "2026-05-11",
                "model": "Nothing Ear",
                "cust_problem": "Left bud audio low",
                "repair_status": "closed",
            },
        ]


class MockJiraTools:
    async def user_exist_or_not(self, name: str) -> bool:
        await asyncio.sleep(0.1)
        return bool(name.strip())

    async def get_accountid_by_name(self, name: str) -> str | None:
        await asyncio.sleep(0.1)
        return "mock-account-1001" if name.strip() else None

    async def pending_task_by_person(self, person_name: str) -> list[Ticket]:
        await asyncio.sleep(0.2)
        return [
            Ticket(issue_key="SUP-2201", summary="Nothing Phone 2a - Display: Screen flickering", status="In Progress", product_label="Nothing Phone 2a")
        ]

    async def fetch_issues_by_person(self, person_name: str) -> list[Ticket]:
        await asyncio.sleep(0.2)
        return [
            Ticket(issue_key="SUP-2201", summary="Nothing Phone 2a - Display: Screen flickering", status="In Progress", product_label="Nothing Phone 2a"),
            Ticket(issue_key="SUP-1930", summary="Nothing Ear - Audio: Left bud volume low", status="Resolved", product_label="Nothing Ear"),
        ]

    async def get_priority(self, category: str, repeat: bool) -> str:
        await asyncio.sleep(0.1)
        if repeat:
            return "High"
        if category in {"dead_device", "charging", "display"}:
            return "High"
        return "Medium"

    async def create_issue(
        self, account_id: str | None, summary: str, description: str, priority: str
    ) -> Ticket:
        await asyncio.sleep(0.3)
        return Ticket(issue_key="SUP-1234", summary=summary, priority=priority, status="Open")

    async def post_comment(self, issue_key: str, body: str) -> None:
        await asyncio.sleep(0.2)

    async def set_priority(self, issue_key: str, priority: str) -> None:
        await asyncio.sleep(0.2)
