import { LegalPageLayout } from "@/pages/LegalPageLayout";

export default function ServicePolicies() {
  return (
    <LegalPageLayout title="Service Policies">
      <nav aria-label="On this page" className="flex flex-wrap gap-x-5 gap-y-2">
        <a href="#billing">Billing and cancellation</a>
        <a href="#outreach">Acceptable use</a>
        <a href="#cookies">Cookies and browser storage</a>
      </nav>

      <section id="billing" className="scroll-mt-6">
        <h2>Billing, cancellation, and charge disputes</h2>
        <p>Stripe processes payments for Smady subscriptions. Review the plan, currency, taxes, and renewal interval shown before confirming payment. An active subscription renews at the selected interval until canceled.</p>
        <p>Open Billing and use the Stripe billing portal to manage your payment method or cancel. Cancel before the renewal date to prevent the next renewal. When cancellation is scheduled for the period end, access continues through the paid period. Check the portal for your cancellation confirmation and end date. Deleting an account or disconnecting Google does not replace cancellation through the billing portal.</p>
        <p>For duplicate, incorrect, or unrecognized charges, use the contact information below. Include the invoice reference, charge date, and account email. Keep payment card details and passwords out of your message. Refund eligibility depends on the terms applicable to the purchase and any rights provided by law.</p>
      </section>

      <section id="outreach" className="scroll-mt-6">
        <h2>Acceptable use and outreach</h2>
        <p>Use Smady only for lawful business activity. Have permission to use the contact data you import, maintain accurate sender information, honor opt-outs promptly, and follow the marketing and privacy rules that apply to your recipients. Sourced contact data alone does not establish consent to receive messages.</p>
        <p>Review AI generated content, recipient lists, and meeting details before sending or scheduling. Do not send spam, impersonate others, distribute malware, evade sending limits, or use accounts or data without authorization.</p>
        <p>Report suspected abuse using the contact below. Include enough information to identify the activity, such as the sender, date, and message reference. Smady may restrict access while investigating abuse or a security incident.</p>
      </section>

      <section id="cookies" className="scroll-mt-6">
        <h2>Cookies and browser storage</h2>
        <ul>
          <li><strong>Session cookies</strong> support sign-in and keep your session active as you move between pages.</li>
          <li><strong>Google authorization cookies</strong> help verify that the callback belongs to the authorization request started in your browser.</li>
          <li><strong>Preference storage</strong> remembers your light or dark theme in your browser.</li>
        </ul>
        <p>You can clear site data or change cookie settings in your browser. This can sign you out, reset preferences, or interrupt Google sign-in. See the <a href="/privacy">Privacy Policy</a> for how Smady handles personal information.</p>
      </section>
    </LegalPageLayout>
  );
}
