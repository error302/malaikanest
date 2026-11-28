"""Every customer-facing email must carry the real Malaika Nest logo."""

from django.template.loader import render_to_string
from django.test import SimpleTestCase

LOGO_URL = "https://malaikanest.com/static/storefront/logo-email.png"

class SafeObject:
    """Renders any template lookup as an empty string without raising."""

    def __getattr__(self, _name):
        return ""


CONTEXT = {
    "order": SafeObject(),
    "invoice": SafeObject(),
    "user": SafeObject(),
    "customer_name": "Test Customer",
    "company_name": "Malaika Nest",
    "title": "Test notification",
    "description": "A test notification.",
    "total": 1000,
    "subtotal": 1000,
    "items": [],
}

TEMPLATES = [
    "verify_email.html",
    "order_confirmation.html",
    "payment_confirmation.html",
    "order_shipped.html",
    "order_delivered.html",
    "review_request.html",
    "abandoned_cart.html",
    "data_export_ready.html",
    "transactional_update.html",
    "invoice_email.html",
]


class EmailBrandingTests(SimpleTestCase):
    def test_customer_emails_include_real_logo(self):
        for name in TEMPLATES:
            with self.subTest(template=name):
                html = render_to_string(f"emails/{name}", CONTEXT)
                self.assertIn(LOGO_URL, html)
                self.assertIn('alt="Malaika Nest"', html)

    def test_footer_uses_the_mombasa_business_location(self):
        for name in TEMPLATES:
            with self.subTest(template=name):
                html = render_to_string(f"emails/{name}", CONTEXT)
                self.assertIn("Likoni, Mombasa, Kenya", html)
                self.assertNotIn("Nairobi, Kenya", html)

    def test_no_broken_or_placeholder_logo_urls(self):
        for name in TEMPLATES:
            with self.subTest(template=name):
                html = render_to_string(f"emails/{name}", CONTEXT)
                self.assertNotIn("mn-logo.png", html)
                self.assertNotIn("original-malaika-logo.webp", html)
