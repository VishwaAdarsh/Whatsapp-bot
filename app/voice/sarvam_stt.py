"""Sarvam AI Speech-to-Text adapter using official sarvamai SDK."""

from __future__ import annotations

import io
from typing import Any

import httpx
from sarvamai import SarvamAI

from app.config import Settings
from app.voice.stt_base import SpeechToTextProvider, STTProviderError, STTResult

_SUPPORTED_LANGUAGE_CODES = frozenset({"unknown", "hi-IN", "en-IN", "mr-IN"})


class SarvamSTTProvider(SpeechToTextProvider):
    """Adapter for Sarvam AI Saaras STT (Hindi, English, Hinglish codemix, Marathi)."""

    def __init__(
        self,
        api_key: str,
        model: str = "saaras:v3",
        mode: str = "codemix",
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
        min_confidence: float = 0.55,
    ) -> None:
        if not api_key.strip():
            raise STTProviderError("SARVAM_API_KEY is not configured for Speech-to-Text.")
        self.provider_name = "sarvam"
        self.model_name = model
        self._mode = mode
        self._max_retries = max_retries
        self._min_confidence = min_confidence
        self._client = SarvamAI(api_subscription_key=api_key, timeout=timeout_seconds)

    def transcribe(
        self,
        audio_bytes: bytes,
        filename: str,
        codec: str,
        language_hint: str | None = None,
    ) -> STTResult:
        if not audio_bytes:
            raise STTProviderError("Cannot transcribe empty audio.")

        lang = language_hint or "unknown"
        if lang not in _SUPPORTED_LANGUAGE_CODES:
            raise STTProviderError(f"Unsupported STT language code: {lang}")

        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                file_obj = io.BytesIO(audio_bytes)
                file_obj.name = filename or f"audio.{codec}"
                response = self._client.speech_to_text.transcribe(
                    file=(file_obj.name, file_obj),
                    model=self.model_name,
                    mode=self._mode,
                    language_code=lang,
                    input_audio_codec=codec,
                )
                return self._parse_response(response)
            except (httpx.TimeoutException, TimeoutError) as exc:
                last_exc = exc
                if attempt >= self._max_retries:
                    raise STTProviderError("Sarvam STT request timed out.", is_timeout=True) from exc
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt >= self._max_retries:
                    raise STTProviderError(
                        f"Sarvam STT network error: {exc.__class__.__name__}"
                    ) from exc
            except STTProviderError:
                raise
            except Exception as exc:
                raise STTProviderError(
                    f"Sarvam STT transcription failed: {exc.__class__.__name__}"
                ) from exc

        raise STTProviderError(f"Sarvam STT failed after retries: {last_exc.__class__.__name__}")

    def _parse_response(self, response: Any) -> STTResult:
        transcript = (getattr(response, "transcript", None) or "").strip()
        detected_lang = getattr(response, "language_code", None)
        prob = getattr(response, "language_probability", None)
        confidence = float(prob) if isinstance(prob, (int, float)) else None
        is_uncertain = (not transcript) or (
            confidence is not None and confidence < self._min_confidence
        )
        return STTResult(
            transcript=transcript,
            detected_language=detected_lang,
            confidence=confidence,
            is_uncertain=is_uncertain,
            provider=self.provider_name,
            model=self.model_name,
        )


def build_stt_provider(settings: Settings) -> SpeechToTextProvider:
    if settings.stt_provider.strip().lower() == "sarvam":
        api_key = (
            settings.sarvam_api_key.get_secret_value()
            or settings.llm_api_key.get_secret_value()
        )
        return SarvamSTTProvider(
            api_key=api_key,
            model=settings.stt_model,
            mode=settings.stt_mode,
            timeout_seconds=settings.stt_timeout_seconds,
            max_retries=settings.stt_max_retries,
            min_confidence=settings.stt_min_confidence,
        )
    raise STTProviderError(f"Unsupported STT_PROVIDER: {settings.stt_provider}")
