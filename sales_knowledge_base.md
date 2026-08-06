# Agent IQ Sales Knowledge Base

## 1. PRODUCT OVERVIEW
Agent IQ is a modern, enterprise-grade AI agent platform designed to help organizations build, deploy, and manage autonomous AI agents. Instead of a simple conversational chatbot, it provides a full execution environment (Agent Runtime) using LangGraph, capable of multi-step planning, tool use, and autonomous reasoning. 

The platform connects to multiple LLM providers seamlessly via LiteLLM, executes enterprise-grade RAG (Retrieval-Augmented Generation) using LlamaIndex, and manages heavy background document processing asynchronously with Celery. On the frontend, it delivers real-time streaming, structured block-based responses (tables, code, artifacts), and comprehensive usage dashboards for strict cost control.

### Core User Flows
1. **Multi-LLM Request Routing:** A user submits a query from the frontend. The backend `llm_gateway` routes the request to the configured provider (OpenAI, Anthropic, Google, etc.) with automatic fallback handling.
2. **Agentic Execution:** The LangGraph-based `agent_runtime` takes the user query, formulates a plan, selects necessary tools (via MCP Action Flow), executes them, and synthesizes a final response.
3. **Advanced Retrieval (RAG):** When knowledge is needed, the `rag_service` performs a hybrid search (vector + keyword) across ingested documents, optionally applying reranking, and extracts exact citations.
4. **Rich Streaming Response:** The backend streams Server-Sent Events (SSE), delivering the response in distinct blocks (`MarkdownBlock`, `TableBlock`, `ArtifactBlock`, `CitationBlock`) which the frontend `BlockRenderer` renders dynamically in real-time.
5. **Cost & Artifact Tracking:** During execution, `llm_usage_events` tracks exact tokens and costs, applying hard quotas if necessary. The user can then download generated files (CSVs, PDFs) via the `artifacts` service.

## 2. FEATURE INVENTORY
- **Multi-LLM Gateway (LiteLLM):** [VERIFIED WORKING] (Evidence: `ai_agent/core/llm_gateway.py`, `src/api/llm.ts`)
- **LangGraph Agent Runtime:** [VERIFIED WORKING] (Evidence: `ai_agent/core/agent_runtime.py`, `src/hooks/useMessageV2.ts`)
- **Advanced RAG with Hybrid Search & Citations:** [VERIFIED WORKING] (Evidence: `ai_agent/core/rag_service.py`)
- **Streaming Server-Sent Events (SSE):** [VERIFIED WORKING] (Evidence: `ai_agent/api/v1/streaming.py`, `src/api/messagesv2.ts`)
- **Structured Block-Based Responses:** [VERIFIED WORKING] (Evidence: `ai_agent/core/response_schemas.py`, `src/components/chat/BlockRenderer.tsx`)
- **Token/Cost Usage Tracking & Quotas:** [VERIFIED WORKING] (Evidence: `ai_agent/core/usage_tracker.py`, `src/api/usage.ts`)
- **File Artifact Generation (PDF/CSV/XLSX):** [VERIFIED WORKING] (Evidence: `ai_agent/api/v1/artifacts.py`, `src/api/artifacts.ts`)
- **Background Async Document Processing (Celery):** [VERIFIED WORKING] (Evidence: `ai_agent/tasks/document_tasks.py`)
- **PII & Prompt Injection Guardrails:** [VERIFIED WORKING] (Evidence: `ai_agent/core/guardrails.py`)
- **MCP Action Flow Pipeline:** [VERIFIED WORKING] (Evidence: `ai_agent/services/pipelines.py`)
- **Langfuse Observability Tracing:** [VERIFIED WORKING] (Evidence: `ai_agent/core/langfuse_integration.py`)
- **Voice Agent Integration:** [SCAFFOLDED ONLY] (Evidence: Listed as a Next Step to refactor old endpoints to new AgentRuntime)
- **Multi-Agent Supervisor Pattern:** [SCAFFOLDED ONLY] (Evidence: Listed in Next Steps, not yet implemented)
- **Visual Workflow Builder:** [SCAFFOLDED ONLY] (Evidence: Listed in Next Steps, currently configured via code)

## 3. KEY SELLING POINTS
- **Zero Vendor Lock-in (Multi-LLM Gateway):** -> *Why buyers care:* If OpenAI raises prices or experiences an outage, you aren't stranded. Flip a single config switch and instantly route traffic to Claude 3.5 Sonnet, Gemini, or open-source models, without rewriting a single line of agent logic.
- **True Agentic Power, Not Just Chat:** -> *Why buyers care:* Simple chatbots hit a wall on complex tasks. Our LangGraph runtime enables multi-step planning, automated tool use, and autonomous execution, letting the agent solve multi-part problems independently.
- **Enterprise-Grade Cost Control:** -> *Why buyers care:* Generative AI costs can spiral fast. Agent IQ tracks every single token and cent per user/agent, enforcing daily or monthly quotas so you never get a surprise cloud bill.
- **Verifiable RAG with Exact Citations:** -> *Why buyers care:* Hallucinations kill enterprise trust. Agent IQ's hybrid search and block-based response system provides exact document and page-level citations for every fact, making the AI's logic instantly auditable.
- **Built-in Security & PII Guardrails:** -> *Why buyers care:* Deploying AI in healthcare or finance requires strict compliance. Agent IQ intercepts sensitive PII (via Presidio) and blocks prompt injections *before* data ever leaves your network.

## 4. TARGET CUSTOMER [PLACEHOLDER]
- **Role:** CIO, VP of Engineering, Head of AI/Innovation.
- **Industry:** Financial Services, Healthcare, Enterprise SaaS, Legal Tech.
- **Company Size:** Mid-market to Enterprise (1000+ employees).
- **Pain Point:** Teams are stuck in "AI Pilot Purgatory." They can build a simple OpenAI wrapper, but struggle to move to production because they lack security guardrails, cost controls, multi-step agent orchestration, and reliable background document ingestion.

## 5. PRICING & PACKAGING [PLACEHOLDER]
- **Pro Tier:** $999/month. Includes Multi-LLM routing, standard RAG ingestion, basic streaming, and up to 50 active users.
- **Business Tier:** $2,499/month. Unlocks the LangGraph Agent Runtime, file artifact generation, strict usage quotas, and Langfuse observability integration.
- **Enterprise Tier:** Custom Pricing. Includes VPC deployment options, advanced PII/security guardrails, custom MCP server integrations, and dedicated support.

## 6. COMPETITIVE POSITIONING [PLACEHOLDER]
- **Versus Raw OpenAI / Assistants API:** Building directly on OpenAI means lock-in. It also means you have to build your own token tracking, PII redaction, background queueing for big PDFs, and frontend streaming. Agent IQ gives you that entire enterprise scaffolding out of the box, completely model-agnostic.
- **Versus "Low-Code" Bot Builders:** No-code tools are great for simple FAQs but break on complex edge cases. Agent IQ is built for engineering teams who want real agentic capability (LangGraph, Celery, LlamaIndex) wrapped in a developer-friendly, robust architecture.

## 7. OBJECTION HANDLING
- **"We are already building an AI wrapper internally."** -> *Response:* Building the API call is easy. But have you built granular token quota tracking? Background Celery queues for large PDF parsing? SSE streaming for rich UI blocks? PII redaction? Agent IQ skips the boilerplate so your team can focus on business logic.
- **"What if we want to change models next year?"** -> *Response:* That's exactly why we built the LiteLLM gateway. You can switch from GPT-4o to Anthropic or even local models by changing a single config variable. Your agent logic and RAG pipeline stay exactly the same.
- **"Is our data secure? We're highly regulated."** -> *Response:* Yes. We have built-in Presidio-based PII detection and prompt injection firewalls. Your data can be sanitized before it ever hits an external LLM, and we support self-hosted/Azure deployments.
- **"AI hallucinates too much for our use case."** -> *Response:* That's why we don't rely on raw LLM knowledge. Our advanced RAG service uses LlamaIndex with hybrid search (keyword + vector) and explicit citations. The frontend explicitly renders the source document and page number for every claim.
- **"We have massive document libraries. Won't that crash the app?"** -> *Response:* No. We use Celery for async background processing. It chunks, embeds, and tracks job progress asynchronously without tying up your web server.

## 8. KNOWN LIMITATIONS
- **Voice Integration Incomplete:** The voice endpoint has not yet been migrated to the new block-based AgentRuntime. If a customer needs voice right now, it will require engineering effort to refactor.
- **No Visual Workflow Builder:** Agent behaviors and multi-step plans must currently be configured via code. There is no drag-and-drop UI for business users to build agents yet.
- **Multi-Agent Collaboration Pending:** While the runtime supports multi-step tool use, advanced multi-agent patterns (e.g., a "Supervisor" agent delegating to "Worker" agents) are on the roadmap but not fully scaffolded.
- **Long-term Memory:** The system tracks persistent run state (`agent_runs`), but cross-session, long-term conceptual memory (remembering user preferences across months) is not natively built into the current v2 schemas.

## 9. EXAMPLE USE CASES [PLACEHOLDER]
When speaking to prospects, weave these real-world examples into the conversation to make the abstract capabilities of Agent IQ feel concrete and valuable.

### Use Case 1: ERP Automation via SAP MCP Integration
- **The Problem:** A manufacturing company's sales team spends 15 hours a week manually logging into SAP to check inventory levels and create purchase orders based on email requests.
- **The Agent IQ Solution:** Using the MCP Action Flow, we connect Agent IQ directly to the SAP MCP server. A sales rep simply asks the agent, "Check inventory for part #4829 and generate a PO for 500 units." Agent IQ autonomously executes the multi-step plan: fetching inventory via the SAP tool, validating stock rules, and executing the PO creation tool—all securely within guardrails.

### Use Case 2: Autonomous Database Querying (Text-to-SQL)
- **The Problem:** Product managers constantly interrupt data engineers for simple SQL queries like "How many active users signed up last month from Europe?"
- **The Agent IQ Solution:** Agent IQ is granted scoped read-only access to a data warehouse (e.g., Snowflake or PostgreSQL) via an MCP connector. When asked a natural language question, the agent's LangGraph runtime formulates the exact SQL query, executes it, fetches the rows, and uses the structured block-response to render a beautiful data table and download an Excel artifact for the PM—zero data engineering time required.

### Use Case 3: Enterprise Legal Document Review (Advanced RAG + Celery)
- **The Problem:** A law firm needs to cross-reference a massive 500-page M&A contract against three years of past agreements, but typical chatbots crash on large PDFs or hallucinate legal clauses.
- **The Agent IQ Solution:** The massive PDF is uploaded and asynchronously processed in the background by Celery so the app never freezes. When the lawyer asks, "Does this contract contain a non-compete clause for executives?", the RAG service uses hybrid search (vector + keyword) to scan all documents. It returns a definitive answer alongside an exact citation (e.g., "M&A_Contract_v3.pdf, Page 47"), giving the lawyer 100% confidence without hallucinations.

### Use Case 4: Customer Support Triage with PII Guardrails
- **The Problem:** A fintech company wants an AI to summarize inbound customer support emails, but the emails contain highly sensitive credit card numbers and Social Security numbers.
- **The Agent IQ Solution:** Agent IQ is deployed with the Presidio PII guardrail enabled. Before the customer's email is ever sent to the LLM (like OpenAI or Claude), the guardrail intercepts and redacts the sensitive data (replacing it with `[CREDIT_CARD]`). The agent safely summarizes the issue, categorizes it, and routes it to the correct human department without ever leaking sensitive financial data to the cloud provider.
