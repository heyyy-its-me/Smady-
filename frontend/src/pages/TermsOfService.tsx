import { LegalPageLayout } from "@/pages/LegalPageLayout";

export default function TermsOfService() {
  const operatorName = import.meta.env.VITE_LEGAL_OPERATOR_NAME?.trim() || "Smady";

  return (
    <LegalPageLayout title="Terms of Service">
      <p>These Terms govern your use of the Smady website and application. By creating an account or using the service, you agree to these Terms. If you do not agree, do not use Smady. The legal operator must complete the operator details and obtain legal review before public launch.</p>

      <section>
        <h2>1. The service</h2>
        <p>Smady provides business productivity tools for company research, lead organization, outreach preparation, proposal workflows, and meeting scheduling. Some features use automated or AI-assisted processing and third-party services. Results can be incomplete or inaccurate; you must review content and decisions before relying on or sending them.</p>
      </section>

      <section>
        <h2>2. Accounts and security</h2>
        <p>You must provide accurate account information, keep your credentials secure, and promptly notify the operator of suspected unauthorized use. You are responsible for activity performed through your account. Choosing Google on Login/Signup asks for Gmail and Calendar permissions in the same authorization flow. If you use email and password, you can choose to connect Google later in Profile. If Google completes sign-in without returning Gmail/Calendar permissions, you can still use Profile to connect them later; canceling the Google authorization stops that sign-in attempt.</p>
      </section>

      <section>
        <h2>3. Google and other connected services</h2>
        <p>If you authorize Google during Login/Signup or later in Profile, you authorize Smady to use the full Gmail and Calendar scopes shown in Google's consent screen to read and send email and read, create, and modify calendar events for the features you invoke. Google also grants the technical ability to permanently delete Gmail messages and calendars and share calendars; Smady workflows do not use those capabilities. Calendar actions may include attendees and Google Meet conference data. You can disconnect Google from Profile or revoke access in your Google Account. Google services remain subject to Google's terms and availability.</p>
        <p>Some actions are carried out by configured automation providers, including n8n. You instruct Smady to transmit the lead, campaign, or event information and temporary integration credentials needed to the selected service to complete your requested workflow. Workflow execution can fail or be delayed; review status in Smady when an outcome is uncertain.</p>
      </section>

      <section>
        <h2>4. Contacts, email consent, and acceptable use</h2>
        <p>You are responsible for the leads, addresses, campaign content, and instructions you submit. You represent that you have the rights and lawful basis needed to use the information and that every email recipient has expressly consented where required to receive the messages you send. You must comply with applicable privacy, marketing, consumer-protection, and anti-spam laws, provide required sender identification and unsubscribe mechanisms, and promptly honor opt-outs.</p>
        <p>You must not use Smady to send unsolicited commercial email, spam, deceptive messages, malware, or unlawful content; evade Gmail limits or abuse safeguards; upload data you are not authorized to use; or interfere with the service or another user's account. Smady may suspend campaign access when abuse or policy violations are suspected. The campaign consent checkbox records your attestation; it does not independently verify consent or make an unlawful campaign permissible.</p>
      </section>

      <section>
        <h2>5. Your content and permissions</h2>
        <p>You retain your rights to content you submit. You grant {operatorName} a limited, non-exclusive permission to host, process, transmit, and display that content as needed to provide, secure, and support the features you request. This permission ends when the content is deleted, except for temporary backups or records retained as described in the Privacy Policy or required by law.</p>
      </section>

      <section>
        <h2>6. Plans, availability, and changes</h2>
        <p>Paid plans are offered for one month at $19.90 per user, six months at $99.90 per user, or twelve months at $149.99 per user. Prices are in USD. Each subscription and usage allowance belongs to one individual account and is not shared with other company or workspace users. Eligible accounts receive a 30-day free trial; the trial is limited to one per account. Subscriptions renew for the selected term until canceled. You can cancel through Stripe; access continues through the paid period end. If payment fails or a subscription expires, access may be restricted after any approved grace period. Plan usage allowances are displayed in billing. The service depends on networks and third-party APIs, so availability and delivery are not guaranteed. Google may reject, limit, or revoke access to its APIs independently of Smady.</p>
      </section>

      <section>
        <h2>7. Suspension and termination</h2>
        <p>You may stop using Smady and request account deletion through the configured privacy contact. Account deletion is not currently self-service and must be processed by the operator. The operator may suspend or terminate access for security, legal compliance, abuse, nonpayment if applicable, or material breach of these Terms. On termination, access to the account may stop; data handling is described in the Privacy Policy.</p>
      </section>

      <section>
        <h2>8. Disclaimers and liability</h2>
        <p>To the extent permitted by law, Smady is provided “as is” and “as available.” The operator does not warrant that AI-assisted research, lead data, message delivery, meeting availability, or third-party integrations will be accurate, uninterrupted, or fit for a particular purpose. You are responsible for reviewing recipients, content, and meeting details before a workflow sends or schedules them.</p>
        <p>Nothing in these Terms excludes rights or remedies that cannot lawfully be excluded. Any limitations of liability, governing law, dispute process, and statutory consumer terms must be completed by the legal operator with counsel before production publication; they are intentionally not invented here.</p>
      </section>

      <section>
        <h2>9. Operator details to complete</h2>
        <p>The codebase does not identify the responsible legal entity, registered address, governing jurisdiction, or monitored support contact. Before publishing, configure `VITE_LEGAL_OPERATOR_NAME` and `VITE_PRIVACY_CONTACT_EMAIL`, fill in the operator's legal details and jurisdiction-specific clauses, and obtain qualified legal review.</p>
      </section>
    </LegalPageLayout>
  );
}
