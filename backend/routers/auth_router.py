from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr
from sqlalchemy import select, insert, update, func, delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError
import hashlib
import hmac
import secrets
import jwt
import logging
from datetime import datetime, timezone, timedelta
from math import ceil

from database import get_db
from mailjet_mailer import send_password_reset_email, send_signup_otp_email
from models import users, password_reset_tokens, customers, signup_email_otps
from auth import (
    hash_password, verify_password, create_access_token, create_refresh_token,
    set_auth_cookies, clear_auth_cookies, user_public, fetch_company_name, get_current_user,
    check_lockout, record_failed_attempt, clear_attempts, get_jwt_secret,
    COOKIE_SECURE, COOKIE_SAMESITE, validate_new_password, enforce_rate_limit,
    rate_limit_key, request_ip,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = logging.getLogger(__name__)
SIGNUP_OTP_EXPIRY_MINUTES = 10
SIGNUP_OTP_RESEND_COOLDOWN_SECONDS = 60
SIGNUP_OTP_MAX_ATTEMPTS = 5


class SignupRequest(BaseModel):
    fullName: str
    email: EmailStr
    company: str
    password: str


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str
    password: str


class SignupOtpRequest(BaseModel):
    email: EmailStr


class VerifySignupOtpRequest(BaseModel):
    email: EmailStr
    code: str


def _signup_otp_hash(email: str, code: str) -> str:
    message = f"signup-otp:{email.lower()}:{code}".encode("utf-8")
    return hmac.new(get_jwt_secret().encode("utf-8"), message, hashlib.sha256).hexdigest()


def _new_signup_otp() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


async def _lock_signup_email(db: AsyncSession, email: str) -> None:
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"signup-otp:{email}"))))


@router.post("/signup")
async def signup(body: SignupRequest, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    email = body.email.lower()
    ip = request_ip(request)
    await enforce_rate_limit(db, rate_limit_key("signup-ip", ip), 10, 3600)
    await enforce_rate_limit(db, rate_limit_key("signup-email", email), 3, 3600)
    validate_new_password(body.password)
    now = datetime.now(timezone.utc)
    await _lock_signup_email(db, email)
    existing_user = await db.execute(select(users).where(users.c.email == email))
    if existing_user.first():
        await db.commit()
        raise HTTPException(status_code=409, detail="An account with this email already exists")

    existing_pending_result = await db.execute(select(signup_email_otps).where(signup_email_otps.c.email == email))
    existing_pending = existing_pending_result.first()
    if existing_pending and existing_pending.expires_at > now:
        await db.commit()
        wait_seconds = max(0, ceil((existing_pending.resend_available_at - now).total_seconds()))
        return {"verification_required": True, "email": email, "resend_available_in": wait_seconds}

    code = _new_signup_otp()
    expires_at = now + timedelta(minutes=SIGNUP_OTP_EXPIRY_MINUTES)
    resend_available_at = now + timedelta(seconds=SIGNUP_OTP_RESEND_COOLDOWN_SECONDS)
    pending_values = {
        "email": email,
        "full_name": body.fullName,
        "company": body.company,
        "password_hash": hash_password(body.password),
        "otp_hash": _signup_otp_hash(email, code),
        "attempts": 0,
        "expires_at": expires_at,
        "resend_available_at": resend_available_at,
    }
    try:
        if existing_pending:
            await db.execute(
                update(signup_email_otps).where(signup_email_otps.c.id == existing_pending.id).values(**pending_values)
            )
        else:
            await db.execute(insert(signup_email_otps).values(**pending_values))
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Signup verification is already pending")

    if not await send_signup_otp_email(email, code, SIGNUP_OTP_EXPIRY_MINUTES):
        await db.execute(
            delete(signup_email_otps).where(
                signup_email_otps.c.email == email,
                signup_email_otps.c.otp_hash == pending_values["otp_hash"],
            )
        )
        await db.commit()
        raise HTTPException(status_code=503, detail="Signup email verification is unavailable. Please try again later.")
    return {
        "verification_required": True,
        "email": email,
        "resend_available_in": SIGNUP_OTP_RESEND_COOLDOWN_SECONDS,
    }


@router.post("/signup/resend-otp")
async def resend_signup_otp(body: SignupOtpRequest, request: Request, db: AsyncSession = Depends(get_db)):
    email = body.email.lower()
    await enforce_rate_limit(db, rate_limit_key("signup-otp-resend-ip", request_ip(request)), 10, 3600)
    await enforce_rate_limit(db, rate_limit_key("signup-otp-resend-email", email), 5, 3600)
    await _lock_signup_email(db, email)
    result = await db.execute(select(signup_email_otps).where(signup_email_otps.c.email == email))
    row = result.first()
    now = datetime.now(timezone.utc)
    if not row or row.expires_at <= now:
        if row:
            await db.execute(delete(signup_email_otps).where(signup_email_otps.c.id == row.id))
            await db.commit()
        else:
            await db.commit()
        raise HTTPException(status_code=404, detail="Signup verification was not found. Start signup again.")
    wait_seconds = max(0, ceil((row.resend_available_at - now).total_seconds()))
    if wait_seconds:
        await db.commit()
        raise HTTPException(
            status_code=429,
            detail="Please wait before requesting another code",
            headers={"Retry-After": str(wait_seconds)},
        )

    code = _new_signup_otp()
    otp_hash = _signup_otp_hash(email, code)
    await db.execute(
        update(signup_email_otps).where(signup_email_otps.c.id == row.id).values(
            otp_hash=otp_hash,
            attempts=0,
            expires_at=now + timedelta(minutes=SIGNUP_OTP_EXPIRY_MINUTES),
            resend_available_at=now + timedelta(seconds=SIGNUP_OTP_RESEND_COOLDOWN_SECONDS),
        )
    )
    await db.commit()
    if not await send_signup_otp_email(email, code, SIGNUP_OTP_EXPIRY_MINUTES):
        await db.execute(
            delete(signup_email_otps).where(
                signup_email_otps.c.email == email,
                signup_email_otps.c.otp_hash == otp_hash,
            )
        )
        await db.commit()
        raise HTTPException(status_code=503, detail="Signup email verification is unavailable. Please try again later.")
    return {"verification_required": True, "email": email, "resend_available_in": SIGNUP_OTP_RESEND_COOLDOWN_SECONDS}


@router.post("/signup/verify")
async def verify_signup_otp(
    body: VerifySignupOtpRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    email = body.email.lower()
    await enforce_rate_limit(db, rate_limit_key("signup-otp-verify-ip", request_ip(request)), 30, 900)
    await enforce_rate_limit(db, rate_limit_key("signup-otp-verify-email", email), 10, 900)
    await _lock_signup_email(db, email)
    result = await db.execute(select(signup_email_otps).where(signup_email_otps.c.email == email))
    pending = result.first()
    if not pending:
        await db.commit()
        raise HTTPException(status_code=400, detail="Signup code is invalid or expired")

    now = datetime.now(timezone.utc)
    if pending.expires_at <= now:
        await db.execute(delete(signup_email_otps).where(signup_email_otps.c.id == pending.id))
        await db.commit()
        raise HTTPException(status_code=400, detail="Signup code has expired. Request a new code.")
    if pending.attempts >= SIGNUP_OTP_MAX_ATTEMPTS:
        await db.commit()
        raise HTTPException(status_code=429, detail="Too many incorrect codes. Request a new code.")
    if not hmac.compare_digest(_signup_otp_hash(email, body.code), pending.otp_hash):
        attempts = pending.attempts + 1
        await db.execute(update(signup_email_otps).where(signup_email_otps.c.id == pending.id).values(attempts=attempts))
        await db.commit()
        if attempts >= SIGNUP_OTP_MAX_ATTEMPTS:
            raise HTTPException(status_code=429, detail="Too many incorrect codes. Request a new code.")
        raise HTTPException(status_code=400, detail="Invalid signup code")

    try:
        customer_result = await db.execute(insert(customers).values(name=pending.company).returning(customers))
        customer_row = customer_result.first()
        user_result = await db.execute(
            insert(users).values(
                email=email,
                password_hash=pending.password_hash,
                full_name=pending.full_name,
                customer_id=customer_row.id,
                is_active=True,
            ).returning(users)
        )
        row = user_result.first()
        await db.execute(delete(signup_email_otps).where(signup_email_otps.c.id == pending.id))
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="An account with this email already exists")

    set_auth_cookies(response, create_access_token(str(row.id), row.email), create_refresh_token(str(row.id)))
    return user_public(row, pending.company)


@router.post("/login")
async def login(body: LoginRequest, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    email = body.email.lower()
    await enforce_rate_limit(db, rate_limit_key("login-ip", request_ip(request)), 60, 300)
    identifier = email
    existing_attempt_row = await check_lockout(db, identifier)

    result = await db.execute(select(users).where(users.c.email == email))
    row = result.first()
    if not row or not verify_password(body.password, row.password_hash):
        await record_failed_attempt(db, identifier, existing_attempt_row)
        raise HTTPException(status_code=401, detail="Invalid email or password")

    await clear_attempts(db, identifier)
    access_token = create_access_token(str(row.id), row.email)
    refresh_token = create_refresh_token(str(row.id))
    set_auth_cookies(response, access_token, refresh_token)
    company = await fetch_company_name(db, row.customer_id)
    return user_public(row, company)


@router.post("/logout")
async def logout(response: Response, user: dict = Depends(get_current_user)):
    clear_auth_cookies(response)
    return {"message": "Logged out"}


@router.get("/me")
async def me(user: dict = Depends(get_current_user)):
    return user


@router.post("/refresh")
async def refresh(request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    token = request.cookies.get("refresh_token")
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = jwt.decode(token, get_jwt_secret(), algorithms=["HS256"])
        if payload.get("type") != "refresh":
            raise HTTPException(status_code=401, detail="Invalid token type")
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

    result = await db.execute(select(users).where(users.c.id == payload["sub"]))
    row = result.first()
    if not row:
        raise HTTPException(status_code=401, detail="User not found")
    access_token = create_access_token(str(row.id), row.email)
    response.set_cookie(key="access_token", value=access_token, httponly=True, secure=COOKIE_SECURE, samesite=COOKIE_SAMESITE, max_age=10800, path="/")
    return {"message": "Refreshed"}


@router.post("/forgot-password")
async def forgot_password(body: ForgotPasswordRequest, request: Request, db: AsyncSession = Depends(get_db)):
    email = body.email.lower()
    ip = request_ip(request)
    await enforce_rate_limit(db, rate_limit_key("password-reset-ip", ip), 10, 3600)
    await enforce_rate_limit(db, rate_limit_key("password-reset-email", email), 3, 86400)
    result = await db.execute(select(users).where(users.c.email == email))
    row = result.first()
    if row:
        token = secrets.token_urlsafe(32)
        await db.execute(
            insert(password_reset_tokens).values(
                user_id=row.id, token=token, expires_at=datetime.now(timezone.utc) + timedelta(hours=1)
            )
        )
        await db.commit()
        # Never log reset tokens, email addresses, or provider response data.
        await send_password_reset_email(email, token)
        logger.info("Password reset requested for an existing account")
    else:
        await db.commit()
    return {"message": "If an account exists and email delivery is configured, a reset link will be sent."}


@router.post("/reset-password")
async def reset_password(body: ResetPasswordRequest, request: Request, db: AsyncSession = Depends(get_db)):
    await enforce_rate_limit(db, rate_limit_key("password-reset-confirm-ip", request_ip(request)), 10, 900)
    validate_new_password(body.password)
    result = await db.execute(select(password_reset_tokens).where(password_reset_tokens.c.token == body.token))
    row = result.first()
    if not row or row.used or row.expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Invalid or expired reset token")
    await db.execute(update(users).where(users.c.id == row.user_id).values(password_hash=hash_password(body.password)))
    await db.execute(update(password_reset_tokens).where(password_reset_tokens.c.id == row.id).values(used=True))
    await db.commit()
    return {"message": "Password updated"}
