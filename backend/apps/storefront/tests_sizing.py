from django.test import TestCase, override_settings
from django.urls import reverse

from apps.products.models import Category, Inventory, Product, ProductImage, ProductVariant, VariantInventory


@override_settings(SECURE_SSL_REDIRECT=False, ALLOWED_HOSTS=['testserver'])
class SizeShoppingTests(TestCase):
    def setUp(self):
        category = Category.objects.create(name='Clothes')
        self.product = Product.objects.create(name='Dress', category=category, price=100, is_active=True, status='published')
        self.variant = ProductVariant.objects.create(product=self.product, size='2y', color='blue')
        VariantInventory.objects.update_or_create(variant=self.variant, defaults={'quantity': 3, 'reserved': 1})
        self.empty = ProductVariant.objects.create(product=self.product, size='3y', color='blue')
        VariantInventory.objects.update_or_create(variant=self.empty, defaults={'quantity': 2, 'reserved': 2})
        self.other = Product.objects.create(name='Romper', category=category, price=200, size_label='newborn', is_active=True, status='published')
        Inventory.objects.update_or_create(product=self.other, defaults={'quantity': 2})

    def test_size_filter_matches_only_available_size(self):
        response = self.client.get(reverse('storefront:product_list'), {'size': '2y'})
        self.assertEqual([p.pk for p in response.context['products']], [self.product.pk])
        empty = self.client.get(reverse('storefront:product_list'), {'size': '3y'})
        self.assertEqual(list(empty.context['products']), [])

    def test_clothing_size_variants_show_and_filter_by_available_stock(self):
        self.variant.size = "xl"
        self.variant.save(update_fields=["size"])
        response = self.client.get(reverse("storefront:product_detail", args=[self.product.slug]))
        self.assertContains(response, "Extra Large (XL)")
        listing = self.client.get(reverse("storefront:product_list"), {"size": "xl"})
        self.assertIn(self.product, listing.context["products"])
        VariantInventory.objects.filter(variant=self.variant).update(reserved=3)
        listing = self.client.get(reverse("storefront:product_list"), {"size": "xl"})
        self.assertNotIn(self.product, listing.context["products"])

    def test_shop_age_range_matches_range_and_existing_exact_year_sizes(self):
        self.variant.size = '9y'
        self.variant.save(update_fields=['size'])
        self.other.size_label = '8-10y'
        self.other.save(update_fields=['size_label'])
        for filter_name in ('age', 'size'):
            response = self.client.get(reverse('storefront:product_list'), {filter_name: '8-10y'})
            self.assertEqual({product.pk for product in response.context['products']}, {self.product.pk, self.other.pk})
            self.assertContains(response, '8–10 years')

    def test_product_detail_preselects_the_only_available_option(self):
        url = reverse('storefront:product_detail', args=[self.product.slug])
        response = self.client.get(url)
        self.assertEqual(response.context['default_variant'], self.variant)
        self.assertContains(response, f'value="{self.variant.pk}" required checked')
        VariantInventory.objects.filter(variant=self.empty).update(reserved=0)
        response = self.client.get(url)
        self.assertIsNone(response.context['default_variant'])

    def test_cards_show_available_sizes_not_reserved_or_inactive(self):
        self.variant.is_active = False
        self.variant.save()
        response = self.client.get(reverse('storefront:product_list'))
        by_id = {p.pk: p for p in response.context['products']}
        self.assertEqual(getattr(by_id[self.product.pk], 'shop_sizes', None), [])
        self.assertEqual(getattr(by_id[self.other.pk], 'shop_sizes', None), ['Newborn'])

    def test_all_inactive_variants_do_not_fall_back_to_parent_stock(self):
        self.product.stock = 10
        self.product.save(update_fields=['stock'])
        self.variant.is_active = False
        self.variant.save(update_fields=['is_active'])
        self.empty.is_active = False
        self.empty.save(update_fields=['is_active'])
        response = self.client.get(reverse('storefront:product_list'))
        by_id = {p.pk: p for p in response.context['products']}
        self.assertEqual(by_id[self.product.pk].shop_stock, 0)
        self.assertEqual(by_id[self.product.pk].shop_sizes, [])

    def test_size_filter_excludes_all_inactive_variants_with_parent_stock(self):
        Product.objects.filter(pk=self.product.pk).update(status='published', stock=10, size_label='2y')
        Inventory.objects.update_or_create(product=self.product, defaults={'quantity': 10, 'reserved': 0})
        self.product.variants.update(is_active=False)
        response = self.client.get(reverse('storefront:product_list'), {'size': '2y'})
        self.assertEqual(list(response.context['products']), [])

    def test_measurements_are_owner_provided_and_escaped(self):
        self.product.size_guide = '2y: chest 54 cm. <script>alert(1)</script>'
        self.product.save()
        response = self.client.get(reverse('storefront:product_detail', args=[self.product.slug]))
        self.assertContains(response, '2y: chest 54 cm.')
        self.assertNotContains(response, '<script>alert(1)</script>')
        self.assertNotContains(response, 'up to 56 cm')

    def test_related_products_use_the_shared_url_image_card(self):
        self.other.category = self.product.category
        self.other.image_url = "https://example.test/romper.jpg"
        self.other.save()
        response = self.client.get(reverse("storefront:product_detail", args=[self.product.slug]))
        self.assertContains(response, 'class="pdp-related-rail"')
        self.assertContains(response, "https://example.test/romper.jpg")
        self.assertContains(response, "Romper")

    def test_blanket_defaults_to_the_available_photographed_variant(self):
        self.product.slug = "soft-plush-baby-blanket-shawl"
        self.product.image_url = "https://example.test/unavailable-blue.webp"
        self.product.save()
        VariantInventory.objects.filter(variant=self.empty).update(reserved=0)
        self.variant.color = "brown"
        self.variant.save()
        self.empty.color = "pink"
        self.empty.save()
        ProductImage.objects.create(product=self.product, variant=self.variant, position=0,
                                    image_url="https://example.test/brown.webp", alt_text="Packaged blanket")
        ProductImage.objects.create(product=self.product, variant=self.variant, position=1,
                                    image_url="https://example.test/brown-detail.webp", alt_text="Fabric close-up")
        response = self.client.get(reverse("storefront:product_detail", args=[self.product.slug]))
        self.assertEqual(response.context["default_variant"], self.variant)
        photos = {item["id"]: item["photos"] for item in response.context["gallery_variants"]}
        self.assertEqual([item["label"] for item in photos[str(self.variant.pk)]], ["Packaged blanket", "Fabric close-up"])
        self.assertEqual(photos[str(self.empty.pk)], [])
        by_id = {item.pk: item for item in response.context["variants"]}
        self.assertEqual(by_id[self.variant.pk].option_photo, "https://example.test/brown.webp")
        self.assertEqual(by_id[self.empty.pk].option_photo, "")
        self.assertContains(response, 'data-colour="pink"')
        self.assertContains(response, "Ask us for the blanket dimensions")
        self.assertNotContains(response, "unavailable-blue.webp")

    def test_pagination_preserves_filters(self):
        Product.objects.bulk_create([
            Product(name=f'Dress {idx}', slug=f'dress-{idx}', category=self.product.category, price=100 + idx, is_active=True, status='published', stock=1)
            for idx in range(18)
        ])
        response = self.client.get(reverse('storefront:product_list'), {'size':'2y', 'condition':'new', 'q':'Dress', 'sort':'price_asc', 'page':'2'})
        query = response.context.get('pagination_query', '')
        self.assertIn('size=2y', query)
        self.assertIn('condition=new', query)
        self.assertIn('q=Dress', query)
        self.assertNotIn('page=', query)
