import logging
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views import View
from django.utils.cache import add_never_cache_headers

from apps.orders.models import Order, PickupCollection, get_delivery_fee_for_region
from apps.orders.services import CheckoutInProgress, OrderService
from apps.payments.models import Payment
from apps.payments.services import PaymentService, StkInitiationUncertain, normalize_phone
from .views_cart import get_free_shipping_threshold, get_or_create_cart

logger = logging.getLogger(__name__)

BUY_GOODS_TILL_NUMBER = "3370347"


def authorize_order_access(request, order: Order) -> bool:
    """
    Validates whether the requester is authorized to view this order.
    1. Authenticated owner: request.user == order.user.
    2. Staff user: request.user.is_staff.
    3. Guest secret: request.GET.get('token') == order.checkout_token.
    4. Session token cache.
    """
    if request.user.is_authenticated and (request.user.is_staff or order.user_id == request.user.pk):
        return True
    if order.user_id is not None:
        return False

    # 1. URL or payload token
    token = (request.GET.get("token") or request.POST.get("token") or "").strip()
    if token and constant_time_compare(token, order.checkout_token):
        request.session[f"order_token_{order.receipt_number}"] = order.checkout_token
        return True

    # 2. Browser session cache
    if request.session.get(f"order_token_{order.receipt_number}") == order.checkout_token:
        return True

    return False


class CheckoutView(View):
    """
    Renders checkout form and creates orders with atomic inventory reservation and payment routing.
    """
    def get(self, request):
        cart = get_or_create_cart(request)
        items = cart.items.select_related("product", "variant").all()
        if not items.exists():
            messages.info(request, "Your shopping bag is empty. Please add items before checking out.")
            return redirect("storefront:cart")

        # Recompute from current catalogue prices so a price change between
        # add-to-cart and checkout can never silently change the charged total
        # (orders/services.py re-prices authoritatively at order time too).
        subtotal = Decimal("0.00")
        for item in items:
            unit = item.product.price
            if item.variant_id and item.variant:
                unit = unit + (item.variant.price_modifier or Decimal("0.00"))
            item.checkout_unit_price = unit
            subtotal += unit * item.quantity
        subtotal = subtotal.quantize(Decimal("0.01"))
        # If the stored cart line prices drifted, tell the customer.
        if cart.subtotal_amount() != subtotal:
            messages.info(request, "Some prices in your bag have been updated to the latest amounts.")
        discount = cart.discount_amount()
        free_shipping_threshold = get_free_shipping_threshold()
        form = request.session.pop("checkout_form", None)
        if form is None:
            user = request.user
            form = {
                "shipping_name": user.full_name,
                "shipping_phone": user.phone_number,
                "guest_email": user.email,
            } if user.is_authenticated else {}
        regions = {
            "mombasa_pickup": "Pick up in Likoni",
            "mombasa": "Mombasa delivery",
            "nairobi": "Nairobi delivery",
            "upcountry": "Other locations in Kenya",
        }
        region_fees = {region: str(get_delivery_fee_for_region(region)) for region in regions}
        default_region = form.get("delivery_region") or cart.delivery_region
        if default_region not in regions:
            default_region = "nairobi"

        if subtotal >= free_shipping_threshold and subtotal > 0:
            delivery_fee = Decimal("0.00")
            free_shipping_qualified = True
        else:
            delivery_fee = Decimal(region_fees[default_region])
            free_shipping_qualified = False

        # Round to whole KES so the displayed total equals the STK charge.
        total = (max(Decimal("0.00"), subtotal - discount) + delivery_fee).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )

        context = {
            "cart": cart,
            "items": items,
            "subtotal": subtotal,
            "discount": discount,
            "delivery_fee": delivery_fee,
            "total": total,
            "free_shipping_qualified": free_shipping_qualified,
            "free_shipping_threshold": free_shipping_threshold,
            "region_fees": region_fees,
            "regions": regions,
            "default_region": default_region,
            # Values typed before a failed validation, so the customer never
            # has to retype the whole form after one mistake.
            "form": form,
            "form_errors": request.session.pop("checkout_form_errors", None) or {},
        }
        response = render(request, "storefront/checkout.html", context)
        add_never_cache_headers(response)
        return response

    def post(self, request):
        cart = get_or_create_cart(request)
        if not cart.items.exists():
            messages.error(request, "Your shopping bag is empty.")
            return redirect("storefront:cart")

        # Collect user input
        shipping_name = request.POST.get("shipping_name", "").strip()
        shipping_phone = request.POST.get("shipping_phone", "").strip()
        guest_email = request.POST.get("guest_email", "").strip().lower()
        shipping_address = request.POST.get("shipping_address", "").strip()
        shipping_city = request.POST.get("shipping_city", "").strip()
        shipping_county = request.POST.get("shipping_county", "").strip()
        delivery_region = request.POST.get("delivery_region", "nairobi").strip()
        payment_method = request.POST.get("payment_method", "mpesa").strip()
        notes = request.POST.get("notes", "").strip()
        is_gift = bool(request.POST.get("is_gift"))
        gift_message = request.POST.get("gift_message", "").strip()

        # Snapshot of everything typed, kept in the session so a validation
        # mistake never makes the customer retype the whole form.
        form_values = {
            "shipping_name": shipping_name,
            "shipping_phone": shipping_phone,
            "guest_email": guest_email,
            "shipping_address": shipping_address,
            "shipping_city": shipping_city,
            "shipping_county": shipping_county,
            "delivery_region": delivery_region,
            "payment_method": payment_method,
            "mpesa_phone": request.POST.get("mpesa_phone", "").strip(),
            "notes": notes,
            "is_gift": "1" if is_gift else "",
            "gift_message": gift_message,
        }

        def fail(field, message):
            request.session["checkout_form"] = form_values
            request.session["checkout_form_errors"] = {field: message}
            return redirect("storefront:checkout")

        if payment_method not in {"mpesa", "paypal"}:
            return fail("payment_method", "Choose M-Pesa STK Push or PayPal.")

        paypal = None
        if payment_method == "paypal":
            from apps.payments.paypal import PayPalGateway

            paypal = PayPalGateway()
            service = paypal.service
            if not (service.client_id and service.client_secret) or (not settings.DEBUG and service.mode != "live"):
                return fail("payment_method", "PayPal is currently unavailable. Please choose M-Pesa STK Push.")

        is_store_pickup = delivery_region == "mombasa_pickup"
        if is_store_pickup:
            if not shipping_address:
                shipping_address = "Store Pickup — Tawakal Toto Wear, Likoni, Mombasa"
            if not shipping_city:
                shipping_city = "Mombasa"
            if not shipping_county:
                shipping_county = "Mombasa"

        # Validation
        if not shipping_name:
            return fail("shipping_name", "Please provide your full name.")

        if not shipping_phone:
            return fail("shipping_phone", "Please provide a valid contact phone number.")
        try:
            shipping_phone = normalize_phone(shipping_phone)
        except ValueError:
            return fail("shipping_phone", "That phone number looks wrong. Use 07XXXXXXXX or +2547XXXXXXXX.")

        mpesa_phone = shipping_phone
        if payment_method == "mpesa" and form_values["mpesa_phone"]:
            try:
                mpesa_phone = normalize_phone(form_values["mpesa_phone"])
            except ValueError:
                return fail("mpesa_phone", "Enter a valid M-Pesa number or leave it blank to use your contact number.")

        if not request.user.is_authenticated and not guest_email:
            return fail("guest_email", "Please provide an email address for order confirmation and receipts.")

        if not is_store_pickup and not shipping_address:
            return fail("shipping_address", "Please provide your delivery address or building / estate.")

        user = request.user if request.user.is_authenticated else None
        user_email = user.email if user else guest_email

        try:
            # Process checkout and reserve inventory atomically
            order = OrderService.process_checkout(
                cart=cart,
                user=user,
                guest_email=user_email,
                guest_phone=shipping_phone,
                coupon=cart.coupon,
                delivery_region=delivery_region,
                is_gift=is_gift,
                gift_message=gift_message,
                shipping_name=shipping_name,
                shipping_phone=shipping_phone,
                shipping_address=shipping_address,
                shipping_city=shipping_city or delivery_region.title(),
                shipping_county=shipping_county or delivery_region.title(),
                notes=notes,
                payment_method=payment_method,
            )
            request.session[f"order_token_{order.receipt_number}"] = order.checkout_token
            request.session["checkout_form"] = form_values
            request.session["checkout_form_order_id"] = str(order.pk)

        except CheckoutInProgress as exc:
            if authorize_order_access(request, exc.order):
                messages.info(request, str(exc))
                return redirect("storefront:order_status", receipt_number=exc.order.receipt_number)
            return fail("order", str(exc))
        except ValueError as exc:
            logger.warning("Checkout failed for cart #%s: %s", cart.id, str(exc))
            request.session["checkout_form"] = form_values
            request.session["checkout_form_errors"] = {"order": str(exc)}
            return redirect("storefront:checkout")
        except Exception as exc:
            logger.exception("Unexpected error in process_checkout: %s", exc)
            return fail("order", "An unexpected error occurred while placing your order. Please try again.")

        # Handle chosen payment method
        status_url = reverse("storefront:order_status", kwargs={"receipt_number": order.receipt_number})

        if payment_method == "mpesa":
            payment, _ = Payment.objects.get_or_create(
                order=order,
                defaults={
                    "amount": order.total,
                    "payment_method": "mpesa",
                    "phone_number": mpesa_phone,
                    "status": "initiated",
                },
            )

            # Try STK Push
            try:
                PaymentService.initiate_mpesa_stk(payment, mpesa_phone)
            except StkInitiationUncertain:
                return redirect(status_url)
            except ValueError:
                try:
                    OrderService.cancel_order(order)
                except ValueError:
                    messages.info(request, "Check the status of this order before trying to pay again.")
                else:
                    messages.info(request, "The M-Pesa prompt could not be started. Your items are still in your bag.")
            return redirect(status_url)

        if paypal:
            # PayPal wallet / cards: create the payment record and send the
            # customer to PayPal to approve, then capture on the way back.
            payment, _ = Payment.objects.get_or_create(
                order=order,
                payment_method="paypal",
                defaults={"status": "pending", "amount": order.total},
            )
            try:
                return_url = reverse("storefront:paypal_return") + "?" + urlencode({"receipt": order.receipt_number})
                result = paypal.initiate(
                    payment,
                    return_url=request.build_absolute_uri(return_url),
                    cancel_url=request.build_absolute_uri(status_url),
                )
            except Exception as exc:
                logger.exception("PayPal initiate failed for order %s: %s", order.receipt_number, exc)
                messages.error(request, "PayPal payment could not be started. Contact the shop about this order.")
                return redirect(status_url)

            approval_url = next(
                (link.get("href") for link in result.get("links", []) if link.get("rel") in {"approve", "payer-action"} and link.get("href")),
                None,
            )
            if not approval_url:
                messages.error(request, "PayPal did not return an approval link. Please try again.")
                return redirect(status_url)
            return redirect(approval_url)

        # Fallback redirect
        return redirect(status_url)


class PayPalReturnView(View):
    """
    Captures authorized PayPal payment when redirected back from PayPal.
    Enforces session/owner authorization so an attacker cannot probe arbitrary receipts
    or receive an order's secret checkout token.
    """
    def get(self, request):
        receipt_number = (request.GET.get("receipt") or "").strip()
        paypal_order_id = (request.GET.get("token") or "").strip()

        if not receipt_number or not paypal_order_id:
            messages.error(request, "Invalid payment return parameters.")
            return redirect("storefront:home")

        order = Order.objects.filter(receipt_number__iexact=receipt_number).first()
        if not order:
            messages.error(request, "Order not found.")
            return redirect("storefront:home")

        # G01 Security Check: Caller must be the authenticated owner or hold the session token
        session_token = request.session.get(f"order_token_{order.receipt_number}")
        is_owner = (request.user.is_authenticated and order.user == request.user)
        is_session_auth = bool(order.user_id is None and session_token and session_token == order.checkout_token)

        if not (is_owner or is_session_auth):
            logger.warning(
                "Unauthorized PayPal return attempt for order %s from IP %s",
                order.receipt_number,
                request.META.get("REMOTE_ADDR"),
            )
            messages.error(request, "Unauthorized payment return request.")
            # NEVER leak the checkout_token or redirect to order_status on unauthorized access!
            return redirect("storefront:home")

        payment = Payment.objects.filter(order=order, payment_method="paypal").order_by("-created_at").first()
        if not payment:
            messages.error(request, "Payment record not found.")
            return redirect(reverse("storefront:order_status", kwargs={"receipt_number": order.receipt_number}))

        if payment.status == "completed":
            return redirect(reverse("storefront:order_status", kwargs={"receipt_number": order.receipt_number}))
        if payment.paypal_transaction_id != paypal_order_id:
            messages.error(request, "This PayPal payment does not match the order.")
            return redirect(reverse("storefront:order_status", kwargs={"receipt_number": order.receipt_number}))

        try:
            from apps.payments.paypal import PayPalService
            paypal_service = PayPalService()
            result = paypal_service.capture_order(paypal_order_id, payment)
            if result.get("status") == "completed":
                messages.success(request, "PayPal payment confirmed. Thank you for your order.")
            else:
                messages.info(request, "PayPal has not confirmed this payment.")
            # Ensure authorized session is set so order_status can be viewed without token in URL
            request.session[f"order_token_{order.receipt_number}"] = order.checkout_token
        except Exception as exc:
            logger.exception("PayPal capture failed for order %s: %s", order.receipt_number, exc)
            messages.error(request, "PayPal payment capture encountered an issue. Our team has been notified.")

        # Redirect cleanly using session-based authorization (NO token in query string)
        return redirect(reverse("storefront:order_status", kwargs={"receipt_number": order.receipt_number}))


class OrderStatusView(View):
    """
    Displays the live status of an order, M-Pesa PIN prompt modal or Till fallback instructions.
    """
    def get(self, request, receipt_number):
        order = (
            Order.objects.select_related("coupon")
            .prefetch_related("items__product")
            .filter(receipt_number__iexact=receipt_number)
            .first()
        )
        if not order and receipt_number.isdigit():
            order = (
                Order.objects.select_related("coupon")
                .prefetch_related("items__product")
                .filter(pk=int(receipt_number))
                .first()
            )
        if not order:
            raise Http404("Order not found")

        if not authorize_order_access(request, order):
            return render(
                request,
                "storefront/order_verify.html",
                {"order": order, "receipt_number": receipt_number},
            )

        if request.GET.get("token"):
            response = redirect("storefront:order_status", receipt_number=order.receipt_number)
            response["Referrer-Policy"] = "no-referrer"
            add_never_cache_headers(response)
            return response

        payment = Payment.objects.filter(order=order).order_by("-created_at").first()

        state = customer_payment_state(order, payment)
        if state == "confirmed" and request.session.get("checkout_form_order_id") == str(order.pk):
            request.session.pop("checkout_form", None)
            request.session.pop("checkout_form_order_id", None)

        context = {
            "order": order,
            "items": order.items.all(),
            "payment": payment,
            "pickup": PickupCollection.objects.filter(order=order).first(),
            "payment_state": state,
            "can_retry": order.status == Order.STATUS_CANCELLED and order.inventory_restored and not order.paid_at,
            "is_paid": state == "confirmed",
            "show_till_instructions": state == "manual",
            "till_number": BUY_GOODS_TILL_NUMBER,
            "whatsapp_order_link": (
                f"https://wa.me/254726771321?text=Hello%20Malaika%20Nest%2C%20I%20am%20inquiring%20about%20Order%20{order.receipt_number}"
            ),
        }
        response = render(request, "storefront/order_status.html", context)
        add_never_cache_headers(response)
        return response

    def post(self, request, receipt_number):
        order = Order.objects.filter(receipt_number__iexact=receipt_number).first()
        if not order and receipt_number.isdigit():
            order = Order.objects.filter(pk=int(receipt_number)).first()
        if not order:
            raise Http404("Order not found")
        if authorize_order_access(request, order):
            # Session is authorized; redirect without exposing secret token in query string
            return redirect(reverse("storefront:order_status", kwargs={"receipt_number": order.receipt_number}))
        return render(
            request,
            "storefront/order_verify.html",
            {
                "order": order,
                "receipt_number": receipt_number,
                "verify_error": "This order could not be verified. Use the secure link in your order email or sign in to your account.",
            },
            status=403,
        )


class OrderLookupView(View):
    """
    Order lookup for account owners and holders of the secret checkout token.
    Includes rate-limiting (throttling) and uniform error responses to prevent enumeration.
    """
    def get(self, request):
        return render(request, "storefront/order_lookup.html")

    def post(self, request):
        from apps.core.utils import get_client_ip
        from django.core.cache import cache

        client_ip = get_client_ip(request)
        throttle_key = f"order_lookup_throttle_{client_ip}"
        attempts = cache.get(throttle_key, 0)
        if attempts >= 8:
            messages.error(request, "Too many lookup attempts. Please wait a moment before trying again.")
            return render(request, "storefront/order_lookup.html", status=429)

        cache.set(throttle_key, attempts + 1, timeout=60)

        order_ref = request.POST.get("order_ref", "").strip().upper()
        contact = request.POST.get("contact", "").strip()

        if not order_ref or (not contact and not request.user.is_authenticated):
            messages.error(request, "Please enter your order number and secure order access code.")
            return render(request, "storefront/order_lookup.html", {"order_ref": order_ref})

        if order_ref.isdigit():
            order = Order.objects.filter(pk=int(order_ref)).first()
        else:
            order = Order.objects.filter(receipt_number__iexact=order_ref).first()

        is_match = bool(order and (
            (request.user.is_authenticated and (request.user.is_staff or order.user_id == request.user.pk))
            or (order.user_id is None and constant_time_compare(contact, order.checkout_token))
        ))

        if is_match and order:
            # Grant access via secure session cache; do NOT expose token in query string
            request.session[f"order_token_{order.receipt_number}"] = order.checkout_token
            return redirect(reverse("storefront:order_status", kwargs={"receipt_number": order.receipt_number}))

        # Uniform error message: prevents receipt enumeration by returning the same error whether
        # the order reference does not exist or the contact does not match
        messages.error(
            request,
            "We could not verify this order. Use the secure link in your order email or sign in to your account."
        )
        return render(request, "storefront/order_lookup.html", {"order_ref": order_ref})


def customer_payment_state(order, payment):
    if order.status in {"paid", "processing", "shipped", "delivered"}:
        if (
            order.paid_at and payment and payment.status == "completed" and payment.completed_at
            and payment.amount == order.total and payment.payment_method == order.payment_method
        ):
            return "confirmed"
        return "review"
    if order.status == "refunded":
        return "closed"
    if order.status == "cancelled":
        if payment and payment.payment_method == "mpesa" and payment.status in {"cancelled", "failed"}:
            return payment.status
        return "closed"
    if order.payment_method == "till":
        return "manual"
    if payment and payment.payment_method == "paypal" and isinstance(payment.raw_callback_json, dict):
        if payment.raw_callback_json.get("paypal_capture_requested"):
            return "review"
    if payment and payment.payment_method == "mpesa":
        if payment.mpesa_issue in {"initiation_unknown", "intent_mismatch", "duplicate_receipt", "query_attempts_exhausted"}:
            return "review"
        if payment.status in {"failed", "cancelled"}:
            return payment.status
        if payment.checkout_request_id:
            return "pending"
    return "awaiting"


class OrderStatusPollView(View):
    def get(self, request, receipt_number):
        order = Order.objects.filter(receipt_number=receipt_number).first()
        session_token = request.session.get(f"order_token_{receipt_number}")
        if not order or not (
            (request.user.is_authenticated and (request.user.is_staff or order.user_id == request.user.pk))
            or (order.user_id is None and session_token and session_token == order.checkout_token)
        ):
            return JsonResponse({"error": "Order not found"}, status=404)
        payment = Payment.objects.filter(order=order).first()
        state = customer_payment_state(order, payment)
        response = JsonResponse({
            "receipt_number": order.receipt_number,
            "status": order.status,
            "status_display": order.get_status_display(),
            "payment_state": state,
            "can_retry": order.status == Order.STATUS_CANCELLED and order.inventory_restored and not order.paid_at,
            "is_paid": state == "confirmed",
            "mpesa_receipt": (order.mpesa_receipt_number or payment.mpesa_receipt_number or "") if state == "confirmed" else "",
        })
        add_never_cache_headers(response)
        return response
