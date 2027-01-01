from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from apps.dashboard.tests.test_permission_enforcement import PermissionEnforcementTestCase
from apps.stores.access_management import save_member_access
from apps.stores.authorization import PRODUCT_CREATE, PRODUCT_EDIT, PRODUCT_VIEW, PRODUCT_DELETE, STAFF_MANAGE, effective_permissions
from apps.stores.models import FirstPasswordChange, StoreMembership, StoreAccessPreset


class CustomAccessTests(PermissionEnforcementTestCase):
    def setUp(self):
        super().setUp()
        self.target = StoreMembership.objects.get(store=self.store, user=self.administrator)

    def test_snapshot_deny_edit_not_create_or_delete(self):
        save_member_access(store=self.store, actor=self.owner, membership_id=self.target.pk,
                           permissions=[PRODUCT_VIEW, PRODUCT_CREATE, PRODUCT_DELETE], preset_name="فروش")
        self._login(self.administrator)
        self.assertEqual(self.client.get(reverse("dashboard:product-list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("dashboard:product-edit", args=[self.product.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("dashboard:product-edit", args=[self.product.pk]), {"name": "changed"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("dashboard:product-add"), follow=True).status_code, 200)
        self.assertTrue(StoreAccessPreset.objects.filter(store=self.store, name="فروش").exists())

    def test_self_owner_unknown_and_other_actor_denied(self):
        for key in [STAFF_MANAGE, "future.unregistered"]:
            with self.assertRaises(ValidationError):
                save_member_access(store=self.store, actor=self.owner, membership_id=self.target.pk, permissions=[key])
        with self.assertRaises(PermissionDenied):
            save_member_access(store=self.store, actor=self.administrator, membership_id=self.target.pk, permissions=[PRODUCT_EDIT])
        with self.assertRaises(PermissionDenied):
            save_member_access(store=self.store, actor=self.owner,
                               membership_id=StoreMembership.objects.get(user=self.owner, store=self.store).pk,
                               permissions=[])

    def test_live_revocation_and_no_new_permission(self):
        self._login(self.administrator)
        url = reverse("dashboard:product-list")
        self.assertEqual(self.client.get(url).status_code, 200)
        save_member_access(store=self.store, actor=self.owner, membership_id=self.target.pk, permissions=[])
        self.assertEqual(self.client.get(url).status_code, 403)
        self.target.refresh_from_db()
        self.assertEqual(effective_permissions(self.target), frozenset())

    def test_first_password_gate_and_completion(self):
        FirstPasswordChange.objects.create(user=self.administrator)
        self._login(self.administrator)
        url = reverse("dashboard:product-list")
        setup = reverse("dashboard:password-setup")
        self.assertRedirects(self.client.post(url), setup, fetch_redirect_response=False)
        self.assertEqual(self.client.get(setup).status_code, 200)
        response = self.client.post(setup, {"new_password1": "M8!new-secret-pass-593", "new_password2": "M8!new-secret-pass-593"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(FirstPasswordChange.objects.filter(user=self.administrator).exists())
        self.assertEqual(self.client.get(url).status_code, 200)


    def test_delegated_registration_cannot_expand_access(self):
        from apps.stores.authorization import STAFF_PROVISION
        save_member_access(store=self.store, actor=self.owner, membership_id=self.target.pk,
                           permissions=[STAFF_PROVISION, PRODUCT_VIEW])
        self._login(self.administrator)
        url = reverse("dashboard:staff-provision")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {"phone": "09123348881", "permissions": [PRODUCT_EDIT]}).status_code, 403)
        self.assertFalse(get_user_model().objects.filter(username="09123348881").exists())

    def test_route_write_can_be_removed_without_removing_base_permission(self):
        from apps.dashboard.operation_registry import initial_operations
        base = [PRODUCT_VIEW, PRODUCT_EDIT]
        ops = initial_operations(base) - {"route.product-edit.w"}
        save_member_access(store=self.store, actor=self.owner, membership_id=self.target.pk,
                           permissions=base, operations=list(ops))
        self._login(self.administrator)
        url = reverse("dashboard:product-edit", args=[self.product.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {"name": "blocked"}).status_code, 403)

    def test_operations_outside_base_are_rejected(self):
        with self.assertRaises(ValidationError):
            save_member_access(store=self.store, actor=self.owner, membership_id=self.target.pk,
                               permissions=[PRODUCT_VIEW], operations=["route.product-edit.w"])

    def test_import_update_cannot_bypass_product_edit_deny(self):
        from apps.stores.authorization import IMPORT_EXPORT_MANAGE
        save_member_access(store=self.store, actor=self.owner, membership_id=self.target.pk,
                           permissions=[PRODUCT_CREATE, IMPORT_EXPORT_MANAGE])
        self._login(self.administrator)
        response = self.client.post(reverse("dashboard:import-upload"), {
            "import_type": "products", "mode": "update_only"})
        self.assertEqual(response.status_code, 403)

    def test_settings_section_has_its_own_permission(self):
        from apps.stores.authorization import SETTINGS_MANAGE
        from apps.dashboard.operation_registry import initial_operations
        ops = initial_operations([SETTINGS_MANAGE]) - {"section.settings.sms"}
        save_member_access(store=self.store, actor=self.owner, membership_id=self.target.pk,
                           permissions=[SETTINGS_MANAGE], operations=list(ops))
        self._login(self.administrator)
        url = reverse("dashboard:settings")
        self.assertEqual(self.client.get(url + "?section=general").status_code, 200)
        self.assertEqual(self.client.get(url + "?section=sms").status_code, 403)

    def test_variant_price_denied_without_disabling_other_variant_access(self):
        from apps.stores.authorization import VARIANT_MANAGE
        from apps.dashboard.operation_registry import initial_operations
        base = [PRODUCT_EDIT, VARIANT_MANAGE]
        ops = initial_operations(base) - {"field.product.price"}
        save_member_access(store=self.store, actor=self.owner, membership_id=self.target.pk,
                           permissions=base, operations=list(ops))
        self._login(self.administrator)
        before = self.variant.price
        response = self.client.post(reverse("dashboard:product-variant-set-price", args=[self.product.pk, self.variant.pk]),
                                    {"variant_price": "99000"})
        self.assertEqual(response.status_code, 403)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.price, before)

    def test_bulk_action_deny_is_independent_of_other_product_edits(self):
        from apps.dashboard.operation_registry import initial_operations
        base = [PRODUCT_VIEW, PRODUCT_EDIT]
        ops = initial_operations(base) - {"action.product-bulk-action.activate"}
        save_member_access(store=self.store, actor=self.owner, membership_id=self.target.pk,
                           permissions=base, operations=list(ops))
        self._login(self.administrator)
        self.assertEqual(self.client.get(reverse("dashboard:product-edit", args=[self.product.pk])).status_code, 200)
        self.assertEqual(self.client.post(reverse("dashboard:product-bulk-action"), {
            "bulk_action": "activate", "product_ids": [self.product.pk]}).status_code, 403)
