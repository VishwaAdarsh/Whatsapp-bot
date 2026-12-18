# Personal AI Agent (WhatsApp-Only) — Final Project Documentation

**Version:** 1.2 (Phases 1–6 + Cloud Production + Reliability, Diagnostics & Auto-Reply Recovery Remediation)  
**Primary User-Facing Interface:** Personal WhatsApp (via Android Companion Bridge)  
**Owner Control Plane:** Token-Gated Admin Knowledge & Situation Console (`/admin`)  
**Backend Stack:** Python 3.14, FastAPI, SQLAlchemy 2.x, Alembic (`0001`–`0008`), `pypdf`, Sarvam AI (`sarvam-105b`, `saaras:v3`, `bulbul:v3`)  
**Database & Cloud Hosting:** Databricks Lakebase Managed PostgreSQL v17.12 + Render Web Service  
**Android Bridge:** Kotlin, `NotificationListenerService`, `RemoteInput`, `Intent.ACTION_SEND`, Android Keystore AES-256-GCM, `WorkManager`, `OkHttp`

---

## 1. Project Overview
A single-owner Personal AI Agent built around the owner's existing personal WhatsApp experience. A cloud Python/FastAPI backend hosted on Render (`https://whatsapp-bot-6mnx.onrender.com`) owns reasoning, conversational memory, persona & situation awareness, voice processing, task/reminder management, and deterministic security policies, backed by Databricks Lakebase Managed PostgreSQL v17.12. An internal Kotlin Android companion bridge (`WhatsApp Bridge`) forwards eligible incoming WhatsApp notifications and user-shared voice notes to the backend and dispatches opt-in contextual replies using Android `RemoteInput`.

---

## 2. Problem Statement
Conventional chatbots lack persistent context, safe autonomy boundaries between the owner and third-party senders, natural Indian multilingual fluency (English/Hindi/Hinglish), structured task/reminder persistence, and non-fragile WhatsApp integration. This system separates conversation understanding from action authorization, verifies all classifications and tool calls deterministically, grounds external replies in owner-curated knowledge/situation state, and reports execution outcomes honestly.

---

## 3. Objectives
1. Channel-agnostic AI agent core with swappable `LLMProvider`, `SpeechToTextProvider`, and `TextToSpeechProvider` abstractions.
2. Supported personal WhatsApp integration via Android `NotificationListenerService`, `RemoteInput`, and `Intent.ACTION_SEND` Share Sheet (zero private DB scraping or reverse-engineered WhatsApp protocols).
3. Multilingual understanding and adaptive response style across English, Hindi, and Hinglish (plus Marathi STT/TTS where supported).
4. Persistent session working memory (`unresolved_question`, `active_topic`) and user-isolated long-term memory with owner-managed live situation updates and PDF/text knowledge ingestion (`/admin`).
5. Personal task management, DST/calendar-safe recurring reminders, and a standalone `python -m app.worker` persistent scheduler.
6. Defense-in-depth security: single-use pairing codes, Keystore AES-GCM device token storage, 300s replay windows, selective contact/group auto-reply gating, OTP/credential/financial blocking, confirmation replay protection, rate limiting, and emergency pause kill switch.

---

## 4. Functional Requirements (Implemented)
- **Conversation & Intent Understanding:** 12-category structured classification (`IntentClassifier`), deterministic `ZoneInfo` time/date extraction (`time_normalizer`), and ambiguity clarification.
- **Persona, Selective Auto-Reply & First-Message Intro:**
  - Supports customizable `FIRST_MESSAGE_INTRO:` (deterministic Turn 1 welcome text or PDF, seeded for Simran's Kaju SYBMS assistant) and fallback Garvit persona intro.
  - Turn 2+ adapts reply language, tone, and length to match the sender while referencing owner-uploaded `CURRENT_SITUATION:` and `[Doc: ...]` / `[PDF: ...]` knowledge chunks.
  - **Selective Contact & Group Rules (`ENABLE_BRIDGE_AUTO_REPLY`):** Unknown 1-on-1 numbers receive auto-replies when enabled; saved contacts receive auto-replies **only** when `contacts.auto_reply_enabled=True`; group chats (`is_group=True`) never receive auto-replies unless that group conversation itself is explicitly added & enabled in `contacts`.
- **Contact Resolution:** Safe resolution (`resolved`, `ambiguous`, `unresolved`) by exact name, alias, name token/prefix (`len >= 2`), and 10+ digit `phone_e164` suffix matching against authorized `contacts` records.
- **Memory & Knowledge Console (`/admin`):** Token-gated web UI (`app/api/admin_routes.py`, `app/api/admin_ui.html`) allowing the owner to update/expire live `CURRENT_SITUATION`, ingest plain-text FAQs and text-selectable PDFs (`pypdf`, up to 10 MB), set/clear `FIRST_MESSAGE_INTRO`, reset `whatsapp_android` sessions, manage selective contact auto-reply toggles, delete memories, and pause/resume the agent.
- **Voice Intelligence:** User-shared voice-note ingestion (`VoiceShareActivity` -> `POST /api/v1/bridge/voice`), MIME/size/magic-byte/WAV-duration validation, immediate temp file cleanup, Sarvam `saaras:v3` STT (`codemix`), and optional `bulbul:v3` TTS.
- **Productivity & Scheduling:** Task CRUD, overdue cooldown tracking, one-time/relative/recurring reminders (`DAILY`, `WEEKDAYS`, `WEEKLY:<DAY>`, `MONTHLY:<1-31>`), and standalone `python -m app.worker` persistent polling worker.
- **Security & Control:** Single-use pairing codes, revocable/rotatable device tokens, emergency kill switch (`POST /api/v1/agent/pause`), sliding-window rate limiter (`60 req / 60s`), and immutable `audit_logs`.

---

## 5. Non-Functional Requirements
- **Reliability:** Idempotent event/task/reminder/voice processing (`processed_events`, `idempotency_key`), exact-timestamp Android event hashing (`messageTimeMs`), instant background dispatch + expedited `WorkManager` retry fallback (`HTTP_TIMEOUT_SECONDS = 45L`), pending-reply recovery on duplicate retries, and crash-safe worker claiming (`FOR UPDATE SKIP LOCKED` on PostgreSQL).
- **Security:** Fail-closed Bearer auth (`AGENT_API_TOKEN`), SHA-256 hashed pairing codes and device tokens, Android Keystore AES-256-GCM storage, HTTPS-only Android URL validation (`usesCleartextTraffic=false`), echo/loop suppression (`3s` burst + `60s` exact reply match), sensitive-secret blocking, and automatic log redaction (`JsonFormatter`).
- **Privacy:** Sensitive-secret rejection across chat, memories, tasks, reminders, text notes, and PDF uploads; ephemeral audio deletion immediately after STT (`TempAudioStore`); zero raw audio stored in PostgreSQL; zero message-body logging in Android `NotificationListenerService`.

---

## 6. System Architecture
```text
[Personal WhatsApp on Android (com.whatsapp / com.whatsapp.w4b)]
   |-- NotificationListenerService (MessagingStyle + RemoteInput)
   |-- Intent.ACTION_SEND Share Sheet (user-shared audio stream)
   v
[Android Companion Bridge (android/)] -- HTTPS + Device Bearer + X-Timestamp
   v
[Render Web Service (https://whatsapp-bot-6mnx.onrender.com -> app/main.py)]
   |-- Auth & Rate Limits (AGENT_API_TOKEN, require_device_auth, 60/60s limiter)
   |-- Admin Console (/admin -> /api/v1/admin/* -> situation/PDF/text/welcome/contacts)
   |-- Voice Pipeline (Audio Validation -> TempAudioStore -> Sarvam STT/TTS)
   |-- AgentOrchestrator (Policy -> History -> Intent/Fast-Path -> Contacts -> Memory -> NL/Tools -> LLM)
   |-- Productivity Engine (TaskService, ReminderService, PendingConfirmations)
   v
[Databricks Lakebase PostgreSQL v17.12] <--> [Standalone Worker (python -m app.worker)]
 (Alembic 0001..0007, 17 tables, -pooler sslmode=require)
```

---

## 7. Technology Stack
- **Backend:** Python 3.14 (`>=3.11`), FastAPI, Uvicorn, Pydantic / Pydantic Settings, SQLAlchemy 2.x, Alembic, `psycopg[binary]>=3.2.0`, `python-multipart`, `pypdf>=5.0.0`, `tzdata`.
- **AI & Voice:** `sarvamai>=0.1.50` (`sarvam-105b` with `max_tokens=4096` and `reasoning_effort="low"` for chat, `saaras:v3` STT, `bulbul:v3` TTS), `openai>=1.55.0` (OpenAI-compatible fallback).
- **Database & Hosting:** Databricks Lakebase Managed PostgreSQL `17.12` (`ep-super-unit-d65g5bn1-pooler.database.ap-southeast-2.cloud.databricks.com`, `sslmode=require`, `86400s` auto-suspend), Render Web Service, UptimeRobot (`GET`/`HEAD /health`).
- **Android:** Kotlin (AGP `8.9.1`, Kotlin `2.1.0`, Gradle `8.14.3`, `compileSdk=36`, `targetSdk=34`, `minSdk=29`), `WorkManager`, `OkHttp 4.12.0`, Material Components, Android Keystore (`AES/GCM/NoPadding`).
- **Testing:** `pytest 9.2.0`, `httpx`, FastAPI `TestClient`, JUnit `4.13.2`.

---

## 8. Implementation Summary Across Phases
- **Phase 1 — Agent Foundation (`0001_initial_phase1`):** FastAPI app (`app/main.py`), `AgentOrchestrator`, `LLMProvider`/`OpenAICompatibleProvider`, `ToolRegistry` (`get_current_datetime`, `ToolPermission` gates), `sessions`/`messages`/`audit_logs`, fail-closed auth, redacted JSON logs.
- **Phase 2 — Android Bridge (`0002_device_pairing_and_bridge`):** Pairing codes, hashed device tokens, `X-Timestamp` replay protection, token rotation/revocation, `WhatsAppNotificationListenerService`, `WhatsAppNotificationParser`, `DeviceCredentialStore`, `EventDeliveryWorker`, `RemoteInputReplyExecutor`, `MainActivity`.
- **Phase 3 — Intelligence & Persistent Memory (`0003_phase3_intelligence_and_memory`):** `SarvamAIProvider`, `IntentClassifier` (12 intents + Pydantic validation), `time_normalizer`, `ContactResolver`, `MemoryService`, `contacts`/`memories` + session working-memory columns.
- **Phase 4 — Voice Intelligence (`0004_phase4_voice_jobs`):** `VoiceShareActivity` (`ACTION_SEND` PoC), `validate_audio_payload`, `TempAudioStore`, `SarvamSTTProvider` (`saaras:v3`), `SarvamTTSProvider` (`bulbul:v3`), `VoicePipelineService`, `voice_jobs`.
- **Phase 5 — Productivity & Persistent Scheduler (`0005_phase5_productivity_scheduler`):** `TaskService`, `ReminderService`, `recurrence.py`, `PersistentSchedulerWorker`, `WhatsAppReminderDeliveryAdapter`, `ProductivityNLHandler`, standalone `app/worker.py`.
- **Phase 6 — Production Integration & Hardening (`0006_phase6_autonomy_and_confirmations`):** `AutonomyTier` (`READ_ONLY`, `LOW_RISK`, `CONFIRMATION_REQUIRED`, `BLOCKED`), `SlidingWindowRateLimiter`, `PendingConfirmationModel` expiration & one-time replay protection, `agent_paused` global kill switch, E2E acceptance Workflows A–H.
- **Post-Phase-6 Production Rollout & Hardening (`0007_contact_auto_reply_toggle` & `0008_reliability_diagnostics_tracing`):**
  - Migrated to live **Databricks Lakebase PostgreSQL v17.12** (`alembic_version.version_num` widened to `VARCHAR(128)` for PostgreSQL in `alembic/env.py`) and deployed on **Render** with `HEAD /health` support for UptimeRobot.
  - Fixed `sarvam-105b` empty-reply reasoning exhaustion (`max_tokens=4096`, `reasoning_effort="low"`), added bounded retry with jitter & error classification (`AI_PROVIDER_TIMEOUT`, `AI_PROVIDER_ERROR`, `AI_RESPONSE_INVALID`), and removed silent synthetic WhatsApp reply fallbacks on empty AI output (`EMPTY_AI_REPLY`).
  - Added WhatsApp live-notification fast-path in `AgentOrchestrator`, selective `auto_reply_enabled` contact toggle + group suppression, deterministic Turn 1 `FIRST_MESSAGE_INTRO` + Garvit/Kaju persona, system/reaction/call alert filtering, and **Admin Knowledge & Situation Console (`/admin`)**.
  - **Reliability & Diagnostics Remediation (`0008`):** Added end-to-end `trace_id` correlation (`tr-...`), 12-gate `_evaluate_reply_policy` returning structured `reply_decision` (`ReplyReasonCode`), atomic single-transaction `ProcessedEventModel` + `ReplyInstructionModel` persistence, validated `ReplyInstructionLifecycle` transitions (`AVAILABLE -> DISPATCHING -> DISPATCHED/EXPIRED/FAILED/CANCELLED`), `RemoteInputReplyExecutor` notification-replacement race fix (`postTimeMs` guard) & per-`reply_id` local dedup, persistent `BridgeDiagnosticsStore` surviving Android process restarts, PostgreSQL `connect_timeout=10` + TCP keepalives + explicit `503 DATABASE_READ_FAILED`/`DATABASE_WRITE_FAILED` errors, `/health/live` & `/health/ready` & DB-aware `503 /health`, worker heartbeats, and `/api/v1/metrics` + `/api/v1/diagnostics`.

---

## 9. Backend Architecture
- **Entrypoint (`app/main.py`):** `create_app()` wires settings, structured logging, pooled SQLAlchemy engine (`pool_pre_ping=True`, `pool_recycle=1800` for PostgreSQL), `ToolRegistry`, centralized exception handlers (`401`, `403`, `404`, `422`, `502`, `504`, `500`), and 4 routers (`router`, `bridge_router`, `productivity_router`, `admin_router`). `lifespan` disposes the DB engine cleanly on shutdown.
- **Config (`app/config.py`):** Pydantic `BaseSettings` loading `.env` for API auth, DB URL, LLM (`sarvam-105b`), STT (`saaras:v3`), TTS (`bulbul:v3`), voice limits (`16 MB`, `300s`), scheduler parameters, and `ENABLE_BRIDGE_AUTO_REPLY`.
- **Dependencies (`app/api/deps.py`):** `get_db`, `require_api_token` (`hmac.compare_digest`), `require_device_auth` (`X-Device-Id`, SHA-256 token hash, `300s` replay window, 60s-throttled `touch_device`), `enforce_agent_rate_limit` (`60 req / 60s`), `get_orchestrator`, `get_stt_provider`, `get_tts_provider`.
- **API Routers:** `app/api/routes.py` (health, agent turns, sessions, contacts, memories, emergency pause), `app/api/bridge_routes.py` (pairing, device status/pause/revoke/rotate, idempotent event ingestion, pending replies, reply outcome, voice upload), `app/api/productivity_routes.py` (tasks, reminders, preferences), `app/api/admin_routes.py` + `app/api/admin_ui.html` (`/admin` UI & knowledge/situation/welcome APIs).

---

## 10. Android Companion Architecture
- **UI (`MainActivity.kt`, `activity_main.xml`):** Setup/diagnostics screen (no separate chat UI) with pairing URL/code inputs, backend connection verification, pause forwarding toggle, live diagnostics summary (`EventDeliveryWorker.lastActivitySummary`), and 3 Android 13–15 setup helper buttons (`Open Notification Access`, `Open App Info` for Restricted Settings, and `Set Battery to Unrestricted`).
- **Listener (`WhatsAppNotificationListenerService.kt`):** Listens only to `com.whatsapp` and `com.whatsapp.w4b`, calls `requestRebind()` on unexpected disconnect and `MainActivity.onResume()`, skips echo notifications, caches `RemoteInput` targets, forwards via an instant `CachedThreadPool` executor with `try/catch (Throwable)` fallback to `EventDeliveryWorker`, and cleans up removed notification keys.
- **Parser (`WhatsAppNotificationParser.kt`):** Extracts `MessagingStyle` (`EXTRA_MESSAGES`), `CONVERSATION_TITLE`, `IS_GROUP_CONVERSATION`, and `RemoteInput` action metadata; ignores group summaries, `"You"` self-echoes, system/call/deleted alerts, and `"Reacted ..."` notifications; flags redacted placeholders and voice placeholders; hashes `packageName|key|sender|text|messageTimeMs` to compute a 40-char SHA-256 `event_id`.
- **Reply Execution (`RemoteInputReplyExecutor.kt`):** Caches `PendingIntent` + free-form `RemoteInput` per conversation (`15m` TTL), fills reply text on-device, records `3s` burst / `60s` echo suppression keys on accepted dispatch, and reports honest `accepted`, `expired`, or `failed` outcomes to the backend.
- **Delivery & Security (`EventDeliveryWorker.kt`, `BridgeApiClient.kt`, `DeviceCredentialStore.kt`, `BridgeConfig.kt`):** `OkHttpClient` with `45s` connect/read/write timeouts (`https://` enforced via `isValidHttpsUrl` and `usesCleartextTraffic="false"`), draining any queued pending replies after event delivery, `WorkManager` exponential backoff (`15s`) retry on network/5xx errors, and AES-256-GCM encrypted token storage in Android Keystore (`allowBackup="false"`).
- **Voice Share Sheet (`VoiceShareActivity.kt`):** Handles `Intent.ACTION_SEND` (`audio/*`, `application/ogg`), reads shared `content://` stream with temporary `FLAG_GRANT_READ_URI_PERMISSION`, uploads multipart audio to `POST /api/v1/bridge/voice`, and displays transcript + text reply.

---

## 11. Agent Orchestration (`AgentOrchestrator.handle_turn`)
1. Resolve/create `SessionModel` enforcing `channel` (`403`) and `external_user_id` (`403` / `404`) isolation.
2. Check global emergency kill switch (`ProductivityPreferenceModel.agent_paused`) and deterministic `evaluate_input_policy` gate (`AutonomyTier.BLOCKED` blocks OTP/credential/financial transmission before persistence or LLM execution).
3. Persist incoming user message (`MessageModel`) and fetch bounded recent session history (`min(max_context_messages, 8)` for untrusted external senders; `max_context_messages=20` for owner).
4. **Classification & Fast-Path:** For internal/owner or non-notification turns, run `IntentClassifier` (`json_mode=True` -> Pydantic validation -> `normalize_relative_time`) + `ContactResolver`. For live incoming WhatsApp text notifications (`whatsapp_android` + `event_type == "notification_posted"`), skip the extra classifier LLM call to halve latency because external senders cannot persist memories or owner tasks/reminders.
5. **Turn 1 Welcome Intro & Retrieval:** If untrusted external Turn 1 has a configured `FIRST_MESSAGE_INTRO:`, return it deterministically without an extra LLM call; otherwise retrieve relevant active memories (`MemoryService.retrieve_relevant`) with `CURRENT_SITUATION:` boosted (`+5.0`).
6. **Productivity Handling (`ProductivityNLHandler`):** For authorized owner turns, evaluate pending confirmations (`PendingConfirmationModel`), schedule clarifications, overdue/pending task queries, completion/cancellation/rescheduling, or task creation.
7. **LLM & Tool Loop:** Assemble a single merged `system` prompt + conversation history; run bounded `max_tool_iterations` loop (`ToolRegistry` with per-turn identical-call deduplication); apply contextual fallback replies (`Garvit` intro on Turn 1 / generic follow-up) if the LLM returns empty content.
8. **Memory & Audit Persistence:** Evaluate `memory_candidate` (strictly rejecting untrusted senders, low-confidence `<0.75` inferences, and sensitive secrets), persist assistant reply, update session working memory (`unresolved_question`, `active_topic`), and record structured `audit_logs`.

---

## 12. Memory & Knowledge Architecture
- **Short-Term Memory:** Bounded `MessageModel` window (`max_context_messages=20`, capped at `8` for untrusted external senders) plus `SessionModel.unresolved_question` and `SessionModel.active_topic`.
- **Long-Term Memory (`memories` table):** User-isolated records (`user_id`), deduplicated by `(user_id, category, SHA-256 content_hash)`, tracking `source_type` (`user_stated` vs `model_inferred`), `confidence`, optional `expires_at`, `last_accessed_at`, and soft-delete (`is_active`).
- **Owner Knowledge & Situation Prefixes:**
  - `FIRST_MESSAGE_INTRO:` — Exact Turn 1 welcome text (ignored during keyword relevance search so it is not injected redundantly into Turn 2+ memory retrieval, while referenced inside external persona instructions).
  - `CURRENT_SITUATION:` — Live owner availability/status with optional expiration (`expires_in_hours`) and a `+5.0` retrieval boost.
  - `[Doc: ...]` and `[PDF: ...]` — Bounded text chunks (`700` chars max, `100` char overlap, capped at 30 chunks for text / 40 for PDF) ingested via `/admin`.

---

## 13. Voice Processing Pipeline
1. **Capture:** Only user-authorized WhatsApp Share Sheet (`VoiceShareActivity`, `Intent.ACTION_SEND`) provides audio bytes (`POST /api/v1/bridge/voice`), since notifications never expose raw `.opus`/`.ogg` attachments.
2. **Validation (`app/voice/audio_storage.py`):** Validates MIME allowlist (`audio/ogg`, `audio/opus`, `application/ogg`, `audio/mpeg`, `audio/mp3`, `audio/wav`, `audio/x-wav`, `audio/wave`, `audio/mp4`, `audio/x-m4a`, `audio/aac`, `audio/flac`), non-empty size (`<= 16 MB`), format magic bytes (`OggS`, `RIFF/WAVE`, `fLaC`, `ID3`/MP3 sync, `ftyp`, ADTS), and WAV duration (`<= 300s`).
3. **Ephemeral Storage & STT (`TempAudioStore`, `SarvamSTTProvider`):** Writes a UUID temp file only for the duration of STT and deletes it immediately in `finally:`, also purging expired files older than `voice_retention_seconds=300`. Transcribes via `saaras:v3` (`mode="codemix"`, language codes `unknown`, `hi-IN`, `en-IN`, `mr-IN`, retries `max_retries=2`, uncertainty threshold `< 0.55`).
4. **Intelligence & Optional TTS (`VoicePipelineService`, `SarvamTTSProvider`):** Empty uncertain transcripts ask for clarification without calling the orchestrator; valid transcripts pass through `AgentOrchestrator` with `is_external_sender` enforcement. Optional `bulbul:v3` MP3 TTS (`speaker="shubh"`) falls back gracefully to text if TTS fails; `audio_delivery_supported` remains `False` because `RemoteInput` only accepts text.

---

## 14. Task, Reminder & Persistent Scheduler Architecture
- **Tasks (`app/productivity/task_service.py`):** Statuses `PENDING`, `IN_PROGRESS`, `COMPLETED`, `CANCELLED`, `ARCHIVED`; priorities `LOW`, `MEDIUM`, `HIGH`, `URGENT`; idempotent creation via `idempotency_key`; owner isolation; sensitive-secret rejection; `today`, `upcoming`, and `overdue` queries respecting `proactive_overdue_cooldown_hours=12`.
- **Reminders & Recurrence (`app/productivity/reminder_service.py`, `recurrence.py`):** Supports one-time, relative, and recurring rules (`DAILY@HH:MM`, `WEEKDAYS@HH:MM`, `WEEKLY:<DAY>@HH:MM`, `MONTHLY:<1-31>@HH:MM`) validated via regex and `ZoneInfo` so local wall-clock times persist across DST transitions and invalid monthly dates (e.g., 31st in Feb/Apr) clamp cleanly to month-end.
- **Persistent Scheduler (`app/productivity/scheduler.py`, `app/worker.py`):**
  - Independent CLI loop (`python -m app.worker`) handling `SIGINT`/`SIGTERM` cleanly, polling `scheduled_jobs` every `5.0s`.
  - Recovers stale `claimed` locks older than `scheduler_stale_claim_seconds=120`.
  - Claims due jobs atomically (`SELECT ... FOR UPDATE SKIP LOCKED` on PostgreSQL; atomic conditional `UPDATE` on SQLite).
  - Enforces global `agent_paused`, 24h expiry window on one-time reminders, exponential backoff retries (`scheduler_base_backoff_seconds=30`, `max_attempts=3`), and logs every attempt in `reminder_delivery_attempts`.
  - **Honest Delivery Boundary (`app/productivity/delivery.py`):** `WhatsAppReminderDeliveryAdapter` defaults to `status="unsupported"` (`delivery_status="unsupported_outbound_whatsapp"`) and never falsifies `DELIVERED` or falls back silently to SMS/email.

---

## 15. Database Schema & Migrations (Alembic `0001`–`0008`)
Verified live on **Databricks Lakebase PostgreSQL 17.12** up to `0007_contact_auto_reply_toggle` (`0008_reliability_diagnostics_tracing` verified on isolated SQLite Alembic migrations; ready for Render auto-migration on next deploy):
- `alembic_version` (widened to `VARCHAR(128)` for PostgreSQL compatibility in `alembic/env.py`)
- **Phase 1 (`0001_initial_phase1`):** `sessions`, `messages`, `audit_logs`
- **Phase 2 (`0002_device_pairing_and_bridge`):** `pairing_codes`, `devices`, `processed_events`, `reply_instructions`
- **Phase 3 (`0003_phase3_intelligence_and_memory`):** `contacts`, `memories`, plus `sessions.unresolved_question` and `sessions.active_topic`
- **Phase 4 (`0004_phase4_voice_jobs`):** `voice_jobs`
- **Phase 5 (`0005_phase5_productivity_scheduler`):** `tasks`, `reminders`, `scheduled_jobs`, `reminder_delivery_attempts`, `productivity_preferences`
- **Phase 6 (`0006_phase6_autonomy_and_confirmations`):** `pending_confirmations`, plus `productivity_preferences.agent_paused`
- **Selective Auto-Reply (`0007_contact_auto_reply_toggle`):** `contacts.auto_reply_enabled` (`Boolean`, default `false`)
- **Reliability & Tracing (`0008_reliability_diagnostics_tracing`):** `processed_events` (`trace_id`, `processing_stage`, `decision_status`, `decision_reason_code`, `updated_at`) and `reply_instructions` (`trace_id`, `event_id`).

---

## 16. API Documentation
Protected routes enforce either admin Bearer token (`AGENT_API_TOKEN`) or enrolled device auth (`X-Device-Id`, `Authorization: Bearer <device_token>`, optional `X-Timestamp` within 300s).

- **System, Health & Observability:** `GET|HEAD /health` (returns `200` if DB ok else `503`), `GET|HEAD /health/live`, `GET|HEAD /health/ready` (`503` if DB or config unready), `GET /api/v1/metrics`, `GET /api/v1/diagnostics`, `POST /api/v1/agent/pause`, `GET /api/v1/agent/status`
- **Agent & Sessions:** `POST /api/v1/agent/turn` (rate-limited `60/60s`), `GET /api/v1/sessions`, `GET /api/v1/sessions/{session_id}`
- **Contacts & Memory:** `POST /api/v1/contacts`, `GET /api/v1/contacts`, `PATCH /api/v1/contacts/{contact_id}/auto-reply`, `POST /api/v1/memories`, `GET /api/v1/memories`, `PATCH /api/v1/memories/{memory_id}`, `DELETE /api/v1/memories/{memory_id}`
- **Admin Console (`app/api/admin_routes.py`):**
  - `GET /admin` (HTML console UI, auth enforced on API calls)
  - `GET /api/v1/admin/overview`
  - `POST /api/v1/admin/situation`, `DELETE /api/v1/admin/situation`
  - `POST /api/v1/admin/knowledge/text`, `POST /api/v1/admin/knowledge/pdf`
  - `POST /api/v1/admin/welcome-intro`, `POST /api/v1/admin/welcome-intro/pdf`, `DELETE /api/v1/admin/welcome-intro`
  - `POST /api/v1/admin/sessions/reset`
- **Android Bridge (`app/api/bridge_routes.py`):**
  - Admin-authenticated: `POST /api/v1/devices/pairing-codes`, `POST /api/v1/devices/{device_id}/revoke`
  - Public single-use enrollment: `POST /api/v1/bridge/pair`
  - Device-authenticated: `GET /api/v1/bridge/status`, `POST /api/v1/bridge/pause`, `POST /api/v1/bridge/token/rotate`, `POST /api/v1/bridge/events` (returns `trace_id`, `processing_stage`, `reply_decision`), `GET /api/v1/bridge/replies/pending`, `POST /api/v1/bridge/replies/{reply_id}/outcome` (validates transitions; returns `409` on invalid terminal overwrite), `POST /api/v1/bridge/voice`
- **Productivity (`app/api/productivity_routes.py`):**
  - Tasks: `POST /api/v1/tasks`, `GET /api/v1/tasks`, `GET /api/v1/tasks/{task_id}`, `PATCH /api/v1/tasks/{task_id}`, `POST /api/v1/tasks/{task_id}/complete`, `POST /api/v1/tasks/{task_id}/cancel`, `DELETE /api/v1/tasks/{task_id}`
  - Reminders: `POST /api/v1/reminders`, `GET /api/v1/reminders`, `PATCH /api/v1/reminders/{reminder_id}`, `POST /api/v1/reminders/{reminder_id}/pause|resume|cancel`, `DELETE /api/v1/reminders/{reminder_id}`
  - Preferences: `GET /api/v1/productivity/preferences`, `PUT /api/v1/productivity/preferences`

---

## 17. Security and Privacy Controls
- **Authentication & Device Trust:** Constant-time `hmac.compare_digest` checks on `AGENT_API_TOKEN` and SHA-256 `token_hash`; fail-closed `503` when server token is unconfigured; single-use pairing codes with expiration; Android Keystore AES-256-GCM credential encryption; `usesCleartextTraffic="false"` + HTTPS-only URL check.
- **Untrusted Sender Isolation:** Incoming `whatsapp_android` messages always set `is_untrusted_external=True`: blocked from persisting long-term memories, blocked from creating/modifying owner tasks or reminders, restricted from sensitive tools, and capped at 8 recent context messages.
- **Auto-Reply & Anti-Spam Guardrails:** Group messages never auto-reply unless explicitly opted-in via `contacts`; saved contacts with `auto_reply_enabled=False` receive silent summary/logging without queueing a WhatsApp reply; OTP/credential/financial payloads suppress `ReplyInstructionModel` generation even for unknown senders; `"You"` self-echoes, system alerts, call statuses, deleted notices, `3s` bursts, and `60s` reply echoes are dropped.
- **Confirmation & Policy Enforcement:** `AutonomyTier.BLOCKED` stops OTP/password/financial instructions pre-LLM; `PendingConfirmationModel` enforces 10-minute expiry and single-use `consumed_at`; `ToolRegistry` blocks `RESTRICTED` and unapproved `REQUIRES_APPROVAL` tools; sensitive-secret patterns reject storage in memories, tasks, reminders, text notes, and PDFs; `JsonFormatter` redacts Bearer headers and secret keys.

---

## 18. Setup Instructions
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
# Populate AGENT_API_TOKEN, DATABASE_URL, SARVAM_API_KEY in .env (do not commit .env)
.\.venv\Scripts\alembic.exe upgrade head
```

---

## 19. Environment Variables
Configured in `.env` / cloud environment (see [app/config.py](app/config.py) & [.env.example](.env.example)):
- `APP_NAME`, `APP_ENV`, `LOG_LEVEL`
- `AGENT_API_TOKEN` (required non-empty secret Bearer token)
- `DATABASE_URL` (`postgresql+psycopg://...` or `postgresql://...` with `sslmode=require`, or SQLite for local dev)
- `LLM_PROVIDER` (`sarvam` or `openai_compatible`), `SARVAM_API_KEY`, `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL` (`sarvam-105b`), `LLM_TIMEOUT_SECONDS` (`30.0`)
- `DEFAULT_TIMEZONE` (`Asia/Kolkata`), `INTENT_CONFIDENCE_THRESHOLD` (`0.65`), `MAX_CONTEXT_MESSAGES` (`20`), `MAX_TOOL_ITERATIONS` (`5`), `MAX_RETRIEVED_MEMORIES` (`8`)
- `STT_PROVIDER` (`sarvam`), `STT_MODEL` (`saaras:v3`), `STT_MODE` (`codemix`), `STT_TIMEOUT_SECONDS`, `STT_MAX_RETRIES`, `STT_MIN_CONFIDENCE`
- `TTS_PROVIDER` (`sarvam`), `TTS_MODEL` (`bulbul:v3`), `TTS_SPEAKER` (`shubh`), `TTS_OUTPUT_CODEC` (`mp3`), `TTS_TIMEOUT_SECONDS`, `TTS_ENABLED`
- `MAX_VOICE_FILE_BYTES` (`16777216`), `MAX_VOICE_DURATION_SECONDS` (`300.0`), `VOICE_TEMP_DIR` (`./tmp_voice`), `VOICE_RETENTION_SECONDS` (`300`)
- `SCHEDULER_POLL_INTERVAL_SECONDS` (`5.0`), `SCHEDULER_BATCH_SIZE` (`10`), `SCHEDULER_MAX_RETRIES` (`3`), `SCHEDULER_BASE_BACKOFF_SECONDS` (`30`), `SCHEDULER_STALE_CLAIM_SECONDS` (`120`), `SCHEDULER_DELIVERY_TIMEOUT_SECONDS` (`15.0`), `PROACTIVE_OVERDUE_COOLDOWN_HOURS` (`12`)
- `ENABLE_BRIDGE_AUTO_REPLY` (`false` by default; `true` enables `RemoteInput` reply queuing)

---

## 20. Deployment Architecture & Instructions
Currently deployed components:
1. **Cloud API Server (Render Web Service):** Runs `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT` against Databricks Lakebase PostgreSQL (`-pooler` endpoint with `?sslmode=require`). UptimeRobot pings `GET`/`HEAD https://whatsapp-bot-6mnx.onrender.com/health` every 5–10 minutes to avoid Render free-tier 15-minute idle spin-down.
2. **Database (Databricks Lakebase PostgreSQL v17.12):** Endpoint `projects/whatsapp-ai-bot/branches/production/endpoints/primary` with native Postgres login role and `86400s` (24-hour) suspend timeout.
3. **Standalone Scheduler Worker (Required for Due Reminders):** Run `python -m app.worker` as a separate persistent background process against the same `DATABASE_URL` when reminder scheduling is used (`app/main.py` does not embed the scheduler loop).
4. **Android APK (`android/`):** Build via `cd android && .\gradlew.bat assembleDebug --no-daemon`, install `android/app/build/outputs/apk/debug/app-debug.apk` on the owner's phone, grant Notification Access (and on Android 13–15 allow Restricted Settings + Unrestricted Battery), and pair using a single-use code from `POST /api/v1/devices/pairing-codes`.

---

## 21. Testing Methodology
- **Deterministic Unit & Integration Suite:** Isolated per-test SQLite databases migrated via `alembic upgrade head`, `RecordingStubLLMProvider`, stub STT/TTS/delivery transports, and FastAPI `TestClient`.
- **Live AI API Verification:** Live integration tests against Sarvam AI (`sarvam-105b`, `saaras:v3`, `bulbul:v3`) gated cleanly on `SARVAM_API_KEY`.
- **Android JVM Unit Tests:** `WhatsAppNotificationParserTest` via Gradle (`testDebugUnitTest`).
- **Live Infrastructure & Physical Hardware Checks:** Direct queries/migrations against Databricks Lakebase PostgreSQL, live HTTP probes against Render (`https://whatsapp-bot-6mnx.onrender.com`), and live pairing + notification-to-reply testing on `motorola moto g35 5G` (Android 15 / SDK 35).

---

## 22. Verified Test Results
- **Python Test Suite (`.\.venv\Scripts\python.exe -m pytest -v`):** **61 passed in 128.02s** (0 failed, 0 skipped):
  - **56 deterministic unit, integration & E2E tests:** health/readiness/auth (4), DB & sessions (5), tools (4), orchestrator (4), Phase 2 bridge (5), Phase 3 intelligence & memory (8), Phase 4 voice intelligence (6), Phase 5 productivity & scheduler (7), Phase 6 E2E acceptance (4), Admin knowledge & PDF/text console (1), Garvit/Kaju selective reply & edge cases (2), and **Reliability & Diagnostics (6)** covering all 19 PRD reason codes + `trace_id`, AI timeouts/invalid responses, duplicate pending vs completed replies, restart recovery, DB read/write `503` separation, metrics/diagnostics, and worker heartbeat.
  - **5 live Sarvam AI integration tests:** `test_live_llm_provider_integration`, `test_live_sarvam_phase3_classification_and_proactive`, `test_live_sarvam_tts_stt_and_voice_pipeline_e2e`, `test_live_sarvam_garvit_persona_and_hinglish_tone`, `test_live_sarvam_latency_and_timeout_resilience`.
- **Android JVM Unit Tests & Debug APK Build (`.\gradlew.bat testDebugUnitTest assembleDebug --no-daemon --console=plain` with JDK 17):** **`BUILD SUCCESSFUL in 2m 25s`**:
  - `WhatsAppNotificationParserTest`: **10 passed**, 0 failed, 0 skipped.
  - `ReliabilityDiagnosticsTest`: **5 passed**, 0 failed, 0 skipped (covering action `PendingIntent` + free-form checks, cache expiry, replacement race protection, echo/burst suppression, HTTP `0`/`429`/`504` retry classification, no-reply skip vs queued decisions, bounded retries, and local-TZ diagnostics formatting).
  - Updated APK built at `android/app/build/outputs/apk/debug/app-debug.apk`.
- **Live Databricks Lakebase PostgreSQL v17.12 Verification (Prior to `0008` Code Changes):**
  - Live `alembic current` verified `0007_contact_auto_reply_toggle (head)` and all 17 pre-`0008` tables present; `0008_reliability_diagnostics_tracing` is ready for Render deployment (`alembic upgrade head`) and verified on SQLite migrations.
  - Endpoint `primary` (`ACTIVE`, `suspend_timeout_duration: "86400s"`), 25 pooled parameterized SQLAlchemy queries + 8 `psycopg` (`3.3.10`) transactions on `-pooler` passed with `0` errors.
- **Live Render Verification (Pre-`0008` Production Deploy):** `HEAD /health` (`200`, `1.03s`), `GET /health` (`200`, `0.91s`–`1.69s`, `{"status":"ok","database_connected":true}`), `GET /api/v1/tasks` (`200`, `0.92s`), `GET /api/v1/admin/overview` (`200`, `1.60s`).
- **Real-Device Android Verification (`motorola moto g35 5G`, Android 15 / SDK 35):**
  - Prior APK verified pairing, WhatsApp notification capture, Kaju Turn 1 intro & Turn 2+ replies (`accepted`), and group suppression (`Unofficial TCC SYBMS.`). Post-remediation 5-, 15-, and 30-minute idle hardware tests await installation of the updated APK and deployment of the updated backend to Render.

---

## 23. Known Limitations & Verified Operational Findings
1. **Pending Production Rollout & Idle Physical Validation:** The new `0008` tracing/reason-code backend and updated `app-debug.apk` have passed all 61 Python and 15 Android JVM tests locally, and now require git push + Render redeploy (`alembic upgrade head`) + installing the updated APK on `motorola moto g35 5G` to execute the 15-scenario live checklist (including 5-, 15-, and 30-minute idle runs).
2. **Android 15 Background Process Suspension:** `WhatsAppNotificationListenerService` preserves the non-foreground-service lifecycle per PRD Section 14 until physical idle diagnostics confirm whether OEM battery optimization on Motorola Android 15 still unbinds/freezes the listener when battery is set to `Unrestricted`.
3. **Render Free-Tier Sleep & Worker Separation:** Render free web instances spin down after 15 minutes of inactivity if not pinged by UptimeRobot. Additionally, `python -m app.worker` must be deployed as a separate process for scheduled reminders (`tasks`/`reminders`/`scheduled_jobs` currently contain 0 rows in live Lakebase).
4. **Outbound WhatsApp Initiation & Voice Limitations:** Outbound cold WhatsApp initiation (`unsupported_outbound_whatsapp`) and silent voice-note extraction from notifications remain unsupported by Android/WhatsApp APIs; physical `VoiceShareActivity` upload and Samsung Galaxy A16 testing remain pending.

---

## 24. Future Improvements
1. Execute the 15-scenario physical-device test matrix (including 5/15/30 min idle runs) on the updated APK and review `/api/v1/diagnostics` + `BridgeDiagnosticsStore` traces; evaluate a persistent Android Foreground Service only if physical 30-min idle telemetry proves OS listener eviction.
2. Deploy `python -m app.worker` alongside the Render web service if active reminder scheduling is enabled.
3. Evaluate `pgvector` semantic memory embeddings on Databricks Lakebase and WhatsApp Business Platform if autonomous outbound initiation becomes required.
