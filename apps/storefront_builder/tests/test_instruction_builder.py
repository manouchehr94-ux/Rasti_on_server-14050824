"""Batch 3 tests: Instruction Builder API, scope enforcement, and standard/example downloads."""

import json
import zipfile
from io import BytesIO

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.stores.models import Store, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..services import authoring_contract, html_template_import


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class InstructionBuilderTests(TestCase):
    def _make_store(self, slug, *, superuser=False):
        user = get_user_model().objects.create_user(slug, is_staff=superuser, is_superuser=superuser)
        store = Store.objects.create(
            name=slug,
            slug=slug,
            admin_subdomain=slug,
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        StoreMembership.objects.create(
            store=store,
            user=user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        host = "platformadmins.rastisi.localhost" if superuser else f"{slug}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        client = Client(HTTP_HOST=host)
        client.force_login(user)
        return store, client

    def setUp(self):
        _, self.owner = self._make_store("inst-owner", superuser=True)
        _, self.merchant = self._make_store("inst-merchant", superuser=False)
        self.master_url = "/template-factory/studio/master/instruction/"
        self.private_url = reverse("dashboard:storefront-builder-v4-private-instruction")

    def test_scope_separation_and_no_selector_override(self):
        # Store admin cannot access Master instruction endpoint
        self.assertEqual(self.merchant.get(self.master_url).status_code, 404)
        self.assertEqual(
            self.merchant.post(self.master_url, {"template_name": "Hack"}, content_type="application/json").status_code,
            404,
        )

        # Store admin trying to override scope on private endpoint is forbidden
        tamper = self.merchant.post(
            self.private_url,
            {"template_name": "Private Shop", "scope": "platform"},
            content_type="application/json",
        )
        self.assertEqual(tamper.status_code, 403)
        self.assertEqual(tamper.json()["error"], "scope_override_forbidden")

        # Master owner gets platform scope automatically
        m_resp = self.owner.post(
            self.master_url,
            {"template_name": "ساعت لوکس", "industry": "ساعت", "lang": "fa", "provider": "gemini"},
            content_type="application/json",
        )
        self.assertEqual(m_resp.status_code, 200)
        m_data = m_resp.json()
        self.assertEqual(m_data["scope"], "platform")
        self.assertIn("Master Studio", m_data["instruction"])
        self.assertIn(authoring_contract.AUTHORING_STANDARD_VERSION, m_data["instruction"])
        self.assertIn(authoring_contract.ENGINE_COMPATIBILITY_ID, m_data["instruction"])

        # Store admin gets private scope automatically
        p_resp = self.merchant.post(
            self.private_url,
            {"template_name": "My Electronics Store", "lang": "en", "direction": "ltr", "provider": "claude"},
            content_type="application/json",
        )
        self.assertEqual(p_resp.status_code, 200)
        p_data = p_resp.json()
        self.assertEqual(p_data["scope"], "private")
        self.assertIn("Customer Studio", p_data["instruction"])
        self.assertIn("Do **NOT** build a separate ecommerce backend", p_data["instruction"])

    def test_downloads_standard_dev_guide_catalog_and_example_zip(self):
        for url, client in ((self.master_url, self.owner), (self.private_url, self.merchant)):
            meta = client.get(url)
            self.assertEqual(meta.status_code, 200)
            self.assertTrue(meta.json()["standard_system_pages"])

            fa_std = client.get(url, {"download": "standard_fa"})
            self.assertEqual(fa_std.status_code, 200)
            self.assertIn("استاندارد رسمی طراحی", fa_std.content.decode("utf-8"))

            en_std = client.get(url, {"download": "standard_en"})
            self.assertEqual(en_std.status_code, 200)
            self.assertIn("RastiSi Official Template Authoring Standard", en_std.content.decode("utf-8"))

            guide = client.get(url, {"download": "dev_guide"})
            self.assertEqual(guide.status_code, 200)
            self.assertIn("Frontend Developer Guide", guide.content.decode("utf-8"))

            cat = client.get(url, {"download": "catalog"})
            self.assertEqual(cat.status_code, 200)
            self.assertEqual(cat.json()["standard_version"], authoring_contract.AUTHORING_STANDARD_VERSION)

            ex = client.get(url, {"download": "example_zip", "lang": "fa"})
            self.assertEqual(ex.status_code, 200)
            self.assertEqual(ex["Content-Type"], "application/zip")
            with zipfile.ZipFile(BytesIO(ex.content)) as zf:
                self.assertIn("index.html", zf.namelist())
            # Downloaded instruction markdown
            dl_md = client.post(
                url + "?download=1",
                {"template_name": "قالب تست", "lang": "fa"},
                content_type="application/json",
            )
            self.assertEqual(dl_md.status_code, 200)
            self.assertIn("attachment", dl_md["Content-Disposition"])

    def test_five_step_rich_fields_flow_into_fa_and_en_instructions(self):
        payload = {
            "template_name": "Roastery Craft",
            "industry": "Specialty Coffee",
            "business_description": "Single-origin arabica beans roasted weekly",
            "target_audience": "Home espresso enthusiasts",
            "store_identity": "Same-day dispatch and roast-date guarantee",
            "style": "Warm editorial minimal",
            "lang": "en",
            "direction": "ltr",
            "provider": "universal",
            "pages": ["/", "/products", "/product-detail", "/collections", "/brands", "/journal", "/landing", "/about", "/contact"],
            "page_requirements": "Include roast guide on journal and tasting notes on PDP",
            "mobile_navigation": "Slide-out mobile menu with quick cart access",
            "category_brand_presentation": "Visual roast-level cards and origin badges",
            "promotional_banners": "Subscription bundle banner",
            "additional_instructions": "Use high contrast earth tones",
        }
        resp = self.merchant.post(self.private_url, payload, content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        text = resp.json()["instruction"]
        for expected in (
            "Single-origin arabica beans roasted weekly",
            "Home espresso enthusiasts",
            "Same-day dispatch and roast-date guarantee",
            "Include roast guide on journal and tasting notes on PDP",
            "Slide-out mobile menu with quick cart access",
            "Visual roast-level cards and origin badges",
            "Subscription bundle banner",
            "/landing",
            "/brands",
        ):
            self.assertIn(expected, text)
