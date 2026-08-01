from __future__ import annotations

import asyncio
import unicodedata
from typing import Any

from voiceiq.config import Settings
from voiceiq.models import Customer, Ticket
from voiceiq.mcp_runtime import McpToolInvoker, first_present


class PluggyNothingTools:
    def __init__(self, invoker: McpToolInvoker, settings: Settings) -> None:
        self.invoker = invoker
        self.settings = settings
        self._cache: dict[str, Any] = {}

    async def identify_customer_by_phone(self, phone_number: str) -> Customer | None:
        phone = digits_only(phone_number)[-10:]
        if len(phone) < 7:
            return None
        cache_key = f"phone:{phone}"
        if cache_key in self._cache:
            return self._cache[cache_key]
        predicates = " OR ".join(f"{col} LIKE '%{phone}%'" for col in self.settings.phone_columns)
        rows = await self._select_customers(f"WHERE {predicates}", [])
        if not rows:
            self._cache[cache_key] = None
            return None
        customer = await self._customer_with_latest_product(rows[0])
        self._cache[cache_key] = customer
        return customer

    async def identify_customer_by_name(self, name: str) -> Customer | None:
        cleaned = " ".join(name.strip().split())
        if len(cleaned) < 3:
            return None
        cache_key = f"name:{cleaned.lower()}"
        if cache_key in self._cache:
            return self._cache[cache_key]
        name_col = self.settings.nothing_customer_name_column
        safe_name = cleaned.replace("'", "").replace('"', "")
        rows = await self._select_customers(f"WHERE {name_col} LIKE '%{safe_name}%'", [])
        if not rows:
            self._cache[cache_key] = None
            return None
        customer = await self._customer_with_latest_product(rows[0])
        self._cache[cache_key] = customer
        return customer

    async def get_customer_history(self, customer_id: str) -> list[dict[str, Any]]:
        cache_key = f"history:{customer_id}"
        if cache_key in self._cache:
            return self._cache[cache_key]
        columns = "job_no, open_date, model, technical_model, color, imei, sno, product_cat, cust_problem, cust_problem2, els_rmk, remark, repair_status, service_rmak, dop, warranty_status"
        sql = (
            f"SELECT {columns} FROM {self.settings.nothing_jobsheet_table} "
            f"WHERE {self.settings.nothing_jobsheet_customer_id_column} = ? "
            f"ORDER BY {self.settings.nothing_jobsheet_date_column} DESC LIMIT ?"
        )
        payload = await self._execute_select(sql, [customer_id, self.settings.nothing_history_limit])
        history = [normalize_product_row(row) for row in rows_from_payload(payload)]
        self._cache[cache_key] = history
        return history

    async def _select_customers(self, where_clause: str, parameters: list[Any]) -> list[dict[str, Any]]:
        columns = [
            self.settings.nothing_customer_id_column,
            self.settings.nothing_customer_name_column,
            "phone",
            "mobile",
            "alt_mobile",
            "email",
            "cityid",
            "stateid",
            "area",
        ]
        select_columns = ", ".join(dict.fromkeys(columns))
        sql = (
            f"SELECT {select_columns} FROM {self.settings.nothing_customer_table} "
            f"{where_clause} LIMIT 5"
        )
        payload = await self._execute_select(sql, parameters)
        return rows_from_payload(payload)

    async def _customer_with_latest_product(self, row: dict[str, Any]) -> Customer:
        customer = customer_from_row(row, self.settings)
        latest_product = await self._latest_product(customer.customer_id)
        if latest_product:
            customer.product_info.update(latest_product)
        return customer

    async def _latest_product(self, customer_id: str) -> dict[str, Any]:
        columns = "job_no, open_date, model, technical_model, color, imei, sno, product_cat, cust_problem, cust_problem2, els_rmk, remark, repair_status, service_rmak, dop, warranty_status"
        sql = (
            f"SELECT {columns} FROM {self.settings.nothing_jobsheet_table} "
            f"WHERE {self.settings.nothing_jobsheet_customer_id_column} = ? "
            f"ORDER BY {self.settings.nothing_jobsheet_date_column} DESC LIMIT 1"
        )
        payload = await self._execute_select(sql, [customer_id])
        rows = rows_from_payload(payload)
        if not rows:
            return {}
        return normalize_product_row(rows[0])

    async def _execute_select(self, sql: str, parameters: list[Any]) -> dict[str, Any]:
        if not sql.lstrip().lower().startswith("select"):
            raise ValueError("NOTHING adapter only allows SELECT statements")
        return await self.invoker.call_tool(
            "nothing_execute_query",
            {"query": sql, "parameters": bind_parameters(parameters)},
        )


class JiraPluggyTools:
    def __init__(self, invoker: McpToolInvoker, settings: Settings) -> None:
        self.invoker = invoker
        self.settings = settings
        self._cache: dict[str, Any] = {}

    async def user_exist_or_not(self, name: str) -> bool:
        cache_key = f"exists:{name.strip().lower()}"
        if cache_key in self._cache:
            return self._cache[cache_key]
        result = await self.invoker.call_tool("jira_test_user_exist_or_not", {"payload": {"name": name}})
        value = first_present(result, "exists", "found", "result", "data")
        if isinstance(value, str):
            res = value.lower() not in {"false", "no", "not found", "none", ""}
        else:
            res = bool(value)
        self._cache[cache_key] = res
        return res

    async def get_accountid_by_name(self, name: str) -> str | None:
        cache_key = f"acc:{name.strip().lower()}"
        if cache_key in self._cache:
            return self._cache[cache_key]
        result = await self.invoker.call_tool("jira_test_get_accountid_by_name", {"payload": {"name": name}})
        acc = find_key_recursive(result, {"accountId", "account_id", "id"})
        self._cache[cache_key] = acc
        return acc

    async def pending_task_by_person(self, person_name: str) -> list[Ticket]:
        result = await self.invoker.call_tool(
            "jira_test_pending_task_by_person",
            {"payload": {"name": person_name}},
        )
        return ticket_list_from_payload(result)

    async def fetch_issues_by_person(self, person_name: str) -> list[Ticket]:
        result = await self.invoker.call_tool(
            "jira_test_fetch_issue_by_person_name",
            {"payload": {"name": person_name}},
        )
        return ticket_list_from_payload(result)

    async def get_priority(self, category: str, repeat: bool) -> str:
        if repeat:
            return "High"
        if category in {"dead_device", "charging", "display"}:
            return "High"
        return "Medium"

    async def create_issue(
        self, account_id: str | None, summary: str, description: str, priority: str
    ) -> Ticket:
        if not self.settings.jira_project_key:
            raise RuntimeError("JIRA_PROJECT_KEY is not configured")
        fields: dict[str, Any] = {
            "project": {"key": self.settings.jira_project_key},
            "summary": summary,
            "issuetype": {"name": "Task"},
            "description": adf_doc(description),
        }
        if account_id:
            fields["assignee"] = {"accountId": account_id}
        result = await self.invoker.call_tool("jira_test_create_issue", {"payload": {"fields": fields}})
        issue_key = find_key_recursive(result, {"key", "issue_key", "id"})
        if not issue_key:
            raise RuntimeError(f"Jira create_issue did not return an issue key: {result}")
        ticket = Ticket(issue_key=str(issue_key), summary=summary, priority=priority, status="Open")
        try:
            asyncio.create_task(self.set_priority(ticket.issue_key, priority))
        except Exception:
            pass
        return ticket

    async def post_comment(self, issue_key: str, body: str) -> None:
        await self.invoker.call_tool(
            "jira_test_post_comment",
            {"payload": {"task_id": issue_key, "body": adf_doc(body)}},
        )

    async def set_priority(self, issue_key: str, priority: str) -> None:
        await self.invoker.call_tool(
            "jira_test_set_priority",
            {"payload": {"task_id": issue_key, "fields": {"priority": {"name": priority}}}},
        )


def customer_from_row(row: dict[str, Any], settings: Settings) -> Customer:
    profile = {key: value for key, value in row.items() if value not in (None, "")}
    return Customer(
        customer_id=str(row.get(settings.nothing_customer_id_column) or row.get("customer_id") or ""),
        name=row.get(settings.nothing_customer_name_column) or row.get("name") or row.get("customer_name"),
        product_info={"profile": profile},
    )


def rows_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    rows = first_present(payload, "rows", "data", "result", "items")
    if isinstance(rows, dict):
        nested = first_present(rows, "rows", "data", "result", "items")
        if isinstance(nested, list):
            rows = nested
        elif any(k in rows for k in ("customer_id", "id", "customer_name", "mobile", "job_no", "model", "issue_key", "summary")):
            return [rows]
    if isinstance(rows, list):
        return [row for row in rows if isinstance(row, dict)]
    if isinstance(payload, dict) and any(k in payload for k in ("customer_id", "id", "customer_name", "mobile", "job_no", "model")):
        return [payload]
    return []


def ticket_list_from_payload(payload: dict[str, Any]) -> list[Ticket]:
    items = first_present(payload, "issues", "tickets", "data", "result", "items") or []
    if isinstance(items, dict):
        items = first_present(items, "issues", "tickets", "data", "result") or []
    if not isinstance(items, list):
        return []
    tickets: list[Ticket] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        key = find_key_recursive(item, {"key", "issue_key", "id"})
        if not key:
            continue
        summary = find_key_recursive(item, {"summary", "title", "name"}) or "existing issue"
        status = find_key_recursive(item, {"status", "status_name"})
        product_label = infer_product_label_from_issue(item)
        tickets.append(
            Ticket(
                issue_key=str(key),
                summary=str(summary),
                status=str(status) if status else None,
                product_label=product_label,
                raw=item,
            )
        )
    return tickets


def infer_product_label_from_issue(item: dict[str, Any]) -> str | None:
    text_chunks = []
    for key in ("summary", "description", "title"):
        value = find_key_recursive(item, {key})
        if value:
            text_chunks.append(str(value))
    blob = " ".join(text_chunks).lower()
    for label in ("nothing phone 3a", "nothing phone 2a", "nothing phone 3", "nothing phone 2", "nothing phone 1", "nothing phone"):
        if label in blob:
            return label.title().replace("3A", "3a").replace("2A", "2a")
    return None


def normalize_product_row(row: dict[str, Any]) -> dict[str, Any]:
    product = {key: value for key, value in row.items() if value not in (None, "")}
    model = product.get("model") or product.get("technical_model")
    if model:
        product["spoken_product"] = str(model)
    return product


def bind_parameters(parameters: list[Any]) -> dict[str, Any]:
    return {f"param{index}": value for index, value in enumerate(parameters, start=1)}


def digits_only(value: str) -> str:
    return "".join(
        str(unicodedata.digit(ch)) if unicodedata.category(ch) == "Nd" else ch
        for ch in value
        if ch.isdigit() or unicodedata.category(ch) == "Nd"
    )


def adf_doc(text: str) -> dict[str, Any]:
    paragraphs = []
    for line in text.splitlines() or [text]:
        paragraphs.append(
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": line or " "}],
            }
        )
    return {"type": "doc", "version": 1, "content": paragraphs}


def find_key_recursive(value: Any, keys: set[str] | tuple[str, ...] | list[str]) -> Any:
    ordered_keys: list[str] = []
    if isinstance(keys, (set, dict)):
        priority_order = ("key", "issue_key", "accountId", "account_id", "summary", "title", "name", "status", "status_name", "id")
        for pk in priority_order:
            if pk in keys:
                ordered_keys.append(pk)
        for k in keys:
            if k not in ordered_keys:
                ordered_keys.append(k)
    else:
        ordered_keys = list(keys)

    if isinstance(value, dict):
        for key in ordered_keys:
            if key in value and value[key] not in (None, ""):
                return value[key]
        for nested in value.values():
            found = find_key_recursive(nested, ordered_keys)
            if found not in (None, ""):
                return found
    elif isinstance(value, list):
        for item in value:
            found = find_key_recursive(item, ordered_keys)
            if found not in (None, ""):
                return found
    return None
