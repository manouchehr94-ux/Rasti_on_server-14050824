"""Regression tests for Package 4 gaps:
- Public PDP Category Attributes projection & rendering (storefront-visible only)
- 335 Premium V3 icons exposed to V4 workspace
- Search and Wishlist tenant isolation
"""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.catalog.models import (
    Attribute,
    Category,
    CategoryAttributeSchema,
    Product,
    ProductAttributeValue,
    Vendor,
)
from apps.catalog.views import build_product_detail_context
from apps.core.models import ShopSettings
from apps.core.premium_icons import CANONICAL_IDS
from apps.customers.models import Customer, Wishlist
from apps.storefront_builder.services import layout_service
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class Package4InspectorAndDataSecurityTests(TestCase):
    def _make_store(self, name, *, superuser=False):
        user = get_user_model().objects.create_user(name, is_staff=superuser, is_superuser=superuser)
        store = Store.objects.create(
            name=name, slug=name, admin_subdomain=name, status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        ShopSettings.provision_for(store)
        StoreDomain.objects.create(store=store, hostname=f"{name}.localhost", is_primary=True, verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now())
        StoreMembership.objects.create(
            store=store, user=user, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        vendor = Vendor.objects.create(store=store, name=f"فروشنده {name}", slug=f"v-{name}")
        category = Category.objects.create(store=store, name=f"دسته {name}", slug=f"c-{name}", is_active=True)
        product = Product.objects.create(
            store=store, vendor=vendor, category=category,
            name=f"کالای {name}", slug=f"p-{name}", sku=f"SKU-{name.upper()}",
            price=180000, stock=5, status=Product.Status.ACTIVE,
        )
        return store, user, category, product

    def setUp(self):
        self.store_a, self.user_a, self.cat_a, self.prod_a = self._make_store("pkg4-a", superuser=True)
        self.store_b, self.user_b, self.cat_b, self.prod_b = self._make_store("pkg4-b")

    def test_pdp_category_attributes_render_only_storefront_visible(self):
        pub_attr = Attribute.objects.create(
            store=self.store_a, code="material", label="جنس بدنه",
            data_type=Attribute.DataType.TEXT,
        )
        priv_attr = Attribute.objects.create(
            store=self.store_a, code="supplier_secret", label="کد داخلی تامین‌کننده",
            data_type=Attribute.DataType.TEXT,
        )
        CategoryAttributeSchema.objects.create(
            category=self.cat_a, attribute=pub_attr, group="مشخصات فنی", is_visible_on_storefront=True,
        )
        CategoryAttributeSchema.objects.create(
            category=self.cat_a, attribute=priv_attr, group="داخلی", is_visible_on_storefront=False,
        )
        ProductAttributeValue.objects.create(product=self.prod_a, attribute=pub_attr, text_value="آلومینیوم")
        ProductAttributeValue.objects.create(product=self.prod_a, attribute=priv_attr, text_value="SECRET-999")

        client = Client(HTTP_HOST="pkg4-a.localhost")
        resp = client.get(reverse("catalog:product-detail", args=[self.prod_a.slug]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "آلومینیوم")
        self.assertNotContains(resp, "SECRET-999")
        self.assertNotContains(resp, "کد داخلی تامین‌کننده")

    def test_search_and_wishlist_tenant_isolation(self):
        # Search on store A must never return store B product
        client_a = Client(HTTP_HOST="pkg4-a.localhost")
        search_resp = client_a.get(reverse("catalog:product-list"), {"q": self.prod_b.name})
        self.assertEqual(search_resp.status_code, 200)
        self.assertContains(search_resp, "کالایی یافت نشد")
        self.assertNotContains(search_resp, self.prod_b.slug)

        # Wishlist on store A must only count/show store A items
        customer = Customer.objects.create(user=self.user_a, full_name="مشتری تست", phone="09120001122")
        Wishlist.objects.create(customer=customer, product=self.prod_a)
        Wishlist.objects.create(customer=customer, product=self.prod_b)
        client_a.force_login(self.user_a)
        wl_resp = client_a.get(reverse("customers:wishlist"))
        self.assertEqual(wl_resp.status_code, 200)
        self.assertContains(wl_resp, self.prod_a.name)
        self.assertNotContains(wl_resp, self.prod_b.name)

    def test_v4_workspace_exposes_all_335_premium_icons(self):
        layout_service.get_or_create_draft(self.store_a, user=self.user_a)
        admin = Client(HTTP_HOST=f"pkg4-a.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
        admin.force_login(self.user_a)
        resp = admin.get(reverse("dashboard:storefront-builder-r4-v4"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(CANONICAL_IDS), 335)
        self.assertContains(resp, '"premium_icons"')
        self.assertContains(resp, "RS-0185")
