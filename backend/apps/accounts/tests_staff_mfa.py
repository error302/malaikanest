from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django_otp.oath import totp
from django_otp.plugins.otp_totp.models import TOTPDevice
from rest_framework_simplejwt.tokens import AccessToken


@override_settings(STAFF_MFA_ENFORCE=False)
class StaffMfaTests(TestCase):
    def setUp(self):
        self.password = "isolated-staff-password"
        self.staff = get_user_model().objects.create_superuser(
            email="mfa-staff@example.test", phone_number="+254700009284", password=self.password,
        )
        self.security = reverse("staff-mfa")
        self.dashboard = reverse("admin-dashboard")
        self.staff_api = "/api/products/admin/products/"

    def test_enrolment_requires_password_and_blocks_other_sessions(self):
        self.client.force_login(self.staff)
        other = Client()
        other.force_login(self.staff)
        self.assertEqual(self.client.get(self.security).status_code, 200)
        self.assertEqual(self.client.post(self.security, {"action": "start", "password": "wrong"}).status_code, 400)
        self.assertFalse(TOTPDevice.objects.filter(user=self.staff).exists())
        self.assertRedirects(self.client.post(self.security, {"action": "start", "password": self.password}), self.security)
        self.assertContains(self.client.get(self.security), "Authenticator setup QR code")
        device = TOTPDevice.objects.get(user=self.staff)
        self.assertFalse(device.confirmed)
        self.assertNotContains(other.get(self.security), "Authenticator setup QR code")
        code = f"{totp(device.bin_key):06d}"
        self.assertRedirects(self.client.post(self.security, {"code": code}), self.dashboard, fetch_redirect_response=False)
        device.refresh_from_db()
        self.assertTrue(device.confirmed)
        self.assertEqual(self.client.get(self.staff_api).status_code, 200)
        self.assertEqual(other.get(self.staff_api).status_code, 403)
        self.assertRedirects(other.get(self.dashboard), self.security)
        self.assertEqual(other.post(self.security, {"code": code}).status_code, 400)

    def test_staff_jwt_alone_cannot_access_after_enrolment(self):
        TOTPDevice.objects.create(user=self.staff, confirmed=True)
        access = AccessToken.for_user(self.staff)
        access["token_version"] = self.staff.token_version
        self.assertEqual(self.client.get(self.staff_api, HTTP_AUTHORIZATION=f"Bearer {access}").status_code, 403)
        self.client.cookies["access_token"] = str(access)
        self.assertEqual(self.client.get(self.staff_api).status_code, 403)

    @override_settings(STAFF_MFA_ENFORCE=True)
    def test_enforcement_keeps_unenrolled_staff_out_without_affecting_customers(self):
        self.client.force_login(self.staff)
        self.assertRedirects(self.client.get(self.dashboard), self.security)
        self.assertEqual(self.client.get(self.staff_api).status_code, 403)
        self.assertEqual(self.client.post(self.security, {"action": "start", "password": self.password}).status_code, 403)
        self.client.post(reverse("storefront:signout"))
        customer = get_user_model().objects.create_user("mfa-shopper@example.test", "+254700009285")
        self.client.force_login(customer)
        self.assertEqual(self.client.get(reverse("storefront:account")).status_code, 200)
        self.assertEqual(self.client.get(self.security).status_code, 403)
