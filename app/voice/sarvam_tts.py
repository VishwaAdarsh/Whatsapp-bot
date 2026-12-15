"""Sarvam AI Text-to-Speech adapter using official sarvamai SDK."""

from __future__ import annotations

import base64

from sarvamai import SarvamAI

from app.config import Settings
from app.voice.tts_base import TextToSpeechProvider, TTSProviderError, TTSResult

_LANG_MAP: dict[str, str] = {
    "en": "en-IN",
    "en-in": "en-IN",
    "hi": "hi-IN",
    "hi-in": "hi-IN",
    "hinglish": "hi-IN",
    "mixed": "hi-IN",
    "mr": "mr-IN",
    "mr-in": "mr-IN",
}

_CODEC_MIME: dict[str, str] = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "opus": "audio/opus",
    "aac": "audio/aac",
    "flac": "audio/flac",
}


def normalize_tts_language(language: str | None) -> str:
    if not language:
        return "en-IN"
    return _LANG_MAP.get(language.strip().lower(), "en-IN")


class SarvamTTSProvider(TextToSpeechProvider):
    """Adapter for Sarvam AI Bulbul TTS (Hindi, English, Marathi)."""

    def __init__(
        self,
        api_key: str,
        model: str = "bulbul:v3",
        default_speaker: str = "shubh",
        output_codec: str = "mp3",
        timeout_seconds: float = 30.0,
    ) -> None:
        if not api_key.strip():
            raise TTSProviderError("SARVAM_API_KEY is not configured for Text-to-Speech.")
        self.provider_name = "sarvam"
        self.model_name = model
        self._default_speaker = default_speaker
        self._output_codec = output_codec
        self._client = SarvamAI(api_subscription_key=api_key, timeout=timeout_seconds)

    def synthesize(
        self,
        text: str,
        language_code: str = "en-IN",
        speaker: str | None = None,
    ) -> TTSResult:
        clean_text = text.strip()
        if not clean_text:
            raise TTSProviderError("Cannot synthesize empty text.")

        target_lang = normalize_tts_language(language_code)
        try:
            response = self._client.text_to_speech.convert(
                text=clean_text[:2500],
                language_code=target_lang,
                speaker=speaker or self._default_speaker,
                model=self.model_name,
                output_audio_codec=self._output_codec,
            )
        except Exception as exc:
            raise TTSProviderError(
                f"Sarvam TTS synthesis failed: {exc.__class__.__name__}"
            ) from exc

        audios = getattr(response, "audios", None) or []
        if not audios:
            raise TTSProviderError("Sarvam TTS returned no audio output.")

        try:
            audio_bytes = base64.b64decode(audios[0], validate=True)
        except Exception as exc:
            raise TTSProviderError("Sarvam TTS returned invalid base64 audio.") from exc

        if not audio_bytes:
            raise TTSProviderError("Sarvam TTS returned empty audio bytes.")

        return TTSResult(
            audio_bytes=audio_bytes,
            content_type=_CODEC_MIME.get(self._output_codec, "audio/mpeg"),
            codec=self._output_codec,
            language_code=target_lang,
            provider=self.provider_name,
            model=self.model_name,
        )


def build_tts_provider(settings: Settings) -> TextToSpeechProvider:
    if settings.tts_provider.strip().lower() == "sarvam":
        api_key = (
            settings.sarvam_api_key.get_secret_value()
            or settings.llm_api_key.get_secret_value()
        )
        return SarvamTTSProvider(
            api_key=api_key,
            model=settings.tts_model,
            default_speaker=settings.tts_speaker,
            output_codec=settings.tts_output_codec,
            timeout_seconds=settings.tts_timeout_seconds,
        )
    raise TTSProviderError(f"Unsupported TTS_PROVIDER: {settings.tts_provider}")
