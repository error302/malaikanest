"""Public PWA resources. Never cache personalized pages or transactions."""
import re
from pathlib import Path

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_GET

@require_GET
def manifest(request):
    return JsonResponse({
        "id": "/", "name": "Malaika Nest", "short_name": "Malaika Nest",
        "start_url": "/", "scope": "/", "display": "standalone",
        "background_color": "#ffffff", "theme_color": "#12324a",
        "icons": [{"src": f"/static/img/pwa-{size}.png", "sizes": f"{size}x{size}", "type": "image/png", "purpose": "any"} for size in (192, 512)],
    }, content_type="application/manifest+json")

@require_GET
def service_worker(request):
    worker = Path(__file__).with_name("static") / "storefront" / "sw.js"
    response = HttpResponse(worker.read_text(encoding="utf-8"), content_type="application/javascript")
    response["Cache-Control"] = "no-cache"
    return response


@require_GET
def asset_links(request):
    fingerprints = sorted({
        value.strip().upper()
        for value in settings.PLAY_APP_SIGNING_SHA256.split(",")
        if re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){31}[0-9A-Fa-f]{2}", value.strip())
    })
    statements = []
    if request.get_host() == "malaikanest.com" and fingerprints:
        statements.append({
            "relation": ["delegate_permission/common.handle_all_urls"],
            "target": {
                "namespace": "android_app",
                "package_name": "com.malaikanest.shop",
                "sha256_cert_fingerprints": fingerprints,
            },
        })
    response = JsonResponse(statements, safe=False, status=200 if statements else 404)
    response["Cache-Control"] = "no-cache"
    return response
