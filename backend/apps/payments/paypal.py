"""
PayPal REST API V2 Integration & Payment Gateway for Malaika Nest.

Supports PayPal wallet checkout and Debit/Credit Card processing via PayPal Orders V2.
Follows the architecture documented in Obsidian Vault (METARDU PayPal v6 Engine).
"""
import base64
import logging
import os
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional
import re

import requests
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from apps.core.outbox import publish_event
from apps.orders.models import Order
from apps.orders.services import OrderService
from .gateway import PaymentGateway
from .models import Payment, PaymentAuditLog

logger = logging.getLogger("apps.payments.paypal")
PAYPAL_ID = re.compile(r"[A-Za-z0-9-]{1,128}")

# Supported PayPal currencies
PAYPAL_SUPPORTED_CURRENCIES = {
    "USD", "EUR", "GBP", "AUD", "CAD", "CHF", "CZK", "DKK",
    "HKD", "HUF", "ILS", "JPY", "MXN", "NOK", "NZD", "PHP",
    "PLN", "SEK", "SGD", "THB", "TWD"
}

# Approximate conversion rate for KES to USD if currency is KES
# (can be overridden via KES_USD_EXCHANGE_RATE env var)
DEFAULT_KES_PER_USD = Decimal("130.00")


class PayPalService:
    """
    Client for PayPal REST Orders V2 API.
    Handles token authentication, order creation, capture, and verification.
    """

    def __init__(
        self,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        mode: Optional[str] = None,
    ):
        self.client_id = client_id or os.getenv("PAYPAL_CLIENT_ID", "").strip()
        self.client_secret = client_secret or os.getenv("PAYPAL_CLIENT_SECRET", "").strip()
        self.mode = mode or os.getenv("PAYPAL_MODE", "sandbox").strip().lower()

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    @property
    def base_url(self) -> str:
        return (
            "https://api-m.sandbox.paypal.com"
            if self.mode == "sandbox"
            else "https://api-m.paypal.com"
        )

    def get_access_token(self) -> str:
        """
        Fetch or retrieve cached OAuth2 Bearer token from PayPal.
        """
        if not self.is_configured:
            raise ValueError("PayPal credentials (PAYPAL_CLIENT_ID / PAYPAL_CLIENT_SECRET) are not configured.")

        cache_key = f"paypal_oauth_token_{self.mode}_{self.client_id[:8]}"
        cached_token = cache.get(cache_key)
        if cached_token:
            return cached_token

        credentials = f"{self.client_id}:{self.client_secret}"
        encoded_creds = base64.b64encode(credentials.encode("utf-8")).decode("utf-8")

        url = f"{self.base_url}/v1/oauth2/token"
        headers = {
            "Authorization": f"Basic {encoded_creds}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        data = {"grant_type": "client_credentials"}

        try:
            resp = requests.post(url, headers=headers, data=data, timeout=15)
            resp.raise_for_status()
            res_data = resp.json()
            access_token = res_data["access_token"]
            expires_in = res_data.get("expires_in", 3600)

            # Cache token for 90% of its expiration time
            cache.set(cache_key, access_token, timeout=max(60, expires_in - 120))
            return access_token
        except Exception as exc:
            logger.error("Failed to obtain PayPal access token in %s mode: %s", self.mode, exc)
            raise RuntimeError(f"PayPal authentication failed: {exc}") from exc

    def convert_amount(self, amount_kes: Decimal) -> tuple[Decimal, str]:
        """
        Converts KES amount to USD (or configured target currency) for PayPal processing.
        Returns (converted_amount, currency_code).
        """
        rate_str = os.getenv("KES_USD_EXCHANGE_RATE", "").strip()
        try:
            rate = Decimal(rate_str) if rate_str else DEFAULT_KES_PER_USD
        except Exception:
            rate = DEFAULT_KES_PER_USD

        usd_amount = (Decimal(str(amount_kes)) / rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return max(usd_amount, Decimal("0.01")), "USD"

    def create_order(
        self,
        order: Order,
        payment: Payment,
        return_url: Optional[str] = None,
        cancel_url: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Calls PayPal POST /v2/checkout/orders to create an order.
        """
        token = self.get_access_token()
        usd_amount, currency = self.convert_amount(Decimal(str(order.total)))

        frontend_url = os.getenv("FRONTEND_URL", "https://malaikanest.com").rstrip("/")
        api_url = os.getenv("BACKEND_URL", "https://api.malaikanest.com").rstrip("/")
        # Never put the guest checkout secret in a URL: PayPal return URLs are
        # visible in browser history, Referer headers and provider logs.
        # Guest access is granted through the server-side session instead.
        ret_url = return_url or f"{api_url}/api/v1/payments/paypal/callback/?order_id={order.id}&receipt={order.receipt_number}"
        can_url = cancel_url or f"{frontend_url}/checkout"

        payload = {
            "intent": "CAPTURE",
            "purchase_units": [
                {
                    "reference_id": f"malaika_order_{order.id}",
                    "description": f"Malaika Nest Order #{order.receipt_number}",
                    "custom_id": f"MALAIKA_{order.id}",
                    "invoice_id": str(order.receipt_number),
                    "amount": {
                        "currency_code": currency,
                        "value": str(usd_amount),
                    },
                }
            ],
            "application_context": {
                "brand_name": "Malaika Nest",
                "landing_page": "NO_PREFERENCE",
                "user_action": "PAY_NOW",
                "return_url": ret_url,
                "cancel_url": can_url,
            },
        }

        url = f"{self.base_url}/v2/checkout/orders"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

        headers["PayPal-Request-Id"] = f"order-{payment.pk.hex}"
        headers["Prefer"] = "return=representation"

        logger.info("Creating PayPal order for Order #%s (KES %s -> USD %s)", order.receipt_number, order.total, usd_amount)
        resp = requests.post(url, headers=headers, json=payload, timeout=20)
        
        if not resp.ok:
            logger.error("PayPal create order failed: %s", resp.status_code)
            raise RuntimeError("PayPal did not create an order.")

        data = resp.json()
        paypal_order_id = data.get("id")

        if not isinstance(paypal_order_id, str) or not PAYPAL_ID.fullmatch(paypal_order_id):
            raise ValueError("PayPal did not return a valid order reference.")
        with transaction.atomic():
            current = Payment.objects.select_for_update().get(pk=payment.pk)
            if current.paypal_transaction_id and current.paypal_transaction_id != paypal_order_id:
                raise ValueError("A PayPal order is already associated with this payment.")
            if not current.paypal_transaction_id:
                current.paypal_transaction_id = paypal_order_id
                current.save(update_fields=["paypal_transaction_id", "updated_at"])
                PaymentAuditLog.objects.create(
                    payment=current, event_type="stk_initiated", source="paypal",
                    payload={
                        "paypal_order_id": paypal_order_id, "amount_usd": str(usd_amount),
                        "currency": currency, "mode": self.mode,
                    },
                    notes="PayPal payment intent saved.",
                )

        return {
            "paypal_order_id": paypal_order_id,
            "status": data.get("status"),
            "amount_usd": str(usd_amount),
            "currency": currency,
            "links": data.get("links", []),
        }

    def capture_order(self, paypal_order_id: str, payment: Payment) -> dict[str, Any]:
        """Capture and verify the provider response against the stored intent."""
        if not isinstance(paypal_order_id, str) or not PAYPAL_ID.fullmatch(paypal_order_id):
            raise ValueError("Invalid PayPal order reference.")

        with transaction.atomic():
            current = Payment.objects.select_for_update().get(pk=payment.pk)
            order = Order.objects.select_for_update().get(pk=current.order_id)
            if current.payment_method not in {"paypal", "card"}:
                raise ValueError("This order does not use PayPal.")
            intent = current.audit_logs.filter(
                source="paypal", event_type="stk_initiated",
                payload__paypal_order_id=paypal_order_id,
            ).first()
            if not intent or intent.payload.get("mode") != self.mode:
                raise ValueError("PayPal order does not match a saved payment intent.")
            if current.status == "completed":
                return self._capture_result(current, order)
            if (current.paypal_transaction_id != paypal_order_id or current.amount != order.total
                    or current.status not in {"pending", "initiated"}
                    or not order.can_transition_to(Order.STATUS_PAID)):
                raise ValueError("This order is not awaiting this PayPal payment.")
            expected_currency = intent.payload.get("currency", "USD")
            try:
                expected_amount = Decimal(intent.payload["amount_usd"])
            except (InvalidOperation, KeyError, TypeError):
                raise ValueError("PayPal payment intent cannot be verified.") from None
            if not expected_amount.is_finite() or expected_amount <= 0 or expected_currency != "USD":
                raise ValueError("PayPal payment intent cannot be verified.")
            current.raw_callback_json = {"paypal_capture_requested": True}
            current.save(update_fields=["raw_callback_json", "updated_at"])

        token = self.get_access_token()
        response = requests.post(
            f"{self.base_url}/v2/checkout/orders/{paypal_order_id}/capture",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "PayPal-Request-Id": f"capture-{payment.pk.hex}",
                "Prefer": "return=representation",
            },
            json={},
            timeout=25,
            allow_redirects=False,
        )
        if not response.ok:
            raise RuntimeError("PayPal has not confirmed the capture.")

        data = response.json()
        if not isinstance(data, dict) or data.get("id") != paypal_order_id:
            raise ValueError("PayPal response does not match the saved payment intent.")
        if data.get("status") != "COMPLETED":
            return {"status": "pending", "detail": "PayPal has not confirmed the capture."}
        units = data.get("purchase_units")
        if not isinstance(units, list) or len(units) != 1 or not isinstance(units[0], dict):
            raise ValueError("PayPal did not return the expected purchase unit.")
        unit = units[0]
        if unit.get("custom_id") != f"MALAIKA_{order.pk}":
            raise ValueError("PayPal order does not match local order reference.")
        captures = (unit.get("payments") or {}).get("captures")
        if not isinstance(captures, list) or len(captures) != 1 or not isinstance(captures[0], dict):
            raise ValueError("PayPal did not return the expected capture.")
        capture = captures[0]
        capture_id = capture.get("id")
        amount = capture.get("amount") or {}
        try:
            confirmed_amount = Decimal(amount.get("value", ""))
        except (InvalidOperation, TypeError):
            raise ValueError("PayPal did not return a valid capture amount.") from None
        if (
            not isinstance(capture_id, str) or not PAYPAL_ID.fullmatch(capture_id)
            or capture.get("status") != "COMPLETED" or amount.get("currency_code") != expected_currency
            or not confirmed_amount.is_finite() or confirmed_amount != expected_amount
        ):
            raise ValueError("PayPal capture does not match the saved payment intent.")

        with transaction.atomic():
            current = Payment.objects.select_for_update().get(pk=payment.pk)
            order = Order.objects.select_for_update().get(pk=current.order_id)
            if current.status == "completed":
                return self._capture_result(current, order)
            if not order.can_transition_to(Order.STATUS_PAID) or order.total != current.amount:
                raise ValueError("This captured payment requires staff reconciliation.")

            current.status = "completed"
            current.paypal_transaction_id = capture_id
            current.completed_at = timezone.now()
            current.raw_callback_json = {
                "paypal_order_id": paypal_order_id, "capture_id": capture_id,
                "currency": expected_currency, "amount": str(confirmed_amount),
            }
            current.save(update_fields=[
                "status", "paypal_transaction_id", "completed_at", "raw_callback_json", "updated_at",
            ])
            order.payment_method = current.payment_method
            order.transaction_id = capture_id if len(capture_id) <= 100 else f"paypal:{current.pk}"
            order.save(update_fields=["payment_method", "transaction_id", "updated_at"])
            order.transition_to(Order.STATUS_PAID, publish=False)
            PaymentAuditLog.objects.create(
                payment=current, event_type="callback_completed", source="paypal",
                payload=current.raw_callback_json, notes="PayPal capture verified.",
            )
            OrderService.settle_verified_payment(order)
            publish_event("order", order.pk, "order.paid", {"order_id": str(order.pk)})
            from apps.core.transactional_email import queue

            queue("payment_confirmation", order.pk)
            return self._capture_result(current, order)

    @staticmethod
    def _capture_result(payment, order):
        return {
            "status": "completed",
            "paypal_transaction_id": payment.paypal_transaction_id,
            "order_id": order.pk,
            "receipt_number": order.receipt_number,
        }


class PayPalGateway(PaymentGateway):
    """Concrete gateway strategy for PayPal wallet."""

    def __init__(self, **kwargs):
        self.service = PayPalService()

    def initiate(self, payment: Payment, **kwargs) -> dict[str, Any]:
        return self.service.create_order(
            order=payment.order,
            payment=payment,
            return_url=kwargs.get("return_url"),
            cancel_url=kwargs.get("cancel_url"),
        )

    def verify(self, payment: Payment, **kwargs) -> dict[str, Any]:
        return {
            "status": payment.status,
            "paypal_transaction_id": payment.paypal_transaction_id,
        }

    def cancel(self, payment: Payment, **kwargs) -> dict[str, Any]:
        with transaction.atomic():
            p = Payment.objects.select_for_update().get(pk=payment.pk)
            p.status = "cancelled"
            p.save(update_fields=["status", "updated_at"])
        return {"status": "cancelled"}


class CardGateway(PaymentGateway):
    """Concrete gateway strategy for Debit/Credit Card (processed via PayPal Orders v2)."""

    def __init__(self, **kwargs):
        self.service = PayPalService()

    def initiate(self, payment: Payment, **kwargs) -> dict[str, Any]:
        return self.service.create_order(
            order=payment.order,
            payment=payment,
            return_url=kwargs.get("return_url"),
            cancel_url=kwargs.get("cancel_url"),
        )

    def verify(self, payment: Payment, **kwargs) -> dict[str, Any]:
        return {
            "status": payment.status,
            "paypal_transaction_id": payment.paypal_transaction_id,
        }

    def cancel(self, payment: Payment, **kwargs) -> dict[str, Any]:
        with transaction.atomic():
            p = Payment.objects.select_for_update().get(pk=payment.pk)
            p.status = "cancelled"
            p.save(update_fields=["status", "updated_at"])
        return {"status": "cancelled"}
