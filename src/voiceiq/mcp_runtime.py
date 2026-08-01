from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from voiceiq.models import Customer, Ticket


class McpToolInvoker(Protocol):
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


@dataclass(frozen=True)
class JiraToolNames:
    get_all_ticket_max_100: str = "jira_test_get_all_ticket_max_100"
    pending_tickets: str = "jira_test_pending_tickets"
    fetch_issue_by_person_name: str = "jira_test_fetch_issue_by_person_name"
    set_priority: str = "jira_test_set_priority"
    pending_task_by_person: str = "jira_test_pending_task_by_person"
    get_accountid_by_name: str = "jira_test_get_accountid_by_name"
    create_issue: str = "jira_test_create_issue"
    user_exist_or_not: str = "jira_test_user_exist_or_not"
    get_roles: str = "jira_test_get_roles"
    get_role_by_roleid: str = "jira_test_get_role_by_roleid"
    get_priority: str = "jira_test_get_priority"
    post_comment: str = "jira_test_post_comment"


@dataclass(frozen=True)
class NothingToolNames:
    get_schema: str = "nothing_get_schema"
    execute_query: str = "nothing_execute_query"
    identify_customer_by_phone: str = "identify_customer_by_phone"
    get_customer_history: str = "get_customer_history"


class McpNothingTools:
    def __init__(self, invoker: McpToolInvoker, names: NothingToolNames | None = None) -> None:
        self.invoker = invoker
        self.names = names or NothingToolNames()

    async def identify_customer_by_phone(self, phone_number: str) -> Customer | None:
        result = await self.invoker.call_tool(
            self.names.identify_customer_by_phone,
            {"phone_number": phone_number},
        )
        customer = result.get("customer") if result.get("found") else None
        if not customer:
            return None
        return Customer(
            customer_id=str(customer["customer_id"]),
            name=customer.get("name"),
            product_info=customer.get("product_info") or {},
        )

    async def get_customer_history(self, customer_id: str) -> list[dict[str, Any]]:
        result = await self.invoker.call_tool(
            self.names.get_customer_history,
            {"customer_id": customer_id},
        )
        return list(result.get("history") or [])


class McpJiraTools:
    def __init__(self, invoker: McpToolInvoker, names: JiraToolNames | None = None) -> None:
        self.invoker = invoker
        self.names = names or JiraToolNames()

    async def user_exist_or_not(self, name: str) -> bool:
        result = await self.invoker.call_tool(self.names.user_exist_or_not, {"name": name})
        return bool(result.get("exists", result.get("found", result.get("result", False))))

    async def get_accountid_by_name(self, name: str) -> str | None:
        result = await self.invoker.call_tool(self.names.get_accountid_by_name, {"name": name})
        return first_present(result, "account_id", "accountId", "id")

    async def pending_task_by_person(self, account_id: str) -> list[Ticket]:
        result = await self.invoker.call_tool(
            self.names.pending_task_by_person,
            {"account_id": account_id},
        )
        items = result.get("issues") or result.get("tickets") or result.get("data") or []
        return [
            Ticket(
                issue_key=str(first_present(item, "issue_key", "key", "id") or ""),
                summary=str(first_present(item, "summary", "title", "name") or ""),
                priority=first_present(item, "priority", "priority_name"),
                status=first_present(item, "status", "status_name"),
            )
            for item in items
            if first_present(item, "issue_key", "key", "id")
        ]

    async def get_priority(self, category: str, repeat: bool) -> str:
        result = await self.invoker.call_tool(
            self.names.get_priority,
            {"category": category, "repeat": repeat},
        )
        return str(first_present(result, "priority", "name", "result") or "Medium")

    async def create_issue(
        self, account_id: str, summary: str, description: str, priority: str
    ) -> Ticket:
        result = await self.invoker.call_tool(
            self.names.create_issue,
            {
                "account_id": account_id,
                "summary": summary,
                "description": description,
                "priority": priority,
            },
        )
        issue_key = first_present(result, "issue_key", "key", "id")
        if not issue_key:
            raise RuntimeError("Jira create_issue did not return an issue key")
        return Ticket(issue_key=str(issue_key), summary=summary, priority=priority, status="Open")

    async def post_comment(self, issue_key: str, body: str) -> None:
        await self.invoker.call_tool(
            self.names.post_comment,
            {"issue_key": issue_key, "body": body},
        )

    async def set_priority(self, issue_key: str, priority: str) -> None:
        await self.invoker.call_tool(
            self.names.set_priority,
            {"issue_key": issue_key, "priority": priority},
        )


def first_present(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return None

