"""
Proposals router — Phase 1 of SMADY master build.

Two data sources:
  1. public.proposal_review_log  — n8n Proposal Agent writes here when guardrail/AI review
     flags a proposal for human approval.  INTEGER serial id, meeting_id = Fireflies transcript id.
  2. public.proposal_results     — app-generated proposals (legacy flow, kept for compatibility).

Approve flow: GET  /webhook/proposal-approve?meeting_id={id}  on n8n (the same URL as the
              email button — reuses proven email send logic).
Reject  flow: POST /form/proposal-feedback  with fields {"Meeting ID": id, "Feedback": text}
              — matches the n8n form that already validates min-10-char feedback.

Ownership gap: n8n does NOT populate user_id/customer_id in proposal_review_log.
We scope by matching lead_email against the authenticated user's lead_results rows.
"""

from fastapi import APIRouter, Depends, HTTPException, Header, Query
from pydantic import BaseModel, field_validator
from typing import Optional, List, Dict, Any
from sqlalchemy import select, insert, update, text, and_, or_, func
from sqlalchemy.ext.asyncio import AsyncSession
import uuid
import os
import httpx
import logging
from datetime import datetime

from database import get_db
from models import public_proposal_review_log, proposal_results, pricing_packages, lead_results, users, meetings
from auth import get_current_user, enforce_rate_limit, rate_limit_key
from webhooks import trigger_webhook, is_webhook_configured, verify_callback_secret

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/proposals", tags=["proposals"])


# ── Pydantic models for webhook ──────────────────────────────────────────────

class ProposalWebhookRequest(BaseModel):
    """Payload from N8N Proposal workflow → backend webhook."""
    request_id: Optional[str] = None
    user_id: Optional[str] = None
    customer_id: Optional[str] = None
    meeting_id: Optional[str] = None  # Meeting-linked flow, or legacy review key
    lead_email: str  # Required: for verification
    lead_name: Optional[str] = None
    company: Optional[str] = None
    proposal_json: Optional[Dict[str, Any]] = None
    guardrail_errors: Optional[List[str]] = None
    final_status: str = "Needs Review"  # Default status
    context_json: Optional[Dict[str, Any]] = None


# ── helpers ──────────────────────────────────────────────────────────────────

def _safe_list(val) -> list:
    """Normalise guardrail_errors / reviewer_issues regardless of storage format."""
    if val is None:
        return []
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        import json
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []
    return []


def _serialize_review_log(row) -> dict:
    """Serialise a row from public.proposal_review_log."""
    pj = row.proposal_json or {}
    
    # Handle case where proposal_json was stored as a string (n8n double-encoding bug)
    if isinstance(pj, str):
        try:
            import json
            pj = json.loads(pj)
        except:
            pj = {}
    
    return {
        "id": row.id,  # INTEGER
        "meeting_id": row.meeting_id,
        "lead_email": row.lead_email,
        "final_status": row.final_status,
        "guardrail_errors": _safe_list(row.guardrail_errors),
        "reviewer_approved": row.reviewer_approved,
        "reviewer_issues": _safe_list(row.reviewer_issues),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        # proposal fields extracted from proposal_json
        "package_selected": pj.get("package_selected") if isinstance(pj, dict) else None,
        "quoted_price": pj.get("quoted_price") if isinstance(pj, dict) else None,
        "valid_until": pj.get("valid_until") if isinstance(pj, dict) else None,
        "subject": pj.get("subject") if isinstance(pj, dict) else None,
        "body_html": pj.get("body_html") if isinstance(pj, dict) else None,
        "lead_name": pj.get("lead_name") if isinstance(pj, dict) else None,
        "context_json": row.context_json,
        # revision indicator: final_status was already 'sent_after_revision' in a previous row for same meeting_id
        "is_revision": False,  # populated by list endpoint
    }


def _serialize_proposal_result(row) -> dict:
    """Serialise a row from public.proposal_results (legacy app flow)."""
    return {
        "id": str(row.id),
        "user_id": str(row.user_id),
        "request_id": str(row.request_id) if row.request_id else None,
        "lead_name": row.lead_name,
        "lead_email": row.lead_email,
        "proposal_json": row.proposal_json,
        "guardrail_errors": _safe_list(row.guardrail_errors),
        "reviewer_approved": row.reviewer_approved,
        "final_status": row.final_status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "reviewer_issues": [],
        "context_json": None,
        "meeting_id": None,
        "is_revision": False,
    }


async def _get_user_lead_emails(db: AsyncSession, user_id: str) -> set:
    """
    Return lead emails uniquely owned by this user (via public.lead_results).
    Legacy n8n review rows have no user_id, so an email is a safe ownership key
    only when it maps to exactly one application user.
    """
    result = await db.execute(text("""
        SELECT DISTINCT
            lead_run.user_id,
            lower(btrim(coalesce(
                NULLIF(btrim(lead_item->>'Email'), ''),
                NULLIF(btrim(lead_item->>'email'), ''),
                NULLIF(btrim(lead_item->>'email_address'), ''),
                ''
            ))) AS email
        FROM public.lead_results AS lead_run
        CROSS JOIN LATERAL jsonb_array_elements(
            CASE
                WHEN jsonb_typeof(lead_run.leads) = 'array' THEN lead_run.leads
                ELSE '[]'::jsonb
            END
        ) AS expanded(lead_item)
        WHERE lead_run.user_id IS NOT NULL
          AND lower(btrim(coalesce(
              NULLIF(btrim(lead_item->>'Email'), ''),
              NULLIF(btrim(lead_item->>'email'), ''),
              NULLIF(btrim(lead_item->>'email_address'), ''),
              ''
          ))) <> ''
    """))
    owners_by_email: dict[str, set[str]] = {}
    for row in result.fetchall():
        email = str(row.email).strip().lower()
        owners_by_email.setdefault(email, set()).add(str(row.user_id))
    return {
        email
        for email, owners in owners_by_email.items()
        if owners == {str(user_id)}
    }


def _review_log_scope(user_id: str, user_emails: set):
    """Scope legacy n8n rows by owner, allowing email mapping only if unowned."""
    owner = public_proposal_review_log.c.user_id
    email = func.lower(public_proposal_review_log.c.lead_email)
    return or_(
        owner == user_id,
        and_(owner.is_(None), email.in_(sorted(user_emails))),
    )


async def _resolve_review_owner(db: AsyncSession, meeting_id: str, lead_email: str):
    """Resolve n8n proposal ownership from an application meeting or owned lead."""
    owner_id = None
    try:
        meeting_uuid = uuid.UUID(meeting_id)
    except (ValueError, TypeError):
        meeting_uuid = None
    if meeting_uuid:
        result = await db.execute(select(meetings).where(meetings.c.id == meeting_uuid))
        meeting_row = result.first()
        if not meeting_row:
            raise HTTPException(status_code=404, detail="Meeting not found")
        if (meeting_row.lead_email or "").strip().lower() != lead_email.strip().lower():
            raise HTTPException(status_code=403, detail="Proposal lead does not match the meeting")
        owner_id = meeting_row.user_id
    else:
        result = await db.execute(
            select(lead_results.c.user_id, lead_results.c.leads).where(lead_results.c.user_id.is_not(None))
        )
        owners = set()
        wanted = lead_email.strip().lower()
        for lead_run in result.fetchall():
            for lead in lead_run.leads or []:
                if isinstance(lead, dict):
                    email = lead.get("Email") or lead.get("email") or lead.get("email_address")
                    if email and str(email).strip().lower() == wanted:
                        owners.add(str(lead_run.user_id))
        if len(owners) != 1:
            raise HTTPException(status_code=404, detail="Proposal lead has no unique application owner")
        owner_id = next(iter(owners))

    owner_result = await db.execute(select(users).where(users.c.id == owner_id))
    owner = owner_result.first()
    if not owner:
        raise HTTPException(status_code=404, detail="Proposal owner not found")
    return owner


async def _resolve_manual_proposal_owner(db: AsyncSession, request_id: str, user_id: str, lead_email: str):
    """Resolve a manual proposal to the authenticated app proposal request, without a meeting."""
    try:
        request_uuid = uuid.UUID(request_id)
        owner_uuid = uuid.UUID(user_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid proposal request or user id")

    request_result = await db.execute(
        select(proposal_results).where(
            proposal_results.c.request_id == request_uuid,
            proposal_results.c.user_id == owner_uuid,
        )
    )
    request_row = request_result.first()
    if not request_row:
        raise HTTPException(status_code=404, detail="Proposal request not found")
    if (request_row.lead_email or "").strip().lower() != lead_email.strip().lower():
        raise HTTPException(status_code=403, detail="Proposal lead does not match the request")

    owner_result = await db.execute(select(users).where(users.c.id == owner_uuid))
    owner = owner_result.first()
    if not owner:
        raise HTTPException(status_code=404, detail="Proposal owner not found")
    return owner


# ── GET /api/proposals/packages ───────────────────────────────────────────────

def _serialize_package(r) -> dict:
    return {
        "id": r.id,
        "user_id": str(r.user_id) if r.user_id else None,
        "package_name": r.package_name,
        "floor_price": float(r.floor_price),
        "ceiling_price": float(r.ceiling_price),
        "includes": r.includes,
        "valid_days": r.valid_days,
        "active": r.active,
        "is_own": r.user_id is not None,
    }


class PricingPackageCreate(BaseModel):
    package_name: str
    floor_price: float
    ceiling_price: float
    includes: Optional[str] = None
    valid_days: int = 30
    active: bool = True

    @field_validator("ceiling_price")
    @classmethod
    def _ceiling_gte_floor(cls, v, info):
        floor = info.data.get("floor_price")
        if floor is not None and v < floor:
            raise ValueError("ceiling_price must be >= floor_price")
        return v


class PricingPackageUpdate(BaseModel):
    package_name: Optional[str] = None
    floor_price: Optional[float] = None
    ceiling_price: Optional[float] = None
    includes: Optional[str] = None
    valid_days: Optional[int] = None
    active: Optional[bool] = None


@router.get("/packages")
async def list_packages(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Return this user's own pricing plans plus any global (user_id IS NULL) fallback plans."""
    result = await db.execute(
        select(pricing_packages)
        .where(
            pricing_packages.c.active == True,
            (pricing_packages.c.user_id == user["id"]) | (pricing_packages.c.user_id.is_(None)),
        )
        .order_by(pricing_packages.c.user_id.desc().nullslast(), pricing_packages.c.floor_price)
    )
    return [_serialize_package(r) for r in result.fetchall()]


@router.post("/packages", status_code=201)
async def create_package(body: PricingPackageCreate, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Create a pricing plan owned by the current user."""
    result = await db.execute(
        insert(pricing_packages).values(
            user_id=user["id"],
            package_name=body.package_name,
            floor_price=body.floor_price,
            ceiling_price=body.ceiling_price,
            includes=body.includes,
            valid_days=body.valid_days,
            active=body.active,
            updated_at=datetime.now(),
        ).returning(pricing_packages)
    )
    row = result.first()
    await db.commit()
    return _serialize_package(row)


@router.put("/packages/{package_id}")
async def update_package(package_id: int, body: PricingPackageUpdate, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Update a pricing plan. Only the owning user may edit it; global (user_id NULL) plans are read-only."""
    existing = await db.execute(select(pricing_packages).where(pricing_packages.c.id == package_id))
    row = existing.first()
    if not row:
        raise HTTPException(status_code=404, detail="Pricing plan not found")
    if row.user_id is None or str(row.user_id) != str(user["id"]):
        raise HTTPException(status_code=403, detail="You can only edit your own pricing plans")

    updates = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if updates:
        updates["updated_at"] = datetime.now()
        result = await db.execute(
            update(pricing_packages).where(pricing_packages.c.id == package_id).values(**updates).returning(pricing_packages)
        )
        row = result.first()
        await db.commit()
    return _serialize_package(row)


@router.delete("/packages/{package_id}", status_code=204)
async def delete_package(package_id: int, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Delete a pricing plan owned by the current user."""
    existing = await db.execute(select(pricing_packages).where(pricing_packages.c.id == package_id))
    row = existing.first()
    if not row:
        raise HTTPException(status_code=404, detail="Pricing plan not found")
    if row.user_id is None or str(row.user_id) != str(user["id"]):
        raise HTTPException(status_code=403, detail="You can only delete your own pricing plans")

    await db.execute(pricing_packages.delete().where(pricing_packages.c.id == package_id))
    await db.commit()
    return None


# ── POST /api/proposals/webhook ───────────────────────────────────────────────

@router.post("/webhook")
async def proposal_callback(
    body: ProposalWebhookRequest,
    x_callback_secret: str = Header(None),
    db: AsyncSession = Depends(get_db),
):
    """
    Receive proposal callback from N8N Proposal workflow.
    """
    verify_callback_secret(x_callback_secret)
    if not body.lead_email:
        raise HTTPException(status_code=400, detail="lead_email is required")
    if body.request_id:
        if not body.user_id:
            raise HTTPException(status_code=400, detail="user_id is required for a manual proposal")
        owner = await _resolve_manual_proposal_owner(db, body.request_id, body.user_id, body.lead_email)
        # The workflow uses this value to correlate approval, rejection and regeneration
        # nodes. It is a review key, not a meetings.id, for manual proposals.
        review_key = str(uuid.UUID(body.request_id))
    else:
        if not body.meeting_id:
            raise HTTPException(status_code=400, detail="meeting_id is required")
        owner = await _resolve_review_owner(db, body.meeting_id, body.lead_email)
        review_key = body.meeting_id
    owner_id = owner.id
    customer_id = owner.customer_id
    logger.info("Proposal callback received for an owned meeting/lead; status=%s", body.final_status)
    
    # AUTO-FIX: If proposal_json came as a string, parse it to dict
    if isinstance(body.proposal_json, str):
        try:
            import json
            body.proposal_json = json.loads(body.proposal_json)
            logger.info("Parsed proposal_json from string to dict")
        except json.JSONDecodeError as e:
            logger.error("Failed to parse proposal_json string: %s", e)
            body.proposal_json = {}
    
    # Ensure proposal_json is always a dict
    if not isinstance(body.proposal_json, dict):
        body.proposal_json = {}
    
    # AUTO-FIX: If proposal_json is missing lead_name, add it from top-level field
    if body.lead_name and "lead_name" not in body.proposal_json:
        body.proposal_json["lead_name"] = body.lead_name
        logger.info("Added proposal lead name from the callback field")
    
    try:
        # Check if proposal already exists for this meeting_id
        existing = await db.execute(
            select(public_proposal_review_log).where(
                public_proposal_review_log.c.meeting_id == review_key
            )
        )
        existing_row = existing.first()
        
        if existing_row:
            if existing_row.user_id and str(existing_row.user_id) != str(owner_id):
                raise HTTPException(status_code=409, detail="Meeting is already associated with another user")
            # UPDATE: Keep the ID, update content and status
            stmt = update(public_proposal_review_log).where(
                public_proposal_review_log.c.id == existing_row.id
            ).values(
                user_id=owner_id,
                customer_id=customer_id,
                lead_email=body.lead_email,
                proposal_json=body.proposal_json,
                guardrail_errors=body.guardrail_errors or [],
                final_status=body.final_status,
                context_json=body.context_json,
            ).returning(public_proposal_review_log.c.id)
            
            result = await db.execute(stmt)
            proposal_id = result.scalar()
            await db.commit()
            logger.info("Updated proposal_review_log id=%s", proposal_id)
        else:
            # INSERT: Create new row
            stmt = insert(public_proposal_review_log).values(
                meeting_id=review_key,
                user_id=owner_id,
                customer_id=customer_id,
                lead_email=body.lead_email,
                proposal_json=body.proposal_json,
                guardrail_errors=body.guardrail_errors or [],
                final_status=body.final_status,
                context_json=body.context_json,
                created_at=datetime.utcnow(),
            ).returning(public_proposal_review_log.c.id)
            
            result = await db.execute(stmt)
            proposal_id = result.scalar()
            await db.commit()
            logger.info("Created proposal_review_log id=%s", proposal_id)
        
        return {
            "message": "Proposal stored successfully",
            "proposal_id": proposal_id,
            "user_id": str(owner_id),
            "meeting_id": review_key,
            "final_status": body.final_status,
            "stored_at": datetime.utcnow().isoformat(),
        }
    
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        logger.error("Failed to persist proposal callback")
        await db.rollback()
        raise HTTPException(status_code=500, detail="Failed to store proposal")


# ── GET /api/proposals ────────────────────────────────────────────────────────

@router.get("")
async def list_proposals(
    status: Optional[str] = Query(None, description="Filter by final_status"),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns proposals from public.proposal_review_log (n8n-generated) PLUS
    public.proposal_results (app-generated), most recent first.

    Legacy review rows are scoped by user_id, or by an owned lead email only if
    the row has no user_id. An empty lead mapping returns no unowned rows.
    """
    uid = user["id"]

    # --- n8n review log -------------------------------------------------------
    user_emails = await _get_user_lead_emails(db, uid)

    scope = _review_log_scope(uid, user_emails)
    q = select(public_proposal_review_log).where(scope).order_by(public_proposal_review_log.c.id.desc())
    if status:
        q = q.where(public_proposal_review_log.c.final_status == status)
    result = await db.execute(q)
    n8n_rows = result.fetchall()

    # Detect which meeting_ids already have a 'sent_after_revision' entry
    revision_meeting_ids = {r.meeting_id for r in n8n_rows if r.final_status == "sent_after_revision"}

    review_rows = []
    for r in n8n_rows:
        row_email = (r.lead_email or "").lower()
        row_user_id = str(r.user_id) if r.user_id else None
        # Show row if:
        # 1. User has no leads yet (first-time user), OR
        # 2. Lead email matches user's imported leads, OR
        # 3. user_id matches (manual proposals not in lead_results)
        if row_user_id == str(uid) or (row_user_id is None and row_email in user_emails):
            d = _serialize_review_log(r)
            # Mark second-cycle reviews
            if r.meeting_id and r.meeting_id in revision_meeting_ids and r.final_status in ("needs_review", "Needs Review"):
                d["is_revision"] = True
            review_rows.append(d)

    # --- app proposal_results -------------------------------------------------
    q2 = select(proposal_results).where(proposal_results.c.user_id == uid).order_by(proposal_results.c.created_at.desc())
    if status:
        q2 = q2.where(proposal_results.c.final_status == status)
    result2 = await db.execute(q2)
    app_rows = [_serialize_proposal_result(r) for r in result2.fetchall()]

    return {"review_queue": review_rows, "app_proposals": app_rows}


# ── GET /api/proposals/pending (backward compat) ──────────────────────────────

@router.get("/pending")
async def list_pending(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Backward-compatible: return app-generated proposals for this user."""
    result = await db.execute(
        select(proposal_results).where(proposal_results.c.user_id == user["id"]).order_by(proposal_results.c.created_at.desc())
    )
    return [_serialize_proposal_result(r) for r in result.fetchall()]


# ── GET /api/proposals/{meeting_id} ───────────────────────────────────────────

@router.get("/{proposal_ref}")
async def get_proposal(
    proposal_ref: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Fetch full proposal detail.
    - If proposal_ref is an integer string → look up an authorized review-log row by id.
    - If proposal_ref looks like a UUID → look up public.proposal_results by id.
    - Otherwise treat as meeting_id and search authorized review-log rows.
    """
    user_emails = await _get_user_lead_emails(db, str(user["id"]))
    review_scope = _review_log_scope(str(user["id"]), user_emails)
    # Try integer id first (n8n review log)
    try:
        row_id = int(proposal_ref)
        result = await db.execute(
            select(public_proposal_review_log).where(public_proposal_review_log.c.id == row_id, review_scope)
        )
        row = result.first()
        if row:
            return _serialize_review_log(row)
    except ValueError:
        pass
    else:
        raise HTTPException(status_code=404, detail="Proposal not found")

    # Try UUID (app proposal_results)
    try:
        proposal_uuid = uuid.UUID(proposal_ref)
        result = await db.execute(
            select(proposal_results).where(
                proposal_results.c.id == proposal_uuid,
                proposal_results.c.user_id == user["id"]
            )
        )
        row = result.first()
        if row:
            return _serialize_proposal_result(row)
    except ValueError:
        pass

    # Treat as meeting_id
    result = await db.execute(
        select(public_proposal_review_log)
        .where(public_proposal_review_log.c.meeting_id == proposal_ref, review_scope)
        .order_by(public_proposal_review_log.c.id.desc())
        .limit(1)
    )
    row = result.first()
    if row:
        return _serialize_review_log(row)

    raise HTTPException(status_code=404, detail="Proposal not found")


# ── POST /api/proposals/{meeting_id}/approve ──────────────────────────────────

async def _claim_proposal_notification(db: AsyncSession, meeting_id: str, review_scope):
    sent_states = {"sent", "Sent", "sent_after_revision"}
    result = await db.execute(update(public_proposal_review_log).where(
        public_proposal_review_log.c.meeting_id == meeting_id,
        review_scope,
        public_proposal_review_log.c.final_status.notin_(sent_states | {"sending", "send_unknown"}),
    ).values(final_status="sending").returning(public_proposal_review_log.c.id))
    claim_id = result.scalar_one_or_none()
    if claim_id:
        await db.commit()
    return claim_id


async def _claim_proposal_regeneration(db: AsyncSession, meeting_id: str, review_scope):
    blocked = {"sent", "Sent", "sent_after_revision", "Rejected", "regenerating", "regeneration_unknown"}
    result = await db.execute(update(public_proposal_review_log).where(
        public_proposal_review_log.c.meeting_id == meeting_id,
        review_scope,
        public_proposal_review_log.c.final_status.notin_(blocked),
    ).values(final_status="regenerating").returning(public_proposal_review_log.c.id))
    claim_id = result.scalar_one_or_none()
    if claim_id:
        await db.commit()
    return claim_id

@router.post("/{proposal_ref}/approve")
async def approve_proposal(
    proposal_ref: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Approve a proposal. For n8n-managed proposals, calls the n8n approve webhook
    (same GET URL as the email button — reuses n8n's proven send logic).
    For app proposals, updates final_status locally.

    LIVE-FIRE WARNING: if n8n approve URL is configured, calling this WILL send
    a real email to the lead. Only call after explicit user confirmation.
    """
    logger.info(f"[APPROVE] received proposal_ref={proposal_ref} user_id={user['id']}")
    approve_url = os.environ.get("N8N_PROPOSALS_APPROVE_URL", "").strip()
    logger.info(f"[APPROVE] approve_url configured: {bool(approve_url.strip())}")
    user_emails = await _get_user_lead_emails(db, str(user["id"]))
    review_scope = _review_log_scope(str(user["id"]), user_emails)

    # --- n8n review log (integer id or meeting_id) ---
    meeting_id = None
    try:
        row_id = int(proposal_ref)
        logger.info(f"[APPROVE] parsed as integer: {row_id}")
        result = await db.execute(
            select(public_proposal_review_log).where(public_proposal_review_log.c.id == row_id, review_scope)
        )
        row = result.first()
        if not row:
            raise HTTPException(status_code=404, detail="Proposal not found")
        meeting_id = row.meeting_id
        logger.info("[APPROVE] authorized review-log proposal")
    except ValueError:
        pass

    if meeting_id is None:
        # Try as UUID for app proposals
        try:
            proposal_uuid = uuid.UUID(proposal_ref)
            logger.info(f"[APPROVE] parsed as UUID: {proposal_uuid}")
            owner_check = await db.execute(
                select(proposal_results.c.user_id).where(proposal_results.c.id == proposal_uuid)
            )
            owner_row = owner_check.first()
            if owner_row:
                logger.info(f"[APPROVE] found in proposal_results (app proposal), updating to Approved")
            if not owner_row or str(owner_row.user_id) != user["id"]:
                raise HTTPException(status_code=404, detail="Proposal not found")
            res = await db.execute(
                update(proposal_results).where(proposal_results.c.id == proposal_uuid)
                .values(final_status="Approved").returning(proposal_results)
            )
            row = res.first()
            await db.commit()
            logger.info(f"[APPROVE] app proposal updated to Approved, not calling n8n")
            return _serialize_proposal_result(row)
        except ValueError:
            pass
        # Try as meeting_id string
        logger.info(f"[APPROVE] using {proposal_ref} as meeting_id string")
        meeting_id = proposal_ref
        result = await db.execute(
            select(public_proposal_review_log).where(
                public_proposal_review_log.c.meeting_id == meeting_id, review_scope
            ).limit(1)
        )
        if not result.first():
            raise HTTPException(status_code=404, detail="Proposal not found")

    # Call n8n approve webhook
    if approve_url:
        sent_states = {"sent", "Sent", "sent_after_revision"}
        claim_id = await _claim_proposal_notification(db, meeting_id, review_scope)
        if not claim_id:
            current = await db.execute(select(public_proposal_review_log.c.final_status).where(
                public_proposal_review_log.c.meeting_id == meeting_id, review_scope
            ).limit(1))
            row = current.first()
            status = row.final_status if row else None
            if status in sent_states:
                return {"message": "Proposal email was already sent", "meeting_id": meeting_id, "duplicate": True}
            if status == "sending":
                return {"message": "Proposal email is already being sent", "meeting_id": meeting_id, "duplicate": True}
            if status == "send_unknown":
                raise HTTPException(status_code=409, detail="Proposal send outcome is unknown; reconcile before retrying")
            raise HTTPException(status_code=409, detail="Proposal is not eligible to send")
        webhook_url = f"{approve_url}?meeting_id={meeting_id}"
        logger.info("[APPROVE] calling configured n8n webhook")
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.get(webhook_url)
            logger.info(f"[APPROVE] n8n responded: {resp.status_code}")
            if resp.status_code == 200:
                # n8n's own workflow never updates proposal_review_log.final_status, so do it here
                await db.execute(
                    update(public_proposal_review_log)
                    .where(public_proposal_review_log.c.meeting_id == meeting_id, review_scope)
                    .values(final_status="sent")
                )
                await db.commit()
                return {"message": "Proposal approved and sent via n8n", "meeting_id": meeting_id, "n8n_status": 200}
            elif resp.status_code == 404:
                # n8n workflow is INACTIVE — mark locally, tell user to activate
                result = await db.execute(
                    update(public_proposal_review_log)
                    .where(public_proposal_review_log.c.meeting_id == meeting_id, review_scope)
                    .values(final_status="Approved")
                )
                await db.commit()
                return {
                    "message": "Marked approved locally. n8n approve workflow is inactive — activate the 'Proposal Agent' workflow in n8n to auto-send the email.",
                    "meeting_id": meeting_id,
                    "n8n_status": 404,
                    "local_status": "Approved",
                }
            else:
                logger.error("n8n approve webhook returned status %s", resp.status_code)
                await db.execute(update(public_proposal_review_log).where(
                    public_proposal_review_log.c.meeting_id == meeting_id, review_scope
                ).values(final_status="send_unknown"))
                await db.commit()
                raise HTTPException(status_code=502, detail=f"n8n approve webhook returned {resp.status_code}")
        except HTTPException:
            raise
        except Exception:
            logger.error("n8n approve webhook request failed")
            await db.execute(update(public_proposal_review_log).where(
                public_proposal_review_log.c.meeting_id == meeting_id, review_scope
            ).values(final_status="send_unknown"))
            await db.commit()
            raise HTTPException(status_code=502, detail="Failed to reach n8n approve webhook")
    else:
        # No webhook — update local DB status as a dry-run
        result = await db.execute(
            update(public_proposal_review_log)
            .where(public_proposal_review_log.c.meeting_id == meeting_id, review_scope)
            .values(final_status="Approved")
        )
        await db.commit()
        return {"message": "Proposal marked Approved (n8n URL not configured — email NOT sent)", "meeting_id": meeting_id}


# ── POST /api/proposals/{meeting_id}/reject ───────────────────────────────────

class RejectRequest(BaseModel):
    feedback: str

    @field_validator("feedback")
    @classmethod
    def feedback_min_length(cls, v: str) -> str:
        if len(v.strip()) < 10:
            raise ValueError("Feedback must be at least 10 characters")
        return v.strip()


@router.post("/{proposal_ref}/reject")
async def reject_proposal(
    proposal_ref: str,
    body: RejectRequest,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Reject and queue for regeneration.
    - Validates feedback >= 10 chars.
    - For n8n proposals: POSTs feedback to the n8n rejection webhook which triggers regeneration.
    - For app proposals: marks as Rejected locally.

    LIVE-FIRE WARNING: if the n8n webhook URL is configured, this WILL trigger n8n to
    regenerate and (if it passes) email a revised proposal. Only call after confirmation.
    """
    logger.info(f"[REJECT] received proposal_ref={proposal_ref} user_id={user['id']} feedback_len={len(body.feedback)}")
    reject_url = os.environ.get("N8N_PROPOSALS_REJECT_WEBHOOK_URL", "").strip()
    logger.info(f"[REJECT] reject_url configured: {bool(reject_url.strip())}")
    user_emails = await _get_user_lead_emails(db, str(user["id"]))
    review_scope = _review_log_scope(str(user["id"]), user_emails)

    meeting_id = None
    try:
        row_id = int(proposal_ref)
        result = await db.execute(
            select(public_proposal_review_log).where(public_proposal_review_log.c.id == row_id, review_scope)
        )
        row = result.first()
        if not row:
            raise HTTPException(status_code=404, detail="Proposal not found")
        meeting_id = row.meeting_id
    except ValueError:
        pass

    if meeting_id is None:
        try:
            proposal_uuid = uuid.UUID(proposal_ref)
            owner_check = await db.execute(
                select(proposal_results.c.user_id).where(proposal_results.c.id == proposal_uuid)
            )
            owner_row = owner_check.first()
            if not owner_row or str(owner_row.user_id) != user["id"]:
                raise HTTPException(status_code=404, detail="Proposal not found")
            res = await db.execute(
                update(proposal_results).where(proposal_results.c.id == proposal_uuid)
                .values(final_status="Rejected").returning(proposal_results)
            )
            row = res.first()
            await db.commit()
            return _serialize_proposal_result(row)
        except ValueError:
            meeting_id = proposal_ref

        if meeting_id is not None:
            review_result = await db.execute(
                select(public_proposal_review_log).where(
                    public_proposal_review_log.c.meeting_id == meeting_id, review_scope
                ).limit(1)
            )
            if not review_result.first():
                raise HTTPException(status_code=404, detail="Proposal not found")

    if reject_url:
        claim_id = await _claim_proposal_regeneration(db, meeting_id, review_scope)
        if not claim_id:
            current = await db.execute(select(public_proposal_review_log.c.final_status).where(
                public_proposal_review_log.c.meeting_id == meeting_id, review_scope
            ).limit(1))
            row = current.first()
            status = row.final_status if row else None
            if status in {"Rejected", "regenerating"}:
                return {"message": "Proposal feedback was already submitted", "meeting_id": meeting_id, "duplicate": True}
            if status == "regeneration_unknown":
                raise HTTPException(status_code=409, detail="Proposal regeneration outcome is unknown; reconcile before retrying")
            raise HTTPException(status_code=409, detail="Proposal is not eligible for regeneration")
        # n8n form trigger expects form-encoded POST with the exact field names
        # the form defines: "Meeting ID" and "Feedback"
        form_data = {"Meeting ID": meeting_id, "Feedback": body.feedback}
        logger.info("[REJECT] calling configured n8n feedback webhook")
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.post(reject_url, data=form_data)
            logger.info(f"[REJECT] n8n responded: {resp.status_code}")
            if resp.status_code == 200:
                # n8n's own workflow never updates proposal_review_log.final_status, so do it here
                await db.execute(
                    update(public_proposal_review_log)
                    .where(public_proposal_review_log.c.meeting_id == meeting_id, review_scope)
                    .values(final_status="Rejected")
                )
                await db.commit()
                return {
                    "message": "Feedback submitted — n8n will regenerate the proposal",
                    "meeting_id": meeting_id,
                    "n8n_status": resp.status_code,
                }
            else:
                # n8n form workflow inactive or error — mark locally as Rejected
                await db.execute(
                    update(public_proposal_review_log)
                    .where(public_proposal_review_log.c.meeting_id == meeting_id, review_scope)
                    .values(final_status="Rejected")
                )
                await db.commit()
                return {
                    "message": "Marked rejected locally. n8n feedback form returned an error — activate the 'Proposal Agent' workflow in n8n to enable automatic regeneration.",
                    "meeting_id": meeting_id,
                    "n8n_status": resp.status_code,
                    "local_status": "Rejected",
                }
        except Exception:
            logger.error("n8n reject form request failed")
            await db.execute(update(public_proposal_review_log).where(
                public_proposal_review_log.c.meeting_id == meeting_id, review_scope
            ).values(final_status="regeneration_unknown"))
            await db.commit()
            raise HTTPException(status_code=502, detail="Failed to reach n8n reject form")
    else:
        result = await db.execute(
            update(public_proposal_review_log)
            .where(public_proposal_review_log.c.meeting_id == meeting_id, review_scope)
            .values(final_status="Rejected")
        )
        await db.commit()
        return {"message": "Proposal marked Rejected (n8n URL not configured — no regeneration)", "meeting_id": meeting_id}


# ── POST /api/proposals/generate (existing app flow) ─────────────────────────

class GenerateProposalRequest(BaseModel):
    lead_name: str
    lead_email: str
    proposal_template: str
    proposal_subject: str
    proposal_body: str
    quoted_price: float
    valid_days: int = 30
    key_points: Optional[str] = ""


@router.post("/generate")
async def generate_proposal(body: GenerateProposalRequest, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await enforce_rate_limit(db, rate_limit_key("proposal-generation", str(user["id"])), 20, 3600)
    request_id = uuid.uuid4()
    configured = is_webhook_configured("proposals")
    # Note: this row is just an app-side receipt of the request. The real reviewable
    # proposal is written directly into public.proposal_review_log by n8n's Postgres node
    # (n8n does NOT call back into this backend). Status "submitted" keeps this receipt
    # out of the "Needs Review" queue/count so it doesn't show as a false pending item.
    result = await db.execute(
        insert(proposal_results).values(
            user_id=user["id"],
            request_id=request_id,
            lead_name=body.lead_name,
            lead_email=body.lead_email,
            proposal_json={},
            final_status="submitted" if configured else "webhook_not_configured",
        ).returning(proposal_results)
    )
    row = result.first()
    await db.commit()
    if configured:
        await trigger_webhook("proposals", {
            "request_id": str(request_id), "user_id": user["id"], "user_email": user["email"],
            "lead_name": body.lead_name, "lead_email": body.lead_email,
            "proposal_template": body.proposal_template, "key_points": body.key_points,
            "proposal_subject": body.proposal_subject, "proposal_body": body.proposal_body,
            "quoted_price": float(body.quoted_price), "valid_days": body.valid_days,
        })
    return _serialize_proposal_result(row)


# ── POST /api/proposals/callback ──────────────────────────────────────────────

class ProposalCallbackRequest(BaseModel):
    request_id: str
    customer_id: Optional[str] = None
    user_id: str
    lead_name: str
    lead_email: str
    proposal_json: dict
    guardrail_errors: List[str] = []
    reviewer_approved: bool = False


@router.post("/callback")
async def proposal_callback(body: ProposalCallbackRequest, x_callback_secret: Optional[str] = Header(None), db: AsyncSession = Depends(get_db)):
    verify_callback_secret(x_callback_secret)
    try:
        request_uuid = uuid.UUID(body.request_id)
        callback_user_id = uuid.UUID(body.user_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid proposal request or user id")
    result = await db.execute(
        select(proposal_results).where(
            proposal_results.c.request_id == request_uuid,
            proposal_results.c.user_id == callback_user_id,
        )
    )
    row = result.first()
    if not row:
        raise HTTPException(status_code=404, detail="Proposal request not found")

    await db.execute(
        update(proposal_results).where(
            proposal_results.c.request_id == request_uuid,
            proposal_results.c.user_id == callback_user_id,
        ).values(
            proposal_json=body.proposal_json,
            guardrail_errors=body.guardrail_errors,
            reviewer_approved=body.reviewer_approved,
            final_status="Approved" if body.reviewer_approved else "Needs Review",
        )
    )
    await db.commit()
    return {"message": "Proposal updated"}
