from django.test import SimpleTestCase, override_settings
from django.urls import reverse


@override_settings(ALLOWED_HOSTS=["malaikanest.com", "api.malaikanest.com", "testserver"])
class PlayAssetLinksTests(SimpleTestCase):
    @override_settings(PLAY_APP_SIGNING_SHA256="")
    def test_unconfigured_site_does_not_assert_a_signing_identity(self):
        response = self.client.get(reverse("storefront:asset_links"), HTTP_HOST="malaikanest.com")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), [])

    @override_settings(PLAY_APP_SIGNING_SHA256=":".join(["ab"] * 32) + ", invalid")
    def test_only_canonical_origin_serves_the_play_signing_identity(self):
        url = reverse("storefront:asset_links")
        response = self.client.get(url, HTTP_HOST="malaikanest.com")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [{
            "relation": ["delegate_permission/common.handle_all_urls"],
            "target": {
                "namespace": "android_app",
                "package_name": "com.malaikanest.shop",
                "sha256_cert_fingerprints": [":".join(["AB"] * 32)],
            },
        }])
        self.assertEqual(self.client.get(url, HTTP_HOST="api.malaikanest.com").status_code, 404)
