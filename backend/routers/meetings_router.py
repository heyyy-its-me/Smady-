from fastapi import APIRouter, Depends, HTTPException, Header
from pydantic import BaseModel, Field, field_validator
from typing import Optional
from sqlalchemy import select, insert, update, func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
import uuid
import json
import re
import logging

from datetime import datetime, timedelta, timezone
from database import get_db
from models import meetings, users
from auth import get_current_user, get_optional_current_user
from webhooks import verify_callback_secret, trigger_webhook, is_webhook_configured

logger = logging.getLogger(__name__)
MEETING_DURATION = timedelta(minutes=30)

# IST offset in hours (fixed, no DST)
IST_OFFSET = "+05:30"


def parse_dt(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid meeting_date format")

router = APIRouter(prefix="/api/meetings", tags=["meetings"])


async def _has_conflict(
    db: AsyncSession, user_id, start_dt: datetime, duration_minutes: int = 30,
) -> bool:
    """Use the requested length and retain the existing 30-minute stored-slot assumption."""
    end_dt = start_dt + timedelta(minutes=duration_minutes)
    result = await db.execute(
        select(meetings.c.meeting_date).where(
            meetings.c.user_id == user_id,
            meetings.c.status.notin_(("Cancelled", "Failed")),
        )
    )
    for row in result.fetchall():
        existing_end = row.meeting_date + MEETING_DURATION
        if row.meeting_date < end_dt and start_dt < existing_end:
            return True
    return False


class ScheduleMeetingRequest(BaseModel):
    lead_name: str
    lead_email: str
    meeting_date: str          # ISO date "YYYY-MM-DD"
    meeting_time: Optional[str] = None   # 24hr "HH:mm" (IST), optional for backward compat
    duration: Optional[int] = Field(default=30, gt=0)  # minutes; non-positive values cannot form a Calendar event
    title: Optional[str] = "Discovery Call"
    meeting_link: Optional[str] = None
    notes: Optional[str] = None

    @field_validator("meeting_time")
    @classmethod
    def validate_time_format(cls, v):
        if v is not None and not re.match(r"^\d{1,2}:\d{2}$", v):
            raise ValueError("meeting_time must be HH:mm (24-hour, IST)")
        return v


class MeetingCallbackRequest(BaseModel):
    request_id: Optional[str] = None
    customer_id: Optional[str] = None
    user_id: str
    lead_name: str
    lead_email: str
    meeting_date: str
    meeting_link: Optional[str] = None


class GoogleMeetingResultRequest(BaseModel):
    meeting_id: str
    user_id: str
    meeting_link: str


class UpdateMeetingStatusRequest(BaseModel):
    lead_email: str
    meeting_date: str
    meeting_id: Optional[str] = None
    status: str  # "Scheduled", "Failed", "Cancelled", etc.


def serialize(row):
    return {
        "id": str(row.id),
        "user_id": str(row.user_id),
        "request_id": str(row.request_id) if row.request_id else None,
        "lead_name": row.lead_name,
        "lead_email": row.lead_email,
        "meeting_date": row.meeting_date.isoformat() if row.meeting_date else None,
        "meeting_link": row.meeting_link,
        "status": row.status,
        "source": row.source,
        "notes": row.notes,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("")
async def list_meetings(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(meetings).where(meetings.c.user_id == user["id"]).order_by(meetings.c.meeting_date.asc())
    )
    return [serialize(r) for r in result.fetchall()]


@router.post("/schedule")
async def schedule_meeting(body: ScheduleMeetingRequest, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """
    Schedule a meeting manually.

    If meeting_time is supplied alongside a date-only meeting_date, we combine them
    into a proper IST datetime and convert to UTC for storage.
    The manual form is dispatched to its separate n8n POST webhook. The signed
    book-slot GET endpoint remains reserved for booking-link validation.
    """
    if not is_webhook_configured("manual_meetings"):
        raise HTTPException(status_code=503, detail="Manual meeting scheduling is not configured")

    # Parse meeting_date — accept both ISO datetime and date-only
    raw_date = body.meeting_date.strip()

    if body.meeting_time and re.match(r"^\d{4}-\d{2}-\d{2}$", raw_date):
        # Combine date + time (IST) → UTC
        combined_str = f"{raw_date}T{body.meeting_time}:00{IST_OFFSET}"
        meeting_dt = parse_dt(combined_str)
    else:
        meeting_dt = parse_dt(raw_date)

    # Derive a stable ID from the authenticated owner and exact meeting request so
    # retries reuse both the DB row and the n8n Idempotency-Key.
    identity = json.dumps([
        str(user["id"]), body.lead_name.strip(), body.lead_email.strip().lower(),
        meeting_dt.isoformat(), body.duration or 30, body.title or "Discovery Call",
        body.meeting_link or "", body.notes or f"Meeting scheduled manually with {body.lead_name}",
    ], separators=(",", ":"), ensure_ascii=False)
    meeting_id = uuid.uuid5(uuid.NAMESPACE_URL, f"smady:manual-meeting:{identity}")
    row = (await db.execute(
        select(meetings).where(meetings.c.id == meeting_id, meetings.c.user_id == user["id"])
    )).first()

    if row and row.meeting_link and (row.status or "").lower() == "confirmed":
        return serialize(row)

    if not row:
        if await _has_conflict(db, user["id"], meeting_dt, body.duration or 30):
            raise HTTPException(status_code=409, detail="This time slot is already booked. Please choose a different time.")
        result = await db.execute(
            pg_insert(meetings).values(
                id=meeting_id,
                user_id=user["id"],
                lead_name=body.lead_name,
                lead_email=body.lead_email,
                meeting_date=meeting_dt,
                meeting_link=body.meeting_link,
                notes=body.notes or f"Meeting scheduled manually with {body.lead_name}",
                status="Pending Reply",
                source="manual",
            ).on_conflict_do_nothing(index_elements=[meetings.c.id]).returning(meetings)
        )
        row = result.first()
        if not row:
            row = (await db.execute(
                select(meetings).where(meetings.c.id == meeting_id, meetings.c.user_id == user["id"])
            )).first()
        if not row:
            raise HTTPException(status_code=409, detail="Could not create the manual meeting record")
        await db.commit()
    else:
        # Re-dispatch an existing incomplete row with the same IDs on retry.
        await db.execute(
            update(meetings)
            .where(meetings.c.id == meeting_id, meetings.c.user_id == user["id"])
            .values(status="Pending Reply")
        )
        await db.commit()

    n8n_payload = {
        "meeting_id": str(meeting_id),
        "user_id": str(user["id"]),
        "lead_name": body.lead_name,
        "lead_email": body.lead_email,
        "meeting_date": raw_date if re.match(r"^\d{4}-\d{2}-\d{2}$", raw_date) else meeting_dt.strftime("%Y-%m-%d"),
        "meeting_time": body.meeting_time or meeting_dt.astimezone(timezone.utc).strftime("%H:%M"),
        "duration": body.duration or 30,
        "title": body.title or "Discovery Call",
        "notes": body.notes or f"Meeting scheduled manually with {body.lead_name}",
    }
    webhook_accepted = await trigger_webhook("manual_meetings", n8n_payload)

    # A completed DB update is definitive even if the HTTP response was lost.
    # Conversely, a 2xx alone is only acceptance and must not imply completion.
    confirmed = (await db.execute(
        select(meetings).where(meetings.c.id == meeting_id, meetings.c.user_id == user["id"])
    )).first()
    if confirmed and confirmed.meeting_link and (confirmed.status or "").lower() == "confirmed":
        return serialize(confirmed)

    if not webhook_accepted:
        await db.execute(
            update(meetings)
            .where(meetings.c.id == meeting_id, meetings.c.user_id == user["id"])
            .values(status="Failed")
        )
        await db.commit()
        raise HTTPException(
            status_code=502,
            detail=f"n8n did not confirm Calendar creation and meeting database update (meeting_id: {meeting_id})",
        )

    raise HTTPException(
        status_code=502,
        detail=f"n8n accepted the request but has not confirmed Calendar creation and meeting database update (meeting_id: {meeting_id})",
    )


@router.post("/callback")
async def meeting_callback(body: MeetingCallbackRequest, x_callback_secret: Optional[str] = Header(None), db: AsyncSession = Depends(get_db)):
    verify_callback_secret(x_callback_secret)
    try:
        user_uuid = uuid.UUID(body.user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid user_id")
    user_check = await db.execute(select(users.c.id).where(users.c.id == user_uuid))
    if not user_check.first():
        raise HTTPException(status_code=404, detail="Unknown user_id — refusing to record meeting")

    result = await db.execute(
        insert(meetings).values(
            user_id=user_uuid,
            request_id=body.request_id,
            lead_name=body.lead_name,
            lead_email=body.lead_email,
            meeting_date=parse_dt(body.meeting_date),
            meeting_link=body.meeting_link,
            status="Auto-Booked",
            source="agent",
        ).returning(meetings)
    )
    row = result.first()
    await db.commit()
    return serialize(row)


@router.post("/google-event-callback")
async def google_event_callback(
    body: GoogleMeetingResultRequest,
    x_callback_secret: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
):
    """Save the Google Calendar/Meet link onto the app-created meeting, without inserting a duplicate."""
    verify_callback_secret(x_callback_secret)
    try:
        meeting_uuid = uuid.UUID(body.meeting_id)
        user_uuid = uuid.UUID(body.user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid meeting_id or user_id")

    result = await db.execute(
        update(meetings)
        .where(meetings.c.id == meeting_uuid, meetings.c.user_id == user_uuid)
        .values(meeting_link=body.meeting_link, status="Confirmed", updated_at=func.now())
        .returning(meetings)
    )
    row = result.first()
    if not row:
        raise HTTPException(status_code=404, detail="Meeting not found for this user")
    await db.commit()
    return serialize(row)


@router.put("/update-status")
async def update_meeting_status(
    body: UpdateMeetingStatusRequest,
    x_callback_secret: Optional[str] = Header(None),
    user: Optional[dict] = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Update one exact meeting, scoped to a user or authorized webhook caller."""
    if user is None:
        verify_callback_secret(x_callback_secret)

    if body.meeting_id:
        try:
            meeting_uuid = uuid.UUID(body.meeting_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid meeting_id")
        target = select(meetings).where(
            meetings.c.id == meeting_uuid,
            meetings.c.lead_email == body.lead_email,
            meetings.c.status != "Cancelled",
        )
    else:
        # Backward compatibility for existing n8n callers: match one meeting for
        # this email on this date. Refuse ambiguous matches instead of updating all.
        day_start = parse_dt(body.meeting_date) if "T" in body.meeting_date else parse_dt(f"{body.meeting_date}T00:00:00+00:00")
        day_start = day_start.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        target = select(meetings).where(
            meetings.c.lead_email == body.lead_email,
            meetings.c.meeting_date >= day_start,
            meetings.c.meeting_date < day_end,
            meetings.c.status != "Cancelled",
        )
    if user is not None:
        target = target.where(meetings.c.user_id == user["id"])
    matches = (await db.execute(target)).fetchall()
    if not matches:
        raise HTTPException(status_code=404, detail="Meeting not found")
    if len(matches) > 1:
        raise HTTPException(status_code=409, detail="Multiple meetings match; provide meeting_id")

    result = await db.execute(
        update(meetings)
        .where(
            meetings.c.id == matches[0].id,
            meetings.c.status != "Cancelled",
            *([meetings.c.user_id == user["id"]] if user is not None else []),
        )
        .values(status=body.status, updated_at=func.now())
        .returning(meetings)
    )
    row = result.first()
    await db.commit()
    
    if not row:
        raise HTTPException(status_code=404, detail="Meeting not found")
    
    logger.info("Meeting status updated to %s", body.status)
    return serialize(row)


@router.get("/{meeting_id}")
async def get_meeting(meeting_id: str, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    try:
        meeting_uuid = uuid.UUID(meeting_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Meeting not found")
    result = await db.execute(
        select(meetings).where(meetings.c.id == meeting_uuid, meetings.c.user_id == user["id"])
    )
    row = result.first()
    if not row:
        raise HTTPException(status_code=404, detail="Meeting not found")
    return serialize(row)
