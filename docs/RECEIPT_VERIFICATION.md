# Verifying a Malaika Nest payment receipt

A receipt PDF or screenshot is a **presentation** of a payment, not proof of it.
The authoritative record is the server-side payment and receipt record.
**Receipt verification is performed by an authorized staff member in the Store
Manager dashboard** (`https://malaikanest.com/manage/dashboard/` → *Verify a
receipt*). It is not a public page.

## What each receipt carries (like a banknote)

| Feature | Purpose |
| --- | --- |
| Unique receipt number (`MN-R-…`) | Operational serial, not a secret. |
| 8-character verification code | Short human-readable reference derived from the secret verification token; type it into Store Manager if the QR cannot be scanned. |
| 16-character fingerprint | SHA-256 of canonical receipt facts (receipt number, order number, issue time, total, payment method, provider reference, line items and token hash). Compare it with the value Store Manager shows. |
| QR code | Opens the Store Manager verification panel with the secret in a URL fragment. It contains **no transaction data** and is not proof by itself. Staff sign-in is required. |
| Payment reference | M-Pesa/PayPal reference from the provider where available. |
| Issued timestamp | Africa/Nairobi time (EAT). |

The fingerprint is a server-side integrity check, **not** a standards-compliant
digitally signed PDF or a KRA tax invoice. A forged document cannot be made
valid by its printed codes.

## Staff verification steps

1. Sign in to **Store Manager** and open the **Verify a receipt** panel (or scan
   the receipt QR, which opens the same panel with the code filled in).
2. Enter the full 43-character token from the QR link, or the short 8-character
   verification code printed on the receipt.
3. The endpoint resolves the hashed token against the private receipt record and
   only returns data when the order still has an authoritative completed payment.
4. Compare the returned receipt number, amount, issued time, fingerprint, customer,
   payment method and order status with the document presented. The panel shows a
   **What to compare** checklist next to the form so a less frequent staff member can
   work through the same points in order, including the identity check (name, phone,
   email) that catches a genuine receipt presented by the wrong person.
5. "Refunded" or "requires review" means do not treat the receipt as a valid paid
   receipt. Escalate to a finance administrator; never override payment status.
6. **Verification does not authorize collection.** Use the separate single-use
   pickup code in the collection workflow.

Each verification attempt is rate-limited per staff account and written to the
protected application log with the actor, outcome and request IP (no customer
secrets or tokens).

## What a customer should be told

Customers cannot verify a receipt on the public website. Tell them to contact
`hello@malaikanest.com` or WhatsApp `+254 726 771 321` with the receipt number if
they want confirmation. A QR code can be copied onto a fake PDF, so the staff
verification result — not the scanned square — is authoritative.

## Technical notes

- Staff-only endpoint: `POST /api/v1/orders/admin/receipts/verify/` with
  `IsAdminUser`, session or cookie-JWT authentication, and CSRF protection.
- The old public route `/verify/receipt/` now redirects to the Store Manager and
  returns no receipt data. It keeps old printed links from dead-ending.
- Public receipt downloads still enforce ownership (`authorize_order_access`).
- KRA eTIMS obligations are separate; this commercial receipt is not represented
  as a KRA electronic tax invoice.
