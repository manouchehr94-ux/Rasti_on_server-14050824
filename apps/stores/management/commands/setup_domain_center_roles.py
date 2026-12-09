"""Create (idempotently) the permission groups of the Domain Management Center.

    domain_ops_admin           everything in the center
    domain_support_specialist  view + operate (checks, provisioning, retries) + assign
    domain_readonly_support    view only
    domain_security_auditor    view + read the audit trail

The platform owner is a superuser and needs no group. Merchant roles are untouched. Adds permissions only; never removes any.
"""

from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

from apps.stores.services.domain_center_service import ROLES


class Command(BaseCommand):
    help = "Create the Domain Management Center permission groups."

    def handle(self, *args, **options):
        for group_name, perms in ROLES.items():
            group, _ = Group.objects.get_or_create(name=group_name)
            for perm in perms:
                app_label, codename = perm.split(".", 1)
                permission = Permission.objects.get(content_type__app_label=app_label, codename=codename)
                group.permissions.add(permission)
            self.stdout.write(f"{group_name}: {', '.join(p.split('.', 1)[1] for p in perms)}")
