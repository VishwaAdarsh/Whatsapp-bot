"""Natural-language productivity handler bridging Phase 3 intents to TaskService and ReminderService."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.db.models import PendingConfirmationModel, ProductivityPreferenceModel, SessionModel
from app.db.repository import SessionRepository
from app.productivity.reminder_service import ReminderService, ReminderValidationError
from app.productivity.task_service import TaskService, TaskValidationError
from app.schemas.intelligence import IntentCategory, IntentClassificationResult
from app.schemas.productivity import (
    ReminderCreateIn,
    ReminderUpdateIn,
    TaskCreateIn,
    TaskPriority,
    TaskStatus,
)

_AFFIRMATIVE_RE = re.compile(r"^\s*(yes|yeah|yep|yup|ok|okay|sure|haan|ha|kar do|schedule it|confirm)\b", re.IGNORECASE)
_NEGATIVE_RE = re.compile(r"^\s*(no|nope|nah|nahi|cancel|mat karo|don't)\b", re.IGNORECASE)


@dataclass
class NLProductivityOutcome:
    context_note: str | None = None
    direct_reply: str | None = None
    pending_topic: str | None = None
    pending_unresolved: str | None = None
    clear_pending: bool = False


class ProductivityNLHandler:
    """Handles task/reminder natural-language operations with confirmation & untrusted-sender guards."""

    def __init__(self, db: Session, default_timezone: str = "Asia/Kolkata") -> None:
        self._db = db
        self._default_tz = default_timezone
        self._tasks = TaskService(db)
        self._reminders = ReminderService(db)

    def get_user_timezone(self, user_id: str) -> str:
        pref = self._db.get(ProductivityPreferenceModel, user_id)
        return pref.timezone if pref else self._default_tz

    def handle(
        self,
        user_id: str,
        message: str,
        session: SessionModel,
        classification: IntentClassificationResult | None,
        is_untrusted_external: bool,
    ) -> NLProductivityOutcome:
        if is_untrusted_external:
            # Untrusted third-party WhatsApp messages must NEVER create/modify owner tasks or reminders
            return NLProductivityOutcome()

        user_tz = self.get_user_timezone(user_id)

        # 1. Check pending confirmation in DB (with expiration & replay protection)
        pending_rec = self._db.scalars(
            select(PendingConfirmationModel)
            .where(
                PendingConfirmationModel.session_id == session.id,
                PendingConfirmationModel.user_id == user_id,
                PendingConfirmationModel.status == "pending",
            )
            .order_by(desc(PendingConfirmationModel.created_at))
            .limit(1)
        ).first()

        if pending_rec is not None:
            now_utc = datetime.now(timezone.utc)
            exp = (
                pending_rec.expires_at.replace(tzinfo=timezone.utc)
                if pending_rec.expires_at.tzinfo is None
                else pending_rec.expires_at.astimezone(timezone.utc)
            )
            if exp < now_utc:
                pending_rec.status = "expired"
                self._db.commit()
                return NLProductivityOutcome(
                    direct_reply="That confirmation expired. Please repeat your request if you still want to proceed.",
                    clear_pending=True,
                )

            if _AFFIRMATIVE_RE.match(message):
                try:
                    pending = pending_rec.payload_json
                    sched_dt = datetime.fromisoformat(pending["scheduled_at_utc"])
                    rem, _ = self._reminders.create_reminder(
                        user_id=user_id,
                        data=ReminderCreateIn(
                            title=pending["title"],
                            scheduled_at_utc=sched_dt,
                            timezone=pending.get("timezone", user_tz),
                            recurrence_rule=pending.get("recurrence_rule"),
                        ),
                    )
                    pending_rec.status = "confirmed"
                    pending_rec.consumed_at = now_utc
                    self._db.commit()
                    SessionRepository(self._db).record_audit(
                        event_type="confirmation_accepted",
                        status="success",
                        session_id=session.id,
                        actor="owner",
                        detail_json={"confirmation_id": pending_rec.id, "reminder_id": rem.id},
                    )
                    return NLProductivityOutcome(
                        direct_reply=f"Reminder scheduled: {rem.title} ({rem.scheduled_at_utc.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}, {rem.timezone}).",
                        clear_pending=True,
                    )
                except (KeyError, ValueError, ReminderValidationError) as exc:
                    return NLProductivityOutcome(
                        direct_reply=f"Could not schedule the pending reminder: {exc}",
                        clear_pending=True,
                    )
            if _NEGATIVE_RE.match(message):
                pending_rec.status = "cancelled"
                pending_rec.consumed_at = now_utc
                self._db.commit()
                SessionRepository(self._db).record_audit(
                    event_type="confirmation_dismissed",
                    status="dismissed",
                    session_id=session.id,
                    actor="owner",
                    detail_json={"confirmation_id": pending_rec.id},
                )
                return NLProductivityOutcome(
                    direct_reply="Okay, I did not schedule that reminder.",
                    clear_pending=True,
                )

        if classification is None:
            return NLProductivityOutcome()

        lower = message.lower()

        # 2. Querying tasks / schedules / commitments
        if classification.intent in (
            IntentCategory.INFORMATION_REQUEST,
            IntentCategory.GENERAL_QUESTION,
            IntentCategory.TASK_REQUEST,
            IntentCategory.REMINDER_REQUEST,
        ):
            if any(k in lower for k in ("overdue", "missed")):
                overdue = self._tasks.list_overdue_tasks(user_id=user_id)
                if not overdue:
                    return NLProductivityOutcome(context_note="Authoritative overdue tasks: none.")
                lines = "\n".join(f"- [{t.priority}] {t.title} (due {t.due_date_str or 'N/A'})" for t in overdue)
                return NLProductivityOutcome(context_note=f"Authoritative overdue tasks:\n{lines}")

            if any(k in lower for k in ("what tasks", "pending tasks", "my tasks", "what do i have", "today")):
                pending = self._tasks.list_tasks(user_id=user_id, status=TaskStatus.PENDING)
                rems = self._reminders.list_reminders(user_id=user_id)
                t_lines = "\n".join(f"- Task [{t.priority}]: {t.title} (due {t.due_date_str or 'unscheduled'})" for t in pending[:10]) or "- No pending tasks"
                r_lines = "\n".join(f"- Reminder [{r.status}]: {r.title} at {r.scheduled_at_utc.isoformat()}" for r in rems[:10]) or "- No reminders"
                return NLProductivityOutcome(context_note=f"Authoritative tasks & reminders:\n{t_lines}\n{r_lines}")

        # 3. Complete / Cancel / Reschedule existing items
        if any(k in lower for k in ("mark", "complete", "completed", "done", "finish")):
            if classification.intent == IntentCategory.TASK_REQUEST and not any(
                k in lower for k in ("create", "add", "new")
            ):
                matched = self._match_task_by_keywords(user_id, message)
                if len(matched) == 1:
                    done = self._tasks.complete_task(user_id, matched[0].id)
                    if done:
                        return NLProductivityOutcome(direct_reply=f"Marked task as completed: {done.title}.")
                elif len(matched) > 1:
                    names = ", ".join(t.title for t in matched[:5])
                    return NLProductivityOutcome(direct_reply=f"Multiple tasks match ({names}). Which one did you complete?")

        if "cancel" in lower and "reminder" in lower:
            matched_rems = self._match_reminder_by_keywords(user_id, message)
            if len(matched_rems) == 1:
                cancelled = self._reminders.cancel_reminder(user_id, matched_rems[0].id)
                if cancelled:
                    return NLProductivityOutcome(direct_reply=f"Cancelled reminder: {cancelled.title}.")

        if any(k in lower for k in ("move", "reschedule", "shift")) and "reminder" in lower:
            matched_rems = self._match_reminder_by_keywords(user_id, message)
            if len(matched_rems) == 1 and classification.time_information and classification.time_information.normalized_iso:
                try:
                    new_dt = datetime.fromisoformat(classification.time_information.normalized_iso)
                    updated = self._reminders.update_reminder(
                        user_id, matched_rems[0].id, ReminderUpdateIn(scheduled_at_utc=new_dt)
                    )
                    if updated:
                        return NLProductivityOutcome(
                            direct_reply=f"Updated reminder '{updated.title}' to {classification.time_information.normalized_iso}."
                        )
                except (ValueError, ReminderValidationError):
                    pass

        # 4. Explicit Task Creation
        if classification.intent == IntentCategory.TASK_REQUEST and any(
            k in lower for k in ("create", "add", "task", "karna hai", "finish", "complete")
        ):
            title = (
                classification.extracted_action
                or (classification.entities.tasks[0] if classification.entities.tasks else None)
                or message.strip()
            )
            priority = TaskPriority.HIGH if "high" in lower or "urgent" in lower else TaskPriority.MEDIUM
            due_dt = None
            if classification.time_information and classification.time_information.normalized_iso:
                try:
                    parsed_iso = datetime.fromisoformat(classification.time_information.normalized_iso)
                    if parsed_iso.tzinfo is not None:
                        due_dt = parsed_iso
                except ValueError:
                    pass
            try:
                task, _ = self._tasks.create_task(
                    user_id=user_id,
                    data=TaskCreateIn(title=title[:255], priority=priority, due_at_utc=due_dt, timezone=user_tz),
                )
                return NLProductivityOutcome(
                    context_note=f"Created task '{task.title}' (priority={task.priority}, status={task.status})."
                )
            except TaskValidationError as exc:
                return NLProductivityOutcome(context_note=f"Task rejected: {exc}")

        # 5. Reminder Request -> ask for clarification if time missing/ambiguous, else stage confirmation
        if classification.intent == IntentCategory.REMINDER_REQUEST:
            t_info = classification.time_information
            if t_info is None or not t_info.normalized_iso:
                return NLProductivityOutcome(
                    direct_reply="What date and time should I set that reminder for?"
                )
            try:
                parsed_dt = datetime.fromisoformat(t_info.normalized_iso)
                if parsed_dt.tzinfo is None:
                    return NLProductivityOutcome(
                        direct_reply=f"I have the date ({t_info.normalized_iso}), what exact time should I remind you?"
                    )
            except ValueError:
                return NLProductivityOutcome(
                    direct_reply="Please specify a clear date and time for the reminder."
                )

            rem_title = (
                classification.extracted_action
                or (classification.entities.tasks[0] if classification.entities.tasks else None)
                or message.strip()
            )[:255]
            payload_dict = {
                "title": rem_title,
                "scheduled_at_utc": parsed_dt.astimezone(timezone.utc).isoformat(),
                "timezone": user_tz,
            }
            conf = PendingConfirmationModel(
                user_id=user_id,
                session_id=session.id,
                action_type="create_reminder",
                payload_json=payload_dict,
                status="pending",
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            self._db.add(conf)
            self._db.commit()
            return NLProductivityOutcome(
                direct_reply=f"I can set a reminder for {t_info.normalized_iso}: {rem_title}. Should I schedule it?",
                pending_topic="pending_reminder_confirmation",
                pending_unresolved=json.dumps(payload_dict),
            )

        return NLProductivityOutcome()

    def _match_task_by_keywords(self, user_id: str, message: str):
        tokens = [w for w in re.findall(r"[a-zA-Z0-9]{3,}", message.lower()) if w not in {"mark", "task", "completed", "complete", "done", "the", "as"}]
        pending = self._tasks.list_tasks(user_id=user_id, status=TaskStatus.PENDING)
        return [t for t in pending if any(tok in t.title.lower() for tok in tokens)]

    def _match_reminder_by_keywords(self, user_id: str, message: str):
        tokens = [w for w in re.findall(r"[a-zA-Z0-9]{3,}", message.lower()) if w not in {"cancel", "move", "shift", "reschedule", "reminder", "the", "my", "to"}]
        rems = self._reminders.list_reminders(user_id=user_id)
        return [r for r in rems if any(tok in r.title.lower() for tok in tokens)]
