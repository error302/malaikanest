"""Signed-in customers see their initial instead of a generic account icon."""

from django.contrib.auth import get_user_model
from django.test import TestCase


class AccountInitialTests(TestCase):
    def test_signed_in_header_and_dock_show_initial(self):
        user = get_user_model().objects.create_user(
            email="initial@example.com",
            phone_number="+254700000123",
            password="StrongPass123!",
            first_name="Amina",
        )
        self.client.force_login(user)
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn('class="account-initial"', html)
        self.assertIn('class="dock-account-initial"', html)
        self.assertIn(">A<", html)

    def test_guest_sees_generic_icon_not_an_initial(self):
        response = self.client.get("/")
        html = response.content.decode("utf-8")
        self.assertNotIn('class="account-initial"', html)
        self.assertNotIn('class="dock-account-initial"', html)
