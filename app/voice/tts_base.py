"""Provider-independent Text-to-Speech interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class TTSResult:
    audio_bytes: bytes
    content_type: str
    codec: str
    language_code: str
    provider: str
    model: str


class TTSProviderError(RuntimeError):
    """Raised when text-to-speech synthesis fails."""


class TextToSpeechProvider(ABC):
    """Abstract base class for all TTS adapters."""

    provider_name: str
    model_name: str

    @abstractmethod
    def synthesize(
        self,
        text: str,
        language_code: str = "en-IN",
        speaker: str | None = None,
    ) -> TTSResult:
        """Synthesize text into validated audio bytes."""
