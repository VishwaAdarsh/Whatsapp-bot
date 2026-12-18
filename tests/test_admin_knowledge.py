"""Tests for Admin Situation & Knowledge (Text + PDF) Console and retrieval."""

from __future__ import annotations

import io
from pathlib import Path

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.api.deps import get_llm_provider
from app.config import Settings
from app.db.models import Base
from app.db.session import create_db_engine
from app.llm.base import LLMResult
from app.main import create_app
from tests.conftest import RecordingStubLLMProvider, TEST_API_TOKEN


def _build_app(tmp_path: Path):
    db_url = f"sqlite:///{tmp_path / 'admin_test.db'}"
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    engine.dispose()
    settings = Settings(app_env="test", agent_api_token=TEST_API_TOKEN, database_url=db_url)
    return create_app(settings_override=settings)


def _make_sample_pdf_bytes(text: str) -> bytes:
    """Build a minimal valid single-page PDF with Helvetica font so pypdf extracts text."""
    safe_text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content = f"BT /F1 12 Tf 20 150 Td ({safe_text}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(content)} >> stream\n".encode("ascii") + content + b"\nendstream endobj\n",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(buf)


def test_admin_console_auth_situation_text_and_pdf_retrieval(tmp_path: Path) -> None:
    app = _build_app(tmp_path)
    stub = RecordingStubLLMProvider(
        [
            LLMResult(content="Hey I'm Garvit, Simran's personal assistant. Simran is in college until 4 PM."),
            LLMResult(content="Here is your AI notes help!"),
        ]
    )
    app.dependency_overrides[get_llm_provider] = lambda: stub
    headers = {"Authorization": f"Bearer {TEST_API_TOKEN}"}

    with TestClient(app) as tc:
        # 1. Admin HTML page loads cleanly
        ui_resp = tc.get("/admin")
        assert ui_resp.status_code == 200
        assert "Garvit Admin Console" in ui_resp.text
        assert TEST_API_TOKEN not in ui_resp.text

        # 2. Protected overview rejects unauthenticated requests
        assert tc.get("/api/v1/admin/overview").status_code in (401, 403)

        # 3. Set & replace current situation
        s1 = tc.post(
            "/api/v1/admin/situation",
            headers=headers,
            json={"situation": "Simran is travelling today."},
        )
        assert s1.status_code == 200
        s2 = tc.post(
            "/api/v1/admin/situation",
            headers=headers,
            json={"situation": "Simran is in college until 4 PM.", "expires_in_hours": 6},
        )
        assert s2.status_code == 200

        # 4. Upload plain text knowledge (and reject secrets)
        bad_txt = tc.post(
            "/api/v1/admin/knowledge/text",
            headers=headers,
            json={"title": "Secret", "text": "My OTP is 482910"},
        )
        assert bad_txt.status_code == 400

        ok_txt = tc.post(
            "/api/v1/admin/knowledge/text",
            headers=headers,
            json={
                "title": "College FAQ",
                "text": "DBMS viva is on Friday at 10 AM in Lab 2.",
            },
        )
        assert ok_txt.status_code == 200
        assert ok_txt.json()["chunks_saved"] == 1

        # 5. Upload PDF knowledge (and reject non-PDF)
        bad_pdf = tc.post(
            "/api/v1/admin/knowledge/pdf",
            headers=headers,
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )
        assert bad_pdf.status_code == 415

        pdf_bytes = _make_sample_pdf_bytes("Project submission deadline is Monday 5 PM.")
        ok_pdf = tc.post(
            "/api/v1/admin/knowledge/pdf",
            headers=headers,
            data={"title": "Project Notice"},
            files={"file": ("notice.pdf", pdf_bytes, "application/pdf")},
        )
        assert ok_pdf.status_code == 200
        assert ok_pdf.json()["chunks_saved"] == 1

        # 6. Overview shows only 1 active situation + uploaded docs
        ov = tc.get("/api/v1/admin/overview", headers=headers)
        assert ov.status_code == 200
        ov_data = ov.json()
        assert "college until 4 PM" in ov_data["current_situation"]["content"]
        assert len(ov_data["memories"]) == 3

        # 7. Incoming WhatsApp turn retrieves current situation & relevant PDF/text info
        turn = tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={
                "channel": "whatsapp_android",
                "external_user_id": "Adarsh",
                "message": "Where is Simran and when is project submission?",
                "metadata": {"event_type": "notification_posted"},
            },
        )
        assert turn.status_code == 200
        prompt_text = "\n".join(m.content or "" for m in stub.recorded_messages[0])
        assert "CURRENT_SITUATION: Simran is in college until 4 PM." in prompt_text
        assert "Project submission deadline is Monday 5 PM." in prompt_text

        # 8. Clear situation
        clr = tc.delete("/api/v1/admin/situation", headers=headers)
        assert clr.status_code == 200
        ov2 = tc.get("/api/v1/admin/overview", headers=headers).json()
        assert ov2["current_situation"] is None

        # 9. Upload PDF Welcome Intro -> Turn 1 of any new chat sends exact PDF intro, Turn 2 continues via LLM
        intro_pdf = _make_sample_pdf_bytes("Hey there! I am Kaju, Simran personal assistant.")
        w_resp = tc.post(
            "/api/v1/admin/welcome-intro/pdf",
            headers=headers,
            files={"file": ("kaju_intro.pdf", intro_pdf, "application/pdf")},
        )
        assert w_resp.status_code == 200

        # New contact Turn 1 -> deterministic welcome intro (does NOT consume stub LLM)
        t1 = tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={
                "channel": "whatsapp_android",
                "external_user_id": "NewStudent",
                "message": "Hii",
                "metadata": {"event_type": "notification_posted"},
            },
        )
        assert t1.status_code == 200
        assert "Hey there! I am Kaju, Simran personal assistant." in t1.json()["reply"]
        sid = t1.json()["session_id"]

        # Turn 2 in same session -> continues conversation with LLM (now stub.recorded_messages[1])
        t2 = tc.post(
            "/api/v1/agent/turn",
            headers=headers,
            json={
                "session_id": sid,
                "channel": "whatsapp_android",
                "external_user_id": "NewStudent",
                "message": "Artificial Intelligence notes please",
                "metadata": {"event_type": "notification_posted"},
            },
        )
        assert t2.status_code == 200
        assert t2.json()["reply"] == "Here is your AI notes help!"
        assert "SUBSEQUENT MESSAGE RULE" in stub.recorded_messages[1][0].content

        # Reset sessions -> removes whatsapp_android sessions cleanly
        rst = tc.post("/api/v1/admin/sessions/reset", headers=headers)
        assert rst.status_code == 200
        assert rst.json()["deleted_sessions"] >= 2
