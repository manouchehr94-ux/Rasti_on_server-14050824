from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from apps.portal.models import PlatformTeamAccess
from apps.stores.models import FirstPasswordChange

HOST = "platformadmins.rastisi.localhost"
User = get_user_model()


@override_settings(ALLOWED_HOSTS=[HOST, "testserver"])
class PlatformTeamTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser(username="access-owner", password="Demo-Owner-123456")
        self.staff = User.objects.create_user(username="access-staff", password="Demo-Staff-123456", is_staff=True)
        self.row = PlatformTeamAccess.objects.create(user=self.staff, permissions=["stores.view"])

    def get(self, path):
        return self.client.get(path, HTTP_HOST=HOST)

    def post(self, path, data):
        return self.client.post(path, data, HTTP_HOST=HOST)

    def test_granted_read_and_ungranted_write_or_owner_area(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.get("/stores/").status_code, 200)
        self.assertEqual(self.get("/plans/").status_code, 403)
        self.assertEqual(self.get("/team/").status_code, 403)
        self.assertNotEqual(self.get("/ops/").status_code, 200)
        self.row.permissions = []
        self.row.save(update_fields=["permissions"])
        self.assertEqual(self.get("/stores/").status_code, 403)

    def test_owner_creates_staff_and_first_login_is_forced(self):
        self.client.force_login(self.owner)
        response = self.post("/team/", {"username": "new-access-staff", "permissions": ["stores.view"]})
        self.assertEqual(response.status_code, 200)
        user = User.objects.get(username="new-access-staff")
        self.assertFalse(user.is_superuser)
        self.assertTrue(FirstPasswordChange.objects.filter(user=user).exists())
        self.client.force_login(user)
        response = self.get("/stores/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.endswith("/password-setup/"))
        self.assertEqual(self.get("/password-setup/").status_code, 200)
        self.assertEqual(self.post("/password-setup/", {"new_password1": "M8!change-secret-973", "new_password2":"M8!change-secret-973"}).status_code, 302)
        self.assertEqual(self.get("/stores/").status_code, 200)

    def test_invalid_permission_rejected(self):
        self.client.force_login(self.owner)
        self.post("/team/", {"username": "illegal-access", "permissions": ["ops-release-activate.write"]})
        self.assertFalse(User.objects.filter(username="illegal-access").exists())


    def test_delegated_creation_rejects_escalation(self):
        self.row.permissions = ["team-provision.view", "team-provision.write", "stores.view"]
        self.row.save(update_fields=["permissions"])
        self.client.force_login(self.staff)
        self.assertEqual(self.get("/team/provision/").status_code, 200)
        self.post("/team/provision/", {"username": "illegal-delegated", "permissions": ["stores.write"]})
        self.assertFalse(User.objects.filter(username="illegal-delegated").exists())
        self.assertEqual(self.post("/team/provision/", {"username": "valid-delegated", "permissions": ["stores.view"]}).status_code, 200)
        self.assertEqual(PlatformTeamAccess.objects.get(user__username="valid-delegated").permissions, ["stores.view"])

    def test_reset_is_owner_only_and_invalidates_existing_session(self):
        from django.test import Client
        self.client.force_login(self.staff)
        self.assertEqual(self.get("/stores/").status_code, 200)
        self.assertEqual(self.post(f"/team/{self.row.pk}/reset-password/", {}).status_code, 403)
        other = Client()
        other.force_login(self.owner)
        result = other.post(f"/team/{self.row.pk}/reset-password/", {}, HTTP_HOST=HOST)
        self.assertEqual(result.status_code, 200)
        self.assertTrue(FirstPasswordChange.objects.filter(user=self.staff).exists())
        self.assertNotEqual(self.get("/stores/").status_code, 200)

    def test_personal_session_revocation_is_scoped(self):
        from django.test import Client
        from apps.stores.models import ManagedAccessSession
        self.client.force_login(self.staff)
        self.assertEqual(self.get("/stores/").status_code, 200)
        other = Client()
        other.force_login(self.staff)
        self.assertEqual(other.get("/stores/", HTTP_HOST=HOST).status_code, 200)
        row = ManagedAccessSession.objects.get(user=self.staff, digest=__import__("hashlib").sha256(other.session.session_key.encode()).hexdigest())
        self.assertEqual(self.post("/account-security/", {"action": "revoke", "session_id": str(row.public_id)}).status_code, 302)
        self.assertNotEqual(other.get("/stores/", HTTP_HOST=HOST).status_code, 200)
        self.assertEqual(self.get("/stores/").status_code, 200)

    def test_notification_route_needs_service_capability(self):
        self.row.permissions = ["notification-catalog.view"]
        self.row.save(update_fields=["permissions"])
        self.client.force_login(self.staff)
        self.assertEqual(self.get("/notifications/").status_code, 403)
        self.row.permissions.append("notification.view_notification_catalog")
        self.row.save(update_fields=["permissions"])
        self.assertEqual(self.get("/notifications/").status_code, 200)

    def test_platform_preset_copies_permissions(self):
        from apps.portal.models import PlatformAccessPreset
        self.client.force_login(self.owner)
        self.post("/team/", {"username": "preset-user", "permissions": ["stores.view"],
                             "preset_name": "مشاهده فروشگاه‌ها"})
        preset = PlatformAccessPreset.objects.get(name="مشاهده فروشگاه‌ها")
        self.assertEqual(preset.permissions, ["stores.view"])
        preset.permissions = []
        preset.save(update_fields=["permissions"])
        self.assertEqual(PlatformTeamAccess.objects.get(user__username="preset-user").permissions, ["stores.view"])

    def test_disable_and_reenable_never_revives_previous_auth_session(self):
        from django.test import Client
        self.client.force_login(self.staff)
        self.assertEqual(self.get("/stores/").status_code, 200)
        owner = Client()
        owner.force_login(self.owner)
        url = f"/team/{self.row.pk}/"
        self.assertEqual(owner.post(url, {"permissions": ["stores.view"]}, HTTP_HOST=HOST).status_code, 302)
        self.assertEqual(owner.post(url, {"permissions": ["stores.view"], "enabled": "on"}, HTTP_HOST=HOST).status_code, 302)
        self.assertNotEqual(self.get("/stores/").status_code, 200)
        self.client.force_login(self.staff)
        self.assertEqual(self.get("/stores/").status_code, 200)

    def test_adopt_legacy_account_is_owner_only_and_preserves_password(self):
        legacy = User.objects.create_user(username="legacy-dedicated", password="Legacy-Secret-123!", is_staff=True)
        url = f"/team/adopt/{legacy.pk}/"
        self.client.force_login(self.staff)
        self.assertEqual(self.post(url, {"permissions": ["stores.view"], "confirm": "yes"}).status_code, 403)
        self.client.force_login(self.owner)
        self.assertEqual(self.post(url, {"permissions": ["stores.view"], "confirm": "yes"}).status_code, 302)
        self.assertEqual(PlatformTeamAccess.objects.get(user=legacy).permissions, ["stores.view"])
        legacy.refresh_from_db()
        self.assertTrue(legacy.check_password("Legacy-Secret-123!"))

    def test_platform_trial_subaction_requires_separate_grant(self):
        self.row.permissions = ["trial-settings.view", "trial-settings.write", "action.trial-settings.limits"]
        self.row.save(update_fields=["permissions"])
        self.client.force_login(self.staff)
        self.assertEqual(self.get("/trial/").status_code, 200)
        self.assertEqual(self.post("/trial/", {"action": "policy"}).status_code, 403)
