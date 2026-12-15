"""Honest WhatsApp reminder delivery adapter respecting Phase 2 integration boundaries."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Protocol

from app.db.models import ReminderModel


@dataclass(frozen=True)
class DeliveryOutcome:
    status: str  # "delivered" | "unsupported" | "failed" | "timeout"
    channel: str
    detail: str | None = None


class DeliveryTransport(Protocol):
    """Optional pluggable transport for supported, authorized delivery tests/routes."""

    def send_reminder(self, reminder: ReminderModel, timeout_seconds: float) -> DeliveryOutcome:
        ...


class ReminderDeliveryAdapter(ABC):
    """Abstract delivery interface for scheduled reminders."""

    @abstractmethod
    def deliver(self, reminder: ReminderModel, timeout_seconds: float = 15.0) -> DeliveryOutcome:
        """Attempt to deliver a due reminder and return an honest outcome."""


class WhatsAppReminderDeliveryAdapter(ReminderDeliveryAdapter):
    """
    Personal WhatsApp delivery adapter.

    Android NotificationListenerService + RemoteInput can only reply to active incoming
    notifications and cannot initiate arbitrary outbound WhatsApp messages. Unless an
    explicitly supported transport is provided, this adapter reports 'unsupported' rather
    than falsely marking a reminder DELIVERED or switching to SMS/email.
    """

    def __init__(self, transport: DeliveryTransport | None = None) -> None:
        self._transport = transport

    def deliver(self, reminder: ReminderModel, timeout_seconds: float = 15.0) -> DeliveryOutcome:
        if self._transport is None:
            return DeliveryOutcome(
                status="unsupported",
                channel="whatsapp_bridge",
                detail=(
                    "Outbound WhatsApp initiation is unsupported via NotificationListenerService/RemoteInput. "
                    "Reminder remains persisted; no false delivery claimed."
                ),
            )
        try:
            return self._transport.send_reminder(reminder, timeout_seconds=timeout_seconds)
        except TimeoutError:
            return DeliveryOutcome(
                status="timeout",
                channel="whatsapp_bridge",
                detail=f"Delivery timed out after {timeout_seconds}s.",
            )
        except Exception as exc:
            return DeliveryOutcome(
                status="failed",
                channel="whatsapp_bridge",
                detail=f"Delivery error: {exc.__class__.__name__}",
            )
