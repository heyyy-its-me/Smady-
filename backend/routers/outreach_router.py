from fastapi import APIRouter, Depends, HTTPException, Header
from pydantic import BaseModel, EmailStr, Field
from typing import Optional, List
from sqlalchemy import select, insert, update, func, or_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from datetime import datetime, timezone, date, timedelta
import uuid
import logging
import os
import hashlib
import hmac

from database import get_db
from models import outreach_campaigns, outreach_emails, outreach_send_claims, outreach_suppressions, lead_results
from auth import get_current_user, enforce_rate_limit, rate_limit_key
from routers.billing_router import enforce_usage_limit
from webhooks import trigger_webhook, is_webhook_configured, verify_callback_secret
from routers.leads_router import _normalize_lead

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/outreach", tags=["outreach"])


async def _eligible_leads(db: AsyncSession, user_id: str, run_id: Optional[str] = None):
    """Recipients live in the real public.lead_results (not the legacy smady.leads table).
    Pass run_id to scope to one specific execution instead of all of the user's leads ever."""
    query = select(lead_results).where(lead_results.c.user_id == user_id)
    if run_id:
        query = query.where(lead_results.c.request_id == run_id)
    result = await db.execute(query)
    out = []
    for row in result.fetchall():
        for i, item in enumerate(row.leads or []):
            lead = _normalize_lead(item, row.request_id, i)
            if lead["status"] in ("New", "Verified", "Contacted") and lead["email"]:
                out.append(lead)
    return out


class CampaignCreateRequest(BaseModel):
    name: str
    subject: Optional[str] = None
    body: str
    companyName: Optional[str] = None
    productName: Optional[str] = None
    productDescription: Optional[str] = None
    recipientSource: str = "all"
    runId: Optional[str] = None
    selectedLeadIds: Optional[List[str]] = None
    recipientsOptedIn: bool = False


class EmailEvent(BaseModel):
    lead_id: Optional[str] = None
    email: str
    status: str


class CampaignCallbackRequest(BaseModel):
    request_id: str
    status: str
    emails: List[EmailEvent] = []


def serialize_campaign(row):
    return {
        "id": str(row.id),
        "requestId": f"#{str(row.request_id)[:8].upper()}",
        "name": row.name,
        "leadsCount": row.leads_count,
        "status": row.status,
        "sentDate": row.sent_date.isoformat() if row.sent_date else "",
        "subject": row.subject,
        "body": row.body,
    }


@router.get("/campaigns")
async def list_campaigns(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(outreach_campaigns).where(outreach_campaigns.c.user_id == user["id"]).order_by(outreach_campaigns.c.created_at.desc())
    )
    return [serialize_campaign(r) for r in result.fetchall()]


@router.post("/campaigns")
async def create_campaign(body: CampaignCreateRequest, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not body.recipientsOptedIn:
        raise HTTPException(
            status_code=400,
            detail="Confirm that every recipient opted in before sending an email campaign",
        )
    await enforce_rate_limit(db, rate_limit_key("outreach-campaign", str(user["id"])), 20, 3600)
    eligible = await _eligible_leads(db, user["id"], run_id=body.runId if body.recipientSource == "run" else None)
    
    # If recipientSource is "selected", filter to only the selected lead IDs
    if body.recipientSource == "selected" and body.selectedLeadIds:
        selected_ids_set = set(body.selectedLeadIds)
        eligible = [lead for lead in eligible if lead.get("id") in selected_ids_set]
    
    leads_count = len(eligible)
    await enforce_usage_limit(db, user["id"], "emails", leads_count)

    subject = (body.subject or body.name).strip()
    request_id = uuid.uuid4()
    configured = is_webhook_configured("outreach")
    status = "Queued" if configured else "Failed"
    result = await db.execute(
        insert(outreach_campaigns).values(
            user_id=user["id"], customer_id=user["customer_id"], request_id=request_id, name=body.name, leads_count=leads_count,
            status=status, subject=subject, body=body.body,
            recipients_opted_in=True,
            recipients_opted_in_at=datetime.now(timezone.utc),
            sent_date=date.today() if configured else None,
        ).returning(outreach_campaigns)
    )
    row = result.first()
    await db.commit()

    if configured:
        # Send full normalized lead objects with all enrichment fields (Lead Score, ICP Match, etc.)
        # N8N outreach workflow uses these fields to compose personalized emails
        recipient_leads = eligible  # l already has 30+ fields from _normalize_lead()
        public_url = os.environ.get("PUBLIC_BACKEND_URL", "").strip()
        webhook_ok = await trigger_webhook("outreach", {
            "campaign_id": str(row.id),  # Include campaign_id for email logging
            "request_id": str(request_id), "user_id": user["id"],
            "recipients_opted_in": True,
            "subject": subject, "body": body.body,
            "callback_url": f"{public_url}/api/outreach/callback" if public_url else None,
            "company_name": body.companyName or "Smady",           # Use form value or default
            "product_name": body.productName or "Smady Outreach",  # Use form value or default
            "product_description": body.productDescription or "",  # Product description for personalization
            "leads": recipient_leads,
        })
        if not webhook_ok:
            await db.execute(update(outreach_campaigns).where(outreach_campaigns.c.request_id == request_id).values(status="Failed"))
            await db.commit()
            row = (await db.execute(select(outreach_campaigns).where(outreach_campaigns.c.request_id == request_id))).first()
    return serialize_campaign(row)


@router.post("/callback")
async def outreach_callback(body: CampaignCallbackRequest, x_callback_secret: Optional[str] = Header(None), db: AsyncSession = Depends(get_db)):
    verify_callback_secret(x_callback_secret)
    result = await db.execute(select(outreach_campaigns).where(outreach_campaigns.c.request_id == body.request_id))
    campaign_row = result.first()
    if not campaign_row:
        raise HTTPException(status_code=404, detail="Campaign not found")

    now = datetime.now(timezone.utc)
    for item in body.emails:
        ts_field = {"sent": "sent_at", "opened": "opened_at", "replied": "replied_at", "bounced": "bounced_at"}.get(item.status)
        values = {"campaign_id": campaign_row.id, "lead_id": item.lead_id, "email": item.email, "status": item.status}
        if ts_field:
            values[ts_field] = now
        await db.execute(insert(outreach_emails).values(**values))

    update_values = {"status": body.status}
    if body.status == "Sent":
        update_values["sent_date"] = date.today()
    await db.execute(update(outreach_campaigns).where(outreach_campaigns.c.request_id == body.request_id).values(**update_values))
    await db.commit()
    return {"message": f"{len(body.emails)} email events recorded"}


@router.get("/stats")
async def outreach_stats(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """
    Return outreach statistics: campaigns run, emails sent, and time-series data
    """
    campaign_ids_result = await db.execute(select(outreach_campaigns.c.id).where(outreach_campaigns.c.user_id == user["id"]))
    campaign_ids = [r.id for r in campaign_ids_result.fetchall()]
    
    # Count campaigns
    campaigns_count = len(campaign_ids)
    
    if not campaign_ids:
        return {
            "campaignsRan": {"value": 0, "sparkline": [0] * 7},
            "emailsSent": {"value": 0, "sparkline": [0] * 7},
            "emailsOverTime": [],
            "campaignPerformance": []
        }

    # Count total emails sent
    sent_result = await db.execute(
        select(func.count()).select_from(outreach_emails).where(
            outreach_emails.c.campaign_id.in_(campaign_ids), 
            outreach_emails.c.status == "sent"
        )
    )
    total_emails_sent = sent_result.scalar() or 0

    # Get daily email count for last 7 days (sparkline)
    daily_result = await db.execute(
        select(func.date(outreach_emails.c.created_at).label("d"), func.count().label("c"))
        .where(outreach_emails.c.campaign_id.in_(campaign_ids), outreach_emails.c.status == "sent")
        .group_by(func.date(outreach_emails.c.created_at))
    )
    daily_map = {str(r.d): r.c for r in daily_result.fetchall()}
    days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    today = date.today()
    weekly = []
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        weekly.append({"label": days[d.weekday()], "value": daily_map.get(str(d), 0)})

    # Get emails sent over time (last 30 days) for line graph
    thirty_days_ago = today - timedelta(days=30)
    emails_over_time_result = await db.execute(
        select(func.date(outreach_emails.c.created_at).label("d"), func.count().label("c"))
        .where(
            outreach_emails.c.campaign_id.in_(campaign_ids),
            outreach_emails.c.status == "sent",
            func.date(outreach_emails.c.created_at) >= thirty_days_ago
        )
        .group_by(func.date(outreach_emails.c.created_at))
        .order_by("d")
    )
    emails_over_time = [
        {"date": str(r.d), "emails": r.c}
        for r in emails_over_time_result.fetchall()
    ]

    # Get campaign performance (emails per campaign)
    # Filter sent emails in the join condition to avoid WHERE clause converting OUTERJOIN to INNER JOIN
    campaign_perf_result = await db.execute(
        select(outreach_campaigns.c.name, func.count(outreach_emails.c.id).label("count"))
        .select_from(outreach_campaigns)
        .outerjoin(
            outreach_emails,
            (outreach_campaigns.c.id == outreach_emails.c.campaign_id) & 
            (outreach_emails.c.status == "sent")
        )
        .where(outreach_campaigns.c.user_id == user["id"])
        .group_by(outreach_campaigns.c.id, outreach_campaigns.c.name)
        .order_by(func.count(outreach_emails.c.id).desc())
    )
    campaign_performance = [
        {"name": r.name or "Untitled", "emails": r.count or 0}
        for r in campaign_perf_result.fetchall()
    ]

    return {
        "campaignsRan": {"value": campaigns_count, "sparkline": [w["value"] for w in weekly]},
        "emailsSent": {"value": total_emails_sent, "sparkline": [w["value"] for w in weekly]},
        "emailsOverTime": emails_over_time,
        "campaignPerformance": campaign_performance
    }


@router.post("/log-emails")
async def log_emails_sent(
    body: dict,
    x_callback_secret: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
):
    """
    Log emails sent from n8n to outreach_emails table.
    This endpoint allows n8n to record emails sent directly (not via campaigns).
    
    POST body (OPTION 1 - with campaign_id):
    {
      "campaign_id": "uuid",
      "emails": [
        {"email": "test@example.com", "lead_id": "123", "status": "sent"},
        ...
      ]
    }
    
    POST body (OPTION 2 - each email has campaign_id):
    {
      "emails": [
        {"email": "test@example.com", "lead_id": "123", "campaign_id": "uuid", "status": "sent"},
        ...
      ]
    }
    
    POST body (OPTION 3 - batch without campaign, just log):
    {
      "emails": [
        {"email": "test@example.com", "lead_id": "123", "status": "sent"},
        ...
      ]
    }
    """
    # This is a machine-to-machine write endpoint. Reject before parsing or writing
    # any email data unless the trusted n8n callback secret is valid.
    verify_callback_secret(x_callback_secret)
    
    # Validate body structure
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Request body must be JSON object")
    
    emails = body.get("emails", [])
    campaign_id = body.get("campaign_id")
    
    if not emails or not isinstance(emails, list):
        raise HTTPException(status_code=400, detail="'emails' must be a list of email objects")
    
    if len(emails) == 0:
        return {"logged": 0, "total": 0, "message": "No emails to log"}
    
    logged_count = 0
    errors = []
    
    for idx, email_data in enumerate(emails):
        try:
            if not isinstance(email_data, dict):
                errors.append(f"Item {idx}: not a dict")
                continue
            
            # Get campaign_id from email or parent level
            email_campaign_id = email_data.get("campaign_id") or campaign_id
            email_addr = email_data.get("email", "").strip()
            lead_id = email_data.get("lead_id", "").strip()
            status = email_data.get("status", "sent").strip().lower()
            
            if not email_addr:
                errors.append(f"Item {idx}: missing 'email' field")
                continue
            
            # Build email record - campaign_id CAN be None (it's nullable in DB)
            email_obj = {
                "id": uuid.uuid4(),
                "campaign_id": email_campaign_id,  # Can be None - that's OK
                "lead_id": lead_id if lead_id else None,
                "email": email_addr,
                "status": status,
                "created_at": datetime.now(timezone.utc),
            }
            
            # Set appropriate timestamp based on status
            if status == "sent":
                email_obj["sent_at"] = datetime.now(timezone.utc)
            elif status == "opened":
                email_obj["opened_at"] = datetime.now(timezone.utc)
            elif status == "replied":
                email_obj["replied_at"] = datetime.now(timezone.utc)
            elif status == "bounced":
                email_obj["bounced_at"] = datetime.now(timezone.utc)
            
            await db.execute(insert(outreach_emails).values(**email_obj))
            logged_count += 1
        except Exception as e:
            logger.error("Failed to persist outreach event at item index %s", idx)
            errors.append(f"Item {idx}: persistence failed")
    
    # Commit all changes at once
    try:
        await db.commit()
    except Exception as e:
        logger.error("Outreach event batch commit failed")
        await db.rollback()
        raise HTTPException(status_code=500, detail="Unable to persist outreach events")
    
    response = {
        "logged": logged_count,
        "total": len(emails),
        "message": f"Logged {logged_count}/{len(emails)} emails"
    }
    
    if errors:
        response["errors"] = errors
    
    return response


class SendClaimRequest(BaseModel):
    campaign_id: str
    user_id: str
    lead_id: str = Field(min_length=1, max_length=200)
    recipient_email: EmailStr


class SendResultRequest(SendClaimRequest):
    status: str
    gmail_message_id: Optional[str] = None
    error_code: Optional[str] = None


class UnsubscribeRequest(BaseModel):
    user_id: str
    email: EmailStr
    token: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


def _unsubscribe_signature(user_id: str, normalized_email: str, secret: str) -> str:
    message = f"{user_id}:{normalized_email}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


@router.post("/unsubscribe")
async def unsubscribe_recipient(body: UnsubscribeRequest, db: AsyncSession = Depends(get_db)):
    """Persist a signed, user-scoped unsubscribe without storing the raw address."""
    secret = os.environ.get("SMADY_UNSUBSCRIBE_SECRET", "").strip()
    if len(secret) < 32:
        raise HTTPException(status_code=503, detail="Unsubscribe processing is not configured")
    try:
        user_uuid = uuid.UUID(body.user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid unsubscribe link")
    normalized_email = str(body.email).strip().lower()
    expected = _unsubscribe_signature(str(user_uuid), normalized_email, secret)
    if not hmac.compare_digest(body.token, expected):
        raise HTTPException(status_code=400, detail="Invalid unsubscribe link")
    email_hash = hashlib.sha256(normalized_email.encode("utf-8")).hexdigest()
    stmt = pg_insert(outreach_suppressions).values(
        user_id=user_uuid, email_hash=email_hash,
    ).on_conflict_do_nothing(index_elements=[outreach_suppressions.c.user_id, outreach_suppressions.c.email_hash])
    await db.execute(stmt)
    await db.commit()
    return {"unsubscribed": True}


@router.post("/send-claim")
async def claim_campaign_email_send(body: SendClaimRequest, x_callback_secret: Optional[str] = Header(None), db: AsyncSession = Depends(get_db)):
    verify_callback_secret(x_callback_secret)
    try:
        campaign_uuid, user_uuid = uuid.UUID(body.campaign_id), uuid.UUID(body.user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid campaign or user id")
    lead_id = body.lead_id.strip()
    if not lead_id:
        raise HTTPException(status_code=400, detail="lead_id is required")
    campaign = await db.execute(select(outreach_campaigns).where(
        outreach_campaigns.c.id == campaign_uuid, outreach_campaigns.c.user_id == user_uuid
    ))
    campaign_row = campaign.first()
    if not campaign_row:
        raise HTTPException(status_code=404, detail="Campaign not found for user")
    if not getattr(campaign_row, "recipients_opted_in", False) or not getattr(campaign_row, "recipients_opted_in_at", None):
        logger.warning("Outreach send claim denied because recipient consent attestation is absent")
        return {"claimed": False, "status": "consent_attestation_required"}

    recipient_email = str(body.recipient_email).strip().lower()
    email_hash = hashlib.sha256(recipient_email.encode("utf-8")).hexdigest()
    suppressed = await db.execute(select(outreach_suppressions.c.id).where(
        outreach_suppressions.c.user_id == user_uuid,
        outreach_suppressions.c.email_hash == email_hash,
    ).limit(1))
    if suppressed.first():
        logger.info("Outreach send claim skipped for a suppressed recipient")
        return {"claimed": False, "status": "recipient_unsubscribed"}

    # Existing tracking rows are the historical source of truth. sent_at is
    # reliable for older rows; opened/replied also prove delivery if sent_at was absent.
    historical = await db.execute(select(outreach_emails.c.id).where(
        outreach_emails.c.campaign_id == campaign_uuid,
        outreach_emails.c.lead_id == lead_id,
        or_(outreach_emails.c.sent_at.is_not(None), func.lower(outreach_emails.c.status).in_({"sent", "opened", "replied"})),
    ).limit(1))
    if historical.first():
        logger.info("Historical successful outreach send found; replay skipped")
        return {"claimed": False, "status": "historical_send_exists"}
    campaign_status = str(campaign_row.status or "").strip().lower()
    if campaign_status not in {"queued", "draft", "failed", ""}:
        logger.warning("Campaign has prior activity but no matching historical lead record; replay blocked")
        return {"claimed": False, "status": "historical_state_unverifiable"}

    stmt = pg_insert(outreach_send_claims).values(
        campaign_id=campaign_uuid, user_id=user_uuid, lead_id=lead_id,
        recipient_email=recipient_email, status="sending", attempt_count=1,
    ).on_conflict_do_nothing(index_elements=[outreach_send_claims.c.campaign_id, outreach_send_claims.c.lead_id]).returning(outreach_send_claims.c.id)
    inserted = await db.execute(stmt)
    claim_id = inserted.scalar_one_or_none()
    if claim_id:
        await db.commit()
        return {"claimed": True, "status": "sending", "attempt_count": 1}
    retry = await db.execute(update(outreach_send_claims).where(
        outreach_send_claims.c.campaign_id == campaign_uuid,
        outreach_send_claims.c.lead_id == lead_id,
        outreach_send_claims.c.recipient_email == recipient_email,
        outreach_send_claims.c.status == "retryable_failure",
        outreach_send_claims.c.attempt_count < 3,
    ).values(status="sending", attempt_count=outreach_send_claims.c.attempt_count + 1, last_error_code=None).returning(outreach_send_claims.c.attempt_count))
    attempt = retry.scalar_one_or_none()
    await db.commit()
    if attempt:
        return {"claimed": True, "status": "sending", "attempt_count": attempt}
    return {"claimed": False, "status": "already_claimed_or_sent"}


@router.post("/send-result")
async def record_campaign_email_send_result(body: SendResultRequest, x_callback_secret: Optional[str] = Header(None), db: AsyncSession = Depends(get_db)):
    verify_callback_secret(x_callback_secret)
    try:
        campaign_uuid, user_uuid = uuid.UUID(body.campaign_id), uuid.UUID(body.user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid campaign or user id")
    if body.status not in {"sent", "retryable_failure", "failed", "unknown"}:
        raise HTTPException(status_code=400, detail="Unsupported send result status")
    if body.status == "sent" and not body.gmail_message_id:
        raise HTTPException(status_code=400, detail="gmail_message_id is required for a sent result")
    if body.status == "retryable_failure" and body.error_code != "429":
        raise HTTPException(status_code=400, detail="Only a confirmed Gmail 429 can be retried")
    result = await db.execute(select(outreach_send_claims).where(
        outreach_send_claims.c.campaign_id == campaign_uuid,
        outreach_send_claims.c.user_id == user_uuid,
        outreach_send_claims.c.lead_id == body.lead_id.strip(),
    ).with_for_update())
    claim = result.first()
    if not claim:
        raise HTTPException(status_code=404, detail="Send claim not found")
    if claim.recipient_email.lower() != str(body.recipient_email).lower():
        raise HTTPException(status_code=409, detail="Recipient does not match the send claim")
    if claim.status == "sent" and body.status == "sent" and claim.gmail_message_id == body.gmail_message_id:
        return {"recorded": True, "status": "sent", "duplicate": True}
    if claim.status == body.status and claim.last_error_code == body.error_code:
        return {"recorded": True, "status": claim.status, "duplicate": True}
    if claim.status != "sending":
        raise HTTPException(status_code=409, detail="Send claim is not in progress")
    if body.status == "sent":
        await db.execute(insert(outreach_emails).values(
            campaign_id=campaign_uuid,
            lead_id=body.lead_id.strip(),
            email=str(body.recipient_email).lower(),
            status="sent",
            sent_at=datetime.now(timezone.utc),
        ))
    await db.execute(update(outreach_send_claims).where(outreach_send_claims.c.id == claim.id).values(
        status=body.status,
        gmail_message_id=body.gmail_message_id if body.status == "sent" else None,
        last_error_code=body.error_code,
    ))
    await db.commit()
    return {"recorded": True, "status": body.status, "duplicate": False}
