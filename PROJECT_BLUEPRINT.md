# WhatsApp-Only Personal AI Agent

## Project Blueprint & Pre-Development Specification

**Document type:** Master project specification\
**Version:** 1.0\
**Status:** Phase 0 --- Research and technical validation\
**Product scope:** WhatsApp only\
**Primary account:** User's existing personal WhatsApp account\
**Development approach:** Research-first, phased implementation

------------------------------------------------------------------------

# 1. Project Definition

## 1.1 Vision

Build a personal AI agent that operates exclusively through the user's
existing WhatsApp experience. The user will interact with the agent
through WhatsApp messages and, where technically supported, voice
messages.

The system will understand conversations, maintain useful context,
interpret instructions, manage tasks and reminders, and perform
explicitly authorized messaging actions.

This is a WhatsApp-only product from the user's perspective. The AI
reasoning engine, database, scheduler and integration services operate
behind the scenes. They are infrastructure, not additional user-facing
products.

## 1.2 Product Definition

> An intelligent, persistent and permission-controlled personal AI agent
> that lives inside the user's existing WhatsApp experience, understands
> accessible conversations and voice messages, manages personal tasks
> and reminders, and executes authorized messaging actions on the user's
> behalf.

## 1.3 Product Boundary

**Included** - Existing personal WhatsApp as the only user-facing
interface. - AI conversations through WhatsApp. - Understanding of
accessible incoming messages and conversation context. - Contextual
replies and authorized third-party messaging. - Voice-message
understanding when audio can be obtained through a supported,
user-authorized workflow. - Personal memory. - Task and reminder
management. - Proactive suggestions and follow-up detection. - Agent
configuration and control through WhatsApp commands where feasible.

**Excluded** - A separate web dashboard as a user interface. - Telegram,
Discord, email or other communication channels. - A general-purpose
standalone assistant app. - A separate web chat interface. -
Unrestricted access to WhatsApp's private database or complete chat
history.

An Android companion application may be required as an internal
integration bridge. It is not a separate user-facing assistant
interface.

------------------------------------------------------------------------

# 2. Problem Statement and Objectives

Traditional chatbots commonly respond to individual messages without
persistent personal context, reliable task continuity or controlled
execution of real-world actions.

A personal agent needs to: - Understand what people are communicating. -
Distinguish instructions from ordinary statements. - Identify who needs
a response or follow-up. - Remember relevant context. - Understand
accessible voice messages. - Manage personal tasks and reminders. -
Execute permitted actions and report their actual outcomes.

## 2.1 Objectives

1.  Build an independent AI agent with reasoning and tool-execution
    capabilities.
2.  Integrate the agent with the user's existing personal WhatsApp
    through a supported method.
3.  Understand incoming message content and available conversation
    context.
4.  Support natural-language conversations in English, Hindi and
    Hinglish.
5.  Process voice messages when audio is available through an authorized
    workflow.
6.  Create, update and manage tasks and reminders.
7.  Identify possible commitments and follow-ups.
8.  Draft and send authorized messages on the user's behalf.
9.  Maintain short-term and long-term memory.
10. Provide a safe way to control and pause autonomous behaviour through
    WhatsApp.

------------------------------------------------------------------------

# 3. Core Functional Requirements

## 3.1 WhatsApp-Native Interaction

The user should be able to communicate with the agent through WhatsApp
using natural-language messages.

Example commands: - "Summarize my important messages." - "Remind me to
call Rahul tomorrow at 5." - "Tell Rahul that the meeting is shifted to
5 PM." - "What tasks are pending?" - "Remember that I prefer short
professional replies." - "Stop automatic replies for now."

The system must not assume that every command can be executed through
every WhatsApp integration method. Each capability must be validated.

## 3.2 Conversation Understanding

The agent should: - Interpret available incoming message content. -
Identify sender information when exposed by the integration. - Retrieve
relevant stored context. - Classify intent. - Identify entities such as
names, dates, times and requested actions. - Recognize ambiguity and ask
for clarification. - Avoid treating ordinary statements as instructions.

Examples:

  -----------------------------------------------------------------------
  Message                             Correct interpretation
  ----------------------------------- -----------------------------------
  "Rahul is coming tomorrow."         Statement; not an instruction to
                                      message Rahul

  "Tell Rahul the meeting is at 5     Explicit third-party messaging
  PM."                                request

  "Remind me to call Rahul tomorrow." Reminder request

  "Reply yes to this message."        Reply in the current conversation

  "We should meet next week."         Possible commitment; suggest a
                                      reminder rather than assuming an
                                      action
  -----------------------------------------------------------------------

## 3.3 Messaging

The agent should support: - Reply drafting. - Replies to the current
sender. - New messages to third-party contacts. - Recipient resolution
using available contact data. - Message generation based on context. -
Delivery-result tracking where the integration exposes it. - Manual
fallback when sending is unsupported or uncertain.

A generated draft is not a sent message. The agent must never report
success unless the sending mechanism provides evidence of success.

## 3.4 Voice Understanding

The intended workflow: 1. Obtain audio through a supported,
user-authorized mechanism. 2. Transcribe speech. 3. Detect language
where supported. 4. Interpret the meaning. 5. Summarize or extract tasks
and instructions. 6. Ask for clarification when transcription or intent
confidence is insufficient. 7. Execute only authorized actions.

Notification access alone must not be assumed to provide voice-note
audio.

## 3.5 Personal Memory

Memory categories: - User preferences. - Approved personal facts. -
Relevant contact context. - Ongoing commitments. - Task-related
context. - Temporary conversation context.

Memory requirements: - Retrieve only relevant information. - Distinguish
temporary context from persistent memory. - Allow correction and
deletion workflows. - Apply retention rules. - Never treat stored
knowledge as permission to perform an action.

## 3.6 Tasks and Reminders

The agent should: - Create tasks from natural-language instructions. -
Extract possible tasks from accessible conversations. - Set deadlines
and priorities. - Update and complete tasks. - Create one-time and
recurring reminders. - Handle timezone-aware scheduling. - Notify
through WhatsApp when the delivery route supports it. - Track scheduled,
delivered, failed and cancelled states.

## 3.7 Proactive Assistance

The agent may identify: - Potential commitments. - Unanswered
requests. - Pending follow-ups. - Possible reminders. - Important
unresolved tasks.

Proactive understanding should normally produce a suggestion. It must
not automatically create commitments or contact people unless an
explicit policy authorizes the action.

## 3.8 WhatsApp-Based Agent Controls

Possible commands include: - Pause agent. - Resume agent. - Show pending
tasks. - Show reminders. - Review recent actions. - Disable automatic
replies. - Enable automatic replies. - Forget a stored preference. -
Change a contact's permission.

These controls must be authenticated and protected against commands from
unauthorized senders.

------------------------------------------------------------------------

# 4. WhatsApp Integration: Feasibility and Constraints

## 4.1 Initial Integration Candidate

The first candidate is an Android companion application using supported
Android notification APIs, particularly `NotificationListenerService`.

The companion may be able to receive notification events and access
notification content or reply actions when the source application
exposes them.

This is a feasibility candidate, not a guarantee of full WhatsApp
integration.

## 4.2 Capabilities to Validate

-   Incoming WhatsApp notification detection.
-   Message text availability.
-   Sender and conversation identification.
-   Notification reply-action availability.
-   Behaviour with muted conversations.
-   Behaviour with hidden notification previews.
-   Group-message handling.
-   Background execution reliability.
-   Battery optimization impact.
-   Audio and attachment accessibility.
-   Outgoing message limitations.
-   Device restart and reconnection behaviour.

## 4.3 Explicit Limitations

Notification access is not equivalent to unrestricted WhatsApp account
access. It does not guarantee: - Complete historical chat access. -
Access to every message. - Access to WhatsApp's private database. -
Access to messages that do not generate accessible notifications. -
Reliable voice-note file access. - Arbitrary outbound messaging. -
Reliable delivery receipts.

The system must not depend on reverse-engineered WhatsApp protocols,
session-cookie extraction, unauthorized database access or fragile
automation as its core integration.

If an action cannot be completed through a supported route, the agent
must create a draft or request manual execution. It must not pretend the
action succeeded.

## 4.4 Official WhatsApp Business API Consideration

The official WhatsApp Business Platform is a separate integration route
with business-oriented account and messaging requirements. It must not
be assumed to provide general-purpose control of an existing personal
WhatsApp account.

It may be evaluated as an alternative only if the user later agrees to a
different account or communication arrangement. It is not the primary
product direction.

------------------------------------------------------------------------

# 5. Proposed System Architecture

## 5.1 Architecture Principles

-   WhatsApp is the only user-facing communication interface.
-   Agent intelligence must be independent of WhatsApp-specific
    integration code.
-   The Android component is a bridge, not the AI brain.
-   The cloud backend owns reasoning, memory, permissions and execution.
-   All incoming channel events should be normalized into an internal
    event format.
-   External actions must pass through a policy and permission layer.
-   Unsupported actions must have an honest manual fallback.

## 5.2 Logical Components

### A. WhatsApp Integration Bridge

-   Android companion application.
-   Device pairing and authentication.
-   Supported notification event capture.
-   Notification reply actions where available.
-   User-authorized audio-sharing workflow.
-   Secure event transmission to the backend.

### B. Agent Core

-   Orchestrator.
-   Intent classification.
-   Entity extraction.
-   Context retrieval.
-   Reasoning and planning.
-   Tool selection.
-   Response generation.
-   Memory retrieval and updates.

### C. Application Services

-   Contact resolution.
-   Messaging service.
-   Voice processing.
-   Task manager.
-   Reminder manager.
-   Background job processing.

### D. Security and Policy Layer

-   Device authentication.
-   Sender authorization.
-   Contact allowlists.
-   Action-level permissions.
-   Sensitive-action restrictions.
-   Rate limits.
-   Duplicate-action prevention.
-   Audit logging.
-   Emergency pause.

### E. Data Layer

-   PostgreSQL for structured operational data.
-   Persistent agent sessions and memory.
-   Task and reminder records.
-   Permissions and action history.
-   Separate object storage for audio or attachments when required.

## 5.3 Event Flow

1.  WhatsApp generates an event visible to the supported Android
    integration.
2.  The Android bridge captures only permitted, available information.
3.  The bridge securely sends a normalized event to the backend.
4.  The backend validates the device and event.
5.  The agent retrieves relevant context.
6.  The agent classifies intent and proposes a response or action.
7.  The policy layer checks authorization.
8.  The action is executed through a supported route, or converted into
    a manual fallback.
9.  The result is recorded.
10. The user receives an honest status update through WhatsApp where
    delivery is supported.

------------------------------------------------------------------------

# 6. Proposed Technology Stack

  -----------------------------------------------------------------------
  Layer                   Proposed technology     Status
  ----------------------- ----------------------- -----------------------
  Backend                 Python + FastAPI        Proposed

  Agent orchestration     Custom modular          Proposed
                          tool-calling            
                          orchestrator            

  Android bridge          Kotlin + Android APIs   Proposed

  WhatsApp integration    Notification-based      Unverified
                          integration candidate   

  Database                Databricks Lakebase     Preferred, unverified
                          PostgreSQL              

  Database alternative    Supabase or another     Candidate
                          managed PostgreSQL      
                          provider                

  LLM                     Provider selected after Unverified
                          capability, privacy and 
                          cost evaluation         

  Speech-to-text          Provider selected after Unverified
                          multilingual testing    

  Scheduling              Persistent job          Proposed
                          scheduler and           
                          background workers      

  Hosting                 Cloud backend with      Proposed
                          local development       

  Version control         Git + GitHub            Proposed
  -----------------------------------------------------------------------

The initial agent should be a modular single-agent system with tools. A
multi-agent architecture is not required unless later evidence justifies
it.

------------------------------------------------------------------------

# 7. Database Strategy

## 7.1 Preferred Candidate: Databricks Lakebase

Lakebase is a managed PostgreSQL offering and is a candidate for
persistent operational agent state.

Potential uses: - User configuration. - Paired devices. - Contact
metadata. - Conversation references. - Permitted message records. -
Agent sessions. - Persistent memory. - Tasks and reminders. - Action
proposals. - Permissions. - Audit logs. - Scheduled jobs. - Processed
event identifiers.

## 7.2 Required Validation

Before selection, evaluate: - Workspace and regional availability. -
Pricing and compute configuration. - Scale-to-zero behaviour. - Wake-up
latency. - Connection pooling and retry behaviour. - Connectivity from
the chosen cloud backend. - Authentication and SSL requirements. -
Backup and recovery. - PostgreSQL compatibility. - Required extension
availability, including pgvector if needed. - Operational monitoring.

Scale-to-zero may reduce cost but can introduce wake-up latency. An
always-on assistant may require a different compute configuration.

## 7.3 Alternatives

Compare Lakebase with Supabase and other managed PostgreSQL services.

The comparison should consider: - Total monthly cost. - Ease of
development. - Authentication requirements. - Network compatibility. -
Reliability. - Backup and recovery. - Vector search requirements. -
Operational complexity.

Do not introduce multiple databases without a specific architectural
requirement.

## 7.4 Logical Data Model

Proposed entities: 1. Users. 2. Devices. 3. Contacts. 4. Conversations.
5. Messages. 6. Agent sessions. 7. Agent memories. 8. Tasks. 9.
Reminders. 10. Action proposals. 11. Action permissions. 12. Action
logs. 13. Processed events. 14. Scheduled jobs. 15. Media assets.

Detailed SQL schemas, indexes, constraints and relationships will be
finalized after the database decision.

The system should not retain every WhatsApp message by default. Data
collection and retention must be minimized and configurable.

------------------------------------------------------------------------

# 8. Agent Intelligence and Tool Design

## 8.1 Initial Tool Categories

**Messaging tools** - Resolve contact. - Draft reply. - Draft new
message. - Send authorized message through an available adapter. - Check
action status where supported.

**Task tools** - Create task. - Update task. - Complete task. - List
pending tasks.

**Reminder tools** - Create reminder. - Update reminder. - Cancel
reminder. - List reminders.

**Memory tools** - Retrieve relevant memory. - Store approved memory. -
Update memory. - Delete memory.

**System tools** - Read agent settings. - Check permissions. - Pause
execution. - Resume execution. - Record audit event.

## 8.2 Intent Categories

The agent should distinguish: - Ordinary statement. - Direct
instruction. - Reply request. - Third-party messaging request. - Task
request. - Reminder request. - Information request. - Potential
commitment. - Sensitive action. - Ambiguous request.

## 8.3 Reasoning and Execution Separation

The agent should first interpret the request and construct a structured
action proposal. A separate policy layer should decide whether that
action is permitted.

The language model must not be the sole authority for access control.

------------------------------------------------------------------------

# 9. Security, Privacy and Autonomy

## 9.1 Security Requirements

-   Secure device pairing.
-   Authenticated bridge-to-backend communication.
-   TLS for network communication.
-   Secrets stored outside source code.
-   Database credentials never embedded in the Android app.
-   Restricted database permissions.
-   Data minimization.
-   Configurable retention.
-   Secure audit logs.
-   Protection against duplicate events and replayed actions.

## 9.2 Autonomy Policy

  -----------------------------------------------------------------------
  Action                              Initial policy
  ----------------------------------- -----------------------------------
  Understand accessible messages      Automatic

  Summarize messages                  Automatic

  Identify possible tasks             Automatic

  Suggest reminders                   Automatic

  Draft replies                       Automatic

  Low-risk replies to authorized      Automatic only when supported and
  contacts                            permitted

  Third-party messaging               Automatic only with clear
                                      instruction and explicit policy
                                      authorization

  Unknown recipient                   Confirmation required

  Ambiguous instruction               Clarification required

  Financial instructions, OTPs and    Block autonomous transmission
  credentials                         

  Irreversible actions                Explicit confirmation
  -----------------------------------------------------------------------

## 9.3 Required Safeguards

-   Separate knowledge from authorization.
-   Separate suggestions from instructions.
-   Separate drafts from sent messages.
-   Validate recipient identity.
-   Apply rate limits.
-   Prevent duplicate sends.
-   Log every attempted external action.
-   Provide an emergency pause command.
-   Do not claim success without verifiable execution results.

## 9.4 Proactive Versus Automatic

The agent may proactively identify a possible commitment or follow-up
and suggest an action.

It must not infer permission to message someone merely because a person
was mentioned in a conversation.

------------------------------------------------------------------------

# 10. Deployment Strategy

## 10.1 Development Environment

-   Windows development machine.
-   VS Code.
-   Python virtual environment.
-   Android Studio.
-   Git and GitHub.
-   Local configuration and secrets.

## 10.2 Production Architecture

-   Cloud-hosted FastAPI backend.
-   Managed PostgreSQL database.
-   Persistent background workers.
-   Android companion application.
-   Separate media storage when needed.

There will be no separate web dashboard in the product scope.

The backend must continue operating when the development laptop is
switched off. The Android bridge may still need the phone to be online
and able to expose the required WhatsApp events.

## 10.3 Reliability Requirements

-   Persistent jobs.
-   Retry policies.
-   Idempotent event processing.
-   Connection recovery.
-   Error reporting through WhatsApp where possible.
-   Database backup and recovery.
-   Monitoring of bridge connectivity.
-   Honest handling of unavailable integration capabilities.

------------------------------------------------------------------------

# 11. Risk Assessment

  -----------------------------------------------------------------------
  Risk                                Mitigation
  ----------------------------------- -----------------------------------
  Personal WhatsApp access            Validate supported Android
  limitations                         integration first

  Incomplete notification content     Define a clear supported input
                                      scope

  Notification reply unavailable      Manual WhatsApp fallback

  Voice-note audio inaccessible       User-authorized audio-sharing
                                      workflow

  Incorrect contact resolution        Confidence checks and confirmation

  Unintended autonomous messages      Explicit permissions and policy
                                      enforcement

  LLM hallucinations                  Ground actions in available context

  Duplicate actions                   Idempotency and event tracking

  Database cost or latency            Benchmark providers and compute
                                      modes

  Backend connectivity failure        Retry logic and monitoring

  Sensitive data exposure             Encryption, minimization and
                                      retention controls

  Android background restrictions     Real-device reliability testing
  -----------------------------------------------------------------------

------------------------------------------------------------------------

# 12. Development Roadmap

## Phase 0 --- Research and Foundation

-   Finalize requirements and product boundaries.
-   Test WhatsApp notification access on the target Android device.
-   Test sender identification and notification reply actions.
-   Investigate an authorized voice-note input workflow.
-   Evaluate Lakebase and alternatives.
-   Validate cloud-to-database connectivity.
-   Evaluate LLM and speech-to-text options.
-   Finalize architecture and security decisions.
-   Approve Phase 1 implementation scope.

**Exit condition:** Major technical assumptions are verified or
explicitly documented as limitations, and the Phase 1 specification is
ready.

## Phase 1 --- Agent Foundation

-   Set up backend.
-   Implement authentication.
-   Build the agent orchestrator.
-   Integrate the selected LLM.
-   Implement the tool framework.
-   Integrate the selected database.
-   Implement persistent sessions and audit logging.

## Phase 2 --- WhatsApp Integration

-   Build Android companion.
-   Implement secure device pairing.
-   Capture supported notification events.
-   Normalize incoming events.
-   Implement supported reply actions.
-   Implement manual fallback.
-   Validate real-device reliability.

## Phase 3 --- Intelligence and Memory

-   Implement intent understanding.
-   Implement entity extraction.
-   Implement contact resolution.
-   Implement context retrieval.
-   Implement persistent memory.
-   Support English, Hindi and Hinglish.
-   Add proactive suggestions.

## Phase 4 --- Voice Intelligence

-   Implement authorized audio input.
-   Integrate speech-to-text.
-   Add multilingual transcription.
-   Implement voice summarization.
-   Extract tasks and instructions from audio.

## Phase 5 --- Autonomous Execution

-   Implement messaging tools.
-   Implement task management.
-   Implement reminders.
-   Enforce permission policies.
-   Implement retries and duplicate prevention.
-   Validate actual action outcomes.

## Phase 6 --- Production Reliability

-   Deploy backend.
-   Configure persistent workers.
-   Implement monitoring.
-   Test security.
-   Validate backup and recovery.
-   Perform end-to-end testing on the actual WhatsApp account and phone.

------------------------------------------------------------------------

# 13. Engineering Rules

1.  Work on one phase at a time.
2.  Inspect existing code before modifying it.
3.  Preserve working functionality.
4.  Avoid unnecessary dependencies and files.
5.  Do not create fake or demo functionality.
6.  Do not assume unsupported WhatsApp capabilities.
7.  Use real integrations and test actual workflows.
8.  Keep the agent core independent of WhatsApp adapter code.
9.  Maintain clear separation between planned, verified and implemented
    features.
10. Never report an external action as successful without evidence.
11. Keep the user-facing product exclusively within WhatsApp.
12. Update this master specification when important decisions change.

------------------------------------------------------------------------

# 14. Phase 0 Acceptance Criteria

Phase 0 is complete when:

-   The WhatsApp-only product scope is finalized.
-   The personal WhatsApp integration route has been tested.
-   Supported and unsupported messaging capabilities are documented.
-   Voice input feasibility is understood.
-   Database provider selection is justified.
-   AI and voice providers are selected based on evaluation.
-   Cloud deployment dependencies are understood.
-   Security and autonomy policies are documented.
-   The architecture is approved.
-   Phase 1 implementation requirements are ready.

No production application development should begin before these criteria
are met.

------------------------------------------------------------------------

# 15. Final Project Documentation Policy

Only two primary project documents will be maintained.

**Document 1 --- PROJECT_BLUEPRINT.md**

This document: the pre-development specification, research findings,
architecture, technical decisions, roadmap and evolving implementation
status.

**Document 2 --- FINAL_PROJECT_DOCUMENTATION.md**

Created only after project completion. It will document the actual
implemented system, including: - Final architecture. - Actual technology
stack. - Repository structure. - Database schema. - API and integration
details. - Agent workflows. - WhatsApp integration. - Voice
processing. - Memory, tasks and reminders. - Security and permissions. -
Deployment and setup instructions. - Testing results. - Known
limitations. - Future improvements.

The final document must reflect the delivered implementation, not simply
repeat the original plan.

------------------------------------------------------------------------

## Final Product Principle

**One user-facing channel: WhatsApp. One central intelligence: the AI
agent. One controlled execution system: authorized actions with
traceable outcomes.**

Build the agent's foundation first, validate WhatsApp integration, and
enable autonomy only after reliability and permissions have been
established.


------------------------------------------------------------------------

# 16. Phase 0 Technical Research & Validation Findings

## 16.1 WhatsApp Android Integration Findings (Section 4)

- **Incoming Text & Metadata (`NotificationListenerService` + `MessagingStyle`):**
  - WhatsApp (`com.whatsapp`) exposes active unread message text and sender/group context via `Notification.MessagingStyle` (`EXTRA_MESSAGES`, `EXTRA_CONVERSATION_TITLE`, `EXTRA_IS_GROUP_CONVERSATION`, and `Person` objects).
  - **Hard Boundaries:** Notifications only expose active, un-dismissed messages. Messages read/dismissed on WhatsApp Web/Desktop before capture are missed, and historical chat archives are inaccessible. Locked/hidden chats suppress text.
- **Replies (`RemoteInput`):**
  - Direct-reply `Notification.Action` with `RemoteInput` allows replying to an *active* notification's `PendingIntent`.
  - **Hard Boundaries:** `PendingIntent` tokens are single-use/expiring (invalidated if the notification is dismissed or replied to elsewhere) and **cannot** initiate cold outbound messages to contacts without an active notification. All `PendingIntent.send()` calls must handle `CanceledException` and fall back to a manual draft (`wa.me` deep link / copyable draft).
- **Voice Notes (`Intent.ACTION_SEND` Share Sheet):**
  - `NotificationListenerService` only sees placeholder text (e.g., `"Voice message (0:15)"`) — raw `.opus`/`.ogg` audio bytes are **never** exposed in notification bundles.
  - **Supported Workflow:** User long-presses a voice note in WhatsApp -> Share -> selects the Android Companion (`Intent.ACTION_SEND` `content://` URI) -> Companion streams `.opus`/`.ogg` to the backend for STT.
- **Background & OEM Restrictions:**
  - Android Doze mode and OEM battery killers (Samsung, Xiaomi, OnePlus) can kill `NotificationListenerService`. Requires onboarding battery-optimization exemption (`REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`), a lightweight Foreground Service, `WorkManager` upload retries, and a backend heartbeat monitor.
- **Pending Real-Device Verification:**
  - Must be tested on the owner's actual Android phone (notification structure, muted chats, hidden previews, group chats, `RemoteInput` reliability, and Share Sheet `.opus` capture).

## 16.2 Database Provider Evaluation (Section 7)

| Criterion | Databricks Lakebase (Primary Candidate) | Supabase Managed Postgres | Neon Serverless Postgres |
|---|---|---|---|
| **Pricing** | ~$0.092/CU-hr autoscaling (~$0.069/CU-hr min baseline); ~$0.345/GB-mo storage; ~$0.200/GB-mo PITR | Free (500 MB, pauses after 1 wk); Pro $25/mo ($10 compute credit, Micro 1 GB RAM, 8 GB disk) | Free (100 CU-hr/mo, 1 GB); Usage-based ~$0.10–$0.22/CU-hr + ~$0.35/GB-mo |
| **Scale-to-Zero & Wake-Up** | 60s–7d timeout; wakes in a few hundred ms (Always-On baseline avoids cold starts) | Always-on on Pro (0 ms wake-up) | Scale-to-zero; wakes in a few hundred ms |
| **Auth & SSL** | `sslmode=require`; OAuth tokens (**60-min lifetime**, requires pool refresh) or native Postgres password | `sslmode=require`; standard Postgres password + JWT | `sslmode=require`; standard Postgres password |
| **`pgvector` & Search** | Native `pgvector` + Lakebase Search (BM25 + vector) | Native `pgvector` + bundled Object Storage | Native `pgvector` + CoW branching |
| **Network / Regions** | Bound to Databricks workspace region (AWS/Azure/select GCP) | Broad AWS regions | Broad AWS & Azure regions |

- **Single-Database Decision:** Use one PostgreSQL database for relational state, `pgvector` memory, and `ScheduledJobs` (`FOR UPDATE SKIP LOCKED`) — no Redis/second DB in Phase 1.
- **Validation Gate:** Run a connectivity, `pgvector`, and latency spike against the owner's Databricks Lakebase workspace (or activate Supabase/Neon fallback if workspace/OAuth friction is too high).

## 16.3 AI & Multilingual Voice (English / Hindi / Hinglish) Evaluation (Section 6)

- **LLM Orchestrator:** Custom modular Python tool-calling loop over a provider-agnostic interface (evaluating Gemini / OpenAI for Hinglish reasoning + structured tool calling).
- **Speech-to-Text (STT) for WhatsApp `.opus`/`.ogg` (English, Hindi, Hinglish):**
  - **OpenAI Whisper:** Strong contextual accuracy on mixed Hindi-English, but tends to output Devanagari script even for romanized Hinglish unless normalized.
  - **Deepgram (Nova-3):** Supports multilingual code-switching (`language=multi`) with very low latency.
  - **Google Chirp 3 / Gemini Audio:** Strong Indian accent/Hindi accuracy; handles `.ogg`/`.opus` audio natively in Gemini multimodal or via Chirp.
  - **Sarvam AI (Saaras):** Purpose-built for Indian languages and natural Hinglish code-switching.
  - **Next Step:** Benchmark top 2 candidates on sample WhatsApp `.opus` voice notes in English, Hindi, and Hinglish before locking Phase 4 STT selection.

## 16.4 Phase 0 Acceptance Criteria Status (Section 14)

- [x] WhatsApp-only product scope finalized (no web dashboard, no other channels).
- [x] Supported and unsupported messaging capabilities documented.
- [x] Voice input feasibility understood (`ACTION_SEND` Share Sheet workflow).
- [x] Database provider comparison & single-DB strategy documented.
- [x] Cloud deployment dependencies understood.
- [x] Security and autonomy policies documented.
- [ ] **Pending Owner/Device Validation:** Real-device Android WhatsApp notification & `RemoteInput` test on target phone.
- [ ] **Pending Workspace Validation:** Databricks Lakebase workspace/region connectivity check (or fallback confirmation).
- [ ] **Pending Audio Benchmark:** Short English/Hindi/Hinglish `.opus` STT benchmark to lock voice provider.


------------------------------------------------------------------------

# 17. Phase 1 Implementation Status (Agent Foundation)

- **Status:** Hardened and verified locally (`17 passed, 1 skipped` in `pytest`, 0 warnings). External live LLM and managed PostgreSQL tests remain blocked pending credentials/infrastructure.
- **Verified Components (Local):**
  - FastAPI backend (`app/main.py`, `app/api/routes.py`, `app/api/deps.py`) with `/health`, fail-closed Bearer-token-protected `/api/v1/agent/turn` and `/api/v1/sessions`, and centralized exception handlers (`401`, `403`, `404`, `422`, `502`, `503`).
  - Environment-based configuration (`app/config.py`, `.env.example`) and structured JSON logging with secret/Bearer redaction (`app/logging_config.py`).
  - SQLAlchemy 2.x models (`sessions`, `messages`, `audit_logs`), `normalize_database_url()` (`postgres://` / `postgresql://` -> `postgresql+psycopg://`), `pool_pre_ping=True`, `pool_recycle=1800` for PostgreSQL/Lakebase, and Alembic migration `0001_initial_phase1` (`app/db/`, `alembic/`).
  - Provider-independent `LLMProvider` interface (`app/llm/base.py`) and `OpenAICompatibleProvider` adapter (`app/llm/openai_compat.py`) with timeout configuration and clean `LLMProviderError` handling.
  - Modular `ToolRegistry` (`app/tools/`) enforcing `RESTRICTED` and `REQUIRES_APPROVAL` permission gates, Pydantic argument validation, and `get_current_datetime`.
  - Channel-agnostic `AgentOrchestrator` (`app/agent/orchestrator.py`) with cross-channel/cross-user session isolation and per-turn identical tool-call deduplication.
- **Security Review Findings & Fixes Applied:**
  - *Fixed:* `ToolRegistry.execute()` now blocks `ToolPermission.REQUIRES_APPROVAL` unless `approved=True` (previously only `RESTRICTED` was blocked).
  - *Fixed:* `AgentOrchestrator._resolve_or_create_session()` now raises `SessionNotFoundError` (404) for unknown `session_id` and `SessionAccessError` (403) for channel/user mismatches instead of silently creating/exposing sessions.
  - *Fixed:* `AgentOrchestrator` deduplicates identical `(tool_name, arguments_json)` calls within a single turn to prevent stuck tool loops.
- **Unverified External Integrations & Remaining Blockers:**
  - **Live LLM Provider:** `test_live_llm_provider_integration` was **skipped** because `LLM_API_KEY` is not configured (`.env` does not exist).
  - **Managed PostgreSQL / Databricks Lakebase:** `DATABASE_URL` is unset in the environment; migrations and persistence were verified on SQLite, not yet against a live PostgreSQL/Lakebase instance (note: if Lakebase uses 60-minute OAuth tokens, Phase 2/deployment must add a token-refresh hook or use native Postgres password auth).


------------------------------------------------------------------------

# 18. Phase 2 Implementation Status (WhatsApp Android Companion Bridge)

- **Status:** Backend bridge + Android Kotlin companion implemented and verified via local unit/integration tests and Gradle APK build. **Physical Samsung Galaxy A16 verification is pending** (no device attached via ADB during build).
- **Backend Additions (`app/` & `alembic/`):**
  - Alembic migration `0002_device_pairing_and_bridge`: `pairing_codes`, `devices`, `processed_events`, `reply_instructions`.
  - Secure single-use pairing code issuance (`POST /api/v1/devices/pairing-codes`, admin-only) and device enrollment (`POST /api/v1/bridge/pair`) returning device-specific bearer tokens stored as SHA-256 hashes.
  - Device auth (`require_device_auth`) with `X-Device-Id`, hashed Bearer token, `X-Timestamp` 300s replay window, token rotation (`/api/v1/bridge/token/rotate`), and admin revocation (`/api/v1/devices/{id}/revoke`).
  - Idempotent event ingestion (`POST /api/v1/bridge/events`) forwarding eligible WhatsApp text notifications to Phase 1 `AgentOrchestrator`, plus pause/resume (`/api/v1/bridge/pause`) and reply outcome reporting (`/api/v1/bridge/replies/{id}/outcome`).
  - Backend verification: `20 passed, 1 skipped` in `pytest` (only `test_live_llm_provider_integration` skipped due to missing `LLM_API_KEY`).
- **Android Companion (`android/`):**
  - Kotlin Gradle project (`compileSdk = 36`, `targetSdk = 34`, `minSdk = 29`) with `gradlew.bat` wrapper; `testDebugUnitTest` (6 parser/URL tests) and `assembleDebug` succeeded (`BUILD SUCCESSFUL`).
  - `WhatsAppNotificationListenerService`, `WhatsAppNotificationParser` (MessagingStyle, group vs 1:1, redacted detection, stable SHA-256 `eventId`, zero message-text logging), `DeviceCredentialStore` (Android Keystore AES-GCM), `BridgeApiClient` (HTTPS-only OkHttp), `EventDeliveryWorker` (`WorkManager` exponential backoff), `RemoteInputReplyExecutor`, and minimal `MainActivity`.
- **Pending Physical-Device Verification (Samsung Galaxy A16):**
  - Device was not connected over ADB; exact Android OS version (`ro.build.version.release` / `sdk`) and all 15 physical-device tests (notification capture, `RemoteInput` reply execution, expired `PendingIntent` handling, battery/background behavior, and network recovery) must be executed on the physical phone.
