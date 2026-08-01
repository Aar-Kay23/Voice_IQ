# VoiceIQ After-Sales Agent

Terminal-testable orchestration for an after-sales complaint registration voice agent.

Chosen voice framework: **Pipecat-ready Python orchestration**. The current entrypoint runs from
the terminal so telephony can be added later without changing the complaint workflow.

## What is included

- `voiceiq-nothing-mcp`: a dedicated read-only MCP server for the NOTHING MySQL database.
- `identify_customer_by_phone(phone_number)`: parameterized SQL, no runtime `execute_query`.
- `get_customer_history(customer_id)`: parameterized SQL, context-only jobsheet history.
- `voiceiq-cli`: a CLI support-call state machine using the script in `script.txt` as the system prompt.
- Provider adapters for Sarvam Saaras STT, OpenAI LLM, Smallest.ai TTS, and filler-audio hooks.

## Setup

1. Create the DB read-only user with `sql/create_readonly_user.sql`.
2. Copy `.env.example` to `.env` and fill keys/DB credentials.
3. Install dependencies:

```powershell
python -m pip install -e .
```

4. Start the NOTHING MCP server:

```powershell
voiceiq-nothing-mcp
```

5. Run terminal workflow testing:

```powershell
voiceiq-cli
```

By default `VOICEIQ_USE_MOCK_TOOLS=true`, so the CLI can exercise the workflow before the MCP
clients are wired into your running Jira/NOTHING servers.

## Important unresolved choices

The implementation intentionally does not assume:

- telephony provider,
- phone number provisioning,
- production Jira project key.

Those should stay config-driven until decided.


## MCP tool names considered

The runtime mappings include your tested Antigravity operations:

- Jira: `jira_test_get_all_ticket_max_100`, `jira_test_pending_tickets`, `jira_test_fetch_issue_by_person_name`, `jira_test_set_priority`, `jira_test_pending_task_by_person`, `jira_test_get_accountid_by_name`, `jira_test_create_issue`, `jira_test_user_exist_or_not`, `jira_test_get_roles`, `jira_test_get_role_by_roleid`, `jira_test_get_priority`, `jira_test_post_comment`.
- NOTHING: `nothing_get_schema`, `nothing_execute_query`.

The generic `nothing_execute_query` should remain a fallback for discovery/operator work. The live complaint flow should use `identify_customer_by_phone` and `get_customer_history` from the new read-only NOTHING MCP server.

## Workflow

1. Greet and collect registered mobile number.
2. Call `identify_customer_by_phone(phone_number)`.
3. Confirm the matched name.
4. Resolve Jira account through `jira_test_user_exist_or_not` and `jira_test_get_accountid_by_name`.
5. Pull jobsheet context with `get_customer_history(customer_id)`.
6. Check live open work with `jira_test_pending_task_by_person`.
7. If same complaint, call `jira_test_get_priority`, `jira_test_post_comment`, then `jira_test_set_priority`.
8. If new complaint, classify, call `jira_test_get_priority`, then `jira_test_create_issue`.

Filler audio is triggered through `FillerAudioController` around every tool dispatch. In terminal mode it prints crossfade markers; in voice mode this is the hook to crossfade pre-recorded clips in and out.

## Live voice agent

Run against the real Pluggy MCP servers:

```powershell
.\.venv\Scripts\python.exe live_voice_agent.py
```

Run a no-network mocked call:

```powershell
.\.venv\Scripts\python.exe live_voice_agent.py --mock --text "9876543210" --text "yes" --text "yes" --text "battery is draining and not charging" --text "no"
```

The live call flow is now: ask for registered number, lookup customer record, confirm name, confirm product, check existing Jira tickets, capture the complaint, create or update the Jira ticket, then sign off.
