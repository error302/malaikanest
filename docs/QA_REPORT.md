# Malaika Nest — independent QA and engineering report

**Audit date:** 28 November 2026
**Branch:** `codex/storefront-reliability-audit`
**Production:** https://malaikanest.com (read-only smoke tests; no payment or customer email was sent)

This report records **independent verification** of the work already committed by the
previous agent, plus the defects fixed during this pass. It deliberately separates
implemented, tested, deployed and physically verified work. A successful build or a
single rendering check is not treated as proof of a working customer journey.

---

## 1. Initial state

- The branch was already **8 commits ahead** of its base (PRs #280–#287: checkout/cart
  preservation, private receipts, pickup authorization, MFA enrolment, transactional
  email, password recovery, dependency patches).
- `docs/ECOMMERCE_AUDIT.md` honestly recorded substantial **open** items; it did not
  claim complete delivery.
- There was uncommitted, in-progress work reflowing the product-detail information
  section into a two-column desktop layout. It was subsequently committed upstream as
  `5eea29b2` ("Reflow product information and compact the mobile cart"), together with
  cart changes. This pass verified that layout locally at 360 and 1440 CSS pixels.

## 2. Audit checklist (independent verification)

| Route / area | Check | Evidence | Result |
| --- | --- | --- | --- |
| 15 public routes | 16 viewport widths (320–2560) | 240 Playwright route×width checks; DOM assertions for document overflow, broken images, HTTP status, page errors | **Pass** — 0 overflow, 0 broken images, 0 errors, 0 failed requests |
| Homepage / PDP / cart | 360 CSS px (Galaxy S22-class) | `docs/qa-screenshots/home-360.png`, `pdp-360.png`, `cart-360.png` | **Pass** — no clipping, overlapping controls or horizontal scroll |
| PDP desktop | 1440 CSS px | `docs/qa-screenshots/pdp-1440.png` | **Pass** |
| Search | Query submission | `input[name=q]` → `/products/?q=romper` | **Pass** |
| Add to cart | Click, count, reload | Count became 1 and survived refresh; cart page showed the product | **Pass** |
| Related products | Rail + images at 360/768/1440 | Two or more cards share a row; 0 broken images; rail is keyboard-focusable with scroll snapping | **Pass**. Some products have only 1 related item or none; the section is omitted/degrades gracefully, as intended. |
| Browser console | Page errors on affected routes | Playwright `pageerror` capture | **Pass** — none |
| Backend tests | Full Django app suite | `python manage.py test apps` on isolated PostgreSQL | **Pass** — 190 tests OK |
| Standalone admin unit scripts | `test_admin_api/serializer/spa.py` | Run directly with `python <file>` | **Pass** — 12 + 20 + 3 tests OK. Note: they call `settings.configure()` at import time and therefore error if collected by `manage.py test`; run them standalone. |
| Frontend gates | Type check + lint | `npx tsc --noEmit`, `npm run lint` | **Pass** — 0 errors, 0 problems |
| Browser E2E suite | New reusable Playwright suite | `npx playwright test --project=chromium` | **Pass** — 7/7 |

Screenshots are production captures, except the local 360/1440 product-detail reflow
screenshots taken during development (kept in the temp workspace, not committed).

## 3. Defects found and fixed in this pass

### 3.1 Checkout secret exposed in PayPal URLs (P0 security)

**Root cause.** `PayPalService.create_order()` built its default return URL with
`checkout_token=<secret>`, and the legacy `PayPalCallbackView.get()` appended the same
secret to the customer redirect. PayPal return URLs appear in browser history,
`Referer` headers and provider logs; the secret grants guest access to an order.

**Fix.**
- `backend/apps/payments/paypal.py` — the default return URL no longer contains the
  token; a comment documents why.
- `backend/apps/payments/views.py` — the callback grants guest access via the existing
  server-side session cache (`order_token_<receipt>`) and redirects to a clean URL.
- Removed the now-unused `urlencode` import.

The storefront PayPal flow (`views_checkout.py`) already used session-based
authorization; this change brings the legacy API path in line with it. No payment
verification or authorization control was weakened.

**Tests.** `backend/apps/payments/tests_token_safety.py` (3 tests) asserts the provider
return URL, customer redirect and unauthorized callback never contain the secret.
All pass.

### 3.2 Stale end-to-end test targeting a removed architecture

**Root cause.** `frontend/tests/e2e/checkout.spec.ts` targeted the retired Next.js
storefront (`/checkout`, `firstName`/`lastName` fields, `/checkout/success`) and could
never pass against the live Django storefront.

**Fix.** Rewritten as a non-financial Django checkout smoke test: add to cart, reach
`/checkout/`, confirm a KES total is rendered, assert no payment endpoint was hit.
Added `frontend/tests/e2e/storefront-responsive.spec.ts`: 4 viewport tests covering
15 routes plus interaction tests for search, cart persistence and the related rail.
Added Playwright output directories to `frontend/.gitignore`.

**Tests.** All 7 Playwright tests pass against production (read-only + cart only).

### 3.3 Privilege-escalation regression coverage gap

**Root cause.** Registration excludes `role`/`is_staff` in the serializer, but no test
proved that a crafted payload could not escalate privileges.

**Fix.** `backend/apps/accounts/tests_privilege_escalation.py` (2 tests) posts
`role=ADMIN&is_staff=true&is_superuser=true` to registration and attempts a profile
self-promotion. Both are rejected/ignored and the account stays `CUSTOMER`. Both pass.

## 4. Independent source review of the existing payment/security work

A skeptical code review (no reliance on the audit document) found the following.
These are **assessments**, not new changes:

| Area | Verdict | Notes |
| --- | --- | --- |
| Cart preservation until verified payment | Implemented | Checkout reserves only; `settle_paid_checkout` removes only the linked purchased quantities after verified payment. |
| STK initiation ≠ payment | Implemented | Callback is advisory; authoritative provider query with lease, attempt cap and order/amount binding. No "mark paid" administrator endpoint. |
| PayPal capture | Implemented | Validates persisted order ID, amount, currency and mode before capture. Secret-in-URL issue fixed in this pass. |
| Receipts | Implemented | Paid-only gate, 256-bit hashed verification token, private download, minimal public verification. |
| Collection | Implemented | 192-bit single-use code, hashed, 24h expiry, atomic consume with staff permission and audit log. |
| Guest authorization | Implemented after this fix | Token via header/body/session, no secret in URLs produced by the application. |
| Payment state machine | **Partial** | Order transitions are explicit; payment states are ad-hoc strings (`initiated/completed/failed/cancelled`, plus an undeclared `pending`). `EXPIRED`, `UNKNOWN`, `RECONCILIATION_REQUIRED` are not first-class states. |
| Inventory reservations | **Partial** | Reservations are pooled per product/variant, not per order. Settlement checks pooled `reserved >= qty`, so a late-paid order could in principle consume another order's reservation. State guards make this unlikely; no DB-level per-order ledger exists. |
| Email tokens at rest | **Partial** | HMAC-signed and expiring, but the raw token is stored and embedded in the outbox `event_key`. No unattended retry sweeper is scheduled. |
| MFA enforcement | **Partial** | Enrolment and verification are implemented, but `STAFF_MFA_ENFORCE` defaults off. Deliberately staged so owners are not locked out; staff must enrol before enforcement. |
| Rate limiting | **Partial** | Some limits use Django's cache, which can be per-process in the lean deployment; not global across workers. |

## 4a. Follow-up fixes from owner feedback (local, not deployed)

- **Sign-in is its own page** — it already used a dedicated template, title and form;
  the confusion came from the shared brand art banner stacking above the form on
  small screens. The banner is now hidden at ≤480 px and the form leads the page.
  Verified at 360 and 1440 px (`signin-after-360.png`, `signin-after-1440.png`).
- **Mobile dock** — Track replaced by Account; a guest tapping it reaches sign-in,
  a signed-in customer reaches `/account/`. "Track an order" is available inside
  the account page and the footer. Verified by real click in the browser.
- **Email branding** — all 10 customer-facing templates now use the real PNG logo
  at `https://malaikanest.com/static/img/logo.png` (HTTP 200) with correct alt text
  and dimensions instead of an "MN" monogram or a 404 image. Added the previously
  missing `emails/invoice_email.html`. A rendering test covers every template;
  the verification email was rendered in Chromium at 390 px and the logo loaded.
- **Homepage product rail** — the dormant `coast-hscroll` CSS is now applied to
  "From the shop", with the correct card selector, swipe/scroll snapping, safe-area
  padding and a focusable `role="region"`. The catalogue grid is unchanged.
  Verified locally at 360/768/1440 px: rail is horizontally scrollable, cards share
  a row, and the document does not overflow. Production still shows the old grid
  until deployment.

Test totals after these changes: **195 backend tests OK**, **7 Playwright tests pass
against production + 1 skipped (rail, not deployed)**, and the rail test passes when
pointed at the local build. Frontend type check and lint remain clean. Playwright is
configured with a single worker to avoid congesting the live origin, and to ignore
the sandbox proxy's certificate error in the test browser only.

## 5. Verification boundary and blockers

**Verified locally / in isolated environments:** migrations, 190 backend tests, 5 new
security tests, 7 browser tests, frontend type/lint checks, local PDP reflow at two widths.
**Verified against production (read-only):** 240 route×width checks, screenshots,
search, add-to-cart and cart persistence, related rail, console/network.
**Not verified:** real M-Pesa/PayPal financial transactions, email delivery to a real
inbox, physical Galaxy S22/iOS hardware, Firefox/WebKit (binaries unavailable in this
environment), live QR scanning, provider callbacks and reconciliation under real load.

External blockers requiring owner action/authorization:
1. Approved low-value provider test (owner authorizes and enters PIN) for STK success,
   insufficient funds, cancellation, timeout and delayed/duplicate callbacks.
2. Mandatory MFA enforcement after every active staff account enrols.
3. DKIM/DMARC confirmation, bounce/complaint handling and delivery to an approved inbox.
4. Genuine product photos (pink blanket variant, missing angles) and confirmed dimensions.
5. Physical-device/browser checks and a measured Core Web Vitals baseline.
6. Restoration of a production backup in an isolated environment; incident rehearsal.
7. Kenyan eTIMS/tax-invoice applicability confirmed with a qualified adviser.

## 6. Deployment status

The fixes in section 3 are **local changes on this branch**. They have **not** been
deployed to production. Production still runs the previously released code; the
production sweep therefore verifies the pre-fix state. Deployment must follow the
authorized workflow (`/.github/workflows/deploy.yml`) with a verified backup, the full
test suite and post-deploy smoke checks.

## 4b. Follow-up fixes from owner feedback — 29 November (local, not yet deployed)

- **Mobile header accounts icon** hidden at ≤767 px; the bottom dock is the single
  Account entry point. For signed-in customers the header (desktop) and dock
  (mobile) now show the customer's **initial** instead of a generic person icon.
- **Shop by age** in the main navigation is now a plain text control (no pill box);
  the Sort trigger on the catalogue keeps its boundary.
- **Catalogue filters** on mobile were ordered *after* the products while Sort stayed
  above them. The filter panel is now above the results and collapsed by default,
  so both controls sit together at the top of the shop.
- **Receipts** were upgraded using current digital-receipt practice: unique serial,
  8-character verification code, a 16-character fingerprint of canonical receipt
  facts, a larger QR and a clearer paid/line-item/totals layout. Following owner
  feedback, verification was moved **out of the public site** into an authenticated
  Store Manager panel (`POST /api/v1/orders/admin/receipts/verify/`, `IsAdminUser`,
  rate-limited and logged). The old public URL redirects with no data; the old
  standalone template/JS were removed. `docs/RECEIPT_VERIFICATION.md` documents the
  staff workflow and what verification does **not** prove (collection, refunds,
  tax invoices). No cryptographic signature or KRA eTIMS claim is made.

Evidence: 8 targeted tests pass (receipt fingerprint, verification page, account
initial, email branding); production browser inspection documented the filter-order
defect before the fix. These changes were merged in PR #291 and deployed on
29 November 2026 by workflow run `46193354992`. Post-deploy production checks:
10/10 Playwright tests pass with the feature gates enabled, the new logo asset and
verification page return 200, and `storefront-design.css?v=coast29` is served.

### Deployment update — 28 November 2026

PR #290 merged to `main` as `04ff76dd`. The self-hosted VM ran the authorized
`Deploy to Production` workflow (`46185956882`, deploy job succeeded in 2m57s),
pulled `main`, rebuilt and restarted the lean stack, and its container health gate passed.

Production verification after the deploy (Chromium, 360 CSS px):

- Homepage: `.nest-home-products.coast-hscroll` present, horizontally scrollable,
  `overflow-x: auto`, no document overflow, `storefront-design.css?v=coast27` served.
- Bottom dock: Home / Shop / Cart / **Account**.
- `/account/signin/`: art hidden, form first, no console errors, no overflow.
- `https://api.malaikanest.com/api/health/` returned 200 with `database: ok`.
  It reports `redis: degraded`; the lean production stack has no Redis service, so
  this is a pre-existing operational condition, not caused by these changes.

The earlier "local, not deployed" notes in this report describe the state before
that merge and are superseded by this section. No live payment, PIN entry or customer
email was initiated during verification.

Do not represent this report as proof that Malaika Nest is fully secure, compliant or
free of defects. Known limitations above remain open.
