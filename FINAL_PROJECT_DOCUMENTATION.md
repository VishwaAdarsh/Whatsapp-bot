# Personal AI Agent (WhatsApp-Only) — Final Project Documentation

**Version:** 1.0 (Phases 1–6 Implemented)  
**Primary User-Facing Interface:** Personal WhatsApp (via Android Companion Bridge)  
**Backend Stack:** Python 3.14, FastAPI, SQLAlchemy 2.x, Alembic, Sarvam AI (`sarvam-105b`, `saaras:v3`, `bulbul:v3`)  
**Android Bridge:** Kotlin, `NotificationListenerService`, `RemoteInput`, Android Keystore, `WorkManager`, `OkHttp`

---

## 1. Project Overview
A single-owner Personal AI Agent designed to operate exclusively through the user's existing personal WhatsApp experience. The cloud Python/FastAPI backend owns all reasoning, memory, voice processing, task/reminder scheduling, and security policies, while an internal Kotlin Android companion bridges supported WhatsApp notifications and user-shared voice notes.

## 2. Problem Statement
Standard chatbots lack persistent personal context, safe action boundaries, multilingual Indian-language (English/Hindi/Hinglish) fluency, and reliable task/reminder continuity. This system separates conversation understanding from external execution, enforces deterministic security policies, and never fabricates delivery or action outcomes.

## 3. Objectives
1. Channel-agnostic AI agent core with provider-independent LLM, STT, and TTS interfaces.
2. Supported WhatsApp integration via Android `NotificationListenerService`, `RemoteInput`, and `Intent.ACTION_SEND` Share Sheet.
3. Multilingual understanding (English, Hindi, Hinglish, and Marathi STT/TTS where supported).
4. Persistent short-term working memory and user-isolated long-term memory.
5. Personal task management, DST/calendar-safe recurring reminders, and a persistent database-backed worker.
6. Strict security: device pairing, Keystore encryption, untrusted-sender isolation, confirmation replay protection, rate limiting, and an emergency kill switch.

## 4. Functional Requirements (Implemented)
- **Conversation & Intent:** 12-category structured intent classification (`IntentClassifier`), entity/time extraction (`time_normalizer`), and ambiguity clarification.
- **Contact Resolution:** Safe resolution (`resolved`, `ambiguous`, `unresolved`) against manually authorized `contacts` records.
- **Memory:** Bounded session context + `unresolved_question`/`active_topic` working memory + deduplicated `memories` (`POST`, `GET`, `PATCH`, `DELETE`).
- **Voice Intelligence:** User-shared voice-note ingestion (`VoiceShareActivity` -> `POST /api/v1/bridge/voice`), audio validation (MIME, 16 MB, magic bytes, WAV duration), temporary file cleanup, Sarvam `saaras:v3` STT, and optional `bulbul:v3` TTS.
- **Productivity & Scheduling:** Task CRUD, overdue detection with cooldown, one-time/relative/recurring reminders, and standalone `python -m app.worker` scheduler.
- **Security & Control:** Single-use pairing codes, revocable device tokens, emergency pause (`POST /api/v1/agent/pause`), and audit logging.

## 5. Non-Functional Requirements
- **Reliability:** Idempotent event/task/reminder/voice processing, atomic worker claiming, crash recovery, and exponential backoff retries.
- **Security:** Fail-closed Bearer auth (`AGENT_API_TOKEN`), SHA-256 hashed device tokens, Android Keystore AES-GCM storage, HTTPS-only Android config (`usesCleartextTraffic=false`), and JSON log secret redaction.
- **Privacy:** Sensitive-secret filtering (OTPs, passwords, API keys, card/account numbers), immediate temp audio deletion, and zero raw audio stored in PostgreSQL.

## 6. System Architecture
```text
[Personal WhatsApp]
   |-- NotificationListenerService / RemoteInput / ACTION_SEND Share Sheet
   v
[Android Companion Bridge (android/)] -- HTTPS + Device JWT + Keystore
   v
[FastAPI Backend (app/main.py)]
   |-- Security Gate (Policy, Rate Limiter, Emergency Pause, Device Auth)
   |-- Voice Pipeline (Audio Validation -> TempAudioStore -> Sarvam STT/TTS)
   |-- AgentOrchestrator (Intent -> Entities/Time -> Contacts -> Memory -> Tools -> LLM)
   |-- Productivity Engine (TaskService, ReminderService, Confirmation Replay Guard)
   v
[Database (SQLAlchemy + Alembic: 0001..0006)] <--> [Standalone Worker (python -m app.worker)]
```

## 7. Technology Stack
- **Backend:** Python 3.14, FastAPI, Pydantic / Pydantic Settings, SQLAlchemy 2.x, Alembic, `psycopg[binary]`, `python-multipart`.
- **AI / Voice:** `sarvamai` (`sarvam-105b`, `saaras:v3`, `bulbul:v3`), `openai` (OpenAI-compatible fallback).
- **Android:** Kotlin, Gradle 8.14.3, AGP 8.9.1 (`compileSdk=36`, `targetSdk=34`, `minSdk=29`), `WorkManager`, `OkHttp`.
- **Testing:** `pytest`, `httpx`, JUnit4.

## 8. Phase 1–6 Implementation Details
- **Phase 1:** FastAPI app, `AgentOrchestrator`, `LLMProvider`, `ToolRegistry` (`get_current_datetime`), `sessions`/`messages`/`audit_logs` (`0001`).
- **Phase 2:** Device pairing, `devices`/`pairing_codes`/`processed_events`/`reply_instructions` (`0002`), Kotlin `WhatsAppNotificationListenerService`, `WhatsAppNotificationParser`, `DeviceCredentialStore`, `EventDeliveryWorker`, `RemoteInputReplyExecutor`.
- **Phase 3:** `contacts`/`memories` (`0003`), `IntentClassifier`, `time_normalizer`, `ContactResolver`, `MemoryService`, `SarvamAIProvider`.
- **Phase 4:** `voice_jobs` (`0004`), `TempAudioStore`, magic-byte `validate_audio_payload`, `SarvamSTTProvider`, `SarvamTTSProvider`, `VoicePipelineService`, `VoiceShareActivity`.
- **Phase 5:** `tasks`/`reminders`/`scheduled_jobs`/`reminder_delivery_attempts`/`productivity_preferences` (`0005`), `recurrence.py`, `TaskService`, `ReminderService`, `PersistentSchedulerWorker`, `WhatsAppReminderDeliveryAdapter`, `ProductivityNLHandler`, `app/worker.py`.
- **Phase 6:** `pending_confirmations` + `agent_paused` (`0006`), `app/security/policy.py` (`AutonomyTier`, `evaluate_input_policy`, `SlidingWindowRateLimiter`), E2E acceptance suite.

## 9. Backend Architecture
- Entrypoint: `app/main.py` (`create_app`).
- Config & Logging: `app/config.py`, `app/logging_config.py`.
- API Routers: `app/api/routes.py` (core/memory/contacts/pause), `app/api/bridge_routes.py` (pairing/events/replies/voice), `app/api/productivity_routes.py` (tasks/reminders/preferences).

## 10. Android Architecture
- Minimal setup/pairing/pause/diagnostics UI (`MainActivity.kt`) and Share Sheet receiver (`VoiceShareActivity.kt`) — no separate chat UI.
- `WhatsAppNotificationListenerService.kt` filters to `com.whatsapp` / `com.whatsapp.w4b`, ignores group summaries and paused state, detects redacted/voice placeholders, caches active `RemoteInput` `PendingIntent`s, and enqueues eligible text events via `EventDeliveryWorker` (`WorkManager`).

## 11. Agent Orchestration
`AgentOrchestrator.handle_turn()` executes: input normalization & trust check -> emergency pause & blocked-policy gate -> short-term history -> `IntentClassifier` -> `ContactResolver` -> `MemoryService` retrieval -> `ProductivityNLHandler` -> LLM + bounded `ToolRegistry` loop -> memory candidate evaluation -> working-memory & audit persistence.

## 12. Memory Architecture
- **Short-Term:** Bounded recent messages (`max_context_messages=20`) + `SessionModel.unresolved_question` / `active_topic`.
- **Long-Term:** User-isolated `memories` with SHA-256 `content_hash` deduplication, `user_stated` vs `model_inferred` provenance, confidence thresholds, sensitive-secret rejection, and `POST`/`GET`/`PATCH`/`DELETE` management.

## 13. Voice Processing
- Validated ingestion (`ALLOWED_AUDIO_MIME_TYPES`, magic-byte container checks, 16 MB / 300s limits) -> `TempAudioStore` (deleted in `finally:`) -> `SarvamSTTProvider` (`saaras:v3`, `codemix`, retries, uncertainty flagging) -> `AgentOrchestrator` -> optional `SarvamTTSProvider` (`bulbul:v3`).

## 14. Task and Reminder Management
- `TaskService` supports `PENDING`, `IN_PROGRESS`, `COMPLETED`, `CANCELLED`, `ARCHIVED` and `LOW`–`URGENT` priorities, overdue cooldowns, and idempotency.
- `ReminderService` + `PersistentSchedulerWorker` handle one-time, relative, and recurring (`DAILY`, `WEEKDAYS`, `WEEKLY:<DAY>`, `MONTHLY:<1-31>` with month-end clamping and `ZoneInfo` DST preservation) reminders.

## 15. Database Schema (Alembic `0001`–`0006`)
Tables: `sessions`, `messages`, `audit_logs`, `pairing_codes`, `devices`, `processed_events`, `reply_instructions`, `contacts`, `memories`, `voice_jobs`, `tasks`, `reminders`, `scheduled_jobs`, `reminder_delivery_attempts`, `productivity_preferences`, `pending_confirmations`.

## 16. API Documentation
All `/api/v1/*` routes (except `POST /api/v1/bridge/pair`) require either `AGENT_API_TOKEN` (`Authorization: Bearer <token>`) or enrolled device auth (`X-Device-Id`, `Authorization: Bearer <device_token>`, `X-Timestamp`).
- System: `GET /health`, `POST /api/v1/agent/pause`, `GET /api/v1/agent/status`
- Agent & Sessions: `POST /api/v1/agent/turn`, `GET /api/v1/sessions`, `GET /api/v1/sessions/{id}`
- Contacts & Memory: `POST/GET /api/v1/contacts`, `POST/GET/PATCH/DELETE /api/v1/memories`
- Bridge: `POST /api/v1/devices/pairing-codes`, `POST /api/v1/devices/{id}/revoke`, `POST /api/v1/bridge/pair`, `GET /api/v1/bridge/status`, `POST /api/v1/bridge/pause`, `POST /api/v1/bridge/token/rotate`, `POST /api/v1/bridge/events`, `GET /api/v1/bridge/replies/pending`, `POST /api/v1/bridge/replies/{id}/outcome`, `POST /api/v1/bridge/voice`
- Productivity: `POST/GET/PATCH/DELETE /api/v1/tasks`, `POST /api/v1/tasks/{id}/complete`, `POST /api/v1/tasks/{id}/cancel`, `POST/GET/PATCH/DELETE /api/v1/reminders`, `POST /api/v1/reminders/{id}/pause|resume|cancel`, `GET/PUT /api/v1/productivity/preferences`

## 17. Security and Privacy
- Fail-closed Bearer auth (`503`/`401`/`403`), single-use device pairing, Android Keystore AES-GCM token storage, 300s replay window, sliding-window rate limiting (`429`), deterministic `AutonomyTier.BLOCKED` filter for OTPs/credentials/financial transfers, `PendingConfirmationModel` expiration & one-time consumption, untrusted external sender isolation, and secret-redacted JSON logs.

## 18. Setup Instructions
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
.\.venv\Scripts\alembic.exe upgrade head
```

## 19. Environment Variables
See [.env.example](.env.example): `AGENT_API_TOKEN`, `DATABASE_URL`, `LLM_PROVIDER`, `SARVAM_API_KEY`, `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `DEFAULT_TIMEZONE`, `STT_MODEL`, `TTS_MODEL`, `VOICE_TEMP_DIR`, `SCHEDULER_POLL_INTERVAL_SECONDS`.

## 20. Deployment Instructions
Run two independent processes against the same managed PostgreSQL `DATABASE_URL`:
1. **API Server:** `uvicorn app.main:app --host 0.0.0.0 --port 8000`
2. **Persistent Worker:** `python -m app.worker`
Build and install the Android APK (`android/gradlew.bat assembleDebug`) on the owner's phone behind an HTTPS reverse proxy.

## 21. Testing Methodology
- Deterministic unit & integration tests using isolated per-test SQLite databases migrated via Alembic `upgrade head`, `RecordingStubLLMProvider`, and stub STT/TTS/delivery transports.
- Live external API tests against Sarvam AI (`sarvam-105b`, `saaras:v3`, `bulbul:v3`).
- Android JVM unit tests (`testDebugUnitTest`) and APK compilation (`assembleDebug`).

## 22. Verified Test Results
- **Python (`.\.venv\Scripts\python.exe -m pytest -v`):** **49 passed in 30.62s** (46 deterministic unit/integration/E2E tests + 3 live Sarvam AI tests).
- **Android (`.\gradlew.bat testDebugUnitTest assembleDebug --no-daemon`):** **BUILD SUCCESSFUL** (7 JVM unit tests + debug APK build).
- **Not Yet Executed:** Live PostgreSQL/Lakebase migration (`DATABASE_URL` unset) and physical Samsung Galaxy A16 ADB tests (no device connected).

## 23. Known Limitations
1. **Outbound WhatsApp Initiation:** `NotificationListenerService` + `RemoteInput` cannot initiate new WhatsApp messages or deliver scheduled reminders to arbitrary chats (`unsupported_outbound_whatsapp`).
2. **Voice-Note Capture:** Notifications do not expose `.opus`/`.ogg` bytes; requires user-triggered Share Sheet (`ACTION_SEND`).
3. **External Verifications Pending:** Live PostgreSQL/Lakebase and physical Samsung Galaxy A16 testing remain unexecuted.

## 24. Future Improvements
1. Execute full ADB validation on the Samsung Galaxy A16 and live migrations on Databricks Lakebase / PostgreSQL.
2. Evaluate an explicitly authorized WhatsApp Business / companion notification delivery route for scheduled reminders.
3. Add `pgvector` semantic memory embeddings once running on PostgreSQL.
