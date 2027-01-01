"""تست‌های لینک‌های شبکه‌های اجتماعی — مدل، داشبورد، فروشگاه."""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.content.models import SOCIAL_ICON_MAP, SocialLink, validate_social_url
from apps.stores.models import Store, StoreMembership


def _grant_akhlaghi_membership(user):
    StoreMembership.objects.create(
        store=Store.objects.get(slug="akhlaghi"), user=user,
        role=StoreMembership.Role.OWNER, status=StoreMembership.MembershipStatus.ACTIVE,
        accepted_at=timezone.now(),
    )


def _akhlaghi():
    return Store.objects.get(slug="akhlaghi")

User = get_user_model()


# ============================================================ MODEL TESTS


class SocialLinkModelTests(TestCase):
    """تست‌های مدل SocialLink."""

    def test_valid_creation(self):
        link = SocialLink.objects.create(store=_akhlaghi(), 
            platform="instagram", title="اینستاگرام ما",
            url="https://instagram.com/myshop", is_active=True,
        )
        self.assertTrue(link.pk)
        self.assertEqual(link.icon_name, "instagram")

    def test_title_required(self):
        link = SocialLink(platform="telegram", title="", url="https://t.me/myshop")
        with self.assertRaises(ValidationError):
            link.full_clean()

    def test_url_required(self):
        link = SocialLink(platform="telegram", title="تلگرام", url="")
        with self.assertRaises(ValidationError):
            link.full_clean()

    def test_https_accepted(self):
        link = SocialLink(platform="instagram", title="T", url="https://instagram.com/x")
        link.full_clean()  # OK

    def test_http_accepted(self):
        link = SocialLink(platform="custom", title="T", url="http://example.com")
        link.full_clean()  # OK

    def test_javascript_rejected(self):
        link = SocialLink(platform="custom", title="T", url="javascript:alert(1)")
        with self.assertRaises(ValidationError):
            link.full_clean()

    def test_data_scheme_rejected(self):
        link = SocialLink(platform="custom", title="T", url="data:text/html,test")
        with self.assertRaises(ValidationError):
            link.full_clean()

    def test_vbscript_rejected(self):
        link = SocialLink(platform="custom", title="T", url="vbscript:MsgBox")
        with self.assertRaises(ValidationError):
            link.full_clean()

    def test_protocol_relative_rejected(self):
        link = SocialLink(platform="custom", title="T", url="//evil.com")
        with self.assertRaises(ValidationError):
            link.full_clean()

    def test_malformed_url_rejected(self):
        link = SocialLink(platform="custom", title="T", url="not a url")
        with self.assertRaises(ValidationError):
            link.full_clean()

    def test_stable_ordering(self):
        SocialLink.objects.create(store=_akhlaghi(), platform="telegram", title="B", url="https://t.me/b", display_order=2)
        SocialLink.objects.create(store=_akhlaghi(), platform="instagram", title="A", url="https://instagram.com/a", display_order=1)
        titles = list(SocialLink.objects.values_list("title", flat=True))
        self.assertEqual(titles, ["A", "B"])

    def test_ordering_tiebreaker_by_id(self):
        a = SocialLink.objects.create(store=_akhlaghi(), platform="telegram", title="First", url="https://t.me/a", display_order=0)
        b = SocialLink.objects.create(store=_akhlaghi(), platform="instagram", title="Second", url="https://instagram.com/b", display_order=0)
        titles = list(SocialLink.objects.values_list("title", flat=True))
        self.assertEqual(titles, ["First", "Second"])

    def test_persian_platform_labels(self):
        link = SocialLink(platform="instagram", title="T", url="https://x.com")
        self.assertEqual(link.get_platform_display(), "اینستاگرام")

    def test_custom_platform(self):
        link = SocialLink.objects.create(store=_akhlaghi(), 
            platform="custom", title="وبسایت", url="https://example.com"
        )
        self.assertEqual(link.effective_icon_name, "link")

    def test_icon_mapping_safety_valid(self):
        link = SocialLink(platform="custom", title="T", url="https://x.com", icon_name="telegram")
        link.full_clean()  # OK — telegram is in allowed values

    def test_icon_mapping_safety_invalid(self):
        link = SocialLink(platform="custom", title="T", url="https://x.com", icon_name="<script>alert(1)</script>")
        with self.assertRaises(ValidationError) as ctx:
            link.full_clean()
        self.assertIn("icon_name", ctx.exception.message_dict)

    def test_effective_icon_from_platform(self):
        link = SocialLink(platform="youtube", title="T", url="https://youtube.com", icon_name="")
        self.assertEqual(link.effective_icon_name, "youtube")

    def test_str_representation(self):
        link = SocialLink(platform="telegram", title="تلگرام فروشگاه", url="https://t.me/x")
        self.assertIn("تلگرام فروشگاه", str(link))

    def test_all_platforms_have_icons(self):
        for platform_val, _ in SocialLink.Platform.choices:
            self.assertIn(platform_val, SOCIAL_ICON_MAP)


class SocialURLValidatorTests(TestCase):
    """تست‌های اعتبارسنجی URL شبکه اجتماعی."""

    def test_https_valid(self):
        validate_social_url("https://instagram.com/shop")

    def test_http_valid(self):
        validate_social_url("http://example.com")

    def test_empty_rejected(self):
        with self.assertRaises(ValidationError):
            validate_social_url("")

    def test_whitespace_only_rejected(self):
        with self.assertRaises(ValidationError):
            validate_social_url("   ")

    def test_javascript_rejected(self):
        with self.assertRaises(ValidationError):
            validate_social_url("javascript:void(0)")

    def test_data_rejected(self):
        with self.assertRaises(ValidationError):
            validate_social_url("data:text/html,<h1>X</h1>")

    def test_vbscript_rejected(self):
        with self.assertRaises(ValidationError):
            validate_social_url("vbscript:MsgBox")

    def test_protocol_relative_rejected(self):
        with self.assertRaises(ValidationError):
            validate_social_url("//evil.com/path")

    def test_ftp_rejected(self):
        with self.assertRaises(ValidationError):
            validate_social_url("ftp://files.example.com")

    def test_mailto_rejected(self):
        """Social links must be http/https only, not mailto."""
        with self.assertRaises(ValidationError):
            validate_social_url("mailto:x@x.com")


# ============================================================ DASHBOARD ACCESS TESTS


class SocialLinkDashboardAccessTests(TestCase):
    """تست‌های دسترسی به داشبورد شبکه‌های اجتماعی."""

    def setUp(self):
        self.staff = User.objects.create_user(username="staff_sl", password="pass!", is_staff=True)
        _grant_akhlaghi_membership(self.staff)
        self.non_staff = User.objects.create_user(username="user_sl", password="pass!", is_staff=False)

    def test_anonymous_redirected(self):
        response = self.client.get(reverse("dashboard:social-link-list"))
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("/admin-portal/login/", response.url)
        self.assertIn("admin_return=", response.url)

    def test_non_staff_rejected(self):
        self.client.login(username="user_sl", password="pass!")
        response = self.client.get(reverse("dashboard:social-link-list"))
        self.assertEqual(response.status_code, 302)

    def test_staff_allowed(self):
        self.client.login(username="staff_sl", password="pass!")
        response = self.client.get(reverse("dashboard:social-link-list"))
        self.assertEqual(response.status_code, 200)

    def test_list_page_accessible(self):
        self.client.login(username="staff_sl", password="pass!")
        response = self.client.get(reverse("dashboard:social-link-list"))
        self.assertContains(response, "شبکه‌های اجتماعی")

    def test_add_page_accessible(self):
        self.client.login(username="staff_sl", password="pass!")
        response = self.client.get(reverse("dashboard:social-link-add"))
        self.assertEqual(response.status_code, 200)

    def test_edit_page_accessible(self):
        self.client.login(username="staff_sl", password="pass!")
        link = SocialLink.objects.create(store=_akhlaghi(), platform="telegram", title="T", url="https://t.me/x")
        response = self.client.get(reverse("dashboard:social-link-edit", args=[link.pk]))
        self.assertEqual(response.status_code, 200)

    def test_delete_requires_post(self):
        self.client.login(username="staff_sl", password="pass!")
        link = SocialLink.objects.create(store=_akhlaghi(), platform="telegram", title="T", url="https://t.me/x")
        response = self.client.get(reverse("dashboard:social-link-delete", args=[link.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(SocialLink.objects.filter(pk=link.pk).exists())

    def test_toggle_requires_post(self):
        self.client.login(username="staff_sl", password="pass!")
        link = SocialLink.objects.create(store=_akhlaghi(), platform="telegram", title="T", url="https://t.me/x")
        response = self.client.get(reverse("dashboard:social-link-toggle", args=[link.pk]))
        self.assertEqual(response.status_code, 405)

    def test_csrf_required(self):
        """CSRF enforcement is consistent with Django middleware defaults."""
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        client.login(username="staff_sl", password="pass!")
        link = SocialLink.objects.create(store=_akhlaghi(), platform="telegram", title="T", url="https://t.me/x")
        response = client.post(reverse("dashboard:social-link-delete", args=[link.pk]))
        self.assertEqual(response.status_code, 403)


# ============================================================ DASHBOARD CRUD TESTS


class SocialLinkDashboardCRUDTests(TestCase):
    """تست‌های CRUD داشبورد شبکه‌های اجتماعی."""

    def setUp(self):
        self.staff = User.objects.create_user(username="staff_crud", password="pass!", is_staff=True)
        _grant_akhlaghi_membership(self.staff)
        self.client.login(username="staff_crud", password="pass!")

    def test_create(self):
        response = self.client.post(reverse("dashboard:social-link-add"), {
            "platform": "instagram", "title": "اینستاگرام فروشگاه",
            "url": "https://instagram.com/myshop", "display_order": "1",
            "is_active": "on", "show_in_footer": "on",
        })
        self.assertRedirects(response, reverse("dashboard:social-link-list"))
        self.assertTrue(SocialLink.objects.filter(title="اینستاگرام فروشگاه").exists())

    def test_edit(self):
        link = SocialLink.objects.create(store=_akhlaghi(), platform="telegram", title="Old", url="https://t.me/old")
        response = self.client.post(reverse("dashboard:social-link-edit", args=[link.pk]), {
            "platform": "telegram", "title": "New Title",
            "url": "https://t.me/new", "display_order": "5",
            "is_active": "on", "show_in_footer": "on",
        })
        self.assertRedirects(response, reverse("dashboard:social-link-list"))
        link.refresh_from_db()
        self.assertEqual(link.title, "New Title")
        self.assertEqual(link.url, "https://t.me/new")

    def test_delete(self):
        link = SocialLink.objects.create(store=_akhlaghi(), platform="telegram", title="Del", url="https://t.me/del")
        response = self.client.post(reverse("dashboard:social-link-delete", args=[link.pk]))
        self.assertRedirects(response, reverse("dashboard:social-link-list"))
        self.assertFalse(SocialLink.objects.filter(pk=link.pk).exists())

    def test_activate(self):
        link = SocialLink.objects.create(store=_akhlaghi(), platform="telegram", title="T", url="https://t.me/x", is_active=False)
        self.client.post(reverse("dashboard:social-link-toggle", args=[link.pk]))
        link.refresh_from_db()
        self.assertTrue(link.is_active)

    def test_deactivate(self):
        link = SocialLink.objects.create(store=_akhlaghi(), platform="telegram", title="T", url="https://t.me/x", is_active=True)
        self.client.post(reverse("dashboard:social-link-toggle", args=[link.pk]))
        link.refresh_from_db()
        self.assertFalse(link.is_active)

    def test_header_visibility_saved(self):
        response = self.client.post(reverse("dashboard:social-link-add"), {
            "platform": "linkedin", "title": "لینکدین",
            "url": "https://linkedin.com/company/x", "display_order": "0",
            "is_active": "on", "show_in_header": "on", "show_in_footer": "on",
        })
        link = SocialLink.objects.get(title="لینکدین")
        self.assertTrue(link.show_in_header)

    def test_footer_visibility_saved(self):
        response = self.client.post(reverse("dashboard:social-link-add"), {
            "platform": "youtube", "title": "یوتیوب",
            "url": "https://youtube.com/c/x", "display_order": "0",
            "is_active": "on", "show_in_footer": "on",
        })
        link = SocialLink.objects.get(title="یوتیوب")
        self.assertTrue(link.show_in_footer)

    def test_display_order_saved(self):
        self.client.post(reverse("dashboard:social-link-add"), {
            "platform": "aparat", "title": "آپارات",
            "url": "https://aparat.com/x", "display_order": "42",
            "is_active": "on", "show_in_footer": "on",
        })
        link = SocialLink.objects.get(title="آپارات")
        self.assertEqual(link.display_order, 42)

    def test_invalid_url_rejected(self):
        response = self.client.post(reverse("dashboard:social-link-add"), {
            "platform": "custom", "title": "Bad",
            "url": "javascript:alert(1)", "display_order": "0",
            "is_active": "on", "show_in_footer": "on",
        })
        # Should not redirect — stays on form with error
        self.assertEqual(response.status_code, 200)
        self.assertFalse(SocialLink.objects.filter(title="Bad").exists())

    def test_invalid_edit_preserves_record(self):
        link = SocialLink.objects.create(store=_akhlaghi(), platform="telegram", title="Keep", url="https://t.me/keep")
        self.client.post(reverse("dashboard:social-link-edit", args=[link.pk]), {
            "platform": "telegram", "title": "",  # Invalid: blank title
            "url": "https://t.me/new", "display_order": "0",
            "is_active": "on", "show_in_footer": "on",
        })
        link.refresh_from_db()
        self.assertEqual(link.title, "Keep")  # Not modified


# ============================================================ STOREFRONT TESTS


class SocialLinkStorefrontTests(TestCase):
    """تست‌های نمایش لینک‌های اجتماعی در فروشگاه."""

    def test_active_footer_link_renders(self):
        SocialLink.objects.create(store=_akhlaghi(), 
            platform="telegram", title="تلگرام ما",
            url="https://t.me/myshop", is_active=True, show_in_footer=True,
        )
        response = self.client.get("/")
        self.assertContains(response, "https://t.me/myshop")
        self.assertContains(response, 'aria-label="تلگرام ما"')

    def test_inactive_link_hidden(self):
        SocialLink.objects.create(store=_akhlaghi(), 
            platform="telegram", title="Hidden",
            url="https://t.me/hidden", is_active=False, show_in_footer=True,
        )
        response = self.client.get("/")
        self.assertNotContains(response, "https://t.me/hidden")

    def test_header_only_absent_from_footer(self):
        SocialLink.objects.create(store=_akhlaghi(), 
            platform="instagram", title="IG",
            url="https://instagram.com/ig", is_active=True,
            show_in_header=True, show_in_footer=False,
        )
        response = self.client.get("/")
        # The footer .socials section should not contain this link
        self.assertNotContains(response, "https://instagram.com/ig")

    def test_footer_only_link_renders_in_footer(self):
        SocialLink.objects.create(store=_akhlaghi(), 
            platform="facebook", title="فیسبوک",
            url="https://facebook.com/fb", is_active=True,
            show_in_header=False, show_in_footer=True,
        )
        response = self.client.get("/")
        self.assertContains(response, "https://facebook.com/fb")

    def test_correct_ordering(self):
        SocialLink.objects.create(store=_akhlaghi(), platform="telegram", title="Second", url="https://t.me/b", is_active=True, show_in_footer=True, display_order=2)
        SocialLink.objects.create(store=_akhlaghi(), platform="instagram", title="First", url="https://instagram.com/a", is_active=True, show_in_footer=True, display_order=1)
        response = self.client.get("/")
        content = response.content.decode()
        pos_first = content.find("https://instagram.com/a")
        pos_second = content.find("https://t.me/b")
        self.assertGreater(pos_first, -1)
        self.assertGreater(pos_second, -1)
        self.assertLess(pos_first, pos_second)

    def test_safe_target_and_rel(self):
        SocialLink.objects.create(store=_akhlaghi(), 
            platform="telegram", title="T",
            url="https://t.me/x", is_active=True, show_in_footer=True,
        )
        response = self.client.get("/")
        self.assertContains(response, 'target="_blank"')
        self.assertContains(response, 'rel="noopener noreferrer"')

    def test_title_escaped(self):
        SocialLink.objects.create(store=_akhlaghi(), 
            platform="custom", title='<script>alert("xss")</script>',
            url="https://example.com", is_active=True, show_in_footer=True,
        )
        response = self.client.get("/")
        self.assertNotContains(response, '<script>alert("xss")</script>')
        self.assertContains(response, "&lt;script&gt;")

    def test_empty_state_omits_wrapper(self):
        """No active social links → .socials div must not render at all."""
        response = self.client.get("/")
        self.assertNotContains(response, 'class="socials"')

    def test_no_hardcoded_fallback(self):
        """No social links → no hardcoded href='#' social links appear."""
        response = self.client.get("/")
        content = response.content.decode()
        import re
        socials_match = re.search(r'<div class="socials">(.*?)</div>', content, re.DOTALL)
        self.assertIsNone(socials_match)

    def test_only_inactive_links_omits_wrapper(self):
        """Only inactive links exist → .socials div must not render."""
        SocialLink.objects.create(store=_akhlaghi(), 
            platform="telegram", title="Inactive",
            url="https://t.me/off", is_active=False, show_in_footer=True,
        )
        response = self.client.get("/")
        self.assertNotContains(response, 'class="socials"')

    def test_only_header_links_omits_footer_wrapper(self):
        """Only header-visible links exist → no footer .socials div."""
        SocialLink.objects.create(store=_akhlaghi(), 
            platform="telegram", title="Header Only",
            url="https://t.me/h", is_active=True,
            show_in_header=True, show_in_footer=False,
        )
        response = self.client.get("/")
        self.assertNotContains(response, 'class="socials"')

    def test_active_footer_link_renders_wrapper(self):
        """At least one active footer link → .socials div renders."""
        SocialLink.objects.create(store=_akhlaghi(), 
            platform="instagram", title="IG",
            url="https://instagram.com/x", is_active=True, show_in_footer=True,
        )
        response = self.client.get("/")
        self.assertContains(response, 'class="socials"')


# ============================================================ ICON COHERENCE TESTS


class SocialLinkIconCoherenceTests(TestCase):
    """تست‌های انسجام پلتفرم و آیکون."""

    def test_standard_platform_derives_correct_icon(self):
        """Instagram platform → icon_name normalized to 'instagram' on save."""
        link = SocialLink.objects.create(store=_akhlaghi(), 
            platform="instagram", title="IG", url="https://instagram.com/x"
        )
        self.assertEqual(link.icon_name, "instagram")

    def test_standard_platform_conflicting_icon_normalized(self):
        """Instagram with icon_name='youtube' → normalized to 'instagram' on save."""
        link = SocialLink(
            platform="instagram", title="IG",
            url="https://instagram.com/x", icon_name="youtube",
        )
        link.full_clean()
        link.save()
        self.assertEqual(link.icon_name, "instagram")

    def test_all_standard_platforms_normalize(self):
        """Every non-CUSTOM platform normalizes icon_name to its mapping."""
        from apps.content.models import SOCIAL_ICON_MAP
        for platform_val, _ in SocialLink.Platform.choices:
            if platform_val == "custom":
                continue
            link = SocialLink.objects.create(store=_akhlaghi(), 
                platform=platform_val, title=f"T-{platform_val}",
                url="https://example.com", icon_name="link",  # deliberate mismatch
            )
            self.assertEqual(link.icon_name, SOCIAL_ICON_MAP[platform_val])

    def test_custom_platform_uses_link_icon(self):
        """Custom platform with no icon → defaults to 'link'."""
        link = SocialLink.objects.create(store=_akhlaghi(), 
            platform="custom", title="Site", url="https://example.com", icon_name=""
        )
        self.assertEqual(link.icon_name, "link")

    def test_custom_platform_valid_icon_accepted(self):
        """Custom platform with valid icon_name 'telegram' → kept."""
        link = SocialLink.objects.create(store=_akhlaghi(), 
            platform="custom", title="Site", url="https://example.com", icon_name="telegram"
        )
        self.assertEqual(link.icon_name, "telegram")

    def test_custom_platform_invalid_icon_rejected(self):
        """Custom platform with arbitrary HTML as icon → rejected by full_clean."""
        link = SocialLink(
            platform="custom", title="T", url="https://example.com",
            icon_name='<img src=x onerror=alert(1)>',
        )
        with self.assertRaises(ValidationError) as ctx:
            link.full_clean()
        self.assertIn("icon_name", ctx.exception.message_dict)

    def test_custom_platform_invalid_icon_normalized_on_save(self):
        """Custom with invalid icon_name (bypassing clean) → normalized to 'link'."""
        link = SocialLink(
            platform="custom", title="T", url="https://example.com",
            icon_name="not_valid",
        )
        link.save()  # bypass full_clean to test save normalization
        self.assertEqual(link.icon_name, "link")

    def test_effective_icon_standard_ignores_stored_value(self):
        """effective_icon_name for standard platform ignores stored icon_name."""
        link = SocialLink(
            platform="youtube", title="T", url="https://youtube.com",
            icon_name="instagram",  # deliberately wrong
        )
        self.assertEqual(link.effective_icon_name, "youtube")

    def test_effective_icon_custom_uses_stored_valid(self):
        """effective_icon_name for CUSTOM uses stored valid icon_name."""
        link = SocialLink(
            platform="custom", title="T", url="https://example.com",
            icon_name="whatsapp",
        )
        self.assertEqual(link.effective_icon_name, "whatsapp")

    def test_effective_icon_custom_invalid_falls_back(self):
        """effective_icon_name for CUSTOM with invalid icon → 'link'."""
        link = SocialLink(
            platform="custom", title="T", url="https://example.com",
            icon_name="bogus",
        )
        self.assertEqual(link.effective_icon_name, "link")

    def test_no_raw_markup_in_icon_name(self):
        """Template tags, CSS classes, JS cannot be stored as icon_name for standard."""
        link = SocialLink.objects.create(store=_akhlaghi(), 
            platform="telegram", title="T", url="https://t.me/x",
            icon_name="<script>alert(1)</script>",
        )
        # Standard platform normalizes
        self.assertEqual(link.icon_name, "telegram")

    def test_dashboard_does_not_expose_icon_input(self):
        """Dashboard form template does not have an icon_name input."""
        from django.contrib.auth import get_user_model
        User = get_user_model()
        staff_icon = User.objects.create_user(username="staff_icon", password="p!", is_staff=True)
        _grant_akhlaghi_membership(staff_icon)
        self.client.login(username="staff_icon", password="p!")
        response = self.client.get(reverse("dashboard:social-link-add"))
        self.assertNotContains(response, 'name="icon_name"')


class SimpleSocialSetupTests(TestCase):
    def setUp(self):
        from django.conf import settings
        from django.test import Client
        self.store = _akhlaghi()
        self.store.admin_subdomain = "social-qa"
        self.store.save(update_fields=["admin_subdomain"])
        self.host = f"social-qa.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.owner = User.objects.create_user(username="social-owner", password="pass!")
        _grant_akhlaghi_membership(self.owner)
        self.client = Client(HTTP_HOST=self.host)
        self.client.force_login(self.owner)
        self.url = reverse("dashboard:social-link-list")

    def get_form(self):
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        data = {"revision": page.context["revision"]}
        for row in page.context["rows"]:
            data[f'url_{row["key"]}'] = row["url"]
            data[f'location_{row["key"]}'] = row["location"]
        return data

    def test_ready_rows_and_one_save_no_empty_rows(self):
        data = self.get_form()
        self.assertEqual(len([k for k in data if k.startswith("url_")]), 8)
        self.assertFalse(SocialLink.objects.filter(store=self.store).exists())
        data.update(url_instagram="https://instagram.com/myshop", location_instagram="both",
                    url_whatsapp="https://wa.me/989121234567", location_whatsapp="header")
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(SocialLink.objects.filter(store=self.store).count(), 2)
        instagram = SocialLink.objects.get(store=self.store, platform="instagram")
        self.assertEqual(instagram.title, "اینستاگرام")
        self.assertTrue(instagram.show_in_header and instagram.show_in_footer and instagram.is_active)
        whatsapp = SocialLink.objects.get(store=self.store, platform="whatsapp")
        self.assertTrue(whatsapp.show_in_header)
        self.assertFalse(whatsapp.show_in_footer)
        fresh = self.get_form()
        self.assertEqual(fresh["url_instagram"], instagram.url)
        self.assertEqual(fresh["location_instagram"], "both")
        self.assertEqual(self.client.post(self.url, fresh).status_code, 302)
        self.assertEqual(SocialLink.objects.filter(store=self.store).count(), 2)
        instagram.refresh_from_db()
        self.assertEqual(instagram.url, fresh["url_instagram"])
        fresh = self.get_form()
        fresh["url_instagram"] = ""
        self.assertEqual(self.client.post(self.url, fresh).status_code, 302)
        self.assertFalse(SocialLink.objects.filter(pk=instagram.pk).exists())
        self.assertEqual(self.get_form()["url_instagram"], "")

    def test_preserve_other_accounts_metadata_and_tenant(self):
        other = Store.objects.create(name="Other", slug="social-other", admin_subdomain="social-other")
        foreign = SocialLink.objects.create(store=other, platform="instagram", title="Other", url="https://instagram.com/other")
        primary = SocialLink.objects.create(store=self.store, platform="instagram", title="Existing title", url="https://instagram.com/a", display_order=5)
        extra = SocialLink.objects.create(store=self.store, platform="instagram", title="Second", url="https://instagram.com/b", display_order=6)
        custom = SocialLink.objects.create(store=self.store, platform="custom", title="Custom", url="https://example.com", icon_name="telegram")
        data = self.get_form()
        data.update(url_instagram="https://instagram.com/new", location_instagram="hidden", store=other.pk)
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        primary.refresh_from_db()
        self.assertEqual((primary.title, primary.display_order, primary.url, primary.is_active),
                         ("Existing title", 5, "https://instagram.com/new", False))
        for obj, original in ((extra, "https://instagram.com/b"), (custom, "https://example.com"), (foreign, "https://instagram.com/other")):
            obj.refresh_from_db()
            self.assertEqual(obj.url, original)
        self.assertEqual(self.get_form()["location_instagram"], "hidden")

    def test_invalid_or_partial_post_is_atomic_and_values_retained(self):
        existing = SocialLink.objects.create(store=self.store, platform="telegram", title="T", url="https://t.me/old")
        data = self.get_form()
        data.update(url_instagram="javascript:alert(1)", url_telegram="https://t.me/new")
        response = self.client.post(self.url, data)
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'aria-invalid="true"', status_code=400)
        self.assertContains(response, "https://t.me/new", status_code=400)
        existing.refresh_from_db()
        self.assertEqual(existing.url, "https://t.me/old")
        self.assertFalse(SocialLink.objects.filter(store=self.store, platform="instagram").exists())
        data = self.get_form()
        del data["url_telegram"]
        data["url_instagram"] = "https://instagram.com/new"
        self.assertEqual(self.client.post(self.url, data).status_code, 400)
        self.assertFalse(SocialLink.objects.filter(store=self.store, platform="instagram").exists())

    def test_stale_form_and_invalid_location_rejected(self):
        data = self.get_form()
        link = SocialLink.objects.create(store=self.store, platform="instagram", title="IG", url="https://instagram.com/other-tab")
        data["url_instagram"] = "https://instagram.com/old-tab"
        self.assertEqual(self.client.post(self.url, data).status_code, 409)
        link.refresh_from_db()
        self.assertEqual(link.url, "https://instagram.com/other-tab")
        data = self.get_form()
        data["location_instagram"] = "invalid"
        self.assertEqual(self.client.post(self.url, data).status_code, 400)

    def test_storefront_projection_ignores_legacy_blank_and_honors_location(self):
        from apps.core.context_processors import shop_settings
        SocialLink.objects.create(store=self.store, platform="instagram", title="Blank", url="", show_in_footer=True, show_in_header=True)
        SocialLink.objects.create(store=self.store, platform="telegram", title="Header", url="https://t.me/header", show_in_footer=False, show_in_header=True)
        SocialLink.objects.create(store=self.store, platform="youtube", title="Both", url="https://youtube.com/both", show_in_footer=True, show_in_header=True)
        # Real request carries all middleware-resolved state.
        page = self.client.get(self.url)
        request = page.wsgi_request
        context = shop_settings(request)
        self.assertEqual({x.title for x in context["SOCIAL_LINKS_HEADER"]}, {"Header", "Both"})
        self.assertEqual({x.title for x in context["SOCIAL_LINKS_FOOTER"]}, {"Both"})
