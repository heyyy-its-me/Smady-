# Google sign-in and n8n mail/calendar setup

Choosing Google on Login/Signup requests identity, Gmail, and Calendar authorization together. Email/password users can connect Google later from Profile. Google refresh tokens are encrypted in the app database. n8n receives only a short-lived access token when it asks for one; it never receives or stores the user's refresh token. Google remembers consent, so it may not show the same permissions prompt on every later login.

## 1. Configure Google OAuth

1. In Google Cloud Console, create/select a project, enable the **Gmail API** and **Google Calendar API**, and configure the OAuth consent screen with your app name, support email, privacy policy, and authorized domains.
2. Create an OAuth client with application type **Web application**.
3. Add the exact callback URL to **Authorized redirect URIs**:
   - Local development: `http://localhost:3000/api/auth/google/callback`
   - Production: `https://YOUR-FRONTEND-DOMAIN/api/auth/google/callback`

   The frontend's same-origin `/api` rewrite forwards this request to FastAPI. Keep the URI identical to `GOOGLE_REDIRECT_URI` including scheme, hostname, and path.
4. Set these backend environment variables (use the deployment host's secret manager, not source control):
   - `GOOGLE_CLIENT_ID`: OAuth client ID
   - `GOOGLE_CLIENT_SECRET`: OAuth client secret
   - `GOOGLE_REDIRECT_URI`: the exact callback URL above
   - `GOOGLE_TOKEN_ENCRYPTION_KEY`: a Fernet key generated with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`; required on Google Login/Signup and Profile connect, and must remain stable so existing tokens can be decrypted
   - `PUBLIC_FRONTEND_URL`: `https://YOUR-FRONTEND-DOMAIN`, used to build password-reset links
   - `MAILJET_API_KEY` / `MAILJET_API_SECRET`: Mailjet v3.1 API credentials; store in the backend secret manager
   - `MAILJET_FROM_EMAIL`: a sender address verified in Mailjet
   - `MAILJET_FROM_NAME`: optional sender display name (defaults to `Smady`)
5. Keep `COOKIE_SECURE=true` in production. The Google callback cookie is short-lived, HttpOnly, and SameSite=Lax.
6. Deploy the backend. Startup creates the new `google_accounts`, `google_identities`, and company-level `customer_subscriptions` tables in `DB_SCHEMA`; no change to the shared `public.users` table or separate migration command is needed.

### Password-reset mail via Mailjet

Password-reset messages are sent through Mailjet Send API v3.1. This is a transactional sender and is independent of user Google sign-in and Gmail/Calendar connections. Verify `MAILJET_FROM_EMAIL` in the Mailjet dashboard before testing. The backend sends a `Messages` array with a single `From`, `To`, `Subject`, `TextPart`, and `HTMLPart` object, using Mailjet API-key/secret Basic Auth. It uses the public frontend URL for the one-hour reset link and does not log reset tokens or recipient addresses.

The endpoint limits password-reset requests to **three per normalized email address per rolling 24 hours**, plus an IP-based limit. The response remains generic to avoid revealing whether an account exists. Delivery requires `MAILJET_API_KEY`, `MAILJET_API_SECRET`, `MAILJET_FROM_EMAIL`, and `PUBLIC_FRONTEND_URL` on the backend.

For deliverability, verify the sender/domain in Mailjet and publish the exact SPF and DKIM DNS records Mailjet provides. Configure a DMARC policy for the sending domain and make sure the visible `From` domain aligns with the authenticated domain. If the domain already has SPF, merge Mailjet's include into the existing SPF record; do not publish multiple SPF records. Start with low transactional volume and monitor Mailjet's delivery/bounce events. Inbox placement depends on domain reputation, recipient/provider policies, and user behavior; **no template or provider can guarantee a 99% inbox rate**. The HTML and plain-text reset template is inline in `backend/mailjet_mailer.py` and does not require a Mailjet template ID.

When users choose Google on Login/Signup, Smady requests identity plus the Gmail and Calendar scopes in the same OAuth flow. The Login/Signup screen explains the permissions and requires the user to affirm consent before redirecting to Google. Google returns the user to Smady, which encrypts and stores the account's OAuth tokens for later user-requested actions. If a user uses email/password instead, they can connect Google later in **Profile → Google account**. A Google identity login can still complete if Google returns identity permission without the requested Gmail/Calendar scopes; the user is then sent to Profile to connect them. These are full-access grants, not read-only scopes:

| Feature | Permission/API | What it allows |
|---|---|---|
| Sign in and identify the Google account | OpenID Connect (`openid`, `email`, `profile`) | Verify identity and read the user's basic profile/email. |
| Read and send Gmail messages | Gmail API + `https://mail.google.com/` | Allows reading, composing, sending, and permanently deleting all Gmail messages. Smady must use it only for the mail actions the user requests; do not use delete capability. |
| Read, create, and modify calendar events | Calendar API + `https://www.googleapis.com/auth/calendar` | Allows viewing, editing, sharing, and permanently deleting all calendars the user can access. Smady must use it only for requested event actions; do not use delete or calendar-sharing capability. |
| Add a Google Meet link to an event | Calendar API + `https://www.googleapis.com/auth/calendar`, using `conferenceDataVersion=1` and `conferenceData.createRequest` | Ask Google Calendar to attach Meet conference details to the event. **No separate Meet OAuth scope is needed for this event-based flow.** |

Enable the **Gmail API** and **Google Calendar API** in the production project. These broad grants include capabilities beyond the current send/event workflows, so the production feature set, data handling, in-product disclosure, and verification evidence must justify them. Google recommends requesting only the access necessary for the feature. If full access is not necessary for a specific production action, use narrower scopes instead. A separate Google Meet API enablement/scope is not required for adding Meet conference data to Calendar events.

The full Gmail scope `https://mail.google.com/` is restricted and Google says to request it only when the app needs immediate permanent deletion; read/send flows can usually use narrower Gmail scopes. If the restricted scope remains, public launch requires restricted-scope verification and a security assessment when restricted data is stored on or transmitted through app servers. The full Calendar scope also grants calendar sharing and deletion. While the consent screen is in Testing, add test users in Google Cloud Console. Do not try to work around Google's verification requirements.

## 1A. Submit the production OAuth app for verification

For a public, external-user launch, use Google's current [submission flow](https://support.google.com/cloud/answer/13461325) and [verification requirements](https://support.google.com/cloud/answer/13464321). Google changes Console navigation occasionally; use the Verification Center links shown in your own project.

1. **Prepare a production project.** Keep development/testing and production OAuth projects separate. Set the production app's audience to External and publish it to Production when the app, site, and policies are ready. Testing mode is for listed testers and has user/token limitations; it is not a public launch path.
2. **Complete brand verification.** In Google Auth Platform → Branding, use the real app name/logo, support email, developer contact, public app homepage, privacy-policy URL, and terms URL. The homepage must be public, describe Smady (not only display a login form), and link to the same privacy policy used in the OAuth configuration. Verify every authorized domain in Search Console using an account with owner/editor access to the Cloud project.
3. **Publish verified branding, then request Data Access verification.** In Data Access, declare the exact scopes requested by the deployed code: OIDC identity, `https://mail.google.com/`, and `https://www.googleapis.com/auth/calendar`. Google's Console determines scope classification and any restricted-scope assessment. The Gmail and Calendar scopes are broader than send-only or owned-event access; keep them only if the product's actual user-requested features require that access.
4. **Provide a justification for every sensitive/restricted scope.** Explain the feature, the exact API method, why the chosen scope is needed, why a narrower scope is insufficient, and how users control the feature. Example wording to adapt (do not claim anything the product does not actually do):
   - **Gmail `https://mail.google.com/`:** describe the exact user-requested read/send workflow and the API methods it uses. Explain why narrower Gmail scopes do not support the implemented feature, how email data is handled, and that Smady does not use the granted ability to delete messages. Do not claim Gmail reading is implemented until the production workflow can demonstrate it. Email recipients must have consented to receive campaign messages.
   - **Calendar `https://www.googleapis.com/auth/calendar`:** describe the exact user-requested read/create/modify workflow and the API methods it uses. Explain why narrower event scopes do not support the implemented feature, and that Smady does not use the granted ability to share or permanently delete calendars.
5. **Upload a review video.** Provide an unlisted YouTube demo in English, recorded from the actual submitted app. Show the public app/brand, the entire sign-in/authorization consent flow and exact scopes, then demonstrate each scope's feature: the explicit user action and Gmail send, and Calendar event creation including the Meet link. Keep the OAuth client ID visible in the browser during the consent page as Google's review instructions request. Do not show client secrets, access/refresh tokens, or real customer data.
6. **Show policy compliance.** Link to relevant in-app feature documentation. The public privacy policy and an in-product disclosure must clearly describe Google data accessed, why/how it is used, encrypted token storage, n8n's role as a processor, sharing, retention/deletion, and how a user disconnects/revokes access. Obtain clear affirmative consent before access; a privacy-policy link alone is not a substitute for the in-product notice. Follow Google's API Services User Data Policy and Limited Use requirements.
7. **Submit and monitor.** Submit through Verification Center after branding is published. Keep project owner/editor and support contact emails monitored; Google may ask follow-up questions or request corrections.

### Important review risks and current app readiness

- **Gmail policy is a product-use gate, not just an OAuth form.** Google's [Gmail API policy](https://developers.google.com/gmail/api/policy) only approves specified user-benefiting purposes. It says CRM/bulk commercial messages are acceptable only when the recipients consented to receive them, and prohibits spam/unsolicited commercial mail. Smady's lead-outreach use must meet this requirement; if the intended use is unsolicited cold email, do not claim it is compliant in the verification request. Google can reject that use case even if the OAuth implementation works.
- **The campaign checkbox is an attestation, not proof of opt-in.** Smady now requires and records the user's confirmation that all campaign recipients consented, but it does not independently verify that consent. You still need a documented source/record for recipient consent, an unsubscribe process in the email workflow, and controls to suppress opted-out recipients. A checked box cannot make unsolicited outreach compliant.
- **Login/Signup includes Google API consent.** The user sees Smady's disclosure and affirmatively opts in before Google requests identity, Gmail, and Calendar scopes together. Email/password users can connect Google later in Profile. Existing grants are not necessarily prompted again on every Google login; Google may show consent when scopes are new or the grant has been revoked. Record the flow and exact scopes that production actually requests in the review video.
- **Legal pages are drafted, but operator details must be completed.** The Privacy Policy and Terms pages are public at `/privacy` and `/terms`, and the landing/signup links point to them. Set `VITE_LEGAL_OPERATOR_NAME` and `VITE_PRIVACY_CONTACT_EMAIL`, confirm data-provider, retention, deletion, and legal-entity details match production, and obtain jurisdiction-specific legal review. Do not submit while the pages show the missing-contact warning or contain inaccurate statements.
- **Provide real operator/contact details.** Set `VITE_LEGAL_OPERATOR_NAME` and `VITE_PRIVACY_CONTACT_EMAIL` in the frontend build environment. Use the legally responsible operator name and a monitored mailbox; do not submit while the page displays its configuration warning. The policies are product-specific drafts, not a substitute for jurisdiction-specific counsel or confirming actual retention/provider arrangements.
- **Time:** Google's current guidance says sensitive-scope verification can take up to 10 days. A restricted-scope security assessment, follow-up requests, or required fixes can extend the launch timeline. Check Verification Center for the current project-specific status; approval timing is not guaranteed.

**Practical acceptance checklist:** published and verified app identity/domains; public functional homepage; accessible, accurate privacy policy and terms; visible pre-consent explanation and affirmative user action; exact least-privilege scopes; approved Gmail use case and recipient consent; scope justifications; review video demonstrating end-to-end use; secure encrypted tokens and user disconnect/deletion flow; no outstanding Google review questions. Google makes the final decision, so passing a checklist is not a guarantee of approval.

## 2. User experience

- The Google buttons on Login/Signup create an account on first sign-in or log in an existing Google-linked account. New users receive the same app-generated UUID user ID as password signups and a personal workspace. The same flow requests identity and the Gmail/Calendar scopes and stores any granted integration tokens encrypted.
- A verified Google email that matches an existing Smady account is linked to that account; the existing password remains unchanged.
- Users who sign up or sign in with email/password can connect or disconnect Google under **Profile → Google account**. A user who declines the Gmail/Calendar scopes during Google login can also connect later from Profile if Google completes the identity login.
- `GET /api/integrations/google/status` reports connection state and the Google email, but never returns credentials.

## 3. Replace Gmail/Calendar nodes in n8n

Do this first in a **test copy** of each workflow. App-triggered lead, outreach, and meeting webhooks include a `user_id`; use the value from the incoming item, not an email address or a hardcoded Smady account ID. The manual meeting payload includes `meeting_id`, `user_id`, `Client Name`, `Client Email`, `Meeting Date`, `Meeting Time (24hr, IST)`, `Duration (minutes)`, `Meeting Title`, and `Notes / Description`.

### A. Store the callback secret as an n8n credential

Create a Header Auth credential in n8n with header name `X-Callback-Secret` and value equal to the backend's `N8N_CALLBACK_SECRET`. Select that credential on the token and result-callback HTTP nodes. Do not paste the secret into an expression, workflow JSON, or a frontend request. Use HTTPS for these calls.

### B. Add a token HTTP Request node

Add an HTTP Request node (for example, name it `Get Google Access Token`) ahead of the Google API call:

- Method: `POST`
- URL: `https://YOUR-BACKEND-HOST/api/integrations/google/n8n-token` (recommended for server-to-server n8n calls). The frontend proxy URL also works if needed: `https://YOUR-FRONTEND-HOST/api/integrations/google/n8n-token`.
- Authentication: select the Header Auth credential above.
- Send body: on; body content type: JSON; specify body using fields/JSON.
- Body: `user_id` = `{{ $json.user_id }}`. If the node is not directly after the webhook trigger, use the actual trigger reference, such as `{{ $('Smady Webhook').first().json.user_id }}`.
- If your n8n version has **Put Output in Field**, enable it and enter `googleToken` so the original lead/meeting fields remain on the item. Otherwise, merge the token response with the original input by position before the Google node.

Expected response: `access_token`, `token_type`, `expires_at`, and `scope`. It is a short-lived bearer token; request it once near the start of an execution and reuse it for that user's Google calls. The endpoint stores/refreshes tokens on the backend and never returns a refresh token.

### C. Replace “Send Email” with Gmail API HTTP Request

The Gmail API expects `raw` to be a base64url-encoded RFC 2822/MIME message, not the usual `{to, subject, body}` object. Add a Code node before the HTTP Request node to construct it. Example (adjust incoming field names to your workflow):

```javascript
return $input.all().map((item, index) => {
   const to = String(item.json.lead_email || item.json["Client Email"] || "").trim();
   if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(to)) throw new Error("Missing or invalid recipient email");

   const subject = String(item.json.subject || "").replace(/[\r\n]+/g, " ");
   const html = String(item.json.email_html || item.json.body || "");
   const encodedSubject = `=?UTF-8?B?${Buffer.from(subject, "utf8").toString("base64")}?=`;
   const mime = [
      `To: ${to}`,
      `Subject: ${encodedSubject}`,
      "MIME-Version: 1.0",
      "Content-Type: text/html; charset=UTF-8",
      "Content-Transfer-Encoding: 8bit",
      "",
      html,
   ].join("\r\n");
   const raw = Buffer.from(mime, "utf8").toString("base64")
      .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
   return { json: { ...item.json, raw }, pairedItem: { item: index } };
});
```

Then configure the HTTP Request node:

- Method: `POST`
- URL: `https://gmail.googleapis.com/gmail/v1/users/me/messages/send`
- Send headers: `Authorization` = `Bearer {{ $json.googleToken.access_token }}` (or the merged token field); `Content-Type` = `application/json`.
- Send body as JSON with one field: `raw` = `{{ $json.raw }}`.

Gmail sends as the connected Google user; don't set a `From` address unless it is a verified Gmail send-as alias. Map the response's `id`/`threadId` as needed. Ensure dynamic HTML content is safely escaped/sanitized by your email-template workflow.

### D. Replace Calendar/Meet nodes with Calendar API HTTP Request

Add an HTTP Request node after the token node:

- Method: `POST`
- URL (event only): `https://www.googleapis.com/calendar/v3/calendars/primary/events?sendUpdates=all`
- URL (event + Google Meet): `https://www.googleapis.com/calendar/v3/calendars/primary/events?sendUpdates=all&conferenceDataVersion=1`
- Headers: same dynamic `Authorization: Bearer {{ $json.googleToken.access_token }}` (or the merged token field) and `Content-Type: application/json`.
- JSON body example:

```json
{
   "summary": "Discovery call with {{ $json['Client Name'] }}",
   "description": "{{ $json['Notes / Description'] }}",
   "start": {
      "dateTime": "{{ $json.start_rfc3339 }}",
      "timeZone": "Asia/Kolkata"
   },
   "end": {
      "dateTime": "{{ $json.end_rfc3339 }}",
      "timeZone": "Asia/Kolkata"
   },
   "attendees": [{ "email": "{{ $json['Client Email'] }}" }],
   "conferenceData": {
      "createRequest": {
         "requestId": "{{ $json.meeting_id }}",
         "conferenceSolutionKey": { "type": "hangoutsMeet" }
      }
   }
}
```

For a meeting payload with `Meeting Date` and `Meeting Time (24hr, IST)`, create `start_rfc3339` and `end_rfc3339` in a Code node before the Calendar request. This example interprets the app's meeting time as India Standard Time (UTC+05:30):

```javascript
return $input.all().map((item, index) => {
   const date = String(item.json["Meeting Date"] || "").slice(0, 10);
   const time = String(item.json["Meeting Time (24hr, IST)"] || "").padStart(5, "0");
   const duration = Number(item.json["Duration (minutes)"] || 30);
   const start = new Date(`${date}T${time}:00+05:30`);
   if (!date || Number.isNaN(start.getTime()) || !Number.isFinite(duration) || duration <= 0) {
      throw new Error("Invalid meeting date, time, or duration");
   }
   const end = new Date(start.getTime() + duration * 60_000);
   return {
      json: {
         ...item.json,
         start_rfc3339: start.toISOString(),
         end_rfc3339: end.toISOString(),
      },
      pairedItem: { item: index },
   };
});
```

Send RFC 3339 timestamps with an offset, such as `2026-11-05T08:30:00.000Z`; do not send a date-only value as `dateTime`. `requestId` must be unique per event; use `meeting_id` for Smady-created meetings. Google can take a moment to populate `hangoutLink`; use the returned event `hangoutLink` (or `htmlLink` if no Meet link was requested).

### E. Return the created link to Smady

For Smady-created meetings, add an HTTP Request node after successful event creation so the app can display the event/Meet link on the existing meeting (this updates it; it does not insert a duplicate):

- Method: `POST`
- URL: `https://YOUR-BACKEND-HOST/api/meetings/google-event-callback`
- Authentication: the same Header Auth credential (`X-Callback-Secret`).
- JSON body:

```json
{
   "meeting_id": "{{ $('Your Meeting Trigger').item.json.meeting_id }}",
   "user_id": "{{ $('Your Meeting Trigger').item.json.user_id }}",
   "meeting_link": "{{ $('Create Calendar Event').item.json.hangoutLink || $('Create Calendar Event').item.json.htmlLink }}"
}
```

Use the actual names of your trigger and Calendar HTTP Request nodes. The callback checks both IDs, sets the meeting link, and marks the meeting confirmed. Do not use the existing `/api/meetings/callback` for this: that route creates a new meeting row.

### F. Test and protect execution data

1. Sign up or sign in with Google and accept the requested scopes, or sign in with email/password and connect a test Google account from **Profile → Google account**.
2. Run the test workflow with that user's `user_id`; confirm the sent message appears in that user's Sent folder and the event/Meet link is in that user's Calendar and Smady meeting.
3. Verify a user who has not connected Google gets a clear `404`; `409` means they need to reconnect Google in Profile. Do not fall back to your personal/shared account.
4. The token response is sensitive. Avoid pinning it, redact it from logs, and configure n8n execution retention not to persist successful run data if that fits your operations. The endpoint sets `Cache-Control: no-store`.

The token endpoint is protected by the same n8n callback secret used by existing callback routes and is scoped to the supplied Smady UUID. Never expose the callback secret or access token to browser/frontend code.

### Outreach unsubscribe protection

Configure `SMADY_UNSUBSCRIBE_SECRET` as an independently generated random secret (at least 64 characters) in both the backend runtime and n8n environment. The values must match and must not be placed in workflow JSON or frontend configuration. The outreach workflow signs an account-bound unsubscribe link, retains the existing n8n suppression lookup for historical opt-outs, and writes new suppressions to `POST /api/outreach/unsubscribe` before displaying confirmation. The backend stores a SHA-256 hash of the normalized recipient address scoped to the Smady user; the send-claim endpoint checks this record immediately before each Gmail send. The signed link carries the recipient address in its URL, so configure n8n, reverse-proxy, and hosting access logs to redact query strings and use a documented retention period. If the setting is absent or mismatched, link processing fails closed and the workflow must not be activated.

The campaign checkbox is a timestamped account-owner attestation for all selected recipients, not proof collected from each recipient. Retain the underlying consent records separately. Import the updated workflow and complete mocked tests before enabling it; do not rely on an older active workflow to enforce backend suppressions.

## 4. Important workflow change

Remove the currently hardcoded Gmail/Calendar credentials from workflows and do not use a shared service account for tenant mail. Pass the Smady `user_id` through each workflow and request the access token for that specific user. Confirm event ownership and sender identity in a test workflow before enabling production sends.
