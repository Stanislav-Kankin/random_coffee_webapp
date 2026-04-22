from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

from app.core.db import SessionLocal
from app.services.matching import count_user_activity, get_matching_settings, next_scheduled_time, run_matching_round

logger = logging.getLogger(__name__)

_worker_started = False
_worker_lock = threading.Lock()


def run_scheduled_matching_if_due() -> None:
    db = SessionLocal()
    try:
        settings = get_matching_settings(db)
        if not settings.auto_enabled or not settings.next_run_at:
            return

        now = datetime.now(timezone.utc)
        next_run_at = settings.next_run_at
        if next_run_at.tzinfo is None:
            next_run_at = next_run_at.replace(tzinfo=timezone.utc)

        if now < next_run_at:
            return

        activity = count_user_activity(db)
        if activity["ready_active_users"] < settings.min_active_users:
            return

        result = run_matching_round(db)
        settings.last_run_at = now
        settings.last_result = (
            f"created={result['created_pairs']};ready={result['ready_users']};available={result['available_users']}"
        )
        settings.next_run_at = next_scheduled_time(now, settings.frequency)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Scheduled matching run failed")
    finally:
        db.close()


def start_matching_scheduler() -> None:
    global _worker_started

    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True

    def _runner() -> None:
        while True:
            run_scheduled_matching_if_due()
            threading.Event().wait(60)

    thread = threading.Thread(target=_runner, name="matching-scheduler-worker", daemon=True)
    thread.start()
