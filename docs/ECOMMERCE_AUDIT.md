# Malaika Nest e-commerce audit

Started 28 November 2026. The following entries describe evidence gathered so
far. Unchecked workflows still require investigation and testing.

| Area | Finding | Evidence | Status |
| --- | --- | --- | --- |
| Cart and payment | Cart lines are deleted when an unpaid order is created. | `OrderService.process_checkout` deletes all cart items after reserving inventory. | Confirmed in source. Payment-safe replacement and tests pending. |
| M-Pesa | A successful STK initiation is followed by server-side status verification. | `mpesa_verification.reconcile` queries the provider before `finish_confirmed`. | Source reviewed. Failure, retry and concurrency scenarios remain to be verified. |
| Related products | Related cards read `image` directly and omit URL-only product photos. | The catalogue uses `shop_image`, while the prior detail template used `rel.image`. | Deployed in PR #279. Live image and 360/768/1440 CSS-pixel layout checks passed; no physical-device check. |
| Storefront | Homepage loaded in the in-app browser. | Public homepage showed navigation, categories and product links. | Initial inspection only. Other routes and viewports remain pending. |
| Physical device | Galaxy S22 interaction and network behavior. | No physical-device test performed in this audit. | Pending. |

No live payment or customer data was modified during this initial audit.

The two recorded M-Pesa attempts inspected had cancelled orders and failed or
cancelled payments. Their recorded callback result codes were 1038 and 1032,
and the stored payment amounts matched their order totals. This does not
establish the cause of the reported insufficient-balance message. Callback
metadata is advisory and final status is reconciled with a provider query.

## Security and communications audit in progress

- Guest order access previously accepted an order reference plus email or phone, including via direct status verification. Local changes require the secret checkout token, an authorized session, or the signed-in owner/staff account. The existing order email contains the secret tracking link. An isolated regression rejects contact-only access; production deployment and browser verification are pending. Customers without their email link must seek support or sign in; a secure recovery flow remains to be designed.
- The existing invoice generation and API paths require further review against verified-payment-only receipt requirements. A paid receipt, independent public verification and one-time collection authorization have not been established by this audit.
- The order-received email was misleadingly described as a receipt and claimed fulfilment had begun before payment. The local template now states when payment is unconfirmed and avoids invented tracking and delivery promises. Isolated rendering tests pass. Delivery reliability, idempotency and production delivery remain unverified.
- The local guest-access fix does not address early cart deletion. The latter remains a critical unresolved payment defect; inventory reservations, duplicate pending orders, guest cart merging and payment finalization must be handled together.
- Full communications, MFA, security, backup, fulfilment and e-commerce scope in the supplied specifications remains unfinished. Do not represent these changes as production completion.

## Further critical findings — 28 November

- Existing PDF generation and owner download could issue documents for unpaid orders. A local payment-record gate now checks paid order state, matching completed payment and completion timestamp before generation, cached download or receipt email. Tests cover unpaid, mismatched, paid, wrong customer and staff paths. This is not a complete secure receipt system or proof that every legacy provider success was correctly validated.
- The guest payment API accepted a public order reference as authorization. Local code now requires the per-order secret. Guest tracking had the same weakness and has been changed locally. Clients using the legacy reference-only API must migrate to the checkout token; local regression coverage passes.
- Order inventory deduction is not reliably idempotent: a repeated paid-order task can consume reservations belonging to another order for the same item. Restoration also lacks locking before its restored flag check. These findings need transaction-safe per-order accounting, migration and concurrency tests before claiming inventory integrity.
- PayPal capture checks a returned custom ID only if present, and does not validate capture currency and amount against a persisted initiation snapshot. Do not treat current PayPal capture as fully verified. A safer reconciliation design and provider-sandbox tests are required.
- Invoice files may be stored as publicly deliverable Cloudinary raw assets. Access-controlled API guards do not revoke any existing public URL. Review actual storage, protect future documents and plan controlled remediation of existing files without deleting customer records.
- SQLite concurrency tests can fail with table locking; PostgreSQL concurrency and migration checks remain required.
- KRA states that persons engaged in business must onboard to eTIMS and issue electronic tax invoices, subject to its published rules. Confirm Malaika Nest's circumstances and existing registration with a qualified Kenyan tax adviser. The store's custom PDF must not be represented as an eTIMS tax invoice. Official source: https://www.kra.go.ke/component/kra_faq/faq/653.


## Checkout and payment hardening

The additive checkout migration records the source cart and cart lines on new
orders. Existing orders retain their prior behavior. Pending orders retain the
bag and block a second checkout on the same bag. Verified payment consumes the
purchased quantities and reserved stock inside an idempotent settlement. A
definitive M-Pesa failure releases the reservation and keeps the bag and form
details for retry. Guest-to-account cart merging waits for active settlement.

PayPal capture requires order ownership or guest authorization, matches the
provider response against the saved order ID, amount and currency, and uses a
stable provider request ID. A PayPal capture whose outcome cannot be confirmed
remains open for reconciliation. Tests use simulated provider responses.

The isolated PostgreSQL 15 regression run exercised migrations and checkout
concurrency. The browser test submitted a local checkout with the provider
unconfigured, then retrieved the same cart and contact name via Return to
checkout. The page fit 360, 768 and 1440 CSS-pixel viewports. The pre-deploy
production backup passed checksum verification and a full archive-read check.
A production provider transaction and a physical-device test remain unverified.

Remaining scope includes private receipt storage and verification, legacy public
receipt URLs, atomic collection authorization, MFA enrollment and enforcement,
transactional email delivery and replay safety, and broader operational and UI
verification.


## Verified releases and remaining work

| Scope | Evidence | Status |
| --- | --- | --- |
| Checkout, guest access and PayPal capture | PR #280, VM a93b1c79. Live tracking and checkout loaded at 360, 768 and 1440 CSS pixels. Isolated PostgreSQL and declined-payment retry tests passed. | Live. Real payment authorization and capture still require an approved provider test. |
| Private payment receipts and order administration | PR #281, VM cded6330. Synthetic private PDF and QR verification passed. Public verification page observed live. The staff order API rejects manual paid status and direct edits. | Live. A VM count found no legacy invoice paths in the database. A separate inventory of unreferenced Cloudinary assets remains open. |
| Manual pickup authorization | PR #282, VM bebb0fd9. Store Manager and guest order tested with a synthetic paid pickup. PostgreSQL verified that two concurrent uses of one code produce one successful collection. The live collection route denied anonymous access. | Live. Pickup location is Likoni. Newly defined prepare and release permissions must be assigned to authorized staff who need them. |
| MFA and staff roles | PR #285, VM a2b1b78f. PostgreSQL tests cover password re-entry, one-time codes, session and staff JWT enforcement after enrolment. An isolated browser sign-in reached Store Manager after a valid authenticator code. | Live for staged enrolment. The production VM had two active staff accounts and zero confirmed devices before rollout. Staff must enrol on their own devices before enforcing MFA for everyone. |
| Transactional communications | PR #283, VM f99ac4af. Registration verification, once-only welcome, order received, verified payment, definitive payment failure, processing, dispatch, delivery and pickup use a durable queue. Production SMTP authentication passed without sending a message. Live confirmation layout fit 360, 768 and 1440 CSS pixels. | Live. Delivery to an approved inbox, provider-confirmed DKIM and bounce or complaint handling remain open. Public DNS had one SPF record and DMARC in monitoring mode. |
| Product image and alternate storefront dependencies | PR #284 deployed Pillow 13.0.0 and limited the image decoders to JPEG, PNG and WebP. PR #287 patched the alternate storefront. GitHub reported zero open critical Dependabot alerts at release. | Live Django dependency patch. The alternate storefront build passed using an isolated CMS database. Other dependency findings remain open. |
| Customer password recovery | PR #286, deployed in VM a2034148. A signed link expires after 15 minutes and can be consumed only once. The reset and session revocation commit together. | Live. Synthetic recovery passed on PostgreSQL. Delivery of the recovery email to an approved inbox remains unverified. |
| Customer, catalogue and operations audit | Earlier related-product fix and checkout widths verified. A complete isolated PostgreSQL restore matched counts for products, orders, email events and migrations. | Full route and device sweep, authorised physical tests, monitoring, and a restore of a production backup in an isolated recovery environment remain open. |

Production deployment backups were written on the VM and passed a complete
archive read and checksum verification. No live provider payment or customer
email was initiated as part of these tests.

### Email delivery operations

The lean VM runs `python manage.py process_transactional_emails --limit 3`
from a separate scheduled job. Check the migration and job after deployment.
`python manage.py process_transactional_emails --status` reports counts without
sending messages or exposing recipients. It is safe to run alongside the worker.
An explicit temporary SMTP rejection permits up to five attempts with backoff.
A timeout, lost worker, or uncertain outcome goes to review. Resolve uncertain
outcomes against provider-side records before initiating any resend. No
historical orders are automatically queued by the migration.

### Staff authenticator rollout

The Store Manager Security page lets existing staff enter their password and
enrol an authenticator. It records successful enrolment in the administrative
audit log. Confirmed devices require a valid one-time code after staff sign-in
for the dashboard, authenticated order views, and staff API access. The shared
deployment leaves `STAFF_MFA_ENFORCE` off while existing staff enrol. After
each active staff account enrols and verifies its recovery arrangements, enable
that setting and verify the sign-in and recovery workflows. An unenrolled
account cannot self-enrol under enforced mode. Provision it through the
controlled staff recovery process.

### Responsive browser evidence

Chromium checked the pre-loved catalogue filter, blanket product page, sign-in,
sign-up, tracking, email confirmation, checkout, and receipt verification at
360, 768 and 1440 CSS pixels. Navigation and the filter worked, with no observed
horizontal overflow on these checks. The blanket's Brown option showed its
assigned photo. Its Pink option needs a verified product photo, so its gallery
shows a placeholder. The sample PDF and isolated pickup browser test use
synthetic data. Physical devices, carrier prompts and mail inbox delivery
require their respective devices, provider approval or test inbox.

The product information layout passed Chromium checks at 360, 768 and 1440
CSS pixels. The cart passed at 320, 360, 768 and 1440 CSS pixels, including
destination changes, coupon application and removal, and pickup selection
carrying into checkout. These checks used a local store and a test coupon.

### Outstanding acceptance items

| Area | Work still open |
| --- | --- |
| Payment and collection | Verify the M-Pesa and PayPal lifecycles with approved provider tests, including the reported pre-PIN failure, reconciliation, refunds and related notifications. Test physical QR scanning and an authorised pickup handover. |
| Staff access | Complete authenticator enrolment before requiring MFA for every staff account. Finish the role-by-role permissions review for fulfilment, support and finance, including who can prepare and release a pickup. |
| Email and tax | Verify inbox delivery and email-client rendering. Confirm DKIM and DMARC alignment, and complete authenticated bounce and complaint handling. Confirm the store's eTIMS setup and integration requirements. |
| Product media | Obtain genuine photos for the pink blanket and the remaining requested angles. Confirm blanket dimensions. Verify the Store Manager upload and publish flow with the production media provider. |
| Storefront quality | Complete the physical Android and iOS/Safari checks, full keyboard and accessibility sweep, SEO verification, and measured Lighthouse and Core Web Vitals baseline. |
| Operations and security | Restore a production backup in an isolated recovery environment. Complete monitoring and alert tests, incident-response rehearsal, legacy media inventory and follow-up on remaining dependency findings. |
### Independent verification pass — 28 November

`docs/QA_REPORT.md` records a separate audit of the committed work: 240 production
route/viewport checks (320–2560 CSS pixels) with zero overflow, broken images, page
errors or failed requests; 190 backend tests and 7 Playwright tests passing; and a
source review of the payment, receipt, collection and authorization claims.

Two concrete defects were fixed in this pass (locally, not yet deployed):

- The legacy PayPal callback and default return URL appended the guest `checkout_token`
  to browser-visible URLs. Authorization now uses the existing server-side session
  grant, with three regression tests.
- The committed Playwright checkout spec targeted the removed Next.js storefront. It
  was replaced with a safe Django checkout smoke test and a reusable responsive suite.

A crafted registration payload cannot grant staff/admin privileges (new regression
test). Remaining risks documented in the QA report include a non-first-class payment
state machine, pooled rather than per-order inventory reservations, raw email tokens
in the outbox key, no unattended email retry sweeper, opt-in staff MFA, and untested
live-provider scenarios.

### Follow-up findings — 28 November (owner-reported)

| Area | Finding | Root cause | Status |
| --- | --- | --- | --- |
| Sign-in page | Dedicated page with its own title and form, but the shared auth art banner stacked above the form at 360 px and read like a shop section. | `account_access.html` reuses the shop frame; `.account-access-art` was visible on small screens. | Fixed locally: art hidden ≤480 px; form is first. Verified at 360/1440 px. |
| Bottom navigation | Home / Shop / Cart / Track. Track should live inside Accounts. | Dock item pointed at `/track/`; account page already had a "Track an order" link. | Fixed locally: fourth dock item is now Account (to `/account/` when signed in, `/account/signin/` otherwise); Track remains in the account page and footer. |
| Confirmation emails | Verification and order emails showed an "MN" monogram instead of the real logo; `data_export_ready` used a 404 URL and the invoice email template was missing. | Template headers never included the brand asset. | Fixed locally: real PNG logo in all 10 customer email templates, added the missing `invoice_email.html`; 2 branding tests pass. Screenshot: `docs/qa-screenshots/email-verify_email-390.png`. |
| Homepage products | "From the shop" was a static 2/4-column grid, not swipeable. | `coast-hscroll` CSS existed but was never applied to the homepage container, and it targeted the wrong card class. | Applied the class with a keyboard-focusable region, corrected card sizing/selector, added a Playwright test. Verified at 360/768/1440 px; no page overflow. **Deployed** in PR #290 (see below). |

All four follow-up items above were merged to `main` in PR #290 (`04ff76dd`) and
deployed by the VM workflow run `46185956882` on 28 November 2026. Post-deploy browser
checks at 360 CSS pixels confirmed the homepage rail, the Account dock item, the
form-first sign-in page and a 200 health response. See `docs/QA_REPORT.md`.
