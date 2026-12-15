"""Audio validation (MIME, magic-bytes, size, duration) and secure temporary file lifecycle."""

from __future__ import annotations

import io
import struct
import time
import uuid
import wave
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

ALLOWED_AUDIO_MIME_TYPES: dict[str, str] = {
    "audio/ogg": "ogg",
    "audio/opus": "opus",
    "application/ogg": "ogg",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/mp4": "mp4",
    "audio/x-m4a": "mp4",
    "audio/aac": "aac",
    "audio/flac": "flac",
}


class AudioValidationError(ValueError):
    """Raised when an audio payload is empty, corrupted, oversized, or unsupported."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class ValidatedAudio:
    raw_bytes: bytes
    mime_type: str
    codec: str
    size_bytes: int
    duration_seconds: float | None = None


def validate_audio_payload(
    raw_bytes: bytes,
    content_type: str | None,
    max_bytes: int = 16 * 1024 * 1024,
    max_duration_seconds: float = 300.0,
) -> ValidatedAudio:
    """Validate MIME type, size, magic-byte container integrity, and duration where inspectable."""
    mime = (content_type or "").split(";")[0].strip().lower()
    if mime not in ALLOWED_AUDIO_MIME_TYPES:
        raise AudioValidationError(
            f"Unsupported audio MIME type: {mime or 'unknown'}", status_code=415
        )

    size_bytes = len(raw_bytes)
    if size_bytes == 0:
        raise AudioValidationError("Empty audio file.", status_code=400)
    if size_bytes > max_bytes:
        raise AudioValidationError(
            f"Audio file exceeds maximum size of {max_bytes} bytes.", status_code=413
        )

    codec = ALLOWED_AUDIO_MIME_TYPES[mime]
    _validate_magic_bytes(raw_bytes, codec)

    duration_sec: float | None = None
    if codec == "wav":
        duration_sec = _inspect_wav_duration(raw_bytes)
        if duration_sec is not None and duration_sec > max_duration_seconds:
            raise AudioValidationError(
                f"Audio duration ({duration_sec:.1f}s) exceeds limit ({max_duration_seconds:.0f}s).",
                status_code=413,
            )

    return ValidatedAudio(
        raw_bytes=raw_bytes,
        mime_type=mime,
        codec=codec,
        size_bytes=size_bytes,
        duration_seconds=duration_sec,
    )


def _validate_magic_bytes(raw: bytes, codec: str) -> None:
    if len(raw) < 4:
        raise AudioValidationError("Corrupted or truncated audio header.", status_code=400)

    if codec in ("ogg", "opus"):
        if not raw.startswith(b"OggS"):
            raise AudioValidationError("Corrupted OGG/Opus audio header.", status_code=400)
    elif codec == "wav":
        if len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
            raise AudioValidationError("Corrupted WAV audio header.", status_code=400)
    elif codec == "flac":
        if not raw.startswith(b"fLaC"):
            raise AudioValidationError("Corrupted FLAC audio header.", status_code=400)
    elif codec == "mp3":
        is_id3 = raw.startswith(b"ID3")
        is_sync = raw[0] == 0xFF and (raw[1] & 0xE0) == 0xE0
        if not (is_id3 or is_sync):
            raise AudioValidationError("Corrupted MP3 audio header.", status_code=400)
    elif codec == "mp4":
        if len(raw) < 8 or raw[4:8] != b"ftyp":
            raise AudioValidationError("Corrupted MP4/M4A audio header.", status_code=400)
    elif codec == "aac":
        is_adts = raw[0] == 0xFF and (raw[1] & 0xF6) == 0xF0
        if not is_adts:
            raise AudioValidationError("Corrupted AAC audio header.", status_code=400)


def _inspect_wav_duration(raw: bytes) -> float | None:
    try:
        with wave.open(io.BytesIO(raw), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            if rate > 0:
                return frames / float(rate)
    except (wave.Error, EOFError, struct.error) as exc:
        raise AudioValidationError("Corrupted WAV container.", status_code=400) from exc
    return None


class TempAudioStore:
    """Manages short-lived temporary audio files and guarantees deterministic cleanup."""

    def __init__(self, base_dir: str | Path, retention_seconds: int = 300) -> None:
        self._dir = Path(base_dir)
        self._retention_seconds = retention_seconds
        self._dir.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def temporary_file(self, data: bytes, suffix: str = ".ogg") -> Iterator[Path]:
        self.cleanup_expired()
        safe_suffix = suffix if suffix.startswith(".") else f".{suffix}"
        path = self._dir / f"{uuid.uuid4().hex}{safe_suffix}"
        try:
            path.write_bytes(data)
            yield path
        finally:
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass

    def save_ephemeral(self, data: bytes, suffix: str = ".mp3") -> Path:
        self.cleanup_expired()
        safe_suffix = suffix if suffix.startswith(".") else f".{suffix}"
        path = self._dir / f"tts_{uuid.uuid4().hex}{safe_suffix}"
        path.write_bytes(data)
        return path

    def cleanup_expired(self) -> int:
        now = time.time()
        removed = 0
        if not self._dir.exists():
            return 0
        for item in self._dir.iterdir():
            if not item.is_file():
                continue
            try:
                if now - item.stat().st_mtime > self._retention_seconds:
                    item.unlink()
                    removed += 1
            except OSError:
                pass
        return removed
