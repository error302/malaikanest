import logging
import mimetypes
import os
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.templatetags.static import static
from django.db import models
from apps.core.models import BaseModel
from django.db.models import Q
from django.db.models import Sum
from django.utils.text import slugify

logger = logging.getLogger(__name__)


def validate_image_file(image):
    """Validate image file type and size."""
    allowed_extensions = [".jpg", ".jpeg", ".png", ".webp"]
    max_size = 5 * 1024 * 1024  # 5MB

    if image:
        ext = os.path.splitext(image.name)[1].lower()
        if ext not in allowed_extensions:
            raise ValidationError("Unsupported format. Allowed: JPG, PNG, WEBP")

        if image.size > max_size:
            raise ValidationError("Image too large. Maximum size is 5MB")

        # Verify the ACTUAL file content, not just the declared extension /
        # mimetype (which are attacker-controlled), to block content-type spoofing.
        try:
            from PIL import Image

            with Image.open(image, formats=("JPEG", "PNG", "WEBP")) as img:
                img.verify()
        except Exception:
            logger.debug("Product photo validation rejected unsupported or corrupt content")
            raise ValidationError("Invalid or corrupted image file")
        finally:
            # Cloudinary's storage adapter reads the stream from its current position.
            image.seek(0)


class Brand(BaseModel):
    name = models.CharField(max_length=120, unique=True)
    slug = models.SlugField(max_length=140, unique=True, blank=True)
    logo = models.ImageField(upload_to="brands/", blank=True, null=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.name) or "brand"
            candidate = base_slug
            counter = 2
            while Brand.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f"{base_slug}-{counter}"
                counter += 1
            self.slug = candidate
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Category(BaseModel):
    INTERNAL_ROOTS = ("shop-photo-review",)
    LEGACY_CATEGORY_PHOTOS = {
        "baby-essentials": "/photo-1596870230751-ebdfce98ec42",
        "clothing": "/photo-1515488042361-ee00e0ddd4e4",
        "gifts": "/photo-1513885535751-8b9238bd345a",
        "nursery": "/photo-1543857778-c4a1a3e0b2eb",
        "toys": "/photo-1566576912321-d58ddd7a6088",
        "travel": "/photo-1591088398332-8a7791972843",
    }
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, blank=True)
    description = models.TextField(blank=True)
    image = models.ImageField(
        upload_to="categories/",
        blank=True,
        null=True,
        validators=[validate_image_file],
    )
    image_url = models.URLField(
        max_length=500,
        blank=True,
        null=True,
        help_text="Paste direct Cloudinary URL here instead of uploading",
    )
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        related_name="children",
        on_delete=models.SET_NULL,
    )
    group = models.CharField(
        max_length=120,
        blank=True,
        help_text="Top-level group for mega menu navigation",
    )

    class Meta:
        ordering = ["name"]
        indexes = [
            models.Index(fields=["slug"]),
            models.Index(fields=["group"]),
            models.Index(fields=["parent"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["parent", "slug"], name="uniq_category_parent_slug"
            ),
            models.UniqueConstraint(
                fields=["slug"],
                condition=Q(parent__isnull=True),
                name="uniq_root_category_slug",
            ),
        ]

    def _generate_unique_slug(self, source_value=None):
        base_slug = slugify(source_value or self.slug or self.name) or "category"
        sibling_qs = Category.objects.filter(parent=self.parent).exclude(pk=self.pk)
        candidate = base_slug
        counter = 2
        while sibling_qs.filter(slug=candidate).exists():
            candidate = f"{base_slug}-{counter}"
            counter += 1
        return candidate

    @property
    def root_category(self):
        current = self
        while current.parent_id:
            current = current.parent
        return current

    @property
    def level(self):
        depth = 0
        current = self.parent
        while current:
            depth += 1
            current = current.parent
        return depth

    @property
    def full_slug(self):
        parts = [self.slug]
        current = self.parent
        while current:
            parts.append(current.slug)
            current = current.parent
        return "/".join(reversed([part for part in parts if part]))

    @property
    def breadcrumb(self):
        trail = []
        current = self
        while current:
            trail.append(
                {
                    "name": current.name,
                    "slug": current.slug,
                    "full_slug": current.full_slug,
                }
            )
            current = current.parent
        return list(reversed(trail))

    def descendant_ids(self, include_self=True):
        ids = [self.pk] if include_self and self.pk else []
        for child in self.children.all():
            ids.extend(child.descendant_ids(include_self=True))
        return ids

    @classmethod
    def resolve_by_path(cls, path_str):
        """
        Resolves a category by full hierarchical path (e.g. 'girls/dresses')
        or single slug, disambiguating same-slug leaves under different parents.
        """
        if not path_str:
            return None
        parts = [p.strip() for p in str(path_str).strip("/").split("/") if p.strip()]
        if not parts:
            return None

        # 1. Full hierarchical walk from root
        current = cls.objects.filter(slug=parts[0], parent__isnull=True).first()
        if current:
            for part in parts[1:]:
                current = cls.objects.filter(slug=part, parent=current).first()
                if not current:
                    return None
            return current

        # 2. Single slug direct match (or fallback if path root was not found)
        target_slug = parts[-1]
        matches = list(cls.objects.filter(slug=target_slug))
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            # If multiple have the same slug, prefer one that matches the immediate parent slug if provided
            if len(parts) >= 2:
                parent_slug = parts[-2]
                for m in matches:
                    if m.parent and m.parent.slug == parent_slug:
                        return m
            return matches[0]
        return None

    def save(self, *args, **kwargs):
        self.slug = self._generate_unique_slug(self.slug or self.name)
        if self.parent is None:
            self.group = self.group or self.name
        else:
            self.group = self.parent.group or self.parent.root_category.name
        super().save(*args, **kwargs)

    @property
    def is_top_level(self):
        return self.parent is None

    @classmethod
    def storefront_roots(cls):
        return cls.objects.filter(parent__isnull=True).exclude(slug__in=cls.INTERNAL_ROOTS).order_by("name")

    @property
    def is_storefront_root(self):
        return not self.parent_id and self.slug not in self.INTERNAL_ROOTS

    @property
    def custom_image_url(self):
        if self.image_url and self.is_storefront_root and self.slug in self.LEGACY_CATEGORY_PHOTOS:
            url = urlsplit(self.image_url)
            if url.netloc == "images.unsplash.com" and url.path == self.LEGACY_CATEGORY_PHOTOS[self.slug]:
                return ""
        return self.image_url

    @property
    def get_image_url(self) -> str:
        custom_url = self.custom_image_url
        if custom_url:
            return custom_url
        if self.image and custom_url == self.image_url:
            try:
                return self.image.url
            except Exception:
                return str(self.image)
        if self.is_storefront_root and self.slug in self.LEGACY_CATEGORY_PHOTOS:
            return static(f"nest-home/categories/{self.slug}.webp")
        return ""

    def __str__(self):
        return self.name


class Tag(BaseModel):
    name = models.CharField(max_length=80, unique=True)
    slug = models.SlugField(max_length=120, unique=True, db_index=True, blank=True)

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.name) or "tag"
            candidate = base_slug
            counter = 2
            while Tag.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f"{base_slug}-{counter}"
                counter += 1
            self.slug = candidate
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Banner(BaseModel):
    title = models.CharField(max_length=200, blank=True)
    subtitle = models.CharField(max_length=300, blank=True)
    button_text = models.CharField(max_length=50, blank=True)
    button_link = models.CharField(max_length=255, blank=True, null=True)
    image = models.ImageField(upload_to="banners/", validators=[validate_image_file])
    image_url = models.URLField(
        blank=True,
        null=True,
        help_text="Paste Cloudinary URL here instead of uploading",
    )
    mobile_image = models.ImageField(upload_to="banners/", blank=True, null=True)
    mobile_image_url = models.URLField(
        blank=True, null=True, help_text="Paste Cloudinary URL for mobile"
    )
    is_active = models.BooleanField(default=True)
    start_date = models.DateTimeField(null=True, blank=True)
    end_date = models.DateTimeField(null=True, blank=True)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "-created_at"]

    def __str__(self):
        return self.title or f"Banner {self.pk}"

    @property
    def get_image_url(self):
        if self.image_url:
            return self.image_url
        if self.image:
            return self.image.url
        return None

    @property
    def get_mobile_image_url(self):
        if self.mobile_image_url:
            return self.mobile_image_url
        if self.mobile_image:
            return self.mobile_image.url
        return self.get_image_url


class Product(BaseModel):
    GENDER_CHOICES = [
        ("boy", "Boy"),
        ("girl", "Girl"),
        ("unisex", "Unisex"),
    ]
    AGE_GROUP_CHOICES = [
        ("baby", "Baby (0-2 years)"),
        ("toddler", "Toddler (2-5 years)"),
        ("kids", "Kids (6-12 years)"),
    ]
    AGE_SIZE_CHOICES = [
        ("newborn", "Newborn"),
        ("0-3m", "0–3 months"),
        ("3-6m", "3–6 months"),
        ("6-12m", "6–12 months"),
        ("1-2y", "1–2 years"),
        ("2-4y", "2–4 years"),
        ("4-6y", "4–6 years"),
        ("6-8y", "6–8 years"),
        ("8-10y", "8–10 years"),
        ("10-12y", "10–12 years"),
    ]
    CLOTHING_SIZE_CHOICES = [
        ("xs", "Extra Small (XS)"),
        ("s", "Small (S)"),
        ("m", "Medium (M)"),
        ("l", "Large (L)"),
        ("xl", "Extra Large (XL)"),
        ("xxl", "Double Extra Large (XXL)"),
    ]
    PACK_SIZE_CHOICES = [
        ("2-pack", "2-Pack"),
        ("3-pack", "3-Pack"),
        ("4-pack", "4-Pack"),
        ("6-pack", "6-Pack"),
        ("12-pack", "12-Pack"),
    ]
    SHOP_SIZE_CHOICES = [*AGE_SIZE_CHOICES, *CLOTHING_SIZE_CHOICES, ("one-size", "One size"), *PACK_SIZE_CHOICES]
    SHOP_AGE_RANGE_CHOICES = [(label.replace("–", "-"), label) for _, label in AGE_SIZE_CHOICES]
    AGE_RANGE_CHOICES = [
        *SHOP_AGE_RANGE_CHOICES,
        ("2-3 years", "2-3 years"),
        ("3-5 years", "3-5 years"),
        ("9-12 years", "9-12 years"),
    ]
    SIZE_CHOICES = [
        *SHOP_SIZE_CHOICES,
        *PACK_SIZE_CHOICES,
        ("1y", "1Y"),
        ("2y", "2Y"),
        ("3y", "3Y"),
        ("4y", "4Y"),
        ("5y", "5Y"),
        ("6y", "6Y"),
        ("7y", "7Y"),
        ("8y", "8Y"),
        ("9y", "9Y"),
        ("10y", "10Y"),
        ("11y", "11Y"),
        ("12y", "12Y"),
    ]
    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("published", "Published"),
    ]

    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=300, unique=True)
    sku = models.CharField(max_length=100, unique=True, blank=True, null=True)
    description = models.TextField(blank=True)
    fabric = models.TextField(
        blank=True,
        help_text="Fabric / material and care instructions shown on the product page",
    )
    whats_included = models.TextField(
        blank=True,
        help_text="What's included in the package (e.g. 'Pack of 3 onesies')",
    )
    category = models.ForeignKey(
        Category, related_name="products", on_delete=models.PROTECT
    )
    brand = models.ForeignKey(
        "Brand",
        related_name="products",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    price = models.DecimalField(max_digits=10, decimal_places=2)
    compare_price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    discount_price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    stock = models.PositiveIntegerField(default=0)
    low_stock_threshold = models.PositiveIntegerField(default=5)
    weight = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True, help_text="Weight in kg"
    )
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES, default="unisex")
    CONDITION_CHOICES = [
        ("new", "Brand New"),
        ("mtumba", "Mtumba (Pre-Loved)"),
    ]
    condition = models.CharField(
        max_length=12,
        choices=CONDITION_CHOICES,
        default="new",
        db_index=True,
        help_text="Mtumba items are quality-checked second-hand clothes, sold as-is.",
    )
    age_group = models.CharField(max_length=20, blank=True, choices=AGE_GROUP_CHOICES)
    age_range = models.CharField(
        max_length=50,
        blank=True,
        choices=AGE_RANGE_CHOICES,
        help_text="Recommended age range for browsing filters",
    )
    size_label = models.CharField(max_length=20, blank=True, choices=SIZE_CHOICES)
    size_guide = models.TextField(
        blank=True,
        help_text='Actual measurements for this item, by size, in cm. State whether these are body measurements or garment measurements (e.g. chest circumference, length, waist). Leave blank until verified; do not use a different brand’s chart.',
    )
    featured = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="draft")
    seo_title = models.CharField(max_length=70, blank=True)
    seo_description = models.CharField(max_length=160, blank=True)
    image = models.ImageField(
        upload_to="products/",
        blank=True,
        null=True,
        max_length=500,
        validators=[validate_image_file],
    )
    image_url = models.URLField(
        max_length=500,
        blank=True,
        null=True,
        help_text="Paste direct Cloudinary or external image URL here instead of uploading",
    )
    is_active = models.BooleanField(default=True)
    tags = models.ManyToManyField(Tag, blank=True, related_name="products")

    class Meta:
        indexes = [
            models.Index(fields=["slug"]),
            models.Index(fields=["sku"]),
            models.Index(fields=["name"]),
            models.Index(fields=["-created_at"]),
            models.Index(fields=["is_active", "-created_at"]),
            models.Index(fields=["category", "is_active"]),
            models.Index(fields=["price"]),
            models.Index(fields=["featured"]),
            models.Index(fields=["status"]),
            models.Index(fields=["age_group"]),
            models.Index(fields=["age_range"]),
            models.Index(fields=["gender"]),
            models.Index(fields=["size_label"]),
        ]

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.name) or "product"
            candidate = base_slug
            counter = 2
            while Product.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f"{base_slug}-{counter}"
                counter += 1
            self.slug = candidate
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    @property
    def has_variants(self):
        if hasattr(self, "_prefetched_objects_cache") and "variants" in self._prefetched_objects_cache:
            return any(v.is_active for v in self.variants.all())
        return self.variants.filter(is_active=True).exists()

    def _variant_inventory_summary(self):
        summary = VariantInventory.objects.filter(
            variant__product=self,
            variant__is_active=True,
        ).aggregate(
            total_quantity=Sum("quantity"),
            total_reserved=Sum("reserved"),
        )
        total_quantity = int(summary.get("total_quantity") or 0)
        total_reserved = int(summary.get("total_reserved") or 0)
        return total_quantity, total_reserved

    @property
    def is_new(self):
        """True if the product was created within the last 14 days."""
        from django.utils import timezone
        return (timezone.now() - self.created_at).days < 14

    @property
    def in_stock(self):
        if self.has_variants:
            return self.available_stock > 0
        try:
            return self.inventory.available() > 0
        except Exception:
            logger.debug("in_stock: inventory lookup failed for product %s, falling back to stock", self.pk)
            return self.stock > 0

    @property
    def available_stock(self):
        if self.has_variants:
            total_quantity, total_reserved = self._variant_inventory_summary()
            return max(total_quantity - total_reserved, 0)
        try:
            return self.inventory.available()
        except Exception:
            logger.debug("available_stock: inventory lookup failed for product %s, falling back to stock", self.pk)
            return self.stock

    @property
    def is_low_stock(self):
        try:
            return self.inventory.available() <= self.low_stock_threshold
        except Exception:
            logger.debug("is_low_stock: inventory lookup failed for product %s, falling back to stock", self.pk)
            return self.stock <= self.low_stock_threshold

    @property
    def discount_percentage(self):
        if self.compare_price and self.compare_price > self.price:
            return int(((self.compare_price - self.price) / self.compare_price) * 100)
        if self.discount_price and self.discount_price < self.price:
            return int(((self.price - self.discount_price) / self.price) * 100)
        return 0

    @property
    def get_image_url(self):
        if self.image_url:
            return self.image_url
        if self.image:
            return self.image.url
        return ""


class Inventory(BaseModel):
    product = models.OneToOneField(
        Product, related_name="inventory", on_delete=models.CASCADE
    )
    quantity = models.PositiveIntegerField(default=0)
    reserved = models.PositiveIntegerField(default=0)

    def available(self):
        return max(self.quantity - self.reserved, 0)

    def __str__(self):
        return f"{self.product.name} inventory: {self.quantity}"


class ProductVariant(BaseModel):
    SIZE_CHOICES = Product.SIZE_CHOICES
    COLOR_CHOICES = [
        ("white", "White"),
        ("black", "Black"),
        ("gray", "Gray"),
        ("pink", "Pink"),
        ("blue", "Blue"),
        ("green", "Green"),
        ("yellow", "Yellow"),
        ("red", "Red"),
        ("purple", "Purple"),
        ("orange", "Orange"),
        ("brown", "Brown"),
        ("beige", "Beige"),
        ("multi", "Multi"),
    ]

    product = models.ForeignKey(
        Product, related_name="variants", on_delete=models.CASCADE
    )
    size = models.CharField(max_length=20, choices=SIZE_CHOICES, blank=True, null=True)
    color = models.CharField(
        max_length=20, choices=COLOR_CHOICES, blank=True, null=True
    )
    sku = models.CharField(max_length=100, unique=True, blank=True, null=True)
    price_modifier = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    image = models.ImageField(
        upload_to="products/variants/",
        blank=True,
        null=True,
        validators=[validate_image_file],
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ("product", "size", "color")
        indexes = [
            models.Index(fields=["product", "size", "color"]),
            models.Index(fields=["sku"]),
        ]

    def __str__(self):
        parts = [self.product.name]
        if self.size:
            parts.append(self.size)
        if self.color:
            parts.append(self.color)
        return " - ".join(parts)

    @property
    def image_url(self):
        if self.image:
            return self.image.url
        if self.product.image:
            return self.product.image.url
        return None


class ProductImage(BaseModel):
    product = models.ForeignKey(
        Product, related_name="images", on_delete=models.CASCADE
    )
    variant = models.ForeignKey(
        ProductVariant, related_name="gallery_images", on_delete=models.CASCADE,
        blank=True, null=True,
    )
    image = models.ImageField(
        upload_to="products/gallery/",
        validators=[validate_image_file],
        blank=True,
        null=True,
        max_length=500,
    )
    image_url = models.URLField(
        max_length=500,
        blank=True,
        null=True,
        help_text="Paste direct Cloudinary or external image URL here instead of uploading",
    )
    alt_text = models.CharField(max_length=200, blank=True)
    is_primary = models.BooleanField(default=False)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "-created_at"]
        unique_together = ("product", "position")

    def __str__(self):
        return f"{self.product.name} - Image {self.position}"

    @property
    def get_image_url(self):
        if self.image_url:
            return self.image_url
        if self.image:
            return self.image.url
        return ""


class VariantInventory(BaseModel):
    variant = models.OneToOneField(
        ProductVariant, related_name="inventory", on_delete=models.CASCADE
    )
    quantity = models.PositiveIntegerField(default=0)
    reserved = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [
            models.Index(fields=["quantity"]),
            models.Index(fields=["variant"]),
        ]

    def available(self):
        return max(self.quantity - self.reserved, 0)

    def __str__(self):
        return f"{self.variant} inventory: {self.quantity}"


def sync_product_stock(product):
    product_id = product.pk if isinstance(product, Product) else product
    if not product_id:
        return

    variant_summary = VariantInventory.objects.filter(
        variant__product_id=product_id,
        variant__is_active=True,
    ).aggregate(
        total_quantity=Sum("quantity"),
        total_reserved=Sum("reserved"),
    )
    total_quantity = int(variant_summary.get("total_quantity") or 0)
    total_reserved = int(variant_summary.get("total_reserved") or 0)

    if total_quantity > 0 or ProductVariant.objects.filter(product_id=product_id, is_active=True).exists():
        Product.objects.filter(pk=product_id).update(stock=total_quantity)
        Inventory.objects.update_or_create(
            product_id=product_id,
            defaults={"quantity": total_quantity, "reserved": total_reserved},
        )


class InventoryLog(BaseModel):
    CHANGE_TYPE_CHOICES = [
        ("order_placed", "Order Placed"),
        ("order_cancelled", "Order Cancelled"),
        ("restock", "Restock"),
        ("manual_adjustment", "Manual Adjustment"),
    ]

    product = models.ForeignKey(
        Product, related_name="inventory_logs", on_delete=models.CASCADE
    )
    order = models.ForeignKey(
        "orders.Order",
        related_name="inventory_logs",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    change_type = models.CharField(max_length=30, choices=CHANGE_TYPE_CHOICES)
    quantity_change = models.IntegerField()
    reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["product", "-created_at"]),
            models.Index(fields=["change_type"]),
        ]

    def __str__(self):
        return f"{self.product.name} {self.change_type} {self.quantity_change}"


class Review(BaseModel):
    product = models.ForeignKey(
        Product, related_name="reviews", on_delete=models.CASCADE
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviews",
    )
    user_email = models.EmailField(blank=True)
    rating = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=200, blank=True)
    body = models.TextField(blank=True)

    class Meta:
        unique_together = [("product", "user")]
        indexes = [
            models.Index(fields=["product"]),
            models.Index(fields=["-created_at"]),
        ]

    def __str__(self):
        identifier = self.user.email if self.user else self.user_email
        return f"{self.product.name} review by {identifier}"


class Wishlist(BaseModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="wishlist",
        null=True,
        blank=True,
    )
    product = models.ForeignKey(Product, on_delete=models.CASCADE)

    class Meta:
        unique_together = ("user", "product")
