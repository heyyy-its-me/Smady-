import os
import logging
import hmac
import httpx

logger = logging.getLogger(__name__)

WEBHOOK_ENV_MAP = {
    "icp": "N8N_ICP_WEBHOOK_URL",
    "leads": "N8N_LEADS_WEBHOOK_URL",
    "outreach": "N8N_OUTREACH_WEBHOOK_URL",
    "meetings": "N8N_MEETINGS_WEBHOOK_URL",
    "manual_meetings": "N8N_MANUAL_MEETINGS_WEBHOOK_URL",
    "proposals": "N8N_PROPOSALS_WEBHOOK_URL",
}

# Webhooks that use GET with query params instead of POST with JSON body.
# Discovered empirically: n8n book-slot is configured as GET.
WEBHOOK_GET_KINDS = {"meetings"}


def is_webhook_configured(kind: str) -> bool:
    return bool(os.environ.get(WEBHOOK_ENV_MAP[kind], "").strip())


async def trigger_webhook(kind: str, payload: dict) -> bool:
    """Fire the configured n8n webhook.
    - Most webhooks: POST with JSON body.
    - Meetings (book-slot): GET with query params (n8n configured as GET method).
    - Manual meetings: POST JSON with a stable idempotency key.
    Returns True if accepted (2xx), False otherwise.
    """
    url = os.environ.get(WEBHOOK_ENV_MAP[kind], "").strip()
    if not url:
        logger.warning(f"n8n webhook for '{kind}' is not configured (env var {WEBHOOK_ENV_MAP[kind]} is empty)")
        return False
    try:
        timeout = 60 if kind == "manual_meetings" else 15
        async with httpx.AsyncClient(timeout=timeout) as client:
            if kind in WEBHOOK_GET_KINDS:
                # Send as GET with query params — n8n book-slot is GET-only
                resp = await client.get(url, params=payload)
            elif kind == "manual_meetings":
                headers = {
                    "Idempotency-Key": f"manual-meeting:{payload['user_id']}:{payload['meeting_id']}"
                }
                username = os.environ.get("N8N_MANUAL_MEETINGS_BASIC_AUTH_USER", "")
                password = os.environ.get("N8N_MANUAL_MEETINGS_BASIC_AUTH_PASSWORD", "")
                if username or password:
                    if not username or not password:
                        logger.error("Manual meeting webhook Basic Auth requires both username and password")
                        return False
                    resp = await client.post(
                        url, json=payload, headers=headers,
                        auth=httpx.BasicAuth(username, password),
                    )
                else:
                    resp = await client.post(url, json=payload, headers=headers)
            else:
                resp = await client.post(url, json=payload)
            if resp.status_code >= 400:
                if kind == "manual_meetings":
                    logger.error("n8n webhook '%s' returned HTTP %s", kind, resp.status_code)
                    if resp.status_code in {401, 403}:
                        logger.error("Manual meeting webhook authentication rejected; check its n8n authentication settings and backend credentials")
                else:
                    logger.error(f"n8n webhook '{kind}' returned {resp.status_code}: {resp.text[:200]}")
                return False
            logger.info(f"n8n webhook '{kind}' → {resp.status_code}")
        return True
    except Exception:
        # Request exception strings can contain the configured webhook URL.
        logger.error("Failed to trigger n8n webhook '%s'", kind)
        return False


def verify_callback_secret(secret: str | None):
    from fastapi import HTTPException
    expected = os.environ.get("N8N_CALLBACK_SECRET")
    if not expected or not secret or not hmac.compare_digest(secret, expected):
        raise HTTPException(status_code=401, detail="Invalid callback secret")
