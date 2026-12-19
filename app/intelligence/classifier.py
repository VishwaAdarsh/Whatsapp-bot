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
    "GREETING", "GENERAL_QUESTION", "INFORMATION_REQUEST", "STATEMENT", "REPLY_REQUEST",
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
1. Standalone greetings ("Hello", "Hii", "Hi", "Hey", "Namaste") -> GREETING (confidence >= 0.9, requires_clarification=false).
2. Questions about companies, platforms, websites, technology, concepts, or general knowledge (e.g. asking about a platform or programming language) -> GENERAL_QUESTION or INFORMATION_REQUEST (confidence >= 0.9, requires_clarification=false; set extracted_action to the named subject). Never mark a clear company/platform/technical question as unclear.
3. Short context-dependent follow-ups ("Tell me", "Yes", "Why", "Explain", "More details", "Haan", "Batao") when Recent context contains a prior topic/question -> FOLLOW_UP (confidence >= 0.85, requires_clarification=false, extracted_action=the ongoing topic from Recent context). If no prior context exists, set requires_clarification=true.
4. "Rahul is coming tomorrow." -> STATEMENT (NOT a request to message Rahul).
5. "We should discuss the project next week." -> COMMITMENT with a proactive_suggestion (e.g., suggesting a reminder).
6. "Tell Rahul that the meeting is at 5 PM." -> THIRD_PARTY_MESSAGE_REQUEST.
7. "Kal Rahul ko call karna hai." / "Remind me to call Rahul tomorrow." -> REMINDER_REQUEST or TASK_REQUEST.
8. "Isko yaad rakhna." / "Remember that..." -> MEMORY_UPDATE.
9. "Last time maine kya decide kiya tha?" -> MEMORY_RECALL.
10. Only choose AMBIGUOUS_REQUEST when the message is genuinely unclear even with Recent context.
"""

_GREETING_RE = re.compile(
    r"^(h+i+|h+e+l+o+|h+e+y+|h+a+l+o+|namaste|namaskar|good\s+(?:morning|afternoon|evening|night)|gm)[!.\s😊👋]*$",
    re.IGNORECASE,
)
_FOLLOWUP_RE = re.compile(
    r"^(tell\s+me(\s+more)?|yes|yeah|yep|yup|why|how|haan|ha|batao|bataiye|aur\s+batao|explain|more|continue|ok(?:ay)?\s+tell\s+me)[?!.\s]*$",
    re.IGNORECASE,
)
_URL_ONLY_RE = re.compile(r"^\s*(?:🔗\s*)?(?:https?://\S+|www\.\S+)(?:\s*\|\s*(?:https?://\S+|www\.\S+))?\s*$", re.IGNORECASE)
_QUESTION_RE = re.compile(
    r"(\?$|^(?:what|who|where|when|why|how|do\s+you|did\s+you|can\s+you|is|are|kya|kaise|kaun|kaha)\b)",
    re.IGNORECASE,
)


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

    @staticmethod
    def classify_fast_heuristic(
        message: str,
        recent_context: list[str] | None = None,
    ) -> IntentClassificationResult:
        """Zero-latency deterministic intent hint for live bridge notifications and parse fallbacks."""
        text = (message or "").strip()
        lower = text.lower()
        has_context = bool(recent_context)

        if _GREETING_RE.match(lower):
            return IntentClassificationResult(
                intent=IntentCategory.GREETING,
                confidence=0.92,
                requires_clarification=False,
                extracted_action="greeting",
                original_message=message,
            )

        if _FOLLOWUP_RE.match(lower):
            if has_context:
                return IntentClassificationResult(
                    intent=IntentCategory.FOLLOW_UP,
                    confidence=0.88,
                    requires_clarification=False,
                    extracted_action="continue_previous_topic",
                    original_message=message,
                )
            return IntentClassificationResult(
                intent=IntentCategory.FOLLOW_UP,
                confidence=0.6,
                requires_clarification=True,
                ambiguity_reason="Follow-up phrase received without prior topic in context.",
                original_message=message,
            )

        if _URL_ONLY_RE.match(text):
            return IntentClassificationResult(
                intent=IntentCategory.INFORMATION_REQUEST,
                confidence=0.85,
                requires_clarification=False,
                extracted_action="shared_url",
                original_message=message,
            )

        if _QUESTION_RE.search(text):
            return IntentClassificationResult(
                intent=IntentCategory.GENERAL_QUESTION,
                confidence=0.9,
                requires_clarification=False,
                extracted_action="answer_question",
                original_message=message,
            )

        if len(text.split()) >= 2:
            return IntentClassificationResult(
                intent=IntentCategory.STATEMENT,
                confidence=0.75,
                requires_clarification=False,
                extracted_action="conversational_reply",
                original_message=message,
            )

        return IntentClassificationResult(
            intent=IntentCategory.AMBIGUOUS_REQUEST,
            confidence=0.45,
            requires_clarification=not has_context,
            ambiguity_reason="Unable to infer specific topic." if not has_context else None,
            original_message=message,
        )

    def classify(
        self,
        message: str,
        recent_context: list[str] | None = None,
        is_untrusted_external: bool = False,
        reference_utc: datetime | None = None,
    ) -> IntentClassificationResult:
        context_block = "\n".join(recent_context[-6:]) if recent_context else "(none)"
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

        parsed = self._parse_llm_json(
            result.content or "",
            original_message=message,
            recent_context=recent_context,
        )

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

        # Greetings & contextual follow-ups with history should not trigger false clarification
        if parsed.intent in (IntentCategory.GREETING,) or (
            parsed.intent == IntentCategory.FOLLOW_UP and recent_context
        ):
            parsed.requires_clarification = False

        # Confidence threshold & safe fallback
        if parsed.confidence < self._threshold and parsed.intent not in (
            IntentCategory.AMBIGUOUS_REQUEST,
            IntentCategory.GREETING,
        ):
            parsed.requires_clarification = True
            if not parsed.ambiguity_reason:
                parsed.ambiguity_reason = (
                    f"Classification confidence ({parsed.confidence:.2f}) below threshold ({self._threshold:.2f})."
                )

        parsed.original_message = message
        return parsed

    @staticmethod
    def _parse_llm_json(
        raw_text: str,
        original_message: str,
        recent_context: list[str] | None = None,
    ) -> IntentClassificationResult:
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
            heuristic = IntentClassifier.classify_fast_heuristic(original_message, recent_context)
            if heuristic.intent in (IntentCategory.GREETING, IntentCategory.FOLLOW_UP):
                return heuristic
            return IntentClassificationResult(
                intent=IntentCategory.AMBIGUOUS_REQUEST,
                confidence=0.0,
                requires_clarification=True,
                ambiguity_reason="Unable to parse structured intent classification safely.",
                original_message=original_message,
            )
