from django.test import SimpleTestCase
from django.urls import URLResolver
from apps.stores.authorization import ALL_PERMISSIONS, ROLE_PERMISSIONS, STAFF_PROVISION
from apps.stores.models import StoreMembership
from apps.dashboard.decorators import EXPLICIT_NONSTANDARD_ROUTES
from apps.portal.platform_access import ROUTES, PERMISSIONS, RESTRICTED_ROUTES, PERSONAL_ROUTES
from apps.dashboard.operation_registry import ROUTES as MERCHANT_ROUTES, PERSONAL_ROUTES as MERCHANT_PERSONAL


class AccessRegistryTests(SimpleTestCase):
    def test_dashboard_routes_are_classified(self):
        from apps.dashboard.urls import urlpatterns
        def walk(patterns):
            for item in patterns:
                if isinstance(item, URLResolver):
                    walk(item.url_patterns)
                else:
                    self.assertIn(item.name, set(MERCHANT_ROUTES) | MERCHANT_PERSONAL)
                    permissions = getattr(item.callback, "_merchant_permissions", ())
                    self.assertTrue(permissions or item.name in EXPLICIT_NONSTANDARD_ROUTES,
                                    f"Route {item.name} must declare its access requirements")
                    self.assertTrue(set(permissions) <= ALL_PERMISSIONS)
        walk(urlpatterns)

    def test_platform_registry_routes_exist_and_exclude_sensitive_ops(self):
        from apps.portal.platform_admin_urls import urlpatterns
        route_names = {p.name for p in urlpatterns if hasattr(p, "name")}
        self.assertTrue(set(ROUTES) <= route_names)
        self.assertEqual(route_names, set(ROUTES) | RESTRICTED_ROUTES | PERSONAL_ROUTES)
        self.assertFalse(any(key.startswith(("ops-release-activate", "ops-release-approve", "ops-owner-", "ops-release-rollback", "ops-permissions")) for key in PERMISSIONS))
        self.assertFalse(set(ROUTES) & RESTRICTED_ROUTES)
        self.assertFalse(any(key.startswith("store-support-login") for key in PERMISSIONS))
        self.assertNotIn(STAFF_PROVISION, ROLE_PERMISSIONS[StoreMembership.Role.ADMINISTRATOR])

    def test_new_route_is_not_implicitly_granted_to_legacy_or_snapshot(self):
        from unittest.mock import patch
        from apps.dashboard import operation_registry as reg
        from apps.stores.authorization import PRODUCT_VIEW
        legacy = StoreMembership(role=StoreMembership.Role.ADMINISTRATOR, status=StoreMembership.MembershipStatus.ACTIVE)
        custom = StoreMembership(role=StoreMembership.Role.ADMINISTRATOR, status=StoreMembership.MembershipStatus.ACTIVE,
                                 permission_snapshot=[PRODUCT_VIEW], operation_snapshot=list(reg.initial_operations([PRODUCT_VIEW])))
        with patch.dict(reg.ROUTES, {"future-catalog": ("future-catalog", (PRODUCT_VIEW,), "r", False)}):
            self.assertFalse(reg.operation_allowed(legacy, "future-catalog"))
            self.assertFalse(reg.operation_allowed(custom, "future-catalog"))
            custom.operation_snapshot.append("route.future-catalog.r")
            self.assertTrue(reg.operation_allowed(custom, "future-catalog"))

    def test_r4_commands_have_explicit_grants_and_batch_checks_every_command(self):
        from apps.storefront_builder.services.r4_mutation_service import _MUTATION_HISTORY_LABELS
        from apps.dashboard.action_registry import R4_MUTATIONS, mutation_allowed
        from apps.storefront_builder.services.composition_commands import _OPERATIONS
        from apps.dashboard.operation_registry import initial_operations, route_key
        from apps.stores.authorization import STOREFRONT_LAYOUT_MANAGE
        self.assertTrue(set(_MUTATION_HISTORY_LABELS) <= set(R4_MUTATIONS))
        self.assertTrue(set(_OPERATIONS) <= set(R4_MUTATIONS))
        self.assertIn("route.customer-bulk-action.w", initial_operations(["customer.export"]))
        self.assertEqual(route_key("product-add", "GET"), "route.product-add.w")
        base = [STOREFRONT_LAYOUT_MANAGE]
        ops = initial_operations(base) - {"action.storefront-builder-r4-mutation.composition.remove"}
        member = StoreMembership(role=StoreMembership.Role.ADMINISTRATOR,
                                 status=StoreMembership.MembershipStatus.ACTIVE,
                                 permission_snapshot=base, operation_snapshot=list(ops))
        self.assertTrue(mutation_allowed(member, {"type": "composition.update"}))
        self.assertFalse(mutation_allowed(member, {"type": "composition.remove"}))
        self.assertFalse(mutation_allowed(member, {"type": "composition.batch", "operations": [
            {"type": "composition.update"}, {"type": "composition.remove"}]}))
        self.assertTrue(mutation_allowed(member, {"type": "composition.batch", "operations": [
            {"type": "composition.update"}]}))
