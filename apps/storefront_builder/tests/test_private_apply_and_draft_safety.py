"""Batch 9 backend tests: Private template apply draft safety, stale_revision, cross-tenant isolation, and unconditional preflight enforcement."""

import hashlib
import io
import zipfile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.stores.models import Store, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..models import MasterCompositionTemplate, StorefrontPage, StorefrontSection
from ..services import edit_history_service, layout_service


def _make_png():
    buf = io.BytesIO()
    Image.new("RGB", (48, 48), (40, 80, 140)).save(buf, format="PNG")
    return buf.getvalue()


def _make_zip(entries: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class PrivateApplyAndDraftSafetyTests(TestCase):
    def _make_store(self, slug):
        user = get_user_model().objects.create_user(slug, is_staff=False, is_superuser=False)
        store = Store.objects.create(
            name=f"Store {slug}",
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
        client = Client(HTTP_HOST=f"{slug}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
        client.force_login(user)
        draft = layout_service.get_or_create_draft(store, user=user)
        return store, user, client, draft

    def setUp(self):
        cache.clear()
        self.store_a, self.user_a, self.client_a, self.draft_a = self._make_store("b9-alpha")
        self.store_b, self.user_b, self.client_b, self.draft_b = self._make_store("b9-beta")
        self.private_url = reverse("dashboard:storefront-builder-v4-private")
        self.history_url = reverse("dashboard:storefront-builder-r4-history")

    def test_private_apply_preserves_customer_draft_config_sections_provenance_and_supports_undo(self):
        # 1. Populate Store A's draft with merchant header/footer/appearance/provenance/section
        self.draft_a.header_config = {"header_variant": "luxury_search", "custom_tag": "keep-me"}
        self.draft_a.footer_config = {"footer_variant": "minimal", "copyright": "Merchant A"}
        self.draft_a.appearance_config = {"palette_slug": "warm_sand"}
        self.draft_a.template_provenance = {"origin": "merchant_custom"}
        self.draft_a.save(update_fields=["header_config", "footer_config", "appearance_config", "template_provenance"])
        home_page, _ = StorefrontPage.objects.get_or_create(version=self.draft_a, page_type=StorefrontPage.PageType.HOME)
        existing_section = StorefrontSection.objects.create(
            page=home_page,
            section_key="rich_text",
            order=1,
            settings={"title": "محتوای ارزشمند فروشگاه"},
        )
        published_before = layout_service.get_or_create_layout(self.store_a).published_version
        original_comp = self.draft_a.composition

        # 2. Import a private HTML/ZIP template (storefront_state has ONLY import_diagnostics)
        z_bytes = _make_zip({
            "index.html": (
                "<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'><title>قالب خصوصی امن</title></head>"
                "<body><header><a class='store-logo' href='/'>برند</a></header>"
                "<main><h1>طراحی جدید خصوصی</h1><img src='assets/p.png' alt='p'></main>"
                "<footer><p>فوتر</p></footer></body></html>"
            ),
            "assets/p.png": _make_png(),
        })
        sha = hashlib.sha256(z_bytes).hexdigest()
        imp = self.client_a.post(
            self.private_url,
            {
                "action": "import_html",
                "file": SimpleUploadedFile("priv.zip", z_bytes, content_type="application/zip"),
                "analyzed_package_sha256": sha,
                "name": "قالب خصوصی امن",
            },
        )
        self.assertEqual(imp.status_code, 200, imp.content)
        tpl = MasterCompositionTemplate.objects.get(pk=imp.json()["id"])
        self.assertEqual(set(tpl.storefront_state.keys()), {"import_diagnostics"})

        # 3. Apply private template to Store A's customer draft
        self.draft_a.refresh_from_db()
        apply_resp = self.client_a.post(
            self.private_url,
            {
                "action": "apply",
                "id": tpl.pk,
                "revision": tpl.revision,
                "draft_id": self.draft_a.pk,
                "base_revision": self.draft_a.edit_revision,
                "confirm_replace": True,
            },
            content_type="application/json",
        )
        self.assertEqual(apply_resp.status_code, 200, apply_resp.content)
        body = apply_resp.json()
        self.draft_a.refresh_from_db()
        self.assertEqual(body["applied_customer_draft_id"], self.draft_a.pk)
        self.assertEqual(body["applied_customer_revision"], self.draft_a.edit_revision)

        # 4. Verify new composition applied AND ALL existing merchant config/sections/provenance preserved!
        self.assertEqual(self.draft_a.composition, tpl.draft)
        self.assertEqual(self.draft_a.header_config, {"header_variant": "luxury_search", "custom_tag": "keep-me"})
        self.assertEqual(self.draft_a.footer_config, {"footer_variant": "minimal", "copyright": "Merchant A"})
        self.assertEqual(self.draft_a.appearance_config, {"palette_slug": "warm_sand"})
        self.assertEqual(self.draft_a.template_provenance, {"origin": "merchant_custom"})
        self.assertTrue(StorefrontSection.objects.filter(pk=existing_section.pk).exists())
        # Published storefront was NOT auto-published
        self.assertEqual(layout_service.get_or_create_layout(self.store_a).published_version, published_before)
        # Private template remains intact
        tpl.refresh_from_db()
        self.assertIn("import_diagnostics", tpl.storefront_state)

        # 5. Undo restores previous composition cleanly
        undo_resp = self.client_a.post(
            self.history_url,
            {"command": "undo", "draft_id": self.draft_a.pk, "base_revision": self.draft_a.edit_revision},
            content_type="application/json",
        )
        self.assertEqual(undo_resp.status_code, 200, undo_resp.content)
        self.draft_a.refresh_from_db()
        self.assertEqual(self.draft_a.composition, original_comp)

    def test_genuine_stale_revision_and_cross_tenant_apply_rejected(self):
        tpl = MasterCompositionTemplate.objects.create(
            store=self.store_a,
            library=MasterCompositionTemplate.Library.PRIVATE,
            name="Private Stale Test",
            draft={},
            storefront_state={"import_diagnostics": {"pages": ["/"]}},
        )
        stale_rev = self.draft_a.edit_revision
        # Bump customer draft revision genuinely
        before = edit_history_service.snapshot_draft(self.draft_a)
        self.draft_a.header_config = {"header_variant": "minimal"}
        self.draft_a.save(update_fields=["header_config"])
        edit_history_service.record_change(draft=self.draft_a, actor=self.user_a, action_label="تغییر موازی", before_state=before)
        self.draft_a.refresh_from_db()
        self.assertGreater(self.draft_a.edit_revision, stale_rev)

        # Apply with stale base_revision -> HTTP 409 stale_revision
        stale_resp = self.client_a.post(
            self.private_url,
            {
                "action": "apply",
                "id": tpl.pk,
                "revision": tpl.revision,
                "draft_id": self.draft_a.pk,
                "base_revision": stale_rev,
                "confirm_replace": True,
            },
            content_type="application/json",
        )
        self.assertEqual(stale_resp.status_code, 409)
        self.assertEqual(stale_resp.json().get("code"), "stale_revision")

        # Cross-tenant Store B cannot apply Store A's private template -> 404
        cross_resp = self.client_b.post(
            self.private_url,
            {
                "action": "apply",
                "id": tpl.pk,
                "revision": tpl.revision,
                "draft_id": self.draft_b.pk,
                "base_revision": self.draft_b.edit_revision,
                "confirm_replace": True,
            },
            content_type="application/json",
        )
        self.assertEqual(cross_resp.status_code, 404)

    def test_unconditional_server_side_enforcement_cannot_be_bypassed_without_preflight_flag(self):
        warn_zip = _make_zip({
            "index.html": "<!doctype html><html lang='fa' dir='rtl'><head><title>Warn</title></head><body><main><a href='missing.html'>broken</a></main></body></html>",
        })
        sha = hashlib.sha256(warn_zip).hexdigest()

        # Omitting preflight_required AND analyzed_package_sha256 -> 400 preflight_identity_required
        r1 = self.client_a.post(
            self.private_url,
            {"action": "import_html", "file": SimpleUploadedFile("w.zip", warn_zip, content_type="application/zip")},
        )
        self.assertEqual(r1.status_code, 400)
        self.assertEqual(r1.json()["error"], "preflight_identity_required")

        # Omitting preflight_required AND warnings_accepted on READY_WITH_WARNINGS -> 400 warnings_acceptance_required
        r2 = self.client_a.post(
            self.private_url,
            {
                "action": "import_html",
                "file": SimpleUploadedFile("w.zip", warn_zip, content_type="application/zip"),
                "analyzed_package_sha256": sha,
            },
        )
        self.assertEqual(r2.status_code, 400)
        self.assertEqual(r2.json()["error"], "warnings_acceptance_required")

    def test_private_version_management_and_delete_with_confirmation(self):
        import io
        import zipfile
        from PIL import Image, ImageDraw
        from ..master_factory import gallery_releases
        from ..models import MasterCompositionTemplate

        def _make_rich_png(bg, fg):
            img = Image.new("RGB", (320, 200), bg)
            draw = ImageDraw.Draw(img)
            draw.rectangle([16, 16, 304, 184], outline=fg, width=5)
            draw.ellipse([90, 40, 230, 160], fill=fg)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue()

        created = self.client_a.post(
            self.private_url,
            {"action": "create", "name": "قالب نسخه و حذف", "industry": "کتاب", "style": "مینیمال"},
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 200)
        tpl = MasterCompositionTemplate.objects.get(pk=created.json()["id"])

        # Create region and add a meaningful native heading node for version 1
        reg_r = self.client_a.post(
            self.private_url,
            {
                "action": "edit",
                "id": tpl.pk,
                "revision": tpl.revision,
                "mutation": {"type": "composition.create", "placement": "home_start"},
            },
            content_type="application/json",
        )
        self.assertEqual(reg_r.status_code, 200, reg_r.content)
        tpl.refresh_from_db()
        region_id, region = next(iter(tpl.draft["regions"].items()))
        cell_id = next(nid for nid, node in region["nodes"].items() if node.get("type") == "cell")

        add_r = self.client_a.post(
            self.private_url,
            {
                "action": "edit",
                "id": tpl.pk,
                "revision": tpl.revision,
                "mutation": {
                    "type": "composition.insert",
                    "region_id": region_id,
                    "parent_cell_id": cell_id,
                    "element_type": "heading",
                    "props": {"text": "عنوان نسخه اول — کلکسیون بهاری"},
                },
            },
            content_type="application/json",
        )
        self.assertEqual(add_r.status_code, 200, add_r.content)
        tpl.refresh_from_db()
        region = tpl.draft["regions"][region_id]
        heading_node_id = next(
            nid for nid, node in region["nodes"].items() if node.get("type") == "heading"
        )

        # Save version 1 (must NEVER appear in public gallery releases)
        sv1 = self.client_a.post(
            self.private_url,
            {"action": "save_version", "id": tpl.pk, "revision": tpl.revision},
            content_type="application/json",
        )
        self.assertEqual(sv1.status_code, 200, sv1.content)
        self.assertEqual(sv1.json()["published_version"], 1)
        self.assertFalse(gallery_releases().filter(template=tpl).exists())

        # Meaningfully modify the document before saving version 2
        tpl.refresh_from_db()
        edit_v2 = self.client_a.post(
            self.private_url,
            {
                "action": "edit",
                "id": tpl.pk,
                "revision": tpl.revision,
                "mutation": {
                    "type": "composition.update",
                    "region_id": region_id,
                    "node_id": heading_node_id,
                    "props": {"text": "عنوان نسخه دوم — ویرایش کامل تابستانی"},
                },
            },
            content_type="application/json",
        )
        self.assertEqual(edit_v2.status_code, 200, edit_v2.content)
        tpl.refresh_from_db()

        # Save version 2
        sv2 = self.client_a.post(
            self.private_url,
            {"action": "save_version", "id": tpl.pk, "revision": tpl.revision},
            content_type="application/json",
        )
        self.assertEqual(sv2.status_code, 200, sv2.content)
        self.assertEqual(sv2.json()["published_version"], 2)

        # List versions and preview BOTH versions verifying distinct rendered content
        ver_resp = self.client_a.get(self.private_url + f"?versions={tpl.pk}")
        self.assertEqual(ver_resp.status_code, 200)
        self.assertEqual(ver_resp.json()["versions"], [2, 1])

        prev_v1 = self.client_a.get(self.private_url + f"?preview={tpl.pk}&version=1")
        prev_v2 = self.client_a.get(self.private_url + f"?preview={tpl.pk}&version=2")
        self.assertEqual(prev_v1.status_code, 200)
        self.assertEqual(prev_v2.status_code, 200)
        self.assertIn("عنوان نسخه اول — کلکسیون بهاری", prev_v1.content.decode("utf-8"))
        self.assertNotIn("عنوان نسخه دوم — ویرایش کامل تابستانی", prev_v1.content.decode("utf-8"))
        self.assertIn("عنوان نسخه دوم — ویرایش کامل تابستانی", prev_v2.content.decode("utf-8"))
        self.assertNotIn("عنوان نسخه اول — کلکسیون بهاری", prev_v2.content.decode("utf-8"))

        # Restore version 1 and verify actual document content reverted
        tpl.refresh_from_db()
        rest = self.client_a.post(
            self.private_url,
            {"action": "restore_version", "id": tpl.pk, "revision": tpl.revision, "number": 1},
            content_type="application/json",
        )
        self.assertEqual(rest.status_code, 200, rest.content)
        tpl.refresh_from_db()
        self.assertEqual(
            tpl.draft["regions"][region_id]["nodes"][heading_node_id]["props"]["text"],
            "عنوان نسخه اول — کلکسیون بهاری",
        )

        # Undo restoration and verify document returns to version 2 content
        undo_r = self.client_a.post(
            self.private_url,
            {"action": "undo", "id": tpl.pk, "revision": tpl.revision},
            content_type="application/json",
        )
        self.assertEqual(undo_r.status_code, 200, undo_r.content)
        tpl.refresh_from_db()
        self.assertEqual(
            tpl.draft["regions"][region_id]["nodes"][heading_node_id]["props"]["text"],
            "عنوان نسخه دوم — ویرایش کامل تابستانی",
        )

        # Rename & Duplicate
        ren = self.client_a.post(
            self.private_url,
            {"action": "metadata", "id": tpl.pk, "revision": tpl.revision, "name": "قالب تغییرنام‌یافته", "industry": "کتاب", "style": "مدرن"},
            content_type="application/json",
        )
        self.assertEqual(ren.status_code, 200, ren.content)
        tpl.refresh_from_db()
        self.assertEqual(tpl.name, "قالب تغییرنام‌یافته")

        dup = self.client_a.post(
            self.private_url,
            {"action": "duplicate", "id": tpl.pk, "revision": tpl.revision},
            content_type="application/json",
        )
        self.assertEqual(dup.status_code, 200, dup.content)
        dup_id = dup.json()["id"]
        self.assertNotEqual(dup_id, tpl.pk)

        # Delete without confirm_delete=True must be rejected
        tpl.refresh_from_db()
        no_conf = self.client_a.post(
            self.private_url,
            {"action": "delete", "id": tpl.pk, "revision": tpl.revision},
            content_type="application/json",
        )
        self.assertEqual(no_conf.status_code, 400)
        self.assertTrue(MasterCompositionTemplate.objects.filter(pk=tpl.pk).exists())

        # Cross-tenant delete by Store B must be denied (404)
        cross = self.client_b.post(
            self.private_url,
            {"action": "delete", "id": tpl.pk, "revision": tpl.revision, "confirm_delete": True},
            content_type="application/json",
        )
        self.assertEqual(cross.status_code, 404)
        self.assertTrue(MasterCompositionTemplate.objects.filter(pk=tpl.pk).exists())

        # Confirmed delete by Store A succeeds cleanly
        ok_del = self.client_a.post(
            self.private_url,
            {"action": "delete", "id": tpl.pk, "revision": tpl.revision, "confirm_delete": True},
            content_type="application/json",
        )
        self.assertEqual(ok_del.status_code, 200, ok_del.content)
        self.assertTrue(ok_del.json().get("deleted"))
        self.assertFalse(MasterCompositionTemplate.objects.filter(pk=tpl.pk).exists())

        # Safe original-design comparison strips untrusted scripts & serves strict CSP
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr("assets/hero.png", _make_rich_png("#1E3A5F", "#E2A03F"))
            zf.writestr("styles.css", "body{font-family:Vazirmatn,sans-serif;background:#FAF8F5;} .hero{color:#1E3A5F;}")
            zf.writestr(
                "index.html",
                "<!DOCTYPE html><html lang='fa' dir='rtl'><head><meta charset='utf-8'>"
                "<title>قالب امن تست</title><link rel='stylesheet' href='styles.css'></head>"
                "<body onload='window.__xss=1'><header><nav><a href='/'>خانه</a></nav></header>"
                "<main><section class='hero'><h1 onclick='alert(1)'>تیتر اصلی امن</h1>"
                "<img src='assets/hero.png' alt='بنر'></section></main>"
                "<script>window.__xss_ran = true;</script>"
                "<footer><p>پاورقی امن</p></footer></body></html>",
            )
        zbuf.seek(0)
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile("safe-compare.zip", zbuf.getvalue(), content_type="application/zip")
        an = self.client_a.post(self.private_url, {"action": "analyze_html", "file": upload})
        self.assertEqual(an.status_code, 200, an.content)
        an_data = an.json()
        self.assertTrue(an_data.get("preflight_preview_url"))
        self.assertTrue(an_data.get("preflight_original_preview_url"))
        orig_resp = self.client_a.get(an_data["preflight_original_preview_url"])
        self.assertEqual(orig_resp.status_code, 200)
        csp = orig_resp.headers.get("Content-Security-Policy", "")
        self.assertIn("script-src 'none'", csp)
        orig_html = orig_resp.content.decode("utf-8")
        self.assertNotIn("<script", orig_html.lower())
        self.assertNotIn("__xss_ran", orig_html)
        self.assertNotIn("onload=", orig_html.lower())
        self.assertNotIn("onclick=", orig_html.lower())
        self.assertIn("data:image/png;base64,", orig_html)
        self.assertIn("font-family:Vazirmatn", orig_html)
