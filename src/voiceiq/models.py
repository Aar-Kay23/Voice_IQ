from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class CallState(StrEnum):
    GREETING = "greeting"
    QUALIFYING = "qualifying"
    PITCHING = "pitching"
    OBJECTION_HANDLING = "objection_handling"
    CLOSING = "closing"
    END = "end"


@dataclass
class LeadProfile:
    name: str
    role: str
    company_size: str
    industry: str
    contact_info: str | None = None


@dataclass
class CallContext:
    mode: str = "inbound"  # "inbound" or "outbound"
    state: CallState = CallState.GREETING
    lead: LeadProfile | None = None
    call_outcome: str | None = None
    open_questions: list[str] = field(default_factory=list)
    preferred_language: str | None = None

