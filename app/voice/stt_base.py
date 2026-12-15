"""Provider-independent Speech-to-Text interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class STTResult:
    transcript: str
    detected_language: str | None
    confidence: float | None
    is_uncertain: bool
    provider: str
    model: str


class STTProviderError(RuntimeError):
    """Raised when speech-to-text transcription fails or times out."""

    def __init__(self, message: str, is_timeout: bool = False) -> None:
        super().__init__(message)
        self.is_timeout = is_timeout


class SpeechToTextProvider(ABC):
    """Abstract base class for all STT adapters."""

    provider_name: str
    model_name: str

    @abstractmethod
    def transcribe(
        self,
        audio_bytes: bytes,
        filename: str,
        codec: str,
        language_hint: str | None = None,
    ) -> STTResult:
        """Transcribe audio bytes into normalized text and language metadata."""
