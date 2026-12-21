# WhatsApp Personal AI Agent & Android Bridge

A single-owner Personal AI Agent that operates through your existing **personal WhatsApp** using an Android `NotificationListenerService` + `RemoteInput` companion bridge, a **FastAPI** backend, **PostgreSQL** persistence (tested with **Databricks Lakebase** & SQLite for local dev/tests), and **Sarvam AI** (`sarvam-105b`, `saaras:v3`, `bulbul:v3`) with OpenAI-compatible fallback.

> [!NOTE]
> Uses supported Android system APIs (`NotificationListenerService`, `RemoteInput`, `Intent.ACTION_SEND`) without private WhatsApp database access or unofficial protocol automation.

---

## Architecture

```mermaid
flowchart LR
    WA["WhatsApp / WhatsApp Business<br/>(Android Notifications & Share Sheet)"] -->|Notification & PendingIntent| Bridge["Android Companion Bridge<br/>(Kotlin + WorkManager + Keystore)"]
    Bridge -->|HTTPS + Device Bearer + X-Timestamp| API["FastAPI Backend<br/>(Render / Uvicorn)"]
    Bridge <-->|Poll Pending / Report Outcome| API
    API -->|Reasoning / Intent / Memory / Policy| Orch["AgentOrchestrator & Guardrails"]
    Orch <-->|Chat / STT / TTS| Sarvam["Sarvam AI / OpenAI-Compatible"]
    API <-->|SQLAlchemy + Alembic 0001-0009| DB[("PostgreSQL / Databricks Lakebase")]
    Worker["Standalone Scheduler<br/>(python -m app.worker)"] <--> DB
    Owner["Owner Control Plane<br/>(/admin Web Console & REST API)"] --> API
```

### Core Capabilities

- **Context-Aware Conversational AI:** 12-category intent classification (`IntentClassifier` + zero-latency heuristic fast-path for live notifications), timezone-aware date/time normalization (`Asia/Kolkata` default), per-conversation session isolation, and customizable first-message welcome intro + adaptive tone/language (English, Hindi, Hinglish).
- **Selective Auto-Reply Policy:**
  - Unknown 1-on-1 senders can receive automatic replies when `ENABLE_BRIDGE_AUTO_REPLY=true`.
  - Saved contacts receive automatic replies **only** when `auto_reply_enabled=true`.
  - Group messages (`is_group=true`) are ignored unless the group itself is explicitly added and enabled.
  - Sensitive content (OTPs, credentials, financial secrets) is blocked before automatic reply queueing.
- **Owner Knowledge & Situation Console (`/admin`):** Token-gated web UI to publish/expire `CURRENT_SITUATION` context, set or clear the `FIRST_MESSAGE_INTRO` (text or PDF), upload plain-text notes or text-selectable PDFs (`pypdf`), toggle contact auto-replies, reset WhatsApp sessions, and trigger the emergency pause kill switch.
- **Voice Note Intelligence (`Intent.ACTION_SEND`):** Android Share Sheet forwards shared WhatsApp audio notes to `POST /api/v1/bridge/voice` with MIME/size/duration validation, ephemeral temp storage cleanup, Sarvam `saaras:v3` STT, and optional `bulbul:v3` TTS.
- **Productivity & Persistent Scheduler:** Tasks, relative/recurring reminders (`DAILY`, `WEEKDAYS`, `WEEKLY:<DAY>`, `MONTHLY:<1-31>`), one-time confirmation replay protection, and a standalone background worker (`python -m app.worker`).
- **End-to-End Traceability & Reliability:**
  - Every bridge event gets a `trace_id`, explicit `BridgeEventStage`, machine-readable `ReplyReasonCode`, and persisted `event_timestamp_utc` + `delivery_lag_seconds` diagnostics (`/api/v1/diagnostics`).
  - Filters non-chat alerts (`Calling…`, `Ringing…`, ongoing progress alerts, emoji reactions), deduplicates retries safely without losing queued replies, excludes unsent skipped assistant drafts from external prompt history, and syncs active notifications/pending replies on listener reconnect.

---

## Project Structure

```text
├── app/
│   ├── main.py                  # FastAPI app factory & exception handlers
│   ├── config.py                # Pydantic settings (.env)
│   ├── worker.py                # Standalone persistent scheduler entrypoint
│   ├── observability.py         # Trace IDs, masked identifiers, metrics counters
│   ├── logging_config.py        # Secret-redacting JSON logger
│   ├── agent/orchestrator.py    # Turn orchestration, history isolation, tool loop
│   ├── api/
│   │   ├── routes.py            # Health, readiness, metrics, diagnostics, core agent API
│   │   ├── bridge_routes.py     # Pairing, events, reply lifecycle, voice ingest
│   │   ├── admin_routes.py      # /admin UI + situation/PDF/knowledge management APIs
│   │   └── productivity_routes.py # Tasks, reminders, preferences APIs
│   ├── db/                      # SQLAlchemy models, sessions, repositories
│   ├── intelligence/            # Intent classifier, memory service, contact & time helpers
│   ├── llm/                     # Sarvam AI & OpenAI-compatible providers
│   ├── productivity/            # Task/reminder services, recurrence, scheduler worker
│   ├── security/                # Input/sensitive-message policy checks
│   ├── tools/                   # Permission-gated agent tools (e.g. datetime)
│   └── voice/                   # Audio validation, temp store, Sarvam STT/TTS
├── android/                     # Kotlin Android Companion Bridge (Gradle / AGP 8.9.1)
├── alembic/versions/            # Database migrations (0001 through 0009)
├── tests/                       # Pytest integration, policy, diagnostics, & live tests
├── PROJECT_BLUEPRINT.md         # Multi-phase design blueprint
└── FINAL_PROJECT_DOCUMENTATION.md # Detailed technical documentation
```

---

## Backend Setup (Local / Development)

### 1. Prerequisites

- Python `3.11+` (`>=3.11` declared in [`pyproject.toml`](pyproject.toml))
- PostgreSQL (e.g. Databricks Lakebase, Supabase, Neon) for production, or SQLite for quick local development

### 2. Install Dependencies

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -e ".[dev]"
```

### 3. Configure Environment Variables

Copy `.env.example` to `.env` and replace placeholder values with your own secrets:

| Variable | Default / Example | Description |
|---|---|---|
| `APP_ENV` | `development` | `development`, `production`, or `test` |
| `AGENT_API_TOKEN` | `<your-random-bearer-token>` | Required Bearer token for `/api/v1/*` and `/admin` login |
| `DATABASE_URL` | `sqlite:///./agent_dev.db` | PostgreSQL (`postgresql+psycopg://...`) or SQLite URL |
| `LLM_PROVIDER` | `sarvam` | `"sarvam"` or `"openai_compatible"` |
| `SARVAM_API_KEY` | `<your-sarvam-api-key>` | Required for Sarvam LLM (`sarvam-105b`), STT (`saaras:v3`), TTS (`bulbul:v3`) |
| `LLM_API_KEY` | `""` | API key when `LLM_PROVIDER=openai_compatible` |
| `LLM_BASE_URL` | `https://api.openai.com/v1` | Base URL for OpenAI-compatible provider |
| `LLM_MODEL` | `sarvam-105b` | Chat completion model |
| `ENABLE_BRIDGE_AUTO_REPLY` | `false` | Set `true` to allow queueing automatic WhatsApp bridge replies |
| `DEFAULT_TIMEZONE` | `Asia/Kolkata` | Default IANA timezone for date/time normalization |

See [`app/config.py`](app/config.py) for optional STT/TTS, context window, timeout, and scheduler tuning settings.

### 4. Apply Migrations & Run Server

```bash
alembic upgrade head
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Optional persistent reminder scheduler (run in a separate process for scheduled delivery):

```bash
python -m app.worker
```

---

## Android Companion Bridge (`android/`)

Built with Kotlin `2.1.0`, AGP `8.9.1`, Gradle `8.14.3`, `minSdk 29`, `targetSdk 34`, `compileSdk 36`, `WorkManager`, `OkHttp`, and Android Keystore (`AES/GCM/NoPadding`).

### Build Debug APK & Run Unit Tests

Requires **JDK 17**:

```bash
cd android
# macOS/Linux:
./gradlew testDebugUnitTest assembleDebug --no-daemon
# Windows PowerShell:
.\gradlew.bat testDebugUnitTest assembleDebug --no-daemon --console=plain
```

Output APK: `android/app/build/outputs/apk/debug/app-debug.apk`

### Pair an Android Device

1. Generate a single-use pairing code from your backend:

   ```bash
   curl -X POST "https://<your-backend-host>/api/v1/devices/pairing-codes" \
     -H "Authorization: Bearer <YOUR_AGENT_API_TOKEN>" \
     -H "Content-Type: application/json" \
     -d '{"device_name":"motorola moto g35 5G","ttl_minutes":30}'
   ```

2. Install and open **WhatsApp Bridge** on Android (on Android 13–15+ sideloaded APKs, grant *"Allow restricted settings"* in App Info before enabling Notification Access).
3. Enter your **HTTPS** Backend URL and the 8-character Pairing Code, then tap **Pair Device**.
4. Enable **Notification Access** for **WhatsApp Bridge** and disable aggressive battery optimization if needed for background delivery.
5. Tap **Verify Connection** to confirm backend + database health and drain any pending replies.

---

## API Overview

Interactive OpenAPI documentation is served at `/docs` when running the backend.

| Area | Key Endpoints | Auth |
|---|---|---|
| **Health & Diagnostics** | `GET /health`, `GET /health/live`, `GET /health/ready`, `GET /api/v1/metrics`, `GET /api/v1/diagnostics` | Health public; `/api/v1/*` uses `AGENT_API_TOKEN` |
| **Device Pairing** | `POST /api/v1/devices/pairing-codes`, `POST /api/v1/devices/{device_id}/revoke`, `POST /api/v1/bridge/pair` | Admin token (`pairing-codes`/`revoke`) or pairing code (`pair`) |
| **Bridge Events & Voice** | `GET /api/v1/bridge/status`, `POST /api/v1/bridge/pause`, `POST /api/v1/bridge/token/rotate`, `POST /api/v1/bridge/events`, `GET /api/v1/bridge/replies/pending`, `POST /api/v1/bridge/replies/{reply_id}/outcome`, `POST /api/v1/bridge/voice` | Device Bearer token + `X-Device-Id` + `X-Timestamp` (within 300s window) |
| **Agent, Contacts & Memory** | `POST /api/v1/agent/turn`, `POST /api/v1/agent/pause`, `GET /api/v1/agent/status`, `GET /api/v1/sessions`, `POST/GET /api/v1/contacts`, `PATCH /api/v1/contacts/{contact_id}/auto-reply`, `POST/GET /api/v1/memories`, `PATCH/DELETE /api/v1/memories/{memory_id}` | `AGENT_API_TOKEN` |
| **Admin Console** | `GET /admin`, `GET /api/v1/admin/overview`, `POST/DELETE /api/v1/admin/welcome-intro`, `POST /api/v1/admin/welcome-intro/pdf`, `POST/DELETE /api/v1/admin/situation`, `POST /api/v1/admin/knowledge/text`, `POST /api/v1/admin/knowledge/pdf`, `POST /api/v1/admin/sessions/reset` | `AGENT_API_TOKEN` |
| **Tasks & Reminders** | `/api/v1/tasks*`, `/api/v1/reminders*`, `GET/PUT /api/v1/productivity/preferences` | `AGENT_API_TOKEN` |

---

## Testing

```bash
# Backend suite (uses isolated temp SQLite DBs; includes live provider tests when configured)
.\.venv\Scripts\python.exe -m pytest -v

# Android JVM unit tests
cd android
.\gradlew.bat testDebugUnitTest --no-daemon --console=plain
```

Latest verified test counts:
- **Backend (`pytest`):** `68 passed` (`tests/`)
- **Android (`testDebugUnitTest`):** `18 passed` (`11` in `WhatsAppNotificationParserTest`, `7` in `ReliabilityDiagnosticsTest`)

---

## Production Deployment (Render + PostgreSQL / Lakebase)

- **Build command:** `pip install .`
- **Start command:** `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- **Required Render environment variables:** `APP_ENV=production`, `AGENT_API_TOKEN`, `DATABASE_URL`, `LLM_PROVIDER`, `SARVAM_API_KEY` (or `LLM_API_KEY`), `LLM_MODEL`, and `ENABLE_BRIDGE_AUTO_REPLY=true` when enabling auto-replies.
- Configure external uptime checks (e.g., UptimeRobot) against `GET /health` or `HEAD /health`. Note that scheduled reminder delivery also requires running `python -m app.worker` as a separate worker service.

---

## Security & Privacy Practices

- Never commit `.env` or API keys; paired Android credentials are encrypted on-device using Android Keystore (`AES/GCM/NoPadding`) and transmitted only over HTTPS (`usesCleartextTraffic=false`).
- Incoming sensitive content (passwords, OTPs, PINs, card/account numbers) is blocked from auto-replying and rejected from memory/knowledge persistence.
- Application logs redact Bearer tokens, API keys, and URLs containing credentials.

---

## Further Documentation

- [`PROJECT_BLUEPRINT.md`](PROJECT_BLUEPRINT.md) — Architecture, security design, and phased engineering blueprint
- [`FINAL_PROJECT_DOCUMENTATION.md`](FINAL_PROJECT_DOCUMENTATION.md) — Detailed system specification and engineering notes
