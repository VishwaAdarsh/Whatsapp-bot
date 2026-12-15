"""Standalone persistent background worker process (python -m app.worker)."""

from __future__ import annotations

import signal
import threading

from app.config import get_settings
from app.db.session import create_db_engine, create_session_factory
from app.logging_config import configure_logging, get_logger
from app.productivity.delivery import WhatsAppReminderDeliveryAdapter
from app.productivity.scheduler import PersistentSchedulerWorker

logger = get_logger(__name__)


def run_worker() -> None:
    """Run the persistent reminder scheduler loop with graceful shutdown."""
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = create_db_engine(settings.database_url)
    session_factory = create_session_factory(engine)

    worker = PersistentSchedulerWorker(
        session_factory=session_factory,
        delivery_adapter=WhatsAppReminderDeliveryAdapter(),
        batch_size=settings.scheduler_batch_size,
        base_backoff_seconds=settings.scheduler_base_backoff_seconds,
        stale_claim_seconds=settings.scheduler_stale_claim_seconds,
        delivery_timeout_seconds=settings.scheduler_delivery_timeout_seconds,
    )

    stop_event = threading.Event()

    def _handle_signal(_signum: int, _frame: object) -> None:
        logger.info("Worker shutdown signal received")
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    logger.info("Persistent scheduler worker started")
    try:
        while not stop_event.is_set():
            try:
                worker.process_once()
            except Exception:
                logger.exception("Worker poll iteration failed")
            stop_event.wait(settings.scheduler_poll_interval_seconds)
    finally:
        engine.dispose()
        logger.info("Persistent scheduler worker stopped")


if __name__ == "__main__":
    run_worker()
