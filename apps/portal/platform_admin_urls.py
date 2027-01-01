from . import platform_team_views
from apps.stores.password_setup import password_setup
from apps.stores.access_sessions import account_security
from django.urls import path

from apps.notifications.inbox_views import VIEWS_PLAT, url_patterns as _inbox_patterns
from . import platform_admin_views as views
from . import platform_admin_features as feature_views
from . import platform_admin_photo_views as photo_views
from . import platform_admin_trial as trial_views
from . import platform_admin_site_views as site_views
from . import notification_admin_views as notif_views
from . import platform_admin_coupon_views as coupon_views
from . import platform_admin_domain_center as domain_center_views
from apps.ops_center import views as ops_views
from apps.storefront_builder import platform_master_views

app_name = "portal_platform_admin"

urlpatterns = [
    path("password-setup/", password_setup, name="password-setup"),
    path("account-security/", account_security, name="account-security"),
    *_inbox_patterns(VIEWS_PLAT),     # صندوقِ اعلانِ مدیرانِ پلتفرم (همان پیاده‌سازیِ مشترک)
    path("", views.home, name="home"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),

    # --- فروشگاه‌ها ---
    path("stores/", views.stores, name="stores"),
    path("stores/<uuid:store_public_id>/", views.store_detail, name="store-detail"),
    path("stores/<uuid:store_public_id>/suspend/", views.store_suspend, name="store-suspend"),
    path("stores/<uuid:store_public_id>/activate/", views.store_activate, name="store-activate"),
    path("stores/<uuid:store_public_id>/support-login/", views.store_support_login, name="store-support-login"),
    path("stores/<uuid:store_public_id>/extend-trial/", views.store_extend_trial, name="store-extend-trial"),
    path("stores/<uuid:store_public_id>/set-trial-end/", views.store_set_trial_end, name="store-set-trial-end"),
    path("stores/<uuid:store_public_id>/end-trial-now/", views.store_end_trial_now, name="store-end-trial-now"),
    path("stores/<uuid:store_public_id>/change-plan/", views.store_change_plan, name="store-change-plan"),
    path("stores/<uuid:store_public_id>/extend-subscription/", views.store_extend_subscription, name="store-extend-subscription"),
    path("stores/<uuid:store_public_id>/reinstate-financial-suspension/", views.store_reinstate_financial_suspension, name="store-reinstate-financial-suspension"),
    path("stores/<uuid:store_public_id>/add-note/", views.store_add_note, name="store-add-note"),

    # --- کاربران ---
    path("team/provision/", platform_team_views.team_manage, name="team-provision"),
    path("team/", platform_team_views.team_manage, name="team-manage"),
    path("team/workspace/", platform_team_views.team_home, name="team-home"),
    path("team/adopt/<int:user_id>/", platform_team_views.team_adopt, name="team-adopt"),
    path("team/<int:pk>/reset-password/", platform_team_views.team_reset_password, name="team-reset-password"),
    path("team/<int:pk>/", platform_team_views.team_edit, name="team-edit"),
    path("users/", views.users, name="users"),
    path("users/<int:user_id>/", views.user_detail, name="user-detail"),
    path("users/<int:user_id>/activate/", views.user_activate, name="user-activate"),
    path("users/<int:user_id>/suspend/", views.user_suspend, name="user-suspend"),
    path("users/<int:user_id>/add-note/", views.user_add_note, name="user-add-note"),

    # --- عکس‌های سایت عمومی (فقط مدیر پلتفرم) ---
    path("public-photos/", photo_views.public_photos, name="public-photos"),
    path("public-photos/<slug:slot>/", photo_views.public_photo_edit, name="public-photo-edit"),
    path("public-photos/<slug:slot>/reset/", photo_views.public_photo_reset, name="public-photo-reset"),

    # --- متن‌ها، رنگ‌ها و فونت‌های سایت عمومی (فقط مدیر پلتفرم) ---
    # --- استودیو مستر و کارخانه قالب ---
    path("template-factory/master-studio/", views.template_factory_master_studio, name="master-studio"),
    path("template-factory/public-templates/", views.template_factory_public_templates, name="public-templates"),
    path("template-factory/gallery/", views.template_factory_gallery_admin, name="gallery-admin"),
    path("template-factory/versions/", views.template_factory_versions, name="template-versions"),
    path("template-factory/studio/", platform_master_views.platform_master_studio, name="master-studio-workspace"),
    path("template-factory/studio/master/", platform_master_views.platform_master_templates, name="master-studio-api"),
    path("template-factory/studio/master/instruction/", platform_master_views.platform_master_instruction, name="master-studio-instruction"),
    path("template-factory/studio/gallery/", platform_master_views.platform_master_gallery_catalogue, name="master-studio-gallery-catalogue"),
    path("template-factory/studio/gallery/<int:release_id>/", platform_master_views.platform_master_gallery_preview, name="master-studio-gallery-preview"),
    path("template-factory/studio/media/upload/", platform_master_views.platform_master_media_upload, name="master-studio-media-upload"),
    path("template-factory/studio/templates/<slug:key>/preview/", platform_master_views.platform_master_template_live_preview, name="master-studio-template-live-preview"),

    path("public-site/", site_views.public_site_home, name="public-site"),
    path("public-site/switch/", site_views.public_site_switch, name="public-site-switch"),
    path("public-site/<slug:slug>/", site_views.public_site_edit, name="public-site-edit"),
    path("public-site/<slug:slug>/reset/", site_views.public_site_reset, name="public-site-reset"),

    # --- پلن‌های اشتراک ---
    path("trial/", trial_views.trial_settings, name="trial-settings"),
    path("plans/", views.plans, name="plans"),
    path("plans/content/", views.pricing_content, name="pricing-content"),
    path("plans/assignments/", feature_views.assignment_matrix, name="assignment-matrix"),
    path("plans/<int:plan_id>/migrate/", feature_views.plan_migration, name="plan-migration"),
    path("features/", feature_views.features, name="features"),
    path("features/add/", feature_views.feature_form, name="feature-add"),
    path("features/<int:feature_id>/edit/", feature_views.feature_form, name="feature-edit"),
    path("plans/add/", views.plan_form, name="plan-add"),
    path("plans/<int:plan_id>/edit/", views.plan_form, name="plan-edit"),
    path("plans/<int:plan_id>/archive/", views.plan_archive, name="plan-archive"),
    path("plans/<int:plan_id>/versions/<int:version_id>/publish/", views.plan_version_publish, name="plan-version-publish"),

    # --- اشتراک فروشگاه‌ها ---
    path("subscriptions/", views.subscriptions, name="subscriptions"),
    path("subscriptions/<int:subscription_id>/cancel/", views.subscription_cancel, name="subscription-cancel"),
    path("subscriptions/<int:subscription_id>/suspend/", views.subscription_suspend, name="subscription-suspend"),
    path("subscriptions/<int:subscription_id>/resume/", views.subscription_resume, name="subscription-resume"),

    # --- پرداخت‌ها و فاکتورها ---
    path("payments/", views.payments, name="payments"),
    path("payments/invoice/<int:invoice_id>/", views.payment_invoice_detail, name="payment-invoice-detail"),
    path("payments/manual/", views.payment_manual_add, name="payment-manual-add"),
    path("payments/zibal/", views.billing_zibal_settings, name="billing-zibal-settings"),
    path("payments/gateways/", views.payment_gateways, name="payment-gateways"),
    path("payments/transactions/", views.payment_transactions, name="payment-transactions"),
    path("payments/reconciliation/", views.payment_reconciliation, name="payment-reconciliation"),
    path("payments/verify/<str:kind>/<int:attempt_id>/", views.payment_verify_now, name="payment-verify-now"),
    path("payments/duplicates/<str:kind>/<int:attempt_id>/<str:action>/", views.payment_duplicate_action, name="payment-duplicate-action"),
    path("payments/card-claims/", views.manual_claims, name="manual-claims"),
    path("payments/card-claims/<int:claim_id>/", views.manual_claim_detail, name="manual-claim-detail"),
    path("payments/card-claims/<int:claim_id>/receipt/", views.manual_claim_receipt, name="manual-claim-receipt"),
    path("payments/card-claims/<int:claim_id>/<str:action>/", views.manual_claim_action, name="manual-claim-action"),
    path("payments/invoice/<int:invoice_id>/refund/", views.payment_invoice_refund, name="payment-invoice-refund"),
    path("payments/refund/<int:refund_id>/approve/", views.payment_refund_approve, name="payment-refund-approve"),
    path("payments/refund/<int:refund_id>/reject/", views.payment_refund_reject, name="payment-refund-reject"),
    path("payments/refund/<int:refund_id>/complete/", views.payment_refund_complete, name="payment-refund-complete"),
    path("payments/sms-purchases/", views.sms_purchases, name="sms-purchases"),
    path("payments/sms-purchases/<int:purchase_id>/<str:action>/", views.sms_purchase_action, name="sms-purchase-action"),

    # --- کوپن و کمپینِ پلتفرم ---
    path("coupons/", coupon_views.coupons, name="coupons"),
    path("coupons/add/", coupon_views.coupon_form, name="coupon-add"),
    path("coupons/<int:coupon_id>/", coupon_views.coupon_detail, name="coupon-detail"),
    path("coupons/<int:coupon_id>/edit/", coupon_views.coupon_form, name="coupon-edit"),
    path("coupons/<int:coupon_id>/duplicate/", coupon_views.coupon_duplicate, name="coupon-duplicate"),
    path("coupons/<int:coupon_id>/<str:action>/", coupon_views.coupon_status, name="coupon-status"),

    # --- پیامک ---
    path("sms/settings/", views.sms_settings, name="sms-settings"),  # legacy alias
    path("sms/providers/", views.sms_providers, name="sms-providers"),
    path("sms/templates/", views.sms_templates, name="sms-templates"),
    path("sms/templates/<str:event_key>/", views.sms_template_edit, name="sms-template-edit"),
    path("sms/messages/", views.sms_messages, name="sms-messages"),
    path("sms/packages/", views.sms_packages, name="sms-packages"),
    path("sms/packages/add/", views.sms_package_form, name="sms-package-add"),
    path("sms/packages/<int:package_id>/edit/", views.sms_package_form, name="sms-package-edit"),
    path("sms/packages/<int:package_id>/archive/", views.sms_package_archive, name="sms-package-archive"),
    path("sms/credits/", views.sms_credits, name="sms-credits"),
    path("sms/credits/<uuid:store_public_id>/adjust/", views.sms_credit_adjust, name="sms-credit-adjust"),
    path("sms/logs/", views.sms_logs, name="sms-logs"),

    # --- اعلان‌ها (SMS + ایمیل)
    path("notifications/", notif_views.notification_catalog, name="notification-catalog"),
    path("notifications/senders/", notif_views.notification_senders, name="notification-senders"),
    path("notifications/senders/<int:pk>/toggle/", notif_views.notification_sender_toggle, name="notification-sender-toggle"),
    path("notifications/delivery/", notif_views.notification_delivery, name="notification-delivery"),
    path("notifications/audit/", notif_views.notification_audit, name="notification-audit"),
    path("notifications/<str:event_key>/", notif_views.notification_platform_template, name="notification-platform-template"),
    path("notifications/<str:event_key>/preview/", notif_views.notification_platform_template_preview, name="notification-platform-template-preview"),
    path("notifications/<str:event_key>/test/", notif_views.notification_platform_template_test, name="notification-platform-template-test"),

    # --- صنف‌ها و قالب‌ها ---
    path("industries/", views.industries, name="industries"),
    path("industries/suggestions/<int:installation_id>/review/", views.industry_review_suggestion, name="industry-review-suggestion"),
    path("industries/new/", views.industry_author, name="industry-new"),
    path("industries/<int:template_id>/new-version/", views.industry_author, name="industry-new-version"),
    path("industries/<int:template_id>/", views.industry_detail, name="industry-detail"),

    # --- دامنه‌ها ---
    path("domains/", views.domains, name="domains"),
    path("domains/<int:domain_id>/check/", views.domain_check, name="domain-check"),
    path("domains/<int:domain_id>/set-primary/", views.domain_set_primary, name="domain-set-primary"),
    path("domain-center/", domain_center_views.domain_center, name="domain-center"),
    path("domain-center/<int:domain_id>/", domain_center_views.domain_center_detail, name="domain-center-detail"),

    # --- رخدادها و تنظیمات ---
    path("audit-log/", views.audit_log, name="audit-log"),
    path("configuration/", views.configuration, name="configuration"),

    # --- مرکز عملیات و انتشار خودکار (Packages A–G) ---
    path("ops/", ops_views.ops_overview, name="ops-overview"),
    path("ops/health/probe/", ops_views.ops_health_probe, name="ops-health-probe"),
    path("ops/backups/", ops_views.ops_backups, name="ops-backups"),
    path("ops/backups/action/", ops_views.ops_backup_action, name="ops-backup-action"),
    path("ops/backups/sets/", ops_views.ops_backup_sets, name="ops-backup-sets"),
    path("ops/backups/sets/action/", ops_views.ops_backup_set_action, name="ops-backup-set-action"),
    path("ops/ci/", ops_views.ops_ci_results, name="ops-ci"),
    path("ops/scheduler/apply/", ops_views.ops_scheduler_apply, name="ops-scheduler-apply"),
    path("ops/releases/", ops_views.ops_releases, name="ops-releases"),
    path("ops/releases/discover/", ops_views.ops_releases_discover, name="ops-releases-discover"),
    path("ops/releases/portable/status/", ops_views.ops_portable_status_json, name="ops-portable-status"),
    path("ops/releases/portable/upload/init/", ops_views.ops_portable_upload_init, name="ops-portable-upload-init"),
    path("ops/releases/portable/upload/<uuid:session_id>/chunk/", ops_views.ops_portable_upload_chunk, name="ops-portable-upload-chunk"),
    path("ops/releases/portable/upload/<uuid:session_id>/finalize/", ops_views.ops_portable_upload_finalize, name="ops-portable-upload-finalize"),
    path("ops/releases/portable/upload/<uuid:session_id>/status/", ops_views.ops_portable_upload_status_json, name="ops-portable-upload-status"),
    path("ops/releases/portable/upload-direct/", ops_views.ops_portable_upload_direct, name="ops-portable-upload-direct"),
    path("ops/releases/build-request/", ops_views.ops_build_request_create, name="ops-build-request-create"),
    path("ops/releases/build-request/<int:pk>/verify/", ops_views.ops_build_request_verify, name="ops-build-request-verify"),
    path("ops/releases/build-request/<int:pk>/status/", ops_views.ops_build_request_status_json, name="ops-build-request-status-json"),
    path("ops/releases/history/", ops_views.ops_release_history, name="ops-release-history"),
    path("ops/releases/rollback/", ops_views.ops_release_rollback, name="ops-release-rollback"),
    path("ops/releases/<int:pk>/", ops_views.ops_release_detail, name="ops-release-detail"),
    path("ops/releases/<int:pk>/stage/", ops_views.ops_release_stage, name="ops-release-stage"),
    path("ops/releases/<int:pk>/approve/", ops_views.ops_release_approve, name="ops-release-approve"),
    path("ops/releases/<int:pk>/activate/", ops_views.ops_release_activate, name="ops-release-activate"),
    path("ops/releases/<int:pk>/authorize-activate/", ops_views.ops_release_authorize_activate, name="ops-release-authorize-activate"),
    path("ops/releases/<int:pk>/prepare-backup/", ops_views.ops_release_prepare_backup, name="ops-release-prepare-backup"),
    path("ops/releases/<int:pk>/ci-sync/", ops_views.ops_ci_sync, name="ops-ci-sync"),
    path("ops/owner-auth/status/", ops_views.ops_owner_auth_status, name="ops-owner-auth-status"),
    path("ops/owner-auth/enroll/begin/", ops_views.ops_owner_enroll_begin, name="ops-owner-enroll-begin"),
    path("ops/owner-auth/enroll/complete/", ops_views.ops_owner_enroll_complete, name="ops-owner-enroll-complete"),
    path("ops/releases/<int:pk>/owner-auth/begin/", ops_views.ops_release_owner_auth_begin, name="ops-release-owner-auth-begin"),
    path("ops/releases/<int:pk>/owner-auth/complete/", ops_views.ops_release_owner_auth_complete, name="ops-release-owner-auth-complete"),
    path("ops/releases/rollback/owner-auth/begin/", ops_views.ops_rollback_owner_auth_begin, name="ops-rollback-owner-auth-begin"),
    path("ops/releases/rollback/owner-auth/complete/", ops_views.ops_rollback_owner_auth_complete, name="ops-rollback-owner-auth-complete"),
    path("ops/releases/<int:pk>/owner-auth/ssh/begin/", ops_views.ops_release_owner_ssh_begin, name="ops-release-owner-ssh-begin"),
    path("ops/releases/<int:pk>/owner-auth/ssh/complete/", ops_views.ops_release_owner_ssh_complete, name="ops-release-owner-ssh-complete"),
    path("ops/releases/rollback/owner-auth/ssh/begin/", ops_views.ops_rollback_owner_ssh_begin, name="ops-rollback-owner-ssh-begin"),
    path("ops/releases/rollback/owner-auth/ssh/complete/", ops_views.ops_rollback_owner_ssh_complete, name="ops-rollback-owner-ssh-complete"),
    path("ops/owner-auth/ssh/status/<str:request_id>/", ops_views.ops_owner_ssh_status, name="ops-owner-ssh-status"),
    path("ops/owner-auth/ssh/cancel/<str:request_id>/", ops_views.ops_owner_ssh_cancel, name="ops-owner-ssh-cancel"),
    path("ops/owner-auth/ssh/submit-code/<str:request_id>/", ops_views.ops_owner_ssh_submit_code, name="ops-owner-ssh-submit-code"),
    path("ops/jobs/<int:pk>/status/", ops_views.ops_job_status_json, name="ops-job-status-json"),
    path("ops/bugs/", ops_views.ops_bugs, name="ops-bugs"),
    path("ops/bugs/<int:pk>/", ops_views.ops_bug_detail, name="ops-bug-detail"),
    path("ops/bugs/<int:pk>/sync-ci/", ops_views.ops_bug_sync_ci, name="ops-bug-sync-ci"),
    path("ops/alerts/", ops_views.ops_alerts, name="ops-alerts"),
    path("ops/alerts/action/", ops_views.ops_alert_action, name="ops-alert-action"),
    path("ops/automation/", ops_views.ops_automation, name="ops-automation"),
    path("ops/jobs/", ops_views.ops_jobs, name="ops-jobs"),
    path("ops/jobs/<int:pk>/", ops_views.ops_job_detail, name="ops-job-detail"),
    path("ops/permissions/", ops_views.ops_permissions, name="ops-permissions"),
]
