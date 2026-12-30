import os
import logging
import re
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from typing import List, Optional
from sqlalchemy import select, insert, update
from sqlalchemy.ext.asyncio import AsyncSession
import httpx
import uuid

from database import get_db
from models import icp_profiles, company_profiles
from auth import get_current_user, enforce_rate_limit, rate_limit_key

router = APIRouter(prefix="/api/icp", tags=["icp"])
logger = logging.getLogger(__name__)

_ICP_NON_INFORMATIVE_WORDS = {
    "a", "about", "an", "and", "are", "as", "at", "be", "based", "by", "company",
    "do", "for", "from", "have", "in", "into", "is", "it", "make", "of", "on", "or",
    "our", "provide", "sell", "service", "services", "solution", "solutions", "some",
    "stuff", "the", "their", "there", "thing", "things", "to", "we", "with", "work",
}


def _informative_word_count(value: str) -> int:
    words = (word.lower() for word in re.findall(r"[A-Za-z0-9]+", value))
    return len({word for word in words if len(word) > 1 and word not in _ICP_NON_INFORMATIVE_WORDS})


class ICPGenerateRequest(BaseModel):
    productName: str
    productDescription: str
    companyName: str
    companyDetails: str
    countries: List[str] = []
    targetIndustries: List[str] = []
    subIndustries: List[str] = []
    # Legacy alias for clients and saved ICPs created before industry segmentation.
    industries: List[str] = []
    businessStage: str
    priority: str

    @field_validator("productDescription", "companyDetails")
    @classmethod
    def require_specific_description(cls, value: str) -> str:
        cleaned = value.strip()
        if _informative_word_count(cleaned) < 4:
            raise ValueError("Add at least four specific words describing the product or company")
        return cleaned


def serialize(row):
    return {
        "request_id": str(row.request_id),
        "status": row.status,
        "input": row.input,
        "result": row.result,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _map_icp_result(
    analysis: dict,
    requested_target_industries: Optional[List[str]] = None,
    requested_sub_industries: Optional[List[str]] = None,
    requested_geography: Optional[List[str]] = None,
) -> dict:
    """Maps the real ICP Engine API response to the ICPResult shape the frozen UI expects,
    plus the extra fields for the 'View Full Analysis' detail modal."""
    a = analysis.get("analysis") or {}
    persona = analysis.get("buyer_persona") or {}
    gtm = analysis.get("gtm_strategy") or {}
    secondary = analysis.get("secondary_icps") or []
    generated_target_industries = a.get("target_industries") or analysis.get("target_industries") or []
    target_industries = list(dict.fromkeys(
        requested_target_industries if requested_target_industries else generated_target_industries
    ))
    legacy_generated_industries = a.get("industries") or []
    if requested_target_industries:
        legacy_generated_industries = [item for item in legacy_generated_industries if item not in requested_target_industries]
    generated_sub_industries = a.get("sub_industries") or analysis.get("sub_industries") or legacy_generated_industries
    sub_industries = list(dict.fromkeys(
        requested_sub_industries if requested_sub_industries else generated_sub_industries
    ))
    return {
        "targetIndustries": target_industries,
        "subIndustries": sub_industries,
        # Keep the old shape readable by any existing clients.
        "industry": sub_industries or target_industries,
        "targetRoles": persona.get("role") or [],
        "companySize": [],  # ICP Engine API has no company-size field (confirmed) - Leads page has its own filter
        "geography": (
            list(dict.fromkeys(requested_geography))
            if requested_geography
            else gtm.get("target_countries") or []
        ),
        "painPoints": persona.get("pain_points") or [],
        "positioning": a.get("positioning"),
        "differentiator": a.get("differentiator"),
        "coreProblem": a.get("core_problem"),
        "buyerPain": a.get("buyer_pain"),
        "confidenceScore": analysis.get("confidence_score"),
        "gtmChannels": gtm.get("recommended_channels") or [],
        "gtmRegions": gtm.get("target_regions") or [],
        "secondaryIcps": [{"icp": s.get("icp"), "score": s.get("score")} for s in secondary],
    }


async def _upsert_company_profile(db: AsyncSession, user: dict, body: ICPGenerateRequest, analysis: dict):
    customer_id = user.get("customer_id")
    if not customer_id:
        return
    a = analysis.get("analysis") or {}
    primary_icp = analysis.get("primary_icp") or {}
    values = dict(
        company_name=body.companyName,
        product_name=body.productName,
        positioning=a.get("positioning"),
        differentiator=a.get("differentiator"),
        core_problem=a.get("core_problem"),
        buyer_pain=a.get("buyer_pain"),
        target_segment=primary_icp.get("icp"),
        confidence_score=analysis.get("confidence_score"),
        icp_data={
            **analysis,
            "target_industries": body.targetIndustries,
            "sub_industries": body.subIndustries or (body.industries if not body.targetIndustries else []),
        },
        gtm_strategy=analysis.get("gtm_strategy"),
        buyer_persona=analysis.get("buyer_persona"),
    )
    existing = await db.execute(select(company_profiles).where(company_profiles.c.customer_id == customer_id))
    row = existing.first()
    if row:
        await db.execute(update(company_profiles).where(company_profiles.c.id == row.id).values(**values))
    else:
        await db.execute(insert(company_profiles).values(customer_id=customer_id, **values))


@router.post("/generate")
async def generate_icp(body: ICPGenerateRequest, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await enforce_rate_limit(db, rate_limit_key("icp-generation", str(user["id"])), 10, 3600)
    request_id = uuid.uuid4()
    api_url = os.environ.get("ICP_ENGINE_API_URL", "").strip()
    payload = {
        "product_description": body.productDescription,
        "company_details": body.companyDetails,
        "target_geography": ", ".join(body.countries) if body.countries else "Global",
        "business_stage": body.businessStage,
        "priority": body.priority,
        "company_name": body.companyName,
        "product_name": body.productName,
        "target_industries": body.targetIndustries,
        "sub_industries": body.subIndustries or (body.industries if not body.targetIndustries else []),
        # Older ICP service integrations may still read this field.
        "industries": body.industries or body.subIndustries or body.targetIndustries,
    }

    result = None
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(api_url, json=payload)
            resp.raise_for_status()
            analysis = resp.json()
        requested_sub_industries = body.subIndustries or (body.industries if not body.targetIndustries else [])
        result = _map_icp_result(analysis, body.targetIndustries, requested_sub_industries, body.countries)
        await _upsert_company_profile(db, user, body, analysis)
        status = "completed"
    except Exception:
        logger.error("ICP Engine API call failed")
        status = "failed"

    await db.execute(
        insert(icp_profiles).values(
            user_id=user["id"],
            request_id=request_id,
            status=status,
            input=body.model_dump(),
            result=result,
        )
    )
    await db.commit()
    return {"request_id": str(request_id), "status": status}


@router.get("/status/{request_id}")
async def get_icp_status(request_id: str, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(icp_profiles).where(icp_profiles.c.request_id == request_id, icp_profiles.c.user_id == user["id"]))
    row = result.first()
    if not row:
        raise HTTPException(status_code=404, detail="ICP request not found")
    return serialize(row)


@router.get("/latest")
async def get_latest_icp(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(icp_profiles).where(icp_profiles.c.user_id == user["id"]).order_by(icp_profiles.c.created_at.desc()).limit(1)
    )
    row = result.first()
    if not row:
        return None
    return serialize(row)


@router.get("/list")
async def list_icps(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """All of this user's completed ICP generations - lets the Leads page offer a picker instead
    of silently always re-applying whichever one happens to be the most recent."""
    result = await db.execute(
        select(icp_profiles)
        .where(icp_profiles.c.user_id == user["id"], icp_profiles.c.status == "completed")
        .order_by(icp_profiles.c.created_at.desc())
        .limit(30)
    )
    out = []
    for row in result.fetchall():
        input_data = row.input or {}
        out.append({
            "request_id": str(row.request_id),
            "company_name": input_data.get("companyName", "Untitled"),
            "product_name": input_data.get("productName", ""),
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "result": row.result,
        })
    return out
