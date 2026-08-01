from __future__ import annotations

import asyncio

from voiceiq.config import get_settings
from voiceiq.filler import FillerAudioController
from voiceiq.orchestrator import SupportCallOrchestrator
from voiceiq.tool_clients import MockJiraTools, MockNothingTools, ToolBroker


async def run_cli() -> None:
    settings = get_settings()
    filler = FillerAudioController(settings.voiceiq_filler_audio_dir)
    tools = ToolBroker(
        nothing=MockNothingTools(),
        jira=MockJiraTools(),
        filler=filler,
    )
    agent = SupportCallOrchestrator(tools)

    print(f"Agent> {await agent.start()}")
    while True:
        user_text = input("Customer> ").strip()
        if user_text.lower() in {"exit", "quit"}:
            print("Agent> Thank you for calling, have a good day.")
            return
        response = await agent.handle_user_turn(user_text)
        print(f"Agent> {response}")
        if response == "Thank you for calling, have a good day.":
            return


def main() -> None:
    asyncio.run(run_cli())


if __name__ == "__main__":
    main()
