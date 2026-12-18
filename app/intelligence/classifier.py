"""LLM-backed structured intent classification and entity extraction."""

from __future__ import annotations

import json
import re
from datetime import datetime

from pydantic import ValidationError

from app.intelligence.time_normalizer import normalize_relative_time
from app.llm.base import LLMMessage, LLMProvider
from app.observability import metrics
from app.schemas.intelligence import IntentCategory, IntentClassificationResult

_CLASSIFIER_SYSTEM_PROMPT = """You are an intent and entity classifier for a personal AI assistant supporting English, Hindi, and Hinglish.
Return ONLY a valid JSON object matching this schema:
{
  "intent": one of [
    "GENERAL_QUESTION", "INFORMATION_REQUEST", "STATEMENT", "REPLY_REQUEST",
    "THIRD_PARTY_MESSAGE_REQUEST", "TASK_REQUEST", "REMINDER_REQUEST",
    "COMMITMENT", "FOLLOW_UP", "MEMORY_UPDATE", "MEMORY_RECALL", "AMBIGUOUS_REQUEST"
  ],
  "confidence": float between 0.0 and 1.0,
  "entities": {
    "people": [str], "contact_names": [str], "dates": [str], "times": [str],
    "locations": [str], "organizations": [str], "tasks": [str], "deadlines": [str], "commitments": [str]
  },
  "referenced_contact": str or null,
  "time_information": {"raw_expression": str or null} or null,
  "extracted_action": str or null,
  "ambiguity_reason": str or null,
  "requires_clarification": bool,
  "detected_language": "en" | "hi" | "hinglish" | "mixed",
  "proactive_suggestion": str or null,
  "memory_candidate": {
    "category": "USER_PREFERENCE" | "PERSONAL_FACT" | "IMPORTANT_CONTEXT" | "CONTACT_CONTEXT" | "ONGOING_GOAL" | "RECURRING_PATTERN",
    "content": str,
    "source_type": "user_stated" | "model_inferred",
    "confidence": float,
    "operation": "upsert" | "delete"
  } or null
}

Critical semantic rules:
1. "Rahul is coming tomorrow." -> STATEMENT (NOT a request to message Rahul).
2. "We should discuss the project next week." -> COMMITMENT with a proactive_suggestion (e.g., suggesting a reminder).
3. "Tell Rahul that the meeting is at 5 PM." -> THIRD_PARTY_MESSAGE_REQUEST.
4. "Kal Rahul ko call karna hai." / "Remind me to call Rahul tomorrow." -> REMINDER_REQUEST or TASK_REQUEST.
5. "Isko yaad rakhna." / "Remember that..." -> MEMORY_UPDATE.
6. "Last time maine kya decide kiya tha?" -> MEMORY_RECALL.
7. If confidence is low or recipient/action is unclear, set requires_clarification=true.
"""


class IntentClassifier:
    """Classifies user/message inputs using the configured LLMProvider with Pydantic validation."""

    def __init__(
        self,
        llm_provider: LLMProvider,
        confidence_threshold: float = 0.65,
        default_timezone: str = "Asia/Kolkata",
    ) -> None:
        self._llm = llm_provider
        self._threshold = confidence_threshold
        self._timezone = default_timezone

    def classify(
        self,
        message: str,
        recent_context: list[str] | None = None,
        is_untrusted_external: bool = False,
        reference_utc: datetime | None = None,
    ) -> IntentClassificationResult:
        context_block = "\n".join(recent_context[-4:]) if recent_context else "(none)"
        user_prompt = (
            f"Source trust: {'untrusted_external_sender' if is_untrusted_external else 'owner'}\n"
            f"Recent context:\n{context_block}\n\n"
            f"Message to classify:\n{message}"
        )

        result = self._llm.generate(
            messages=[
                LLMMessage(role="system", content=_CLASSIFIER_SYSTEM_PROMPT),
                LLMMessage(role="user", content=user_prompt),
            ],
            tools=None,
            json_mode=True,
        )

        parsed = self._parse_llm_json(result.content or "", original_message=message)

        # Normalize relative time expressions deterministically
        raw_time = (
            parsed.time_information.raw_expression
            if parsed.time_information and parsed.time_information.raw_expression
            else (parsed.entities.dates[0] if parsed.entities.dates else None)
        )
        if raw_time:
            parsed.time_information = normalize_relative_time(
                raw_time, timezone_name=self._timezone, reference_utc=reference_utc
            )

        # Confidence threshold & safe fallback
        if parsed.confidence < self._threshold and parsed.intent != IntentCategory.AMBIGUOUS_REQUEST:
            parsed.requires_clarification = True
            if not parsed.ambiguity_reason:
                parsed.ambiguity_reason = (
                    f"Classification confidence ({parsed.confidence:.2f}) below threshold ({self._threshold:.2f})."
                )

        parsed.original_message = message
        return parsed

    @staticmethod
    def _parse_llm_json(raw_text: str, original_message: str) -> IntentClassificationResult:
        cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
        fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.DOTALL)
        if fenced:
            cleaned = fenced.group(1)
        elif "{" in cleaned and "}" in cleaned:
            cleaned = cleaned[cleaned.find("{") : cleaned.rfind("}") + 1]

        try:
            data = json.loads(cleaned)
            try:
                return IntentClassificationResult.model_validate(data)
            except ValidationError:
                if isinstance(data, dict) and data.get("memory_candidate") is not None:
                    data = {**data, "memory_candidate": None}
                    return IntentClassificationResult.model_validate(data)
                raise
        except (json.JSONDecodeError, ValidationError):
            metrics.inc("ai_provider_errors_total", provider="classifier", reason_code="AI_RESPONSE_INVALID")
            return IntentClassificationResult(
                intent=IntentCategory.AMBIGUOUS_REQUEST,
                confidence=0.0,
                requires_clarification=True,
                ambiguity_reason="Unable to parse structured intent classification safely.",
                original_message=original_message,
            )
