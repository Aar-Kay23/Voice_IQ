from __future__ import annotations

import asyncio
import dataclasses
import json
from typing import Any

from voiceiq.config import get_settings
from voiceiq.models import CallContext, CallState, LeadProfile
from voiceiq.prompt import load_inbound_prompt, load_outbound_prompt
from voiceiq.tool_clients import ToolBroker
from voiceiq.voice_providers import OpenAiTurnLlm

OPENAI_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "log_lead",
            "description": "Log a lead's contact information when they show buying interest.",
            "parameters": {
                "type": "object",
                "properties": {
                    "contact_info": {
                        "type": "string",
                        "description": "The email or phone number of the lead."
                    }
                },
                "required": ["contact_info"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "log_open_question",
            "description": "Log a question that cannot be answered from the Knowledge Base for later follow-up.",
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "The exact question to be followed up on."
                    }
                },
                "required": ["question"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "log_call_outcome",
            "description": "Log the final outcome of the call.",
            "parameters": {
                "type": "object",
                "properties": {
                    "outcome": {
                        "type": "string",
                        "enum": ["declined", "interested - next step scheduled", "follow-up needed", "no answer", "other"],
                        "description": "The outcome of the call."
                    }
                },
                "required": ["outcome"],
            },
        },
    },
]


class BaseSalesOrchestrator:
    def __init__(self, tools: ToolBroker) -> None:
        self.tools = tools
        self.context = CallContext()
        self.llm = OpenAiTurnLlm(get_settings())
        self.messages: list[dict[str, Any]] = []
        self._tools_schema = OPENAI_TOOLS

    from typing import AsyncGenerator

    async def handle_user_turn_stream(self, text: str) -> AsyncGenerator[str, None]:
        self.messages.append({"role": "user", "content": text})

        for _ in range(5):
            stream = self.llm.chat_stream_with_tools(self.messages, self._tools_schema)
            is_tool = False
            full_text = ""
            tool_calls: list[dict[str, Any]] = []

            async for chunk in stream:
                if isinstance(chunk, dict):
                    # It's a tool call!
                    is_tool = True
                    tool_calls.append(chunk)
                elif isinstance(chunk, str):
                    if not is_tool:
                        full_text += chunk
                        yield chunk # Yield tokens directly

            if is_tool:
                # We need to append the assistant's tool calls to self.messages
                # then execute them and append the results.
                self.messages.append({
                    "role": "assistant",
                    "tool_calls": tool_calls,
                })
                for tool_call in tool_calls:
                    tool_name = tool_call["function"]["name"]
                    try:
                        arguments = json.loads(tool_call["function"]["arguments"] or "{}")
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
                        "tool_call_id": tool_call["id"],
                        "content": serial_result,
                    })
            else:
                self.messages.append({"role": "assistant", "content": full_text})
                return

        fallback = "I apologize for the delay. Could you please repeat that?"
        self.messages.append({"role": "assistant", "content": fallback})
        yield fallback

    def _update_context_from_result(self, tool_name: str, arguments: dict[str, Any], result: Any) -> None:
        if tool_name == "log_call_outcome":
            self.context.call_outcome = arguments.get("outcome")
            self.context.state = CallState.END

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


class InboundSalesOrchestrator(BaseSalesOrchestrator):
    def __init__(self, tools: ToolBroker) -> None:
        super().__init__(tools)
        self.context.mode = "inbound"
        self.messages = [{"role": "system", "content": load_inbound_prompt()}]

    async def start(self) -> str:
        self.context.state = CallState.GREETING
        greeting = "Hello! Thank you for calling Agent IQ. May I know your name and what brought you to call us today?"
        self.messages.append({"role": "assistant", "content": greeting})
        return greeting


class OutboundSalesOrchestrator(BaseSalesOrchestrator):
    def __init__(self, tools: ToolBroker, lead: LeadProfile) -> None:
        super().__init__(tools)
        self.context.mode = "outbound"
        self.context.lead = lead
        
        lead_info = f"Name: {lead.name}\nRole: {lead.role}\nCompany Size: {lead.company_size}\nIndustry: {lead.industry}"
        self.messages = [{"role": "system", "content": load_outbound_prompt(lead_info)}]

    async def start(self) -> str:
        self.context.state = CallState.GREETING
        if not self.context.lead:
            greeting = "Hey! This is Raj from Prismberry. We built Agent IQ, an enterprise AI agent platform, and I think it could be genuinely useful for your team. Got 30 seconds?"
            self.messages.append({"role": "assistant", "content": greeting})
            return greeting

        name = self.context.lead.name
        greeting = (
            f"Hey {name}! This is Raj calling from Prismberry. "
            f"We just shipped Agent IQ, our enterprise AI agent platform that takes teams from AI pilot to full production — "
            f"LangGraph runtime, native MCP tool integrations, cost controls, the works. "
            f"I think it could be pretty relevant for what you're building. Have I caught you at an okay time for 30 seconds?"
        )
        self.messages.append({"role": "assistant", "content": greeting})
        return greeting
