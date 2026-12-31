"""Non-destructive preflight guard before rolling back the Unified Responsive Media release (RM-06).

Usage:
    python manage.py check_responsive_media_rollback [--json]

Exit codes:
    0 — Rollback safe: no mobile-only HeroSlide or PromotionalBanner records exist.
    2 — Rollback blocked atomically: one or more mobile-only records exist that legacy
        code (4c64df69) cannot render or edit. Zero data is modified or deleted.
"""

from __future__ import annotations

import json
import sys

from django.core.management.base import BaseCommand

from apps.storefront_builder.responsive_media import audit_rollback_compatibility


class Command(BaseCommand):
    help = "بررسی غیرمخرب امکان بازگشت (Rollback) به نسخه پیش از سیستم یکپارچه رسانه واکنش‌گرا"

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", help="خروجی ساخت‌یافته JSON")

    def handle(self, *args, **options):
        report = audit_rollback_compatibility()
        if options["json"]:
            self.stdout.write(json.dumps(report, ensure_ascii=False, indent=2))
        elif report["rollback_safe"]:
            self.stdout.write(self.style.SUCCESS("ROLLBACK SAFE: هیچ رکورد mobile_only ناسازگار با نسخه قبلی وجود ندارد."))
        else:
            self.stderr.write(
                self.style.ERROR(
                    f"ROLLBACK BLOCKED ATOMICALLY: تعداد {report['blocker_count']} رکورد فقط-موبایل شناسایی شد. "
                    "هیچ داده‌ای حذف یا تغییر داده نشد. برای بازگشت ایمن، ابتدا برای این رکوردها تصویر دسکتاپ ثبت کنید یا در نسخه جدید بمانید:"
                )
            )
            for b in report["blockers"]:
                self.stderr.write(
                    f"  - [{b['model']} #{b['id']}] فروشگاه={b['store_slug']} سکشن={b['section_id']} عنوان=«{b['title']}»"
                )
        if not report["rollback_safe"]:
            sys.exit(2)
