"""Idempotent usage ledger helpers; these functions record facts and never enforce limits."""
from datetime import datetime, timezone

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from models import usage_events


async def record_usage_event(db: AsyncSession, *, user_id, customer_id, activity_type: str,
                             source_key: str, quantity: int = 1, details: dict | None = None,
                             occurred_at: datetime | None = None) -> None:
    event_time = occurred_at or datetime.now(timezone.utc)
    statement = pg_insert(usage_events).values(
        user_id=user_id, customer_id=customer_id, activity_type=activity_type,
        source_key=source_key, quantity=max(0, int(quantity)), details=details, occurred_at=event_time,
    ).on_conflict_do_update(
        constraint="uq_usage_events_activity_source",
        set_={"quantity": max(0, int(quantity)), "details": details, "occurred_at": event_time},
    )
    await db.execute(statement)
