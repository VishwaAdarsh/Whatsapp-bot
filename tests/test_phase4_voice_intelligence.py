"""Comprehensive Phase 4 tests: audio validation, STT, TTS, intelligence, security, and live Sarvam."""

from __future__ import annotations

import io
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agent.orchestrator import AgentOrchestrator
from app.api.deps import get_llm_provider, get_stt_provider, get_temp_audio_store, get_tts_provider
from app.config import Settings
from app.db.intelligence_repository import IntelligenceRepository
from app.db.repository import SessionRepository
from app.db.session import create_db_engine, create_session_factory
from app.intelligence.classifier import IntentClassifier
from app.intelligence.contact_resolver import ContactResolver
from app.intelligence.memory_service import MemoryService
from app.llm.base import LLMResult
from app.llm.openai_compat import build_llm_provider
from app.main import create_app
from app.tools.datetime_tool import build_default_tool_registry
from app.voice.audio_storage import AudioValidationError, TempAudioStore, validate_audio_payload
from app.voice.pipeline import VoicePipelineService
from app.voice.sarvam_stt import SarvamSTTProvider, build_stt_provider
from app.voice.sarvam_tts import SarvamTTSProvider, build_tts_provider, normalize_tts_language
from app.voice.stt_base import SpeechToTextProvider, STTProviderError, STTResult
from app.voice.tts_base import TextToSpeechProvider, TTSProviderError, TTSResult
from tests.conftest import RecordingStubLLMProvider, TEST_API_TOKEN
from tests.test_bridge_pairing_and_events import _pair_test_device


def _make_wav_bytes(duration_seconds: float = 0.5, sample_rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    n_frames = int(duration_seconds * sample_rate)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
    return buf.getvalue()


class _StubSTT(SpeechToTextProvider):
    provider_name = "stub_stt"
    model_name = "stub-saaras"

    def __init__(self, result: STTResult | None = None, error: STTProviderError | None = None) -> None:
        self._result = result
        self._error = error

    def transcribe(
        self, audio_bytes: bytes, filename: str, codec: str, language_hint: str | None = None
    ) -> STTResult:
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


class _StubTTS(TextToSpeechProvider):
    provider_name = "stub_tts"
    model_name = "stub-bulbul"

    def __init__(self, fail: bool = False) -> None:
        self._fail = fail

    def synthesize(
        self, text: str, language_code: str = "en-IN", speaker: str | None = None
    ) -> TTSResult:
        if self._fail:
            raise TTSProviderError("TTS down")
        return TTSResult(
            audio_bytes=b"ID3dummy-mp3",
            content_type="audio/mpeg",
            codec="mp3",
            language_code=language_code,
            provider=self.provider_name,
            model=self.model_name,
        )


def test_audio_validation_covers_valid_empty_corrupted_unsupported_and_oversized() -> None:
    ogg_ok = validate_audio_payload(b"OggS\x00\x02valid-opus", "audio/ogg")
    assert ogg_ok.codec == "ogg"

    wav_ok = validate_audio_payload(_make_wav_bytes(0.5), "audio/wav")
    assert wav_ok.codec == "wav"
    assert wav_ok.duration_seconds is not None and wav_ok.duration_seconds > 0.4

    with pytest.raises(AudioValidationError) as exc_empty:
        validate_audio_payload(b"", "audio/ogg")
    assert exc_empty.value.status_code == 400

    with pytest.raises(AudioValidationError) as exc_corrupt:
        validate_audio_payload(b"NOT_AN_OGG_HEADER", "audio/ogg")
    assert exc_corrupt.value.status_code == 400

    with pytest.raises(AudioValidationError) as exc_mime:
        validate_audio_payload(b"OggS\x00\x02", "application/pdf")
    assert exc_mime.value.status_code == 415

    with pytest.raises(AudioValidationError) as exc_size:
        validate_audio_payload(b"OggS" + b"\x00" * 2048, "audio/ogg", max_bytes=1024)
    assert exc_size.value.status_code == 413

    with pytest.raises(AudioValidationError) as exc_dur:
        validate_audio_payload(_make_wav_bytes(2.0), "audio/wav", max_duration_seconds=1.0)
    assert exc_dur.value.status_code == 413


def test_temp_audio_store_cleans_up_immediately_and_expires_old_files(tmp_path: Path) -> None:
    store = TempAudioStore(tmp_path, retention_seconds=0)
    with store.temporary_file(b"OggS\x00\x02abc", suffix=".ogg") as path:
        assert path.exists()
    assert not path.exists()

    ephemeral = store.save_ephemeral(b"ID3abc", suffix=".mp3")
    assert ephemeral.exists()
    removed = store.cleanup_expired()
    assert removed >= 1
    assert not ephemeral.exists()


def test_stt_and_tts_language_and_error_handling() -> None:
    stt = SarvamSTTProvider(api_key="dummy-key")
    with pytest.raises(STTProviderError):
        stt.transcribe(b"", "empty.ogg", "ogg")
    with pytest.raises(STTProviderError):
        stt.transcribe(b"OggS\x00\x02", "bad.ogg", "ogg", language_hint="fr-FR")

    assert normalize_tts_language("hinglish") == "hi-IN"
    assert normalize_tts_language("mr-IN") == "mr-IN"
    assert normalize_tts_language("en") == "en-IN"

    tts = SarvamTTSProvider(api_key="dummy-key")
    with pytest.raises(TTSProviderError):
        tts.synthesize("   ")


def test_stt_timeout_and_failure_mapped_cleanly_over_api(db_url: str, tmp_path: Path) -> None:
    temp_audio_dir = tmp_path / "voice_tmp"
    settings = Settings(
        app_env="test",
        agent_api_token=TEST_API_TOKEN,
        database_url=db_url,
        voice_temp_dir=str(temp_audio_dir),
    )
    app = create_app(settings_override=settings)
    app.dependency_overrides[get_stt_provider] = lambda: _StubSTT(
        error=STTProviderError("Timed out", is_timeout=True)
    )
    app.dependency_overrides[get_tts_provider] = lambda: None
    app.dependency_overrides[get_temp_audio_store] = lambda: TempAudioStore(temp_audio_dir)

    with TestClient(app) as tc:
        device_id, token = _pair_test_device(tc)
        headers = {"X-Device-Id": device_id, "Authorization": f"Bearer {token}"}
        resp = tc.post(
            "/api/v1/bridge/voice",
            headers=headers,
            files={"file": ("v.ogg", b"OggS\x00\x02audio", "audio/ogg")},
        )
        assert resp.status_code == 504
        assert list(temp_audio_dir.iterdir()) == []


def test_voice_pipeline_multilingual_commitment_untrusted_and_dedup(
    db_url: str, tmp_path: Path
) -> None:
    engine = create_db_engine(db_url)
    db = create_session_factory(engine)()
    try:
        intel_repo = IntelligenceRepository(db)
        intel_repo.create_contact("Rahul", user_id="owner", relationship_label="Friend")
        mem_service = MemoryService(intel_repo)

        stub_llm = RecordingStubLLMProvider(
            [
                # External voice note attempting to store OTP/preference (must be blocked)
                LLMResult(
                    content=(
                        '{"intent":"COMMITMENT","confidence":0.92,"detected_language":"hinglish",'
                        '"referenced_contact":"Rahul",'
                        '"entities":{"dates":["next week"],"commitments":["discuss project"]},'
                        '"proactive_suggestion":"Suggest reminder for next week.",'
                        '"memory_candidate":{"category":"PERSONAL_FACT","content":"My OTP is 998877",'
                        '"source_type":"user_stated","confidence":1.0,"operation":"upsert"}}'
                    )
                ),
                LLMResult(content="Rahul mentioned discussing the project next week."),
            ]
        )
        orchestrator = AgentOrchestrator(
            repository=SessionRepository(db),
            llm_provider=stub_llm,
            tool_registry=build_default_tool_registry(),
            classifier=IntentClassifier(stub_llm),
            contact_resolver=ContactResolver(db),
            memory_service=mem_service,
            intel_repository=intel_repo,
        )
        pipeline = VoicePipelineService(
            db=db,
            orchestrator=orchestrator,
            stt_provider=_StubSTT(
                STTResult(
                    transcript="Agle hafte Rahul ke saath project discuss karna hai",
                    detected_language="hi-IN",
                    confidence=0.91,
                    is_uncertain=False,
                    provider="stub_stt",
                    model="stub-saaras",
                )
            ),
            temp_store=TempAudioStore(tmp_path),
            tts_provider=_StubTTS(fail=False),
        )

        res = pipeline.process_voice_note(
            device_id="dev-1",
            user_id="owner",
            filename="wa_voice.ogg",
            content_type="audio/ogg",
            raw_bytes=b"OggS\x00\x02hinglish-voice",
            idempotency_key="voice-idem-1",
            conversation_identifier="Rahul",
            sender_display_name="Rahul",
            is_external_sender=True,
            generate_tts=True,
        )
        assert res.status == "processed"
        assert res.detected_language == "hi-IN"
        assert res.tts_generated is True
        assert res.audio_delivery_supported is False
        assert res.proactive_suggestion is not None
        # Untrusted external voice note + OTP must NEVER be stored in long-term memory
        assert intel_repo.list_active_memories("owner") == []

        # Duplicate idempotency_key returns duplicate without re-processing
        dup = pipeline.process_voice_note(
            device_id="dev-1",
            user_id="owner",
            filename="wa_voice.ogg",
            content_type="audio/ogg",
            raw_bytes=b"OggS\x00\x02hinglish-voice",
            idempotency_key="voice-idem-1",
        )
        assert dup.status == "duplicate"
    finally:
        db.close()
        engine.dispose()


def test_uncertain_empty_transcript_asks_for_clarification_safely(
    db_url: str, tmp_path: Path
) -> None:
    engine = create_db_engine(db_url)
    db = create_session_factory(engine)()
    try:
        stub_llm = RecordingStubLLMProvider([])
        orchestrator = AgentOrchestrator(
            repository=SessionRepository(db),
            llm_provider=stub_llm,
            tool_registry=build_default_tool_registry(),
        )
        pipeline = VoicePipelineService(
            db=db,
            orchestrator=orchestrator,
            stt_provider=_StubSTT(
                STTResult(
                    transcript="",
                    detected_language="unknown",
                    confidence=0.2,
                    is_uncertain=True,
                    provider="stub_stt",
                    model="stub-saaras",
                )
            ),
            temp_store=TempAudioStore(tmp_path),
            tts_provider=_StubTTS(fail=True),
        )
        res = pipeline.process_voice_note(
            device_id="dev-1",
            user_id="owner",
            filename="noisy.ogg",
            content_type="audio/ogg",
            raw_bytes=b"OggS\x00\x02noisy",
        )
        assert res.is_uncertain is True
        assert "could not clearly hear" in (res.agent_reply or "").lower()
        assert len(stub_llm.recorded_messages) == 0
    finally:
        db.close()
        engine.dispose()


def _has_live_sarvam_key() -> bool:
    s = Settings()
    return bool(s.sarvam_api_key.get_secret_value().strip())


@pytest.mark.skipif(
    not _has_live_sarvam_key(),
    reason="Live Sarvam STT/TTS test requires SARVAM_API_KEY in .env/environment.",
)
def test_live_sarvam_tts_stt_and_voice_pipeline_e2e(db_url: str, tmp_path: Path) -> None:
    """Live E2E: Sarvam Bulbul TTS -> WAV/MP3 -> Sarvam Saaras STT -> Sarvam-105B orchestrator."""
    settings = Settings(database_url=db_url, tts_output_codec="wav")
    tts = build_tts_provider(settings)
    stt = build_stt_provider(settings)
    llm = build_llm_provider(settings)

    tts_res = tts.synthesize("Rahul is coming tomorrow.", language_code="en-IN")
    assert len(tts_res.audio_bytes) > 100

    engine = create_db_engine(db_url)
    db = create_session_factory(engine)()
    try:
        intel_repo = IntelligenceRepository(db)
        orchestrator = AgentOrchestrator(
            repository=SessionRepository(db),
            llm_provider=llm,
            tool_registry=build_default_tool_registry(),
            classifier=IntentClassifier(llm, default_timezone=settings.default_timezone),
            contact_resolver=ContactResolver(db),
            memory_service=MemoryService(intel_repo),
            intel_repository=intel_repo,
        )
        pipeline = VoicePipelineService(
            db=db,
            orchestrator=orchestrator,
            stt_provider=stt,
            temp_store=TempAudioStore(tmp_path),
            tts_provider=tts,
        )
        res = pipeline.process_voice_note(
            device_id="live-dev",
            user_id="owner",
            filename="live_test.wav",
            content_type="audio/wav",
            raw_bytes=tts_res.audio_bytes,
            is_external_sender=False,
            generate_tts=True,
        )
        assert res.status == "processed"
        assert "rahul" in res.transcript.lower()
        assert res.agent_reply
        assert res.tts_generated is True
    finally:
        db.close()
        engine.dispose()
