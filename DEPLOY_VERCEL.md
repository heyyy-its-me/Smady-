# Deploying SMADY to Vercel + a backend host (Render/Railway)

Vercel is built for frontend/serverless — it does **not** run a persistent FastAPI process well
(long-lived DB connections, WebSockets, background polling all fight its serverless model). So
the simple, reliable split is: **frontend on Vercel, backend on Render or Railway** (both have a
free/cheap tier, and both run FastAPI natively via a `Procfile`/start command, no rewrite needed).

## 0. Get your code out of Emergent
In the Emergent chat, use **"Save to GitHub"** (top of the chat input) to push this repo to your
own GitHub account. Everything below starts from that GitHub repo.

## 1. Backend → Render (or Railway) — do this first, you need its URL for step 2

1. Create a new **Web Service** on Render, connect your GitHub repo, root directory `backend/`.
2. Build command: `pip install -r requirements.txt`
3. Start command: `uvicorn server:app --host 0.0.0.0 --port $PORT`
4. Add these Environment Variables directly in the backend host. Do not copy values from a committed or local `.env`; use newly rotated credentials and your approved secret store:

   | Variable | Value / where it comes from |
   |---|---|
   | `DB_HOST` | Your AWS RDS endpoint (unchanged — you keep using the same RDS instance) |
   | `DB_PORT` | `5432` |
   | `DB_USER` | RDS master username |
   | `DB_PASSWORD` | RDS master password |
   | `PG_DATABASE` | `postgres` |
   | `DB_SCHEMA` | `smady` (the app-internal bookkeeping schema — do not change) |
   | `APP_ENV` | `production` |
   | `DB_SSLMODE` | `verify-full` |
   | `DB_SSL_CA` | Path to the mounted RDS CA bundle, if it is not available in the system trust store |
   | `COOKIE_SECURE` | `true` |
   | `COOKIE_SAMESITE` | `lax` |
   | `HSTS_ENABLED` | `true` only after confirming all production hostnames are HTTPS-only |
   | `ICP_ENGINE_API_URL` | The approved ICP Engine endpoint |
   | `N8N_LEADS_WEBHOOK_URL` | Your n8n `lead-management-V2` webhook URL |
   | `N8N_OUTREACH_WEBHOOK_URL` | Your n8n Outreach webhook URL |
   | `N8N_MEETINGS_WEBHOOK_URL` | (if/when you wire an n8n meetings workflow) |
   | `N8N_PROPOSALS_WEBHOOK_URL` | (if/when you wire an n8n proposals workflow) |
   | `N8N_CALLBACK_SECRET` | Generate a new independent random secret of at least 64 characters; update it in every n8n callback node. |
   | `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Credentials for your Google Cloud OAuth **Web application** client. |
   | `GOOGLE_REDIRECT_URI` | `https://YOUR-FRONTEND-DOMAIN/api/auth/google/callback` (must match the Google OAuth client exactly). |
   | `GOOGLE_TOKEN_ENCRYPTION_KEY` | A Fernet key generated with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`; keep it stable and secret. |
   | `PUBLIC_FRONTEND_URL` | The deployed frontend origin, e.g. `https://smady.vercel.app` (used in reset links). |
   | `STRIPE_SECRET_KEY` / `STRIPE_WEBHOOK_SECRET` | Stripe API and webhook signing secrets; store only in the backend secret manager. |
   | `STRIPE_PRICE_MONTHLY` / `STRIPE_PRICE_SIX_MONTH` / `STRIPE_PRICE_YEARLY` | Recurring Stripe Price IDs for the three company plans. |
   | `STRIPE_PAYMENT_GRACE_DAYS` | Approved failed-payment grace period, 0–30 days; defaults to 0. |
   | `BILLING_ENFORCEMENT_ENABLED` | Set to `true` only when existing customers are ready to subscribe and billing configuration is complete. |
   | `MAILJET_API_KEY` / `MAILJET_API_SECRET` | Mailjet API credentials for transactional password-reset emails; store as Render secrets and rotate the credentials previously pasted into chat. |
   | `MAILJET_FROM_EMAIL` | Sender address verified in your Mailjet account. |
   | `MAILJET_FROM_NAME` | Optional display name; defaults to `Smady`. |
   | `PUBLIC_BACKEND_URL` | Your Render service's public URL, e.g. `https://smady-backend.onrender.com` (needed so the backend can tell n8n where to call back) |
   | `CORS_ORIGINS` | Exact production/custom frontend origins, comma-separated; never use `*`. |
   | `VERCEL_PREVIEW_PROJECT_SLUG` / `VERCEL_PREVIEW_TEAM_SLUG` | Optional and intended for a staging backend only. Set both to the Vercel project and team slugs (for example, `smady` / `smady`) to allow that project's changing HTTPS Preview URLs without adding each deployment URL individually. |
   | `JWT_SECRET` | Generate a new independent random secret of at least 64 characters. Rotating this logs out existing sessions. |

5. Deploy. Note the backend origin assigned by your hosting provider — you need it next.
6. Sanity check: `curl https://YOUR-BACKEND-URL/api/auth/me` should return `401` (not a connection error) once it's live.

Configure the Stripe webhook and subscription portal as described in [`BILLING_SETUP.md`](BILLING_SETUP.md).

## 2. Frontend → Vercel

1. Import the same GitHub repo into Vercel, set **Root Directory** to `frontend/`.
2. Framework preset: Vite. Build command: `yarn build`. Output directory: `dist`.
3. Add these Environment Variables for the frontend build and same-origin API function:

   | Variable | Value |
   |---|---|
   | `BACKEND_API_URL` | Set separately by Vercel environment: Preview should use the staging backend; Production should use the production backend. Enter only the backend origin, with no trailing slash or `/api` suffix. |
   | `VITE_LEGAL_OPERATOR_NAME` | Your actual legal business/operator name (not a placeholder). |
   | `VITE_PRIVACY_CONTACT_EMAIL` | A monitored privacy/support email address that users and Google reviewers can contact. |

4. Deploy. Record the frontend origin assigned by Vercel.
5. On the backend host, make sure `CORS_ORIGINS` contains the exact Production frontend origin. For Preview login, set `VERCEL_PREVIEW_PROJECT_SLUG=smady` and `VERCEL_PREVIEW_TEAM_SLUG=smady` on the staging backend (matching this project's Preview hostname pattern), then redeploy that backend. Keep those Preview settings off the production backend unless Preview deployments are intentionally allowed to use production data.

The Vercel API function at `frontend/api/[...path].ts` proxies `/api/*` using `BACKEND_API_URL`; set that variable separately for Preview and Production, and redeploy Vercel after changing it. `frontend/vercel.json` keeps only the SPA fallback so Preview API calls do not fall through to a hard-coded production backend. The browser continues to call the same frontend origin so auth cookies remain first-party. For Preview login, configure both Vercel Preview slugs on the intended staging backend; do not add a broad `*.vercel.app` origin rule. The Google OAuth callback must use an exact authorized frontend origin. Configure the Google Cloud OAuth consent screen and callback as described in [`GOOGLE_N8N_SETUP.md`](GOOGLE_N8N_SETUP.md).

## 3. Update your n8n workflows

Your n8n "HTTP Request" callback nodes (in `lead-management-V2`, Outreach, etc.) that POST back to
`.../api/leads/callback`, `.../api/meetings/callback` etc. need their URL changed from the old
Emergent preview URL to the backend origin assigned by your hosting provider plus `/api/...`, and the
`X-Callback-Secret` header value updated to whatever you set for `N8N_CALLBACK_SECRET` in step 1.

## 4. Custom domain (optional)
Both Vercel and Render support custom domains and auto-HTTPS. Update `CORS_ORIGINS`,
`PUBLIC_BACKEND_URL`, and Vercel's `BACKEND_API_URL` if you change domains.

## Security follow-up: external fonts

The frontend still loads Inter from Google Fonts in `frontend/index.html` and
`frontend/src/pages/LandingV2.tsx`. Subresource Integrity is not reliable for
the dynamically served Google Fonts stylesheet. For a stricter supply-chain
boundary, verify the font license and vendor the required font files, then load
them with local `@font-face` rules. That frontend change has not been made here.

---
**You do NOT need a new database** — this deployment keeps using your existing AWS RDS Postgres
instance exactly as-is (`public` schema = real n8n data, `smady` schema = app bookkeeping).
