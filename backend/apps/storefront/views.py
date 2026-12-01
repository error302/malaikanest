import re
from difflib import SequenceMatcher
from functools import reduce
from operator import and_, or_

from django.core.paginator import Paginator
from django.db.models import Case, Exists, IntegerField, OuterRef, Q, Value, When
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views import View

from decimal import Decimal

from apps.orders.models import get_delivery_fee_for_region
from apps.products.models import Banner, Category, Product, ProductVariant
from apps.orders.models import Order, OrderItem
from django.db.models import Sum
from .sizing import filter_available, filter_size, prepare_product, shopping_queryset
from .views_wishlist import get_wishlist_ids

FREE_SHIPPING_THRESHOLD = Decimal("10000.00")
PUBLIC_STATUS = "published"


def _query_tokens(query):
    return [t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) > 1]


def search_products(queryset, all_products, query):
    """Rank direct matches; if there are none, return close alternatives.

    Returns (matched_queryset, exact_hits, suggestions). The template shows a
    clear "no items match" message plus the suggestions instead of a dead end.
    """
    tokens = _query_tokens(query)
    if not tokens:
        return queryset, True, []

    name_any = reduce(or_, (Q(name__icontains=t) for t in tokens))
    name_all = reduce(and_, (Q(name__icontains=t) for t in tokens))
    text_any = reduce(
        or_,
        (Q(name__icontains=t) | Q(description__icontains=t)
         | Q(category__name__icontains=t) | Q(category__slug__icontains=t)
         for t in tokens),
    )
    rank = Case(
        When(name__iexact=query, then=Value(5)),
        When(name_all, then=Value(4)),
        When(name__icontains=query, then=Value(3)),
        When(name_any, then=Value(2)),
        default=Value(1),
        output_field=IntegerField(),
    )
    matches = queryset.filter(text_any).annotate(_search_rank=rank)
    if matches.exists():
        return matches, True, []

    # No direct hit: score a bounded slice of the full catalogue by name
    # similarity + shared tokens, so the customer still gets useful results.
    needle = query.lower()
    scored = []
    for product in all_products.select_related('category').only(
        'id', 'name', 'slug', 'category__name'
    )[:400]:
        label = f"{product.name} {product.category.name if product.category_id else ''}".lower()
        score = SequenceMatcher(None, needle, label).ratio()
        score += 0.12 * sum(1 for t in tokens if t in label)
        if score >= 0.28:
            scored.append((score, product))
    scored.sort(key=lambda item: (-item[0], item[1].name))
    suggestion_ids = [product.pk for _, product in scored[:8]]
    suggestions = shopping_queryset(all_products.prefetch_related("images")).in_bulk(suggestion_ids)
    return queryset.none(), False, [suggestions[pk] for pk in suggestion_ids if pk in suggestions]


def quick_view(request, slug):
    """JSON payload for the storefront quick-view dialog.

    Returns public catalogue data plus live variant availability so the dialog
    never guesses at stock or price. Everything here is presentation only:
    AddToCartView still re-validates the product, variant and stock inside a
    locked transaction, so a stale dialog can never oversell an item.
    """
    from django.http import JsonResponse
    from django.utils.html import strip_tags

    product = get_object_or_404(
        shopping_queryset(
            Product.objects.filter(is_active=True, status=PUBLIC_STATUS)
            .prefetch_related("images")
            .select_related("category")
        ),
        slug=slug,
    )
    prepare_product(product)

    variants = list(getattr(product, "shop_variants", None) or [])
    color_options = []
    size_options = []
    seen_colors = set()
    seen_sizes = set()
    variant_data = []

    for variant in variants:
        color = variant.color or ""
        size = variant.size or ""
        size_label = variant.get_size_display() if size else ""
        color_label = variant.get_color_display() if color else ""

        if color and color not in seen_colors:
            seen_colors.add(color)
            color_options.append({"value": color, "label": color_label or color})
        if size and size not in seen_sizes:
            seen_sizes.add(size)
            size_options.append({"value": size, "label": size_label or size})

        variant_data.append(
            {
                "id": str(variant.pk),
                "color": color,
                "color_label": color_label or color,
                "size": size,
                "size_label": size_label or size,
                "stock": variant.shop_stock,
                "price": str(variant.shop_price),
            }
        )

    gallery = []
    for image in product.images.all():
        url = image.get_image_url
        if url:
            gallery.append(
                {
                    "url": url,
                    "variant_id": str(image.variant_id) if image.variant_id else None,
                    "alt_text": image.alt_text or "",
                }
            )
    cover = product.get_image_url
    if cover and not any(entry["url"] == cover for entry in gallery):
        gallery.insert(0, {"url": cover, "variant_id": None, "alt_text": "Cover photo"})

    description = " ".join(strip_tags(product.description or "").split())[:600]

    return JsonResponse(
        {
            "product_id": str(product.pk),
            "name": product.name,
            "slug": product.slug,
            "price": str(product.price),
            "compare_price": str(product.compare_price) if product.compare_price else None,
            "image": cover or "",
            "description": description,
            "category": product.category.name if product.category_id else "",
            "age_group": (
                product.get_age_group_display()
                if hasattr(product, "get_age_group_display")
                else product.age_group
            ),
            "color_options": color_options,
            "size_options": size_options,
            "variants": variant_data,
            "stock": product.shop_stock,
            "in_stock": product.shop_stock > 0,
            "low_stock": 0 < product.shop_stock <= (product.low_stock_threshold or 5),
            "url": f"/products/{product.slug}/",
            "gallery": gallery,
        }
    )


def search_suggest(request):
    """Lightweight JSON autocomplete endpoint for the search box."""
    from django.http import JsonResponse
    q = request.GET.get("q", "").strip()
    if len(q) < 2:
        return JsonResponse({"results": []})
    qs = (
        Product.objects.filter(is_active=True, status=PUBLIC_STATUS)
        .filter(Q(name__icontains=q) | Q(description__icontains=q) | Q(category__name__icontains=q))
        .select_related("category")
        .order_by("-featured", "-created_at", "pk")[:8]
    )
    results = []
    for p in qs:
        results.append({
            "name": p.name,
            "slug": p.slug,
            "image": p.get_image_url or "",
            "price": str(p.price),
            "category": p.category.name if p.category_id else "",
        })
    return JsonResponse({"results": results})


class HomeView(View):
    def get(self, request):
        banner = Banner.objects.filter(is_active=True).order_by("position", "pk").first()
        categories = Category.storefront_roots()
        products = shopping_queryset(
            Product.objects.filter(is_active=True, status=PUBLIC_STATUS)
            .prefetch_related("images").select_related("category")
            .order_by("-featured", "-created_at", "pk")
        )
        featured_products = [prepare_product(product) for product in products[:8]]

        # Trending / best sellers: top products by quantity sold in paid orders.
        bestseller_ids = list(
            OrderItem.objects.filter(order__status=Order.STATUS_PAID)
            .values("product_id")
            .annotate(total_sold=Sum("quantity"))
            .order_by("-total_sold")
            .values_list("product_id", flat=True)[:8]
        )
        bestsellers = []
        if bestseller_ids:
            bs_qs = shopping_queryset(
                Product.objects.filter(pk__in=bestseller_ids, is_active=True, status=PUBLIC_STATUS)
                .prefetch_related("images").select_related("category")
            )
            bs_by_id = bs_qs.in_bulk(bestseller_ids)
            bestsellers = [prepare_product(bs_by_id[pk]) for pk in bestseller_ids if pk in bs_by_id]

        # New arrivals by age group.
        age_groups_with_products = []
        for age_value, age_label in Product.AGE_GROUP_CHOICES:
            age_products = list(
                shopping_queryset(
                    Product.objects.filter(is_active=True, status=PUBLIC_STATUS, age_group=age_value)
                    .prefetch_related("images").select_related("category")
                    .order_by("-created_at", "pk")
                )[:4]
            )
            if age_products:
                age_groups_with_products.append({
                    "value": age_value,
                    "label": age_label,
                    "products": [prepare_product(p) for p in age_products],
                })

        from apps.core.models import SiteSettings
        from .context_processors import AGE_GROUPS

        # One scrollable row per top-level category that has products.
        # Subcategory products roll up into their root row.
        parents = dict(Category.objects.filter(parent__isnull=False).values_list("id", "parent_id"))
        featured_ids = {product.pk for product in featured_products}
        products_by_root = {}
        for product in products.exclude(pk__in=featured_ids)[:120]:
            root_id = product.category_id
            while root_id in parents:
                root_id = parents[root_id]
            products_by_root.setdefault(root_id, []).append(product)

        category_rows = []
        for cat in categories:
            items = products_by_root.get(cat.id, [])[:6]
            if items:
                category_rows.append(
                    {"category": cat, "products": [prepare_product(p) for p in items]}
                )

        context = {
            "active_banner": banner,
            "categories": categories,
            "featured_products": featured_products,
            "bestsellers": bestsellers,
            "age_groups_with_products": age_groups_with_products,
            "category_rows": category_rows,
            "new_arrivals": products.order_by("-created_at", "pk")[:12],
            "age_groups": AGE_GROUPS,
            "wishlist_ids": get_wishlist_ids(request),
            "free_shipping_threshold": SiteSettings.get_free_shipping_threshold(),
        }
        return render(request, "storefront/home.html", context)


class ProductListView(View):
    SORTS = (
        ("-created_at", "Newest first", "-created_at"),
        ("price_asc", "Price: low to high", "price"),
        ("price_desc", "Price: high to low", "-price"),
        ("name", "Name: A–Z", "name"),
        ("name_desc", "Name: Z–A", "-name"),
    )
    PRICES = (
        ("under-500", "Under KES 500", Q(price__lt=500)),
        ("500-999", "KES 500 to under 1,000", Q(price__gte=500, price__lt=1000)),
        ("1000-plus", "KES 1,000 and above", Q(price__gte=1000)),
    )

    def get(self, request, category_slug=None):
        all_products = Product.objects.filter(is_active=True, status=PUBLIC_STATUS)
        queryset = (
            all_products.prefetch_related("images")
            .select_related("category")
        )

        cat_param = category_slug or request.GET.get("category")
        selected_category = None
        if cat_param:
            selected_category = Category.resolve_by_path(cat_param)
            if selected_category:
                # Include subcategories
                descendant_ids = selected_category.descendant_ids(include_self=True)
                queryset = queryset.filter(category_id__in=descendant_ids)

        colour = request.GET.get("colour", "").strip()
        age_param = request.GET.get("age")
        if age_param:
            queryset = filter_size(queryset, age_param, match_age_range=True, colour=colour)

        condition_param = request.GET.get("condition")
        if condition_param in ("new", "mtumba"):
            queryset = queryset.filter(condition=condition_param)

        price = request.GET.get("price")
        for value, _, price_filter in self.PRICES:
            if price == value:
                queryset = queryset.filter(price_filter)
        availability = request.GET.get("availability")
        if availability == "in-stock":
            queryset = filter_available(queryset, colour=colour)

        colours = list(
            ProductVariant.objects.filter(product__in=all_products, is_active=True)
            .exclude(color="").order_by("color").values_list("color", flat=True).distinct()
        )
        if colour:
            matches_colour = ProductVariant.objects.filter(
                product_id=OuterRef("pk"), is_active=True, color__iexact=colour,
            )
            queryset = queryset.filter(Exists(matches_colour))

        query = request.GET.get("q", "").strip()
        search_suggestions = []
        exact_search_hits = True
        if query:
            queryset, exact_search_hits, suggestions = search_products(
                queryset, all_products, query
            )
            search_suggestions = [prepare_product(p) for p in suggestions]

        sort_options = {value: (label, field) for value, label, field in self.SORTS}
        requested_sort = request.GET.get("sort")
        sort = requested_sort if requested_sort in sort_options else "-created_at"
        size_param = request.GET.get('size', '').strip()
        if size_param:
            queryset = filter_size(queryset, size_param, colour=colour)
        queryset = shopping_queryset(queryset)
        ordering = [sort_options[sort][1], "pk"]
        if query and exact_search_hits and not requested_sort:
            ordering.insert(0, "-_search_rank")
        queryset = queryset.order_by(*ordering)

        paginator = Paginator(queryset, 16)
        page_number = request.GET.get("page", 1)
        page_obj = paginator.get_page(page_number)
        for product in page_obj:
            prepare_product(product)

        # When a category/filter returns nothing, suggest newest products
        # instead of a blank page.
        suggested_products = []
        if not page_obj and not query:
            suggested = shopping_queryset(
                Product.objects.filter(is_active=True, status=PUBLIC_STATUS)
                .prefetch_related("images").select_related("category")
                .order_by("-created_at", "pk")
            )[:4]
            suggested_products = [prepare_product(p) for p in suggested]
        pagination_params = request.GET.copy()
        pagination_params.pop('page', None)
        categories = Category.storefront_roots()
        catalogue_url = reverse("storefront:product_list")
        params = pagination_params.copy()
        if selected_category:
            params["category"] = selected_category.full_slug

        def catalogue_link(key=None, value=None):
            link_params = params.copy()
            if key:
                link_params.pop(key, None)
                if value:
                    link_params[key] = value
            else:
                link_params.clear()
                if requested_sort:
                    link_params["sort"] = sort
            query_string = link_params.urlencode()
            return f"{catalogue_url}?{query_string}" if query_string else catalogue_url

        category_options = [(cat.full_slug, cat.name) for cat in categories]
        if selected_category and selected_category.parent_id:
            category_options.append((selected_category.full_slug, selected_category.name))
        filter_groups = []
        active_filters = []
        for key, label, choices in (
            ("category", "Category", category_options),
            ("age", "Age", Product.AGE_SIZE_CHOICES),
            ("size", "Size", Product.SHOP_SIZE_CHOICES),
            ("condition", "Condition", (("new", "Brand New"), ("mtumba", "Pre-loved"))),
            ("price", "Price", [(value, title) for value, title, _ in self.PRICES]),
            ("availability", "Availability", (("in-stock", "In stock"),)),
            ("colour", "Colour", [(value, value) for value in colours]),
        ):
            current = params.get(key, "")
            if not choices and not current:
                continue
            options = [
                {"label": title, "href": catalogue_link(key, value), "selected": current == value, "value": value}
                for value, title in [("", "Any"), *choices]
            ]
            if current:
                display = dict(choices).get(current, current)
                active_filters.append({"label": f"{label}: {display}", "href": catalogue_link(key)})
            filter_groups.append({"key": key, "label": label, "options": options, "active": bool(current)})
        if query:
            active_filters.append({"label": f"Search: {query}", "href": catalogue_link("q")})

        context = {
            "products": page_obj,
            "wishlist_ids": get_wishlist_ids(request),
            "selected_category": selected_category,
            "categories": categories,
            "search_query": query,
            "no_search_matches": bool(query) and not exact_search_hits,
            "search_suggestions": search_suggestions,
            "suggested_products": suggested_products,
            "selected_age": age_param,
            "selected_sort": sort,
            "selected_condition": condition_param,
            "total_count": paginator.count,
            "selected_size": size_param,
            "filter_groups": filter_groups,
            "active_filters": active_filters,
            "clear_filters_url": catalogue_link(),
            "sort_options": [
                {"label": label, "href": catalogue_link("sort", value), "selected": sort == value}
                for value, label, _ in self.SORTS
            ],
            "pagination_query": pagination_params.urlencode(),
        }
        return render(request, "storefront/product_list.html", context)


def related_products_for(product, limit=4):
    """Related rail for the product page: same category first, then the rest
    of the product's root category, then any published product.

    A catalogue with many small leaf categories would otherwise leave the
    rail empty on most pages, so each tier fills whatever the previous one
    could not. Uses two or three bounded PK lookups plus one categories
    read - no per-card queries.
    """
    base = (
        Product.objects.filter(is_active=True, status=PUBLIC_STATUS)
        .exclude(pk=product.pk)
        .order_by("-featured", "-created_at", "pk")
    )
    picked = list(base.filter(category_id=product.category_id).values_list("pk", flat=True)[:limit])
    if len(picked) < limit and product.category_id:
        # Everything under the same root category: siblings and cousins.
        parents = {}
        children_map = {}
        for pk, parent_id in Category.objects.values_list("pk", "parent_id"):
            parents[pk] = parent_id
            children_map.setdefault(parent_id, []).append(pk)
        root = product.category_id
        while parents.get(root):
            root = parents[root]
        family = set()
        stack = [root]
        while stack:
            node = stack.pop()
            if node in family:
                continue
            family.add(node)
            stack.extend(children_map.get(node, []))
        picked += list(
            base.filter(category_id__in=family)
            .exclude(pk__in=picked)
            .values_list("pk", flat=True)[: limit - len(picked)]
        )
    if len(picked) < limit:
        picked += list(
            base.exclude(pk__in=picked).values_list("pk", flat=True)[: limit - len(picked)]
        )

    by_id = shopping_queryset(
        Product.objects.filter(pk__in=picked).prefetch_related("images").select_related("category")
    ).in_bulk(picked)
    ordered = [by_id[pk] for pk in picked if pk in by_id]
    for rel in ordered:
        prepare_product(rel)
    return ordered


class ProductDetailView(View):
    def get(self, request, slug):
        product = get_object_or_404(
            shopping_queryset(Product.objects.prefetch_related("images").select_related("category")),
            slug=slug,
            is_active=True,
            status=PUBLIC_STATUS,
        )

        prepare_product(product)

        # Breadcrumb trail from root category down to this product's category.
        category_breadcrumbs = []
        current = product.category
        while current is not None:
            category_breadcrumbs.insert(0, current)
            current = current.parent

        variants = product.shop_variants
        available_variants = [variant for variant in variants if variant.shop_stock > 0]
        blanket = product.slug == "soft-plush-baby-blanket-shawl"
        gallery = list(product.images.all())
        shared = []
        by_variant = {}
        cover = product.get_image_url
        if cover and not blanket and not any(photo.variant_id and photo.get_image_url == cover for photo in gallery):
            shared.append({"url": cover, "label": "Cover photo"})
        for photo in gallery:
            url = photo.get_image_url
            if not url:
                continue
            photos = by_variant.setdefault(photo.variant_id, []) if photo.variant_id else shared
            if not any(entry["url"] == url for entry in photos):
                photos.append({"url": url, "label": photo.alt_text or "Product photo"})

        for variant in variants:
            variant.gallery = list(by_variant.get(variant.pk, []))
            if variant.image:
                name = variant.image.name
                url = name if name.startswith(("https://", "http://")) else variant.image.url
                if not any(photo["url"] == url for photo in variant.gallery):
                    variant.gallery.insert(0, {"url": url, "label": str(variant)})
            variant.option_photo = variant.gallery[0]["url"] if variant.gallery else ""
            variant.option_label = " · ".join(filter(None, [
                variant.get_color_display(), variant.get_size_display(),
            ])) or "Standard"
            variant.gallery = variant.gallery or shared

        default_variant = None
        if len(available_variants) == 1:
            default_variant = available_variants[0]
        elif blanket and available_variants:
            default_variant = next((variant for variant in available_variants if variant.gallery), available_variants[0])
        initial_gallery = default_variant.gallery if default_variant else shared

        # Related products: same category, then same root, then anything
        # published (see related_products_for) so the rail is never empty.
        related_products = related_products_for(product)

        # Complete the look: same age group, different top-level category.
        complete_the_look = []
        if product.age_group:
            current_root = product.category
            while current_root and current_root.parent_id:
                current_root = current_root.parent
            ctl_ids = list(
                Product.objects.filter(
                    is_active=True, status=PUBLIC_STATUS,
                    age_group=product.age_group,
                )
                .exclude(pk=product.pk)
                .exclude(category__in=Category.objects.filter(pk=current_root.pk) if current_root else [])
                .values_list("pk", flat=True)[:8]
            )
            if ctl_ids:
                ctl_qs = shopping_queryset(
                    Product.objects.filter(pk__in=ctl_ids).prefetch_related("images").select_related("category")
                )
                ctl_by_id = ctl_qs.in_bulk(ctl_ids)
                complete_the_look = [prepare_product(ctl_by_id[pk]) for pk in ctl_ids if pk in ctl_by_id][:4]

        # Customers also bought: products co-purchased in paid orders.
        also_bought = []
        co_order_ids = list(
            OrderItem.objects.filter(product=product, order__status=Order.STATUS_PAID)
            .values_list("order_id", flat=True)
        )
        if co_order_ids:
            co_product_ids = list(
                OrderItem.objects.filter(order_id__in=co_order_ids)
                .exclude(product=product)
                .values("product_id")
                .annotate(cnt=Sum("quantity"))
                .order_by("-cnt")
                .values_list("product_id", flat=True)[:4]
            )
            if co_product_ids:
                ab_qs = shopping_queryset(
                    Product.objects.filter(pk__in=co_product_ids, is_active=True, status=PUBLIC_STATUS)
                    .prefetch_related("images").select_related("category")
                )
                ab_by_id = ab_qs.in_bulk(co_product_ids)
                also_bought = [prepare_product(ab_by_id[pk]) for pk in co_product_ids if pk in ab_by_id]

        from apps.core.models import SiteSettings
        free_shipping_threshold = SiteSettings.get_free_shipping_threshold()

        context = {
            "product": product,
            "category_breadcrumbs": category_breadcrumbs,
            "variants": variants,
            "default_variant": default_variant,
            "initial_gallery": initial_gallery,
            "gallery_variants": [{"id": str(variant.pk), "photos": variant.gallery} for variant in variants],
            "blanket": blanket,
            "wishlist_ids": get_wishlist_ids(request),
            "related_products": related_products,
            "complete_the_look": complete_the_look,
            "also_bought": also_bought,
            "mombasa_fee": get_delivery_fee_for_region("mombasa"),
            "nairobi_fee": get_delivery_fee_for_region("nairobi"),
            "upcountry_fee": get_delivery_fee_for_region("upcountry"),
            "free_shipping_threshold": free_shipping_threshold,
        }
        return render(request, "storefront/product_detail.html", context)


class StaticPageView(View):
    """Renders simple static storefront pages (delivery, contact)."""

    template_name = None

    def get(self, request):
        from apps.core.models import SiteSettings
        from apps.orders.models import get_delivery_fee_for_region

        context = {
            "mombasa_fee": get_delivery_fee_for_region("mombasa"),
            "nairobi_fee": get_delivery_fee_for_region("nairobi"),
            "upcountry_fee": get_delivery_fee_for_region("upcountry"),
            "free_shipping_threshold": SiteSettings.get_free_shipping_threshold(),
        }
        return render(request, self.template_name, context)
