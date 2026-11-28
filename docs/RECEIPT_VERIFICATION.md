# Verifying a Malaika Nest payment receipt

A receipt PDF or screenshot is a **presentation** of a payment. It is not, by
itself, proof that Malaika Nest received money. The authoritative record is the
server-side payment and receipt record at `https://malaikanest.com`.

## What each receipt carries (like a banknote)

| Feature | Purpose |
| --- | --- |
| Unique receipt number (`MN-R-…`) | Operational serial, not a secret. |
| 8-character verification code | Short, human-readable reference derived from the secret verification token. Type it on the verification page if you cannot scan the QR. |
| 16-character fingerprint | SHA-256 of the canonical receipt facts (receipt number, order number, issue time, total, payment method, provider reference, line items and token hash). Compare it with the value the verification page shows. |
| QR code | Opens the official verification page. It carries **no transaction data** — only a link with the secret in a URL fragment, so scanning it cannot "prove" anything on its own. |
| Payment reference | M-Pesa/PayPal reference from the provider where available. |
| Issued timestamp | Africa/Nairobi time (EAT). |

The fingerprint is a server-side integrity check, **not** a formal digitally
signed PDF or a KRA tax invoice. It cannot make a forged document valid; it only
gives you a value to compare against the authoritative record.

## How a customer checks a receipt

1. **Scan the QR code** with a phone camera. Confirm the browser address is
   `https://malaikanest.com/verify/receipt/` before entering anything.
   Alternatively open that address and type the 8-character verification code.
2. The page reports **Verified payment** only when it finds the matching hashed
   token and the order still has an authoritative completed payment.
3. Compare the displayed receipt number, amount, order number, issue time and
   fingerprint with the PDF. Any mismatch means the document is not authentic.
4. If the page reports refunded, requires review, or cannot verify, **do not**
   treat the receipt as paid. Contact `hello@malaikanest.com` or WhatsApp
   `+254 726 771 321` with the receipt number.
5. **Receipts do not authorize collection.** A separate, single-use pickup code
   is issued when an order is ready for collection and is verified by staff.

## What scanning proves and what it does not

- It proves the server holds a matching verified payment for that receipt.
- It does not authorize a refund, account access or goods collection.
- A QR code on a fake PDF can link to the real verification page; the page's
  authoritative data is what matters, not the fact that a QR code scans.
- Never share the full verification token or pickup code publicly.

## Operational notes

- Receipts are generated only after `has_completed_order_payment()` passes.
- Private PDF bytes are stored server-side; the public verification route
  returns only status, receipt number, order number, amount, issue time and
  fingerprint — never customer names, phone numbers or addresses.
- Verification is rate-limited by IP and the page sets `noindex, nofollow`,
  `Referrer-Policy` and no-cache headers.
- KRA eTIMS obligations are separate. This commercial receipt is **not**
  represented as a KRA electronic tax invoice. See `docs/ARCHITECTURE.md`.
