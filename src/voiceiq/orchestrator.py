from __future__ import annotations

import asyncio
import dataclasses
import json
from typing import Any

from voiceiq.config import get_settings
from voiceiq.models import CallContext, CallState, Customer, Ticket
from voiceiq.prompt import load_system_prompt
from voiceiq.tool_clients import ToolBroker
from voiceiq.voice_providers import OpenAiTurnLlm

OPENAI_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "identify_customer_by_phone",
            "description": "Look up customer account profile and recent device/service jobsheet records using their registered mobile phone number.",
            "parameters": {
                "type": "object",
                "properties": {
                    "phone_number": {
                        "type": "string",
                        "description": "The 10-digit mobile number given by the caller (e.g. '7095440783' or '9305841015')."
                    }
                },
                "required": ["phone_number"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "identify_customer_by_name",
            "description": "Look up customer account profile and recent device/service jobsheet records using their full name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "The customer's full name (e.g. 'Rohit Singh' or 'Aarav Sharma')."
                    }
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_customer_history",
            "description": "Fetch all previous after-sales service jobsheets (`jobsheet_data`) and repair records for a known customer ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_id": {
                        "type": "string",
                        "description": "The customer ID string (e.g. 'C237560' or 'CUST-1001')."
                    }
                },
                "required": ["customer_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pending_task_by_person",
            "description": "Check if the customer already has open or pending after-sales support tickets in Jira under their name/account.",
            "parameters": {
                "type": "object",
                "properties": {
                    "person_name": {
                        "type": "string",
                        "description": "The customer's name or Jira account ID."
                    }
                },
                "required": ["person_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_issue",
            "description": "Log a new after-sales Jira support ticket when the caller has a technical complaint or device issue.",
            "parameters": {
                "type": "object",
                "properties": {
                    "account_id": {
                        "type": "string",
                        "description": "The customer's Jira account ID or customer ID (if account ID not available)."
                    },
                    "summary": {
                        "type": "string",
                        "description": "Concise title of the issue and device (e.g. 'Nothing Ear - Left earbud low volume')."
                    },
                    "description": {
                        "type": "string",
                        "description": "Detailed description of what the customer reported, including model and previous job numbers if relevant."
                    },
                    "priority": {
                        "type": "string",
                        "enum": ["Low", "Medium", "High"],
                        "description": "Priority level based on severity or repeat issue status."
                    },
                },
                "required": ["summary", "description", "priority"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "post_comment",
            "description": "Add an update or comment to an existing open Jira support ticket.",
            "parameters": {
                "type": "object",
                "properties": {
                    "issue_key": {
                        "type": "string",
                        "description": "The Jira issue key (e.g. 'SUP-1234' or 'SCRUM-70')."
                    },
                    "body": {
                        "type": "string",
                        "description": "The comment text describing the customer's update or escalating notes."
                    },
                },
                "required": ["issue_key", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_priority",
            "description": "Change or escalate the priority of an existing open Jira support ticket.",
            "parameters": {
                "type": "object",
                "properties": {
                    "issue_key": {
                        "type": "string",
                        "description": "The Jira issue key (e.g. 'SUP-1234' or 'SCRUM-70')."
                    },
                    "priority": {
                        "type": "string",
                        "enum": ["Low", "Medium", "High"],
                        "description": "The new priority level."
                    },
                },
                "required": ["issue_key", "priority"],
            },
        },
    },
]


class SupportCallOrchestrator:
    def __init__(self, tools: ToolBroker, client_name: str = "Nothing Customer Care Center") -> None:
        self.tools = tools
        self.client_name = client_name
        self.context = CallContext()
        self.system_prompt = load_system_prompt()
        self.llm = OpenAiTurnLlm(get_settings())
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": self.system_prompt}]
        self._tools_schema = OPENAI_TOOLS

    async def start(self) -> str:
        if self.context.customer and self.context.customer.name:
            self.context.state = CallState.NEW_TICKET
            prod_name = (
                self.context.customer.product_info.get("spoken_product")
                or self.context.customer.product_info.get("product_name")
                or "device"
            )
            msg = f"Hello {self.context.customer.name}, I can see your {prod_name} on record. Please tell me what issue you are facing today."
            self.messages.append({"role": "assistant", "content": msg})
            return msg

        self.context.state = CallState.IDENTIFY
        greeting = (
            f"Hello, thank you for calling {self.client_name} support. "
            "Could I have your registered mobile number to look up your account?"
        )
        self.messages.append({"role": "assistant", "content": greeting})
        return greeting

    async def handle_user_turn(self, text: str) -> str:
        self.messages.append({"role": "user", "content": text})

        for _ in range(5):
            message = await self.llm.chat_with_tools(self.messages, self._tools_schema)
            if getattr(message, "tool_calls", None):
                self.messages.append(message.model_dump(exclude_none=True))
                for tool_call in message.tool_calls:
                    tool_name = tool_call.function.name
                    try:
                        arguments = json.loads(tool_call.function.arguments or "{}")
                    except Exception:
                        arguments = {}

                    print(f"[LLM TOOL CALL] {tool_name}({arguments})")
                    try:
                        result = await self.tools.call(tool_name, **arguments)
                        self._update_context_from_result(tool_name, arguments, result)
                        serial_result = self._serialize_result(result)
                    except Exception as exc:
                        print(f"[TOOL ERROR] {tool_name}: {exc}")
                        serial_result = json.dumps({"error": str(exc)})

                    self.messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": serial_result,
                    })
            else:
                content = (message.content or "").strip()
                self.messages.append({"role": "assistant", "content": content})
                return content

        fallback = "I apologize for the delay. Could you please confirm what issue you are experiencing with your device?"
        self.messages.append({"role": "assistant", "content": fallback})
        return fallback

    def _update_context_from_result(self, tool_name: str, arguments: dict[str, Any], result: Any) -> None:
        if tool_name in ("identify_customer_by_phone", "identify_customer_by_name") and isinstance(result, Customer):
            self.context.customer = result
            if tool_name == "identify_customer_by_phone":
                self.context.phone_number = arguments.get("phone_number")
            self.context.state = CallState.CONFIRM_CUSTOMER
        elif tool_name == "get_customer_history" and isinstance(result, list):
            self.context.history = result
        elif tool_name in ("pending_task_by_person", "fetch_issues_by_person") and isinstance(result, list):
            self.context.all_tickets = result
            self.context.open_tickets = [t for t in result if getattr(t, "status", "") in ("Open", "In Progress")]
        elif tool_name == "create_issue" and isinstance(result, Ticket):
            self.context.created_ticket = result
            self.context.state = CallState.CLOSE

    def _serialize_result(self, result: Any) -> str:
        if dataclasses.is_dataclass(result) and not isinstance(result, type):
            obj = dataclasses.asdict(result)
        elif isinstance(result, list):
            obj = [
                dataclasses.asdict(item) if dataclasses.is_dataclass(item) and not isinstance(item, type) else item
                for item in result
            ]
        else:
            obj = result

        try:
            return json.dumps(obj, default=str, ensure_ascii=False)
        except Exception:
            return str(obj)
