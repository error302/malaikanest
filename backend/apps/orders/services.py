import logging
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.products.models import (
    Inventory,
    InventoryLog,
    Product,
    ProductVariant,
    VariantInventory,
    sync_product_stock,
)
from .models import Cart, CartItem, Coupon, Order, OrderItem, get_delivery_fee_for_region


logger = logging.getLogger(__name__)


class CheckoutInProgress(ValueError):
    def __init__(self, order):
        super().__init__("A checkout for this cart is already in progress. Check its status before trying again.")
        self.order = order


class OrderService:
    @staticmethod
    def _split_shipping_name(shipping_name, user=None):
        full_name = (shipping_name or "").strip()
        if not full_name and user:
            full_name = (user.full_name or "").strip()

        if not full_name:
            return "", ""

        parts = full_name.split(None, 1)
        first_name = parts[0]
        last_name = parts[1] if len(parts) > 1 else ""
        return first_name, last_name

    @staticmethod
    def _get_locked_inventory(product):
        inventory, _ = Inventory.objects.select_for_update().get_or_create(
            product=product,
            defaults={"quantity": product.stock},
        )
        return inventory

    @staticmethod
    def _get_locked_variant_inventory(variant):
        inventory, _ = VariantInventory.objects.select_for_update().get_or_create(
            variant=variant,
            defaults={"quantity": 0},
        )
        return inventory

    @staticmethod
    def _get_locked_variant_inventory_by_reference(variant_reference):
        if not variant_reference:
            return None
        return (
            VariantInventory.objects.select_for_update()
            .select_related("variant")
            .filter(variant_id=variant_reference)
            .first()
        )

    @staticmethod
    def active_checkout(cart):
        return cart.checkout_orders.filter(
            Q(status__in=(Order.STATUS_PENDING, Order.STATUS_INITIATED, Order.STATUS_PAYMENT_FAILED))
            | Q(paid_at__isnull=False, inventory_deducted_at__isnull=True, inventory_restored=False)
        ).first()

    @staticmethod
    def process_checkout(
        cart,
        user=None,
        guest_email=None,
        guest_phone=None,
        coupon=None,
        delivery_region="nairobi",
        is_gift=False,
        gift_message="",
        shipping_name="",
        shipping_phone="",
        shipping_address="",
        shipping_city="",
        shipping_county="",
        shipping_postal_code="",
        notes="",
        payment_method=None,
    ):
        """
        Handles the business logic of creating an order from a cart, atomic inventory locking,
        and pricing logic.
        """
        with transaction.atomic():
            # Lock the cart to prevent concurrent duplicate checkouts
            cart = Cart.objects.select_for_update().get(pk=cart.pk)
            active_order = OrderService.active_checkout(cart)
            if active_order:
                raise CheckoutInProgress(active_order)

            if not cart.items.exists():
                raise ValueError("Cart is empty or already checked out")

            shipping_first_name, shipping_last_name = OrderService._split_shipping_name(
                shipping_name,
                user=user,
            )
            cart_items = list(
                cart.items.select_related("product", "variant").select_for_update(of=("self",)).order_by("pk")
            )
            product_ids = [ci.product_id for ci in cart_items]
            list(Product.objects.select_for_update().filter(pk__in=product_ids).order_by("pk").values_list("pk", flat=True))
            variant_ids = [ci.variant_id for ci in cart_items if ci.variant_id]

            inventories = {
                inv.product_id: inv
                for inv in Inventory.objects.select_for_update().filter(product_id__in=product_ids)
            }
            variant_inventories = {
                inv.variant_id: inv
                for inv in VariantInventory.objects.select_for_update().filter(variant_id__in=variant_ids)
            }

            # G12: Validate delivery region
            ALLOWED_REGIONS = ("nairobi", "mombasa", "upcountry", "mombasa_pickup", "pickup")
            if delivery_region not in ALLOWED_REGIONS:
                raise ValueError(f"Invalid delivery region '{delivery_region}'. Please select a valid region.")

            subtotal = 0
            items = []

            for ci in cart_items:
                # G06: Revalidate product availability and publication status
                if not ci.product.is_active or ci.product.status != "published":
                    raise ValueError(f"Product '{ci.product.name}' is no longer available for purchase.")

                if ci.variant_id:
                    variant = ci.variant
                    if not variant or not variant.is_active:
                        raise ValueError(f"The selected option for '{ci.product.name}' is no longer available.")
                    if variant.product_id != ci.product_id:
                        raise ValueError(f"Invalid option reference for '{ci.product.name}'.")

                    inv = variant_inventories.get(ci.variant_id)
                    if inv is None:
                        inv = OrderService._get_locked_variant_inventory(variant)
                        variant_inventories[ci.variant_id] = inv
                    if inv.available() < ci.quantity:
                        raise ValueError(
                            f"Color {variant.get_color_display() if variant.color else variant.sku or variant.id} is out of stock. Available: {inv.available()}"
                        )
                    # Recompute unit price from the authoritative product/variant
                    # price at checkout time (never trust the stored CartItem.unit_price,
                    # which could be stale if the catalog price changed after add-to-cart).
                    unit_price = ci.product.price + (variant.price_modifier if variant else Decimal("0.00"))
                    line_total = unit_price * ci.quantity
                    subtotal += line_total
                    items.append((ci, variant, unit_price, inv))
                    continue

                # If product now has active variants, require a variant selection
                if ci.product.variants.filter(is_active=True).exists():
                    raise ValueError(f"Please select a specific size/option for '{ci.product.name}'.")

                inv = inventories.get(ci.product_id)
                if inv is None:
                    inv = OrderService._get_locked_inventory(ci.product)
                    inventories[ci.product_id] = inv
                if inv.available() < ci.quantity:
                    raise ValueError(f"Product {ci.product.name} out of stock. Available: {inv.available()}")
                unit_price = ci.product.price
                line_total = unit_price * ci.quantity
                subtotal += line_total
                items.append((ci, None, unit_price, inv))

            discount_amount = 0
            if coupon and coupon.is_active and coupon.is_valid():
                # Count the coupon usage exactly once, at successful order creation
                # (not at apply-to-cart time), so abandoned carts never permanently
                # consume uses. Increment atomically and re-check max_uses.
                coupon = Coupon.objects.select_for_update().get(pk=coupon.pk)
                if coupon.max_uses is not None and coupon.used_count >= coupon.max_uses:
                    raise ValueError("Coupon usage limit reached")
                Coupon.objects.filter(pk=coupon.pk).update(used_count=F("used_count") + 1)
                discount_amount = coupon.calculate_discount(subtotal)
            # G12: Authoritative free delivery threshold from SiteSettings
            from apps.core.models import SiteSettings
            free_shipping_threshold = SiteSettings.get_free_shipping_threshold()
            if subtotal >= free_shipping_threshold > 0:
                delivery_fee = Decimal("0.00")
            else:
                delivery_fee = get_delivery_fee_for_region(delivery_region)
            # M-Pesa STK accepts whole KES only, so the charged amount must be
            # the authoritative order total — not a rounded version of it.
            total = (max(subtotal - discount_amount, 0) + delivery_fee).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )

            order = Order.objects.create(
                user=user,
                checkout_cart=cart,
                checkout_preserves_cart=True,
                subtotal=subtotal,
                discount_amount=discount_amount,
                delivery_fee=delivery_fee,
                tax_amount=0,
                total=total,
                status="pending",
                payment_method=payment_method,
                coupon=coupon,
                guest_email=guest_email,
                guest_phone=guest_phone,
                delivery_region=delivery_region,
                is_gift=is_gift,
                gift_message=gift_message if is_gift else "",
                shipping_first_name=shipping_first_name,
                shipping_last_name=shipping_last_name,
                shipping_phone=shipping_phone or (user.phone_number if user and hasattr(user, 'phone_number') else guest_phone or ""),
                shipping_address=shipping_address,
                shipping_city=shipping_city,
                shipping_region=shipping_county,
                shipping_postal_code=shipping_postal_code,
                shipping_notes=notes,
            )

            for cart_item, variant, price, inv in items:
                product, qty = cart_item.product, cart_item.quantity
                is_variant = variant is not None
                # Reserve stock only. Deduction happens after payment confirmation.
                if is_variant:
                    updated = VariantInventory.objects.filter(
                        pk=inv.pk,
                        quantity__gte=F("reserved") + qty,
                    ).update(reserved=F("reserved") + qty)
                else:
                    updated = Inventory.objects.filter(
                        pk=inv.pk,
                        quantity__gte=F("reserved") + qty,
                    ).update(reserved=F("reserved") + qty)
                if updated != 1:
                    raise ValueError(f"Product {product.name} out of stock. Available: {inv.available()}")
                OrderItem.objects.create(
                    order=order,
                    checkout_cart_item=cart_item,
                    product=product,
                    product_name=product.name,
                    variant_reference=str(variant.pk) if variant else None,
                    variant_details=(
                        {
                            "id": str(variant.pk),
                            "color": variant.color,
                            "color_label": variant.get_color_display() if variant.color else "",
                            "size": variant.size,
                            "size_label": variant.get_size_display() if variant.size else "",
                            "sku": variant.sku,
                        }
                        if variant
                        else None
                    ),
                    price=price,
                    quantity=qty,
                )
                InventoryLog.objects.create(
                    product=product,
                    order=order,
                    change_type="order_placed",
                    quantity_change=0,
                    reason=(
                        f"Stock reserved for {variant.get_color_display()} variant on order {order.receipt_number}"
                        if variant and variant.color
                        else f"Stock reserved for order {order.receipt_number}"
                    ),
                )
                if is_variant:
                    sync_product_stock(product)

            return order

    @staticmethod
    def settle_paid_checkout(order_id):
        """Commit this order's reserved stock and remove its cart quantities once."""
        from .invoice import has_completed_order_payment

        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order_id)
            if order.inventory_deducted_at:
                return "already settled"
            if order.inventory_restored or not has_completed_order_payment(order):
                raise ValueError("Checkout settlement requires a completed payment and reserved stock.")

            if order.checkout_cart_id:
                Cart.objects.select_for_update().filter(pk=order.checkout_cart_id).first()
            items = list(order.items.order_by("product_id", "variant_reference", "pk"))
            list(Product.objects.select_for_update().filter(
                pk__in=[item.product_id for item in items]
            ).order_by("pk").values_list("pk", flat=True))
            lines = {
                item.pk: item
                for item in CartItem.objects.select_for_update().filter(
                    pk__in=[item.checkout_cart_item_id for item in items]
                ).order_by("pk")
            }
            for item in items:
                if item.variant_reference:
                    inventory = VariantInventory.objects.filter(variant_id=item.variant_reference)
                else:
                    inventory = Inventory.objects.filter(product_id=item.product_id)
                updated = inventory.filter(
                    reserved__gte=item.quantity, quantity__gte=item.quantity
                ).update(quantity=F("quantity") - item.quantity, reserved=F("reserved") - item.quantity)
                if updated != 1:
                    raise ValueError("Reserved stock does not match the paid order.")
                if item.variant_reference:
                    sync_product_stock(item.product_id)
                else:
                    stock = inventory.values_list("quantity", flat=True).get()
                    Product.objects.filter(pk=item.product_id).update(stock=stock)

                line = lines.get(item.checkout_cart_item_id)
                if line is not None:
                    if line.quantity <= item.quantity:
                        line.delete()
                    else:
                        line.quantity -= item.quantity
                        line.save(update_fields=["quantity", "updated_at"])

            order.inventory_deducted_at = timezone.now()
            order.save(update_fields=["inventory_deducted_at", "updated_at"])
            return "success"

    @staticmethod
    def settle_verified_payment(order):
        """Keep verified payment durable even if stock needs reconciliation."""
        if order.checkout_preserves_cart:
            try:
                OrderService.settle_paid_checkout(order.pk)
            except ValueError:
                logger.warning("Verified order %s needs checkout settlement review", order.pk)

    @staticmethod
    def cancel_order(order):
        """
        Cancels an order and atomically releases reserved inventory.
        """
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order.pk)
            if order.status == Order.STATUS_CANCELLED:
                raise ValueError("Order is already cancelled")
            if order.paid_at or order.status not in {
                Order.STATUS_PENDING, Order.STATUS_INITIATED, Order.STATUS_PAYMENT_FAILED,
            }:
                raise ValueError("Cannot cancel this order in its current state")

            payment = getattr(order, "payment", None)
            if payment and payment.status == "completed":
                raise ValueError("This order has a confirmed payment.")
            if payment and payment.payment_method == "mpesa" and payment.status == "initiated" and (
                payment.checkout_request_id or payment.mpesa_issue == "initiation_unknown"
            ):
                raise ValueError("Confirm the M-Pesa payment outcome before cancelling this order.")

            if payment and payment.payment_method in {"paypal", "card"} and (
                isinstance(payment.raw_callback_json, dict)
                and payment.raw_callback_json.get("paypal_capture_requested")
            ):
                raise ValueError("Confirm the PayPal payment outcome before cancelling this order.")

            if order.inventory_restored:
                order.transition_to(Order.STATUS_CANCELLED, publish=False)
                return order

            items = list(order.items.select_related("product").order_by("product_id", "variant_reference", "pk"))
            list(Product.objects.select_for_update().filter(
                pk__in=[item.product_id for item in items]
            ).order_by("pk").values_list("pk", flat=True))
            for item in items:
                if item.variant_reference:
                    variant_inventory = OrderService._get_locked_variant_inventory_by_reference(item.variant_reference)
                    if variant_inventory:
                        VariantInventory.objects.filter(
                            pk=variant_inventory.pk,
                            reserved__gte=item.quantity,
                        ).update(reserved=F("reserved") - item.quantity)
                        sync_product_stock(item.product)
                    color_label = ""
                    if isinstance(item.variant_details, dict):
                        color_label = item.variant_details.get("color_label") or item.variant_details.get("color") or ""
                else:
                    color_label = ""
                if not item.variant_reference:
                    Inventory.objects.filter(
                        product=item.product,
                        reserved__gte=item.quantity,
                    ).update(reserved=F("reserved") - item.quantity)
                InventoryLog.objects.create(
                    product=item.product,
                    order=order,
                    change_type="order_cancelled",
                    quantity_change=0,
                    reason=(
                        f"Stock reservation released for {color_label} after cancellation of order {order.receipt_number}"
                        if color_label
                        else f"Stock reservation released after cancellation of order {order.receipt_number}"
                    ),
                )
            # Release the coupon usage: the order was cancelled before payment, so
            # the use counted at checkout must be given back.
            if order.coupon_id:
                Coupon.objects.filter(pk=order.coupon_id, used_count__gt=0).update(
                    used_count=F("used_count") - 1
                )
            order.transition_to(Order.STATUS_CANCELLED, publish=False)
            order.inventory_restored = True
            order.save(update_fields=["inventory_restored", "updated_at"])

        return order

    @staticmethod
    def retry_payment(order):
        """
        Resets order to pending so a new payment can be initiated.
        Deletes the failed payment to allow a new one.
        """
        if order.status != "payment_failed":
            raise ValueError("Can only retry payment for orders with payment_failed status")

        with transaction.atomic():
            if hasattr(order, "payment") and order.payment.status == "failed":
                order.payment.delete()
            order.status = "pending"
            order.save(update_fields=["status"])

        return order
