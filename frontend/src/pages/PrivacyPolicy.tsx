import { LegalPageLayout } from "@/pages/LegalPageLayout";

export default function PrivacyPolicy() {
  const operatorName = import.meta.env.VITE_LEGAL_OPERATOR_NAME?.trim() || "Smady";

  return (
    <LegalPageLayout title="Privacy Policy">
      <p>This policy describes how {operatorName} ("Smady," "we," "us") handles information when you use the Smady website and application. It is written for the current product features and should be reviewed and updated by the legal operator before public launch.</p>

      <section>
        <h2>1. Information we process</h2>
        <ul>
          <li><strong>Account information:</strong> name, email address, organization/workspace information, account identifiers, and authentication records needed to create and secure your account.</li>
          <li><strong>Information you provide:</strong> company/product descriptions, ideal-customer-profile and sales preferences, campaign content, meeting details, notes, and other inputs you choose to submit.</li>
          <li><strong>Lead and business information:</strong> contact details and company information that you upload, enter, or ask Smady to source/enrich. You are responsible for having a lawful basis and any required permissions to provide and use these contacts.</li>
          <li><strong>Service activity:</strong> feature usage, campaign and meeting status, timestamps, error/security records, and support communications.</li>
          <li><strong>Subscription information:</strong> individual account plan, Stripe customer/subscription identifiers, subscription status, billing-period dates, cancellation state, and any approved payment grace-period date. Stripe collects and processes payment-method details.</li>
          <li><strong>Google identity data:</strong> if you choose “Sign in with Google,” we receive your Google account's stable subject identifier, verified email, and basic profile information to authenticate you and associate the login with your Smady account.</li>
          <li><strong>Google API authorization data:</strong> if you choose Google on Login/Signup, or separately choose <strong>Profile → Connect Google</strong> after using email/password. Google asks you to authorize the Gmail and Calendar access described on the screen. We receive and store OAuth access/refresh tokens and the granted scopes. The full Gmail and Calendar grants allow Smady to read and send email and read, create, and modify calendar events for features you request. Google also grants the technical ability to permanently delete Gmail messages and calendars and share calendars; Smady workflows do not use those extra capabilities. Tokens are encrypted at rest using an application-managed Fernet key. If Google completes sign-in without granting Gmail/Calendar scopes, you can use Profile to connect Google later.</li>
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
        <p>We do not use Google API data to serve advertising, sell it, or train generalized AI/ML models. The full-access grants are used only for the user-facing functions you request, and not to permanently delete mail or calendars or share calendars. We use Google data only as described here and as permitted by Google's applicable policies.</p>
      </section>

      <section>
        <h2>3. Google data, n8n, and service providers</h2>
        <p>When you grant Google access during Login/Signup or through Profile, your authorization is associated with your Smady user ID. Smady encrypts the Google tokens in its database and uses them to obtain short-lived access tokens for the relevant workflow. The configured n8n workflow may process lead contact and company details, campaign content, event details, and a short-lived token to perform the action you requested. Smady does not intentionally send the Google refresh token to n8n. The n8n operator's execution-data retention and logging settings are separately configured; operators must disable or redact token and personal-data retention where practical.</p>
        <p>We use service providers that operate or support the application, database, hosting, lead/AI processing, n8n automation, and Stripe billing. They may process information only as needed to provide the configured service. Stripe processes payment details under Stripe's terms and privacy policy; Smady stores Stripe billing identifiers and subscription status, not full payment-card details. Google processes data under Google's own terms and privacy policies when you authorize and use Google APIs. We do not sell Google user data or disclose it for advertising. Before launch, the operator must ensure each production provider and its retention/location settings match this policy and any required agreements.</p>
      </section>

      <section>
        <h2>4. Storage, security, and retention</h2>
        <p>Account, workspace, campaign, lead, and meeting data is stored in the application's configured database. Passwords are stored as one-way password hashes. Google OAuth tokens are encrypted at rest; connections use HTTPS in production. We use access controls and security measures intended to protect information, but no service can guarantee absolute security.</p>
        <p>We retain account and product information while needed to operate the service, meet the purposes above, resolve disputes, and comply with law. Specific retention periods for application logs, database backups, lead-provider records, and n8n executions depend on the production hosting/provider configuration and must be set and published by the operator before launch. n8n may retain workflow execution data according to its own configuration.</p>
      </section>

      <section>
        <h2>5. Your choices, access, and deletion</h2>
        <ul>
          <li>You can use email and password without granting Gmail/Calendar access. Choosing Google on Login/Signup asks for those permissions in the same Google authorization flow. If Google completes sign-in without those scopes, you can connect later from Profile; canceling the entire Google authorization stops that sign-in attempt.</li>
          <li>You can disconnect Google in **Profile → Google account**. Smady attempts to revoke the Google refresh token and removes the stored integration credentials. You can also revoke Smady from your Google Account's third-party connections.</li>
          <li>The application does not currently provide a self-service account deletion or data export control. You may submit an access, correction, or deletion request to the configured privacy contact below; the operator must verify and process it, including review of connected integrations, backups, and records that must be retained by law or for security/legal purposes.</li>
          <li>You can stop a campaign or workflow before it is sent; once an email or calendar invitation has been delivered, deletion from Smady cannot retract it from recipients' accounts.</li>
        </ul>
      </section>

      <section>
        <h2>6. Email recipients and your responsibilities</h2>
        <p>The campaign screen records your timestamped confirmation that every selected recipient explicitly consented to receive the campaign. Smady does not independently verify or store each recipient's underlying consent evidence; retain that evidence separately. The send service checks this campaign attestation and the account's persisted unsubscribe suppressions before each claimed send. An unsubscribe link is signed for the individual Smady account and recipient address; the link includes the recipient address as request data, while the suppression in the account database stores a hash rather than the raw address. Legacy n8n suppression records are also checked by the workflow. n8n and hosting access logs may capture request URLs; the operator must configure redaction and retention accordingly. You remain responsible for having the lawful basis and notices required by the recipient's jurisdiction and for providing any other required opt-out mechanism.</p>
      </section>

      <section>
        <h2>7. Children, international use, and changes</h2>
        <p>Smady is a business productivity service and is not intended for children. Information may be processed in the countries where the operator and service providers operate. We may update this policy when the service or legal requirements change; we will update the effective date and provide any notice required by law.</p>
      </section>

      <section>
        <h2>8. Operator details that must be completed before production</h2>
        <p>The codebase does not identify the responsible legal entity, its registered address, or a monitored privacy contact. Before publishing this page or submitting OAuth verification, the operator must configure `VITE_LEGAL_OPERATOR_NAME` and `VITE_PRIVACY_CONTACT_EMAIL`, confirm the deployed homepage/domain and actual third-party providers/retention periods, and have qualified counsel review this policy for the operator's jurisdiction and business practices.</p>
      </section>
    </LegalPageLayout>
  );
}
