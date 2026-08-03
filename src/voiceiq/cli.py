from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voiceiq.config import get_settings
from voiceiq.filler import FillerAudioController
from voiceiq.models import LeadProfile
from voiceiq.orchestrator import InboundSalesOrchestrator, OutboundSalesOrchestrator
from voiceiq.tool_clients import MockSalesTools, ToolBroker


async def run_cli(mode: str) -> None:
    settings = get_settings()
    filler = FillerAudioController(settings.voiceiq_filler_audio_dir)
    tools = ToolBroker(
        sales=MockSalesTools(),
        filler=filler,
    )

    if mode == "outbound":
        lead = LeadProfile(
            name="Alex CTO",
            role="VP of Engineering",
            company_size="500-1000",
            industry="Enterprise SaaS",
        )
        agent = OutboundSalesOrchestrator(tools, lead=lead)
    else:
        agent = InboundSalesOrchestrator(tools)

    print(f"Agent> {await agent.start()}")
    while True:
        user_text = input("Customer> ").strip()
        if user_text.lower() in {"exit", "quit"}:
            print("Agent> Thank you for calling, have a good day.")
            return
        print("Agent> ", end="", flush=True)
        response_stream = agent.handle_user_turn_stream(user_text)
        async for chunk in response_stream:
            print(chunk, end="", flush=True)
        print()


def main() -> None:
    parser = argparse.ArgumentParser(description="VoiceIQ Sales Agent CLI")
    parser.add_argument(
        "--mode",
        choices=["inbound", "outbound"],
        default="inbound",
        help="Run as inbound or outbound sales agent",
    )
    args = parser.parse_args()
    asyncio.run(run_cli(args.mode))


if __name__ == "__main__":
    main()

