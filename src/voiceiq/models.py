from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class CallState(StrEnum):
    GREETING = "greeting"
    IDENTIFY = "identify"
    CONFIRM_CUSTOMER = "confirm_customer"
    SELECT_PRODUCT = "select_product"
    REVIEW_EXISTING_TICKET = "review_existing_ticket"
    ESCALATE_EXISTING_TICKET = "escalate_existing_ticket"
    NEW_TICKET = "new_ticket"
    CLOSE = "close"
    MANUAL_FOLLOWUP = "manual_followup"


@dataclass
class Customer:
    customer_id: str
    name: str | None
    product_info: dict[str, Any] = field(default_factory=dict)
    jira_account_id: str | None = None


@dataclass
class Ticket:
    issue_key: str
    summary: str
    priority: str | None = None
    status: str | None = None
    product_label: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class CallContext:
    state: CallState = CallState.GREETING
    phone_number: str | None = None
    customer: Customer | None = None
    history: list[dict[str, Any]] = field(default_factory=list)
    open_tickets: list[Ticket] = field(default_factory=list)
    all_tickets: list[Ticket] = field(default_factory=list)
    product_options: list[str] = field(default_factory=list)
    selected_ticket: Ticket | None = None
    selected_history_record: dict[str, Any] = field(default_factory=dict)
    selected_product: dict[str, Any] = field(default_factory=dict)
    issue_description: str | None = None
    issue_category: str | None = None
    priority: str | None = None
    created_ticket: Ticket | None = None
    retry_count: int = 0
    preferred_language: str | None = None
