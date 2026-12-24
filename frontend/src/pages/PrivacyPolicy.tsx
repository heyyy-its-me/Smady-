import { LegalPageLayout } from "@/pages/LegalPageLayout";

export default function PrivacyPolicy() {
  const operatorName = import.meta.env.VITE_LEGAL_OPERATOR_NAME?.trim() || "Smadlytics Inc";

  return (
    <LegalPageLayout title="Privacy Policy">
      <p>This policy describes how {operatorName} ("Smady," "we," "us") handles information when you use the Smady website and application.</p>

      <section>
        <h2>1. Information we process</h2>
        <ul>
          <li><strong>Account information:</strong> name, email address, organization/workspace information, account identifiers, and authentication records needed to create and secure your account.</li>
          <li><strong>Information you provide:</strong> company/product descriptions, ideal-customer-profile and sales preferences, campaign content, meeting details, notes, and other inputs you choose to submit.</li>
          <li><strong>Lead and business information:</strong> contact details and company information that you upload, enter, or ask Smady to source/enrich. You are responsible for having a lawful basis and any required permissions to provide and use these contacts.</li>
          <li><strong>Service activity:</strong> feature usage, campaign and meeting status, timestamps, error/security records, and support communications.</li>
          <li><strong>Subscription information:</strong> company plan, Stripe customer/subscription identifiers, subscription status, billing-period dates, cancellation state, and any approved payment grace-period date. Stripe collects and processes payment-method details.</li>
          <li><strong>Google identity data:</strong> if you choose “Sign in with Google,” we receive your Google account's stable subject identifier, verified email, and basic profile information to authenticate you and associate the login with your Smady account.</li>
          <li><strong>Google API authorization data:</strong> if you choose Google on Login/Signup, or separately choose <strong>Profile → Connect Google</strong> after using email/password. Google asks you to authorize the Gmail and Calendar access described on the screen. We receive and store OAuth access/refresh tokens and the granted scopes. The Gmail permission lets Smady read, compose, and send email, change message labels, and move messages to or from Trash; it does not allow immediate permanent deletion that bypasses Trash. Smady workflows do not change labels or move messages to or from Trash. The Calendar permission lets Smady read, create, modify, and delete events. Smady uses it for requested event actions. Tokens are encrypted at rest using an application-managed Fernet key. If Google completes sign-in without granting Gmail/Calendar scopes, you can use Profile to connect Google later.</li>
        </ul>
      </section>

      <section>
        <h2>2. How we use information</h2>
        <ul>
          <li>Provide, maintain, and secure your account and requested Smady features.</li>
          <li>Process your business inputs and lead information to generate or organize sales research, campaign drafts, proposals, and meeting workflows.</li>
          <li>Read or send email through your connected Gmail account only when you configure or invoke the corresponding feature.</li>
          <li>Read, create, or modify calendar events, invite attendees, and create a Google Meet conference link only when you configure or invoke the corresponding feature.</li>
          <li>Store the resulting campaign/meeting status and link in Smady so you can see the outcome.</li>
          <li>Respond to support requests, prevent abuse, diagnose failures, and comply with legal obligations.</li>
        </ul>
        <p>We do not use Google API data to serve advertising, sell it, or train generalized AI/ML models. The Gmail and Calendar permissions are used only for the user-facing functions you request. Smady does not permanently delete Gmail messages or calendars or share calendars. We use Google data only as described here and as permitted by Google's applicable policies.</p>
      </section>

      <section>
        <h2>3. Google data, n8n, and service providers</h2>
        <p>When you grant Google access through Profile, your authorization is associated with your Smady user ID. Smady encrypts the Google tokens in its database and uses them to obtain short-lived access tokens for the relevant workflow. The configured n8n workflow may process the campaign/event details and short-lived token to perform the action you requested. Smady does not intentionally send the Google refresh token to n8n. The n8n operator's execution-data retention and logging settings are separately configured; those settings affect how long workflow data is available.</p>
        <p>We use service providers that operate or support the application, database, hosting, lead/AI processing, n8n automation, and Stripe billing. They may process information only as needed to provide the configured service. Stripe processes payment details under Stripe's terms and privacy policy; Smady stores Stripe billing identifiers and subscription status, not full payment-card details. Google processes data under Google's own terms and privacy policies when you authorize and use Google APIs. We do not sell Google user data or disclose it for advertising.</p>
      </section>

      <section>
        <h2>4. Storage, security, and retention</h2>
        <p>Account, workspace, campaign, lead, and meeting data is stored in the application's configured database. Passwords are stored as one-way password hashes. Google OAuth tokens are encrypted at rest; connections use HTTPS in production. We use access controls and security measures intended to protect information, but no service can guarantee absolute security.</p>
        <p>How long we keep information depends on the type of record and why we need it.</p>
        <ul>
          <li>Account and workspace records, including saved leads, campaigns, and meetings, are kept as needed to operate and support the workspace.</li>
          <li>Google integration credentials are removed from Smady when you disconnect the integration. Emails and calendar events already created in Google are managed through Google.</li>
          <li>Billing records may be needed to meet accounting and legal obligations, resolve disputes, and process payments.</li>
          <li>Security logs, backups, and workflow execution records may follow different retention schedules depending on the system and provider involved.</li>
        </ul>
        <p>You can ask about the retention or deletion of specific records using the contact details below.</p>
      </section>

      <section>
        <h2>5. Your choices, access, and deletion</h2>
        <ul>
          <li>You can use email and password without granting Gmail/Calendar access. Choosing Google on Login/Signup asks for those permissions in the same Google authorization flow. If Google completes sign-in without those scopes, you can connect later from Profile; canceling the entire Google authorization stops that sign-in attempt.</li>
          <li>You can disconnect Google in <strong>Profile → Google account</strong>. Smady attempts to revoke the Google refresh token and removes the stored integration credentials. You can also revoke Smady from your Google Account's third-party connections.</li>
          <li>You may request access, correction, or deletion of your Smady account and associated data by contacting the privacy address below. We will verify the request and explain any information we must retain by law or for security/legal purposes.</li>
          <li>You can stop a campaign or workflow before it is sent; once an email or calendar invitation has been delivered, deletion from Smady cannot retract it from recipients' accounts.</li>
        </ul>
      </section>

      <section>
        <h2>6. Email recipients and your responsibilities</h2>
        <p>Smady provides tools that can send messages to contacts you choose. You must have a lawful basis and the recipients' required consent before sending, provide any notices and opt-out mechanisms required by applicable law, honor opt-outs, and comply with Gmail's anti-abuse policies. Do not use Smady to send unsolicited messages or spam. You are responsible for the recipient lists and campaign content you provide.</p>
      </section>

      <section>
        <h2>7. Children, international use, and changes</h2>
        <p>Smady is a business productivity service and is not intended for children. Information may be processed in the countries where the operator and service providers operate. We may update this policy when the service or legal requirements change; we will update the effective date and provide any notice required by law.</p>
      </section>

      <section>
        <h2>8. Cookies, browser storage, and privacy requests</h2>
        <p>Smady uses cookies to maintain your signed-in session and complete Google authorization. Browser storage remembers preferences such as your theme. Clearing cookies or restricting them may sign you out or prevent login. See the <a href="/policies#cookies">cookie and browser storage policy</a>.</p>
        <p>Depending on where you live and the circumstances, you may also have rights to object to processing, restrict it, receive a portable copy, withdraw consent, or complain to your privacy authority. If a Smady customer supplied your information, we may refer your request to that customer. Requests can be made using the contact details below.</p>
        <p>Smady’s use and transfer of information received from Google APIs adheres to the <a href="https://developers.google.com/terms/api-services-user-data-policy">Google API Services User Data Policy</a>, including its Limited Use requirements.</p>
      </section>
    </LegalPageLayout>
  );
}