"""Order signal receivers.

Intentionally empty: order confirmation emails must only be sent after the
payment is verified server-side (see apps.payments.mpesa_verification and
apps.payments.paypal, which queue payment_confirmation on verified success).
Emailing at order-creation time wasted quota on unpaid/failed payments.
"""
