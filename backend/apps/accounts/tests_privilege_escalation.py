"""Regression tests: registration must never grant administrative privileges."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

User = get_user_model()


class RegistrationPrivilegeTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_role_and_staff_fields_cannot_be_set_during_registration(self):
        payload = {
            "email": "newcustomer@example.com",
            "phone_number": "0712345678",
            "password": "StrongPass123!",
            "first_name": "New",
            "last_name": "Customer",
            "role": "ADMIN",
            "is_staff": True,
            "is_superuser": True,
            "user_permissions": ["orders.change_order"],
        }
        response = self.client.post("/api/v1/accounts/register/", payload, format="json")
        self.assertIn(response.status_code, (200, 201), response.content[:400])

        user = User.objects.get(email="newcustomer@example.com")
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(user.role, User.ROLE_CUSTOMER)
        self.assertFalse(user.user_permissions.exists())

    def test_customer_cannot_promote_own_profile(self):
        user = User.objects.create_user(
            email="selfpromote@example.com",
            phone_number="+254700000222",
            password="StrongPass123!",
        )
        self.client.force_authenticate(user=user)
        response = self.client.patch(
            "/api/v1/accounts/profile/",
            {"role": "ADMIN", "is_staff": True},
            format="json",
        )
        self.assertIn(response.status_code, (200, 400), response.content[:400])
        user.refresh_from_db()
        self.assertFalse(user.is_staff)
        self.assertEqual(user.role, User.ROLE_CUSTOMER)
