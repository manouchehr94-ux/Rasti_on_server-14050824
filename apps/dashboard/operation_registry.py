"""Frozen, explicit merchant route inventory (v2). No runtime URL auto-grants.
Each tuple: canonical operation, prerequisite permission(s), method class,
owner-only. Legacy roles may use this reviewed baseline, not future additions.
"""

# Reviewed existing routes, including legacy aliases.
BASELINE_ROUTES = {
    'dashboard': ('dashboard', ('dashboard.view',), 'r', False),
    'sales-chart': ('sales-chart', ('dashboard.view',), 'r', False),
    'product-list': ('product-list', ('product.view',), 'r', False),
    'product-stock-alerts': ('product-stock-alerts', ('product.view',), 'r', False),
    'product-table': ('product-table', ('product.view',), 'r', False),
    'product-bulk-action': ('product-bulk-action', ('product.edit', 'product.delete'), 'w', False),
    'product-add': ('product-add', ('product.create',), 'w', False),
    'product-edit': ('product-edit', ('product.create', 'product.edit'), 'rw', False),
    'product-discard-draft': ('product-discard-draft', ('product.create', 'product.edit'), 'w', False),
    'product-set-type': ('product-set-type', ('product.create', 'product.edit'), 'w', False),
    'product-delete': ('product-delete', ('product.delete',), 'w', False),
    'product-preview': ('product-preview', ('product.view',), 'r', False),
    'product-attribute-fields': ('product-attribute-fields', ('product.create', 'product.edit'), 'r', False),
    'product-attribute-fields-edit': ('product-attribute-fields-edit', ('product.create', 'product.edit'), 'r', False),
    'product-attribute-cleanup': ('product-attribute-cleanup', ('product.edit',), 'w', False),
    'product-sku-generate': ('product-sku-generate', ('product.create', 'product.edit'), 'w', False),
    'product-quick-add-brand': ('product-quick-add-brand', ('product.create', 'product.edit'), 'w', False),
    'product-quick-add-collection': ('product-quick-add-collection', ('product.create', 'product.edit'), 'w', False),
    'product-quick-add-category': ('product-quick-add-category', ('product.create', 'product.edit'), 'w', False),
    'product-quick-add-category-edit': ('product-quick-add-category-edit', ('product.create', 'product.edit'), 'w', False),
    'product-quick-add-attribute': ('product-quick-add-attribute', ('product.create', 'product.edit'), 'w', False),
    'product-quick-add-attribute-edit': ('product-quick-add-attribute-edit', ('product.create', 'product.edit'), 'w', False),
    'product-images': ('product-images', ('media.manage',), 'r', False),
    'product-image-upload': ('product-image-upload', ('media.manage',), 'w', False),
    'product-image-delete': ('product-image-delete', ('media.manage',), 'w', False),
    'product-image-set-cover': ('product-image-set-cover', ('media.manage',), 'w', False),
    'product-image-move': ('product-image-move', ('media.manage',), 'w', False),
    'product-image-reorder': ('product-image-reorder', ('media.manage',), 'w', False),
    'product-image-alt': ('product-image-alt', ('media.manage',), 'w', False),
    'product-image-caption': ('product-image-caption', ('media.manage',), 'w', False),
    'product-image-360-toggle': ('product-image-360-toggle', ('media.manage',), 'w', False),
    'product-image-variant': ('product-image-variant', ('media.manage',), 'w', False),
    'product-image-option-value': ('product-image-option-value', ('media.manage',), 'w', False),
    'product-video-add': ('product-video-add', ('media.manage',), 'w', False),
    'product-video-delete': ('product-video-delete', ('media.manage',), 'w', False),
    'product-variants': ('product-variants', ('variant.manage',), 'r', False),
    'product-variant-bulk-add': ('product-variant-bulk-add', ('variant.manage',), 'w', False),
    'product-variant-edit': ('product-variant-edit', ('variant.manage',), 'rw', False),
    'product-variant-toggle': ('product-variant-toggle', ('variant.manage',), 'w', False),
    'product-variant-delete': ('product-variant-delete', ('variant.manage',), 'rw', False),
    'product-variant-duplicate': ('product-variant-duplicate', ('variant.manage',), 'w', False),
    'product-variant-move': ('product-variant-move', ('variant.manage',), 'w', False),
    'attribute-list': ('attribute-list', ('attribute.manage',), 'r', False),
    'attribute-table': ('attribute-table', ('attribute.manage',), 'r', False),
    'attribute-add': ('attribute-add', ('attribute.manage',), 'rw', False),
    'attribute-edit': ('attribute-edit', ('attribute.manage',), 'rw', False),
    'attribute-archive': ('attribute-archive', ('attribute.manage',), 'w', False),
    'attribute-activate': ('attribute-activate', ('attribute.manage',), 'w', False),
    'attribute-delete': ('attribute-delete', ('attribute.manage',), 'w', False),
    'attribute-values': ('attribute-values', ('attribute.manage',), 'r', False),
    'attribute-value-add': ('attribute-value-add', ('attribute.manage',), 'w', False),
    'attribute-value-archive': ('attribute-value-archive', ('attribute.manage',), 'w', False),
    'attribute-value-delete': ('attribute-value-delete', ('attribute.manage',), 'w', False),
    'attribute-value-reorder': ('attribute-value-reorder', ('attribute.manage',), 'w', False),
    'product-options': ('product-options', ('variant.manage',), 'r', False),
    'product-option-add': ('product-option-add', ('variant.manage',), 'w', False),
    'product-option-add-from-library': ('product-option-add-from-library', ('variant.manage',), 'w', False),
    'product-apply-recommended-option': ('product-apply-recommended-option', ('variant.manage',), 'w', False),
    'product-options-reorder': ('product-options-reorder', ('variant.manage',), 'w', False),
    'product-option-move': ('product-option-move', ('variant.manage',), 'w', False),
    'product-option-deactivate': ('product-option-deactivate', ('variant.manage',), 'w', False),
    'product-option-activate': ('product-option-activate', ('variant.manage',), 'w', False),
    'product-option-value-add': ('product-option-value-add', ('variant.manage',), 'w', False),
    'product-option-value-remove': ('product-option-value-remove', ('variant.manage',), 'w', False),
    'product-variants-generate': ('product-variants-generate', ('variant.manage',), 'w', False),
    'product-variant-manual-add': ('product-variant-manual-add', ('variant.manage',), 'w', False),
    'product-variant-set-default': ('product-variant-set-default', ('variant.manage',), 'w', False),
    'product-variant-set-price': ('product-variant-set-price', ('variant.manage',), 'w', False),
    'product-variant-set-sales-limit': ('product-variant-set-sales-limit', ('variant.manage',), 'w', False),
    'product-variants-bulk-sales-limit': ('product-variants-bulk-sales-limit', ('variant.manage',), 'w', False),
    'product-variants-bulk-stock': ('product-variants-bulk-stock', ('variant.manage',), 'w', False),
    'product-variants-bulk-update': ('product-variants-bulk-update', ('variant.manage',), 'w', False),
    'product-variants-bulk-delete': ('product-variants-bulk-delete', ('variant.manage',), 'w', False),
    'product-variants-bulk-activate': ('product-variants-bulk-activate', ('variant.manage',), 'w', False),
    'product-variant-matrix-duplicate': ('product-variant-matrix-duplicate', ('variant.manage',), 'w', False),
    'category-list': ('category-list', ('category.manage',), 'r', False),
    'category-add-main': ('category-add-main', ('category.manage',), 'w', False),
    'category-add-sub': ('category-add-sub', ('category.manage',), 'w', False),
    'category-add-subsub': ('category-add-subsub', ('category.manage',), 'w', False),
    'category-reorder': ('category-reorder', ('category.manage',), 'w', False),
    'category-edit': ('category-edit', ('category.manage',), 'rw', False),
    'category-delete': ('category-delete', ('category.manage',), 'w', False),
    'category-schema': ('category-schema', ('category.manage',), 'r', False),
    'category-schema-add': ('category-schema-add', ('category.manage',), 'w', False),
    'category-schema-toggle-required': ('category-schema-toggle-required', ('category.manage',), 'w', False),
    'category-schema-toggle-override': ('category-schema-toggle-override', ('category.manage',), 'w', False),
    'category-schema-toggle-visibility': ('category-schema-toggle-visibility', ('category.manage',), 'w', False),
    'category-schema-remove': ('category-schema-remove', ('category.manage',), 'w', False),
    'category-schema-move': ('category-schema-move', ('category.manage',), 'w', False),
    'brand-list': ('brand-list', ('brand.manage',), 'r', False),
    'brand-table': ('brand-table', ('brand.manage',), 'r', False),
    'brand-add': ('brand-add', ('brand.manage',), 'rw', False),
    'brand-edit': ('brand-edit', ('brand.manage',), 'rw', False),
    'brand-archive': ('brand-archive', ('brand.manage',), 'w', False),
    'brand-activate': ('brand-activate', ('brand.manage',), 'w', False),
    'brand-delete': ('brand-delete', ('brand.manage',), 'w', False),
    'brand-reorder': ('brand-reorder', ('brand.manage',), 'w', False),
    'brand-bulk-action': ('brand-bulk-action', ('brand.manage',), 'w', False),
    'collection-list': ('collection-list', ('collection.manage',), 'r', False),
    'collection-table': ('collection-table', ('collection.manage',), 'r', False),
    'collection-add': ('collection-add', ('collection.manage',), 'rw', False),
    'collection-picker-create': ('collection-picker-create', ('collection.manage',), 'rw', False),
    'collection-edit': ('collection-edit', ('collection.manage',), 'rw', False),
    'collection-delete': ('collection-delete', ('collection.manage',), 'w', False),
    'collection-toggle': ('collection-toggle', ('collection.manage',), 'w', False),
    'collection-products': ('collection-products', ('collection.manage',), 'r', False),
    'collection-campaign': ('collection-campaign', ('collection.manage',), 'rw', False),
    'collection-products-search': ('collection-products-search', ('collection.manage',), 'r', False),
    'collection-products-add': ('collection-products-add', ('collection.manage',), 'w', False),
    'collection-product-remove': ('collection-product-remove', ('collection.manage',), 'w', False),
    'collection-products-reorder': ('collection-products-reorder', ('collection.manage',), 'w', False),
    'collection-product-move': ('collection-product-move', ('collection.manage',), 'w', False),
    'order-list': ('order-list', ('order.view',), 'r', False),
    'order-table': ('order-table', ('order.view',), 'r', False),
    'card-transfer-list': ('card-transfer-list', ('order.view',), 'r', False),
    'card-transfer-decide': ('card-transfer-decide', ('order.view',), 'w', False),
    'order-detail': ('order-detail', ('order.view',), 'rw', False),
    'invoice-list': ('invoice-list', ('order.view',), 'r', False),
    'invoice-table': ('invoice-table', ('order.view',), 'r', False),
    'invoice-detail': ('invoice-detail', ('order.view',), 'r', False),
    'payment-list': ('payment-list', ('order.view',), 'r', False),
    'payment-table': ('payment-table', ('order.view',), 'r', False),
    'customer-list': ('customer-list', ('customer.view',), 'r', False),
    'customer-table': ('customer-table', ('customer.view',), 'r', False),
    'customer-bulk-action': ('customer-bulk-action', ('customer.note_manage', 'customer.tag_manage', 'customer.export'), 'w', False),
    'customer-detail': ('customer-detail', ('customer.view',), 'r', False),
    'customer-refresh-stats': ('customer-refresh-stats', ('customer.note_manage',), 'w', False),
    'customer-status-update': ('customer-status-update', ('customer.note_manage',), 'w', False),
    'customer-note-add': ('customer-note-add', ('customer.note_manage',), 'w', False),
    'customer-note-delete': ('customer-note-delete', ('customer.note_manage',), 'w', False),
    'customer-tag-toggle': ('customer-tag-toggle', ('customer.tag_manage',), 'w', False),
    'customer-tag-list': ('customer-tag-list', ('customer.tag_manage',), 'r', False),
    'customer-tag-add': ('customer-tag-add', ('customer.tag_manage',), 'w', False),
    'customer-tag-archive': ('customer-tag-archive', ('customer.tag_manage',), 'w', False),
    'segment-list': ('segment-list', ('customer.segment_view', 'customer.segment_manage'), 'r', False),
    'segment-add': ('segment-add', ('customer.segment_manage',), 'rw', False),
    'segment-edit': ('segment-edit', ('customer.segment_manage',), 'rw', False),
    'segment-detail': ('segment-detail', ('customer.segment_view', 'customer.segment_manage'), 'r', False),
    'segment-refresh': ('segment-refresh', ('customer.segment_manage',), 'w', False),
    'segment-toggle': ('segment-toggle', ('customer.segment_manage',), 'w', False),
    'segment-member-add': ('segment-member-add', ('customer.segment_manage',), 'w', False),
    'segment-member-remove': ('segment-member-remove', ('customer.segment_manage',), 'w', False),
    'report-list': ('report-list', ('reports.view',), 'r', False),
    'report-body': ('report-body', ('reports.view',), 'r', False),
    'settings': ('settings', ('settings.manage',), 'r', False),
    'settings-shop-info': ('settings-shop-info', ('settings.manage',), 'w', False),
    'settings-industry-install': ('settings-industry-install', ('settings.manage',), 'w', False),
    'settings-industry-preview': ('settings-industry-preview', ('settings.manage',), 'r', False),
    'settings-industry-update-plan': ('settings-industry-update-plan', ('settings.manage',), 'r', False),
    'settings-industry-update-apply': ('settings-industry-update-apply', ('settings.manage',), 'w', False),
    'settings-industry-update-history': ('settings-industry-update-history', ('settings.manage',), 'r', False),
    'settings-finance': ('settings-finance', ('settings.manage',), 'w', False),
    'settings-gift-wrap': ('settings-gift-wrap', ('settings.manage',), 'w', False),
    'settings-order-expiry': ('settings-order-expiry', ('settings.manage',), 'w', False),
    'gift-wrap-products': ('gift-wrap-products', ('product.view',), 'r', False),
    'campaign-list': ('campaign-list', ('coupon.view', 'discount.manage'), 'r', False),
    'campaign-add': ('campaign-add', ('discount.manage',), 'rw', False),
    'campaign-sms-preview': ('campaign-sms-preview', ('discount.manage',), 'w', False),
    'campaign-detail': ('campaign-detail', ('coupon.view', 'discount.manage'), 'r', False),
    'campaign-edit': ('campaign-edit', ('discount.manage',), 'rw', False),
    'campaign-activate': ('campaign-activate', ('discount.manage',), 'w', False),
    'campaign-pause': ('campaign-pause', ('discount.manage',), 'w', False),
    'campaign-run': ('campaign-run', ('discount.manage',), 'w', False),
    'campaign-preview': ('campaign-preview', ('coupon.view', 'discount.manage'), 'w', False),
    'campaign-delete': ('campaign-delete', ('discount.manage',), 'w', False),
    'settings-messaging': ('settings-messaging', ('settings.manage',), 'r', False),
    'notification-templates': ('notification-templates', ('settings.manage',), 'r', False),
    'notification-history': ('notification-history', ('settings.manage',), 'r', False),
    'payment-reconciliations': ('payment-reconciliations', ('refund.view', 'refund.manage'), 'r', False),
    'payment-reconciliation-resolve': ('payment-reconciliation-resolve', ('refund.manage',), 'w', False),
    'notification-retry': ('notification-retry', ('settings.manage',), 'w', False),
    'notification-sender': ('notification-sender', ('settings.manage',), 'r', False),
    'notification-sender-retry': ('notification-sender-retry', ('settings.manage',), 'w', False),
    'notification-channels': ('notification-channels', ('settings.manage',), 'rw', False),
    'notification-template-edit': ('notification-template-edit', ('settings.manage',), 'rw', False),
    'notification-template-preview': ('notification-template-preview', ('settings.manage',), 'w', False),
    'notification-template-test': ('notification-template-test', ('settings.manage',), 'w', False),
    'gift-wrap-product-update': ('gift-wrap-product-update', ('product.edit',), 'w', False),
    'settings-appearance': ('settings-appearance', ('settings.manage',), 'w', False),
    'settings-identity-assets': ('settings-identity-assets', ('settings.manage',), 'w', False),
    'settings-gateway-toggle': ('settings-gateway-toggle', ('settings.payment',), 'w', False),
    'settings-shipping-toggle': ('settings-shipping-toggle', ('settings.payment',), 'w', False),
    'settings-gateway-config-save': ('settings-gateway-config-save', ('settings.payment',), 'w', False),
    'settings-gateway-config-toggle': ('settings-gateway-config-toggle', ('settings.payment',), 'w', False),
    'settings-sms-connection': ('settings-sms-connection', ('settings.sms',), 'w', False),
    'settings-sms-package-purchase': ('settings-sms-package-purchase', ('settings.sms',), 'w', False),
    'settings-sms-purchase-pay': ('settings-sms-purchase-pay', ('settings.sms',), 'w', False),
    'settings-smsrasti-regenerate-token': ('settings-smsrasti-regenerate-token', ('settings.sms',), 'w', False),
    'sms-template-edit': ('sms-template-edit', ('settings.sms',), 'rw', False),
    'sms-template-toggle': ('sms-template-toggle', ('settings.sms',), 'w', False),
    'sms-test-send': ('sms-test-send', ('settings.sms',), 'w', False),
    'sms-log-list': ('sms-log-list', ('settings.sms',), 'r', False),
    'sms-log-table': ('sms-log-table', ('settings.sms',), 'r', False),
    'sms-log-retry': ('sms-log-retry', ('settings.sms',), 'w', False),
    'sms-outbox-list': ('sms-outbox-list', ('settings.sms',), 'r', False),
    'sms-outbox-retry': ('sms-outbox-retry', ('settings.sms',), 'w', False),
    'settings-domain-add': ('settings-domain-add', ('domain.manage',), 'w', True),
    'settings-domain-begin': ('settings-domain-begin', ('domain.manage',), 'w', True),
    'settings-domain-check': ('settings-domain-check', ('domain.manage',), 'w', True),
    'settings-domain-readiness': ('settings-domain-readiness', ('domain.manage',), 'w', True),
    'settings-domain-assist': ('settings-domain-assist', ('domain.manage',), 'w', True),
    'settings-domain-review': ('settings-domain-review', ('domain.manage',), 'w', True),
    'settings-domain-assist-message': ('settings-domain-assist-message', ('domain.manage',), 'w', True),
    'settings-domain-assist-cancel': ('settings-domain-assist-cancel', ('domain.manage',), 'w', True),
    'settings-domain-assist-access-revoked': ('settings-domain-assist-access-revoked', ('domain.manage',), 'w', True),
    'settings-domain-assist-recovery-consent': ('settings-domain-assist-recovery-consent', ('domain.manage',), 'w', True),
    'settings-domain-provider': ('settings-domain-provider', ('domain.manage',), 'w', True),
    'settings-domain-status': ('settings-domain-status', ('domain.manage',), 'r', True),
    'settings-domain-refresh': ('settings-domain-refresh', ('domain.manage',), 'w', True),
    'settings-domain-activate': ('settings-domain-activate', ('domain.manage',), 'w', True),
    'settings-domain-activate-confirm': ('settings-domain-activate-confirm', ('domain.manage',), 'rw', True),
    'settings-domain-cancel': ('settings-domain-cancel', ('domain.manage',), 'w', True),
    'settings-domain-disconnect': ('settings-domain-disconnect', ('domain.manage',), 'w', True),
    'settings-domain-reconnect': ('settings-domain-reconnect', ('domain.manage',), 'w', True),
    'settings-domain-takeover-challenge': ('settings-domain-takeover-challenge', ('domain.manage',), 'w', True),
    'settings-domain-takeover-confirm': ('settings-domain-takeover-confirm', ('domain.manage',), 'w', True),
    'settings-integration-connect': ('settings-integration-connect', ('settings.manage',), 'w', False),
    'settings-integration-disconnect': ('settings-integration-disconnect', ('settings.manage',), 'w', False),
    'settings-integration-toggle': ('settings-integration-toggle', ('settings.manage',), 'w', False),
    'settings-integration-test': ('settings-integration-test', ('settings.manage',), 'w', False),
    'journal-list': ('journal-list', ('content.manage',), 'r', False),
    'journal-create': ('journal-create', ('content.manage',), 'rw', False),
    'journal-edit': ('journal-edit', ('content.manage',), 'rw', False),
    'journal-publish': ('journal-publish', ('content.manage',), 'w', False),
    'page-list': ('page-list', ('content.manage',), 'r', False),
    'page-add': ('page-add', ('content.manage',), 'rw', False),
    'page-create-about': ('page-create-about', ('content.manage',), 'w', False),
    'page-contact-messages': ('page-contact-messages', ('content.manage',), 'r', False),
    'page-contact-message-delete': ('page-contact-message-delete', ('content.manage',), 'w', False),
    'page-edit': ('page-edit', ('content.manage',), 'rw', False),
    'page-delete': ('page-delete', ('content.manage',), 'w', False),
    'page-publish': ('page-publish', ('content.manage',), 'w', False),
    'storefront-builder-v4-gallery-catalogue': ('storefront-builder-v4-gallery-catalogue', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-v4-master-gallery': ('storefront-builder-v4-master-gallery', ('storefront_layout.manage',), 'rw', False),
    'storefront-builder-v4-master': ('storefront-builder-v4-master', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-v4-master-instruction': ('storefront-builder-v4-master-instruction', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-v4-private': ('storefront-builder-v4-private', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-v4-private-instruction': ('storefront-builder-v4-private-instruction', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-editor': ('storefront-builder-editor', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-r4-editor': ('storefront-builder-r4-editor', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-r4-v4': ('storefront-builder-r4-editor', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-v4-visual-preview': ('storefront-builder-v4-visual-preview', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-r4-announcement-image': ('storefront-builder-r4-announcement-image', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-r4-announcement-inspector': ('storefront-builder-r4-announcement-inspector', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-r4-layout-tree': ('storefront-builder-r4-layout-tree', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-r4-mutation': ('storefront-builder-r4-mutation', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-r4-design-lab': ('storefront-builder-r4-design-lab', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-r4-section-inspector': ('storefront-builder-r4-section-inspector', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-r4-resource-picker': ('storefront-builder-r4-resource-picker', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-r4-media-upload': ('storefront-builder-r4-media-upload', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-r4-history': ('storefront-builder-r4-history', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-r4-publish': ('storefront-builder-r4-publish', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-r4-discard': ('storefront-builder-r4-discard', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-r4-reset-page': ('storefront-builder-r4-reset-page', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-r4-reset-storefront': ('storefront-builder-r4-reset-storefront', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-r4-switch-template': ('storefront-builder-r4-switch-template', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-r4-restore': ('storefront-builder-r4-restore', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-r4-apply-industry-layout': ('storefront-builder-r4-apply-industry-layout', ('storefront_layout.manage',), 'w', False),
    'vision-studio': ('storefront-builder-r4-editor', ('storefront_layout.manage',), 'r', False),
    'vision-studio-mutate': ('storefront-builder-r4-mutation', ('storefront_layout.manage',), 'w', False),
    'vision-studio-section-inspector': ('storefront-builder-r4-section-inspector', ('storefront_layout.manage',), 'r', False),
    'vision-studio-resource-picker': ('storefront-builder-r4-resource-picker', ('storefront_layout.manage',), 'r', False),
    'vision-studio-history': ('storefront-builder-r4-history', ('storefront_layout.manage',), 'w', False),
    'vision-studio-publish': ('storefront-builder-r4-publish', ('storefront_layout.manage',), 'w', False),
    'vision-studio-discard': ('storefront-builder-r4-discard', ('storefront_layout.manage',), 'w', False),
    'vision-studio-reset-page': ('storefront-builder-r4-reset-page', ('storefront_layout.manage',), 'w', False),
    'vision-studio-reset-storefront': ('storefront-builder-r4-reset-storefront', ('storefront_layout.manage',), 'w', False),
    'vision-studio-switch-template': ('storefront-builder-r4-switch-template', ('storefront_layout.manage',), 'w', False),
    'vision-studio-region-preview': ('vision-studio-region-preview', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-templates': ('storefront-builder-templates', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-template-live-preview': ('storefront-builder-template-live-preview', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-preview': ('storefront-builder-preview', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-draft-preview': ('storefront-builder-draft-preview', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-section-product-search': ('storefront-builder-section-product-search', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-history': ('storefront-builder-history', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-apply-preset': ('storefront-builder-apply-preset', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-list': ('storefront-builder-section-media-list', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-section-media-add': ('storefront-builder-section-media-add', ('storefront_layout.manage',), 'rw', False),
    'storefront-builder-section-media-edit': ('storefront-builder-section-media-edit', ('storefront_layout.manage',), 'rw', False),
    'storefront-builder-section-media-delete': ('storefront-builder-section-media-delete', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-adopt-defaults': ('storefront-builder-section-media-adopt-defaults', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-toggle': ('storefront-builder-section-media-toggle', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-move': ('storefront-builder-section-media-move', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-reorder': ('storefront-builder-section-media-reorder', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-legacy-draft-action': ('storefront-builder-section-media-legacy-draft-action', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-media-hub': ('storefront-builder-media-hub', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-sliders': ('storefront-builder-sliders', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-section-media-list-stable': ('storefront-builder-section-media-list', ('storefront_layout.manage',), 'r', False),
    'storefront-builder-section-media-add-stable': ('storefront-builder-section-media-add', ('storefront_layout.manage',), 'rw', False),
    'storefront-builder-section-media-edit-stable': ('storefront-builder-section-media-edit', ('storefront_layout.manage',), 'rw', False),
    'storefront-builder-section-media-delete-stable': ('storefront-builder-section-media-delete', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-adopt-defaults-stable': ('storefront-builder-section-media-adopt-defaults', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-toggle-stable': ('storefront-builder-section-media-toggle', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-move-stable': ('storefront-builder-section-media-move', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-reorder-stable': ('storefront-builder-section-media-reorder', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-legacy-draft-action-stable': ('storefront-builder-section-media-legacy-draft-action', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-start-edit': ('storefront-builder-section-media-start-edit', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-start-edit-stable': ('storefront-builder-section-media-start-edit', ('storefront_layout.manage',), 'w', False),
    'storefront-builder-section-media-publish-live': ('storefront-builder-section-media-publish-live', ('storefront_layout.manage',), 'w', False),
    'hero-list': ('hero-list', ('content.manage',), 'r', False),
    'hero-add': ('hero-add', ('content.manage',), 'rw', False),
    'hero-edit': ('hero-edit', ('content.manage',), 'rw', False),
    'hero-delete': ('hero-delete', ('content.manage',), 'w', False),
    'hero-toggle': ('hero-toggle', ('content.manage',), 'w', False),
    'popup-list': ('popup-list', ('content.manage',), 'r', False),
    'popup-add': ('popup-add', ('content.manage',), 'rw', False),
    'popup-edit': ('popup-edit', ('content.manage',), 'rw', False),
    'popup-toggle': ('popup-toggle', ('content.manage',), 'w', False),
    'popup-delete': ('popup-delete', ('content.manage',), 'w', False),
    'banner-list': ('banner-list', ('content.manage',), 'r', False),
    'banner-add': ('banner-add', ('content.manage',), 'rw', False),
    'banner-edit': ('banner-edit', ('content.manage',), 'rw', False),
    'banner-delete': ('banner-delete', ('content.manage',), 'w', False),
    'banner-toggle': ('banner-toggle', ('content.manage',), 'w', False),
    'social-link-list': ('social-link-list', ('content.manage',), 'rw', False),
    'social-link-add': ('social-link-add', ('content.manage',), 'rw', False),
    'social-link-edit': ('social-link-edit', ('content.manage',), 'rw', False),
    'social-link-delete': ('social-link-delete', ('content.manage',), 'rw', False),
    'social-link-toggle': ('social-link-toggle', ('content.manage',), 'w', False),
    'menu-list': ('menu-list', ('content.manage',), 'r', False),
    'menu-add': ('menu-add', ('content.manage',), 'rw', False),
    'menu-edit': ('menu-edit', ('content.manage',), 'rw', False),
    'menu-delete': ('menu-delete', ('content.manage',), 'rw', False),
    'menu-toggle': ('menu-toggle', ('content.manage',), 'w', False),
    'menu-item-list': ('menu-item-list', ('content.manage',), 'r', False),
    'menu-item-add': ('menu-item-add', ('content.manage',), 'rw', False),
    'menu-item-edit': ('menu-item-edit', ('content.manage',), 'rw', False),
    'menu-item-delete': ('menu-item-delete', ('content.manage',), 'rw', False),
    'menu-item-toggle': ('menu-item-toggle', ('content.manage',), 'w', False),
    'footer-settings': ('footer-settings', ('content.manage',), 'rw', False),
    'footer-trust-badge-list': ('footer-trust-badge-list', ('content.manage',), 'r', False),
    'footer-trust-badge-add': ('footer-trust-badge-add', ('content.manage',), 'rw', False),
    'footer-trust-badge-edit': ('footer-trust-badge-edit', ('content.manage',), 'rw', False),
    'footer-trust-badge-delete': ('footer-trust-badge-delete', ('content.manage',), 'rw', False),
    'footer-trust-badge-toggle': ('footer-trust-badge-toggle', ('content.manage',), 'w', False),
    'footer-payment-logo-list': ('footer-payment-logo-list', ('content.manage',), 'r', False),
    'footer-payment-logo-add': ('footer-payment-logo-add', ('content.manage',), 'rw', False),
    'footer-payment-logo-edit': ('footer-payment-logo-edit', ('content.manage',), 'rw', False),
    'footer-payment-logo-delete': ('footer-payment-logo-delete', ('content.manage',), 'rw', False),
    'footer-payment-logo-toggle': ('footer-payment-logo-toggle', ('content.manage',), 'w', False),
    'staff-permissions': ('staff-permissions', ('staff.manage',), 'rw', True),
    'staff-provision': ('staff-provision', ('staff.provision',), 'rw', False),
    'staff-list': ('staff-list', ('staff.manage',), 'r', True),
    'staff-add': ('staff-add', ('staff.manage',), 'rw', True),
    'staff-change-role': ('staff-change-role', ('staff.manage',), 'w', True),
    'staff-revoke': ('staff-revoke', ('staff.manage',), 'rw', True),
    'staff-reactivate': ('staff-reactivate', ('staff.manage',), 'w', True),
    'staff-transfer-ownership': ('staff-transfer-ownership', ('staff.manage',), 'rw', True),
    'inventory-list': ('inventory-list', ('inventory.manage',), 'r', False),
    'inventory-table': ('inventory-table', ('inventory.manage',), 'r', False),
    'coupon-list': ('coupon-list', ('coupon.view', 'discount.manage'), 'r', False),
    'coupon-add': ('coupon-add', ('discount.manage',), 'rw', False),
    'coupon-edit': ('coupon-edit', ('discount.manage',), 'rw', False),
    'coupon-toggle': ('coupon-toggle', ('discount.manage',), 'w', False),
    'coupon-delete': ('coupon-delete', ('discount.manage',), 'rw', False),
    'audit-log-list': ('audit-log-list', ('audit.view',), 'r', False),
    'audit-log-table': ('audit-log-table', ('audit.view',), 'r', False),
    'export-list': ('export-list', ('import_export.view', 'customer.export'), 'r', False),
    'export-create': ('export-create', ('import_export.manage', 'customer.export'), 'w', False),
    'export-download': ('export-download', ('import_export.view', 'customer.export'), 'r', False),
    'import-list': ('import-list', ('import_export.view',), 'r', False),
    'import-upload': ('import-upload', ('import_export.manage',), 'rw', False),
    'import-template': ('import-template', ('import_export.view',), 'r', False),
    'import-detail': ('import-detail', ('import_export.view',), 'r', False),
    'import-execute': ('import-execute', ('import_export.manage',), 'w', False),
    'import-proposals-approve-all': ('import-proposals-approve-all', ('import_export.manage',), 'w', False),
    'import-proposal-decide': ('import-proposal-decide', ('import_export.manage',), 'w', False),
    'import-cancel': ('import-cancel', ('import_export.manage',), 'w', False),
    'import-download-source': ('import-download-source', ('import_export.view',), 'r', False),
    'import-download-errors': ('import-download-errors', ('import_export.view',), 'r', False),
    'order-refund': ('order-refund', ('refund.view', 'refund.manage'), 'rw', False),
    'order-cod-payment': ('order-cod-payment', ('order.view',), 'w', False),
    'return-list': ('return-list', ('return.view', 'return.manage'), 'r', False),
    'return-create': ('return-create', ('return.manage',), 'rw', False),
    'return-detail': ('return-detail', ('return.view', 'return.manage'), 'r', False),
    'return-review': ('return-review', ('return.manage',), 'w', False),
    'return-approve': ('return-approve', ('return.manage',), 'w', False),
    'return-reject': ('return-reject', ('return.manage',), 'rw', False),
    'return-receive': ('return-receive', ('return.manage',), 'w', False),
    'return-inspect': ('return-inspect', ('return.manage',), 'w', False),
    'return-complete': ('return-complete', ('return.manage',), 'w', False),
    'warehouse-list': ('warehouse-list', ('warehouse.view', 'warehouse.manage'), 'r', False),
    'warehouse-add': ('warehouse-add', ('warehouse.manage',), 'rw', False),
    'warehouse-edit': ('warehouse-edit', ('warehouse.manage',), 'rw', False),
    'warehouse-detail': ('warehouse-detail', ('warehouse.view', 'warehouse.manage'), 'r', False),
    'warehouse-set-default': ('warehouse-set-default', ('warehouse.manage',), 'w', False),
    'warehouse-archive': ('warehouse-archive', ('warehouse.manage',), 'w', False),
    'reservation-list': ('reservation-list', ('reservation.view',), 'r', False),
    'reservation-release': ('reservation-release', ('warehouse.manage',), 'w', False),
    'transfer-list': ('transfer-list', ('transfer.view', 'transfer.manage'), 'r', False),
    'transfer-add': ('transfer-add', ('transfer.manage',), 'rw', False),
    'transfer-detail': ('transfer-detail', ('transfer.view', 'transfer.manage'), 'r', False),
    'transfer-request': ('transfer-request', ('transfer.manage',), 'w', False),
    'transfer-ship': ('transfer-ship', ('transfer.manage',), 'w', False),
    'transfer-receive': ('transfer-receive', ('transfer.manage',), 'w', False),
    'transfer-cancel': ('transfer-cancel', ('transfer.manage',), 'w', False),
    'shipping-setup': ('shipping-setup', ('shipping.view', 'shipping.manage'), 'r', False),
    'shipping-method-toggle': ('shipping-method-toggle', ('shipping.manage',), 'w', False),
    'shipping-method-simple-update': ('shipping-method-simple-update', ('shipping.manage',), 'w', False),
    'shipping-zone-list': ('shipping-zone-list', ('shipping.view', 'shipping.manage'), 'r', False),
    'shipping-zone-add': ('shipping-zone-add', ('shipping.manage',), 'rw', False),
    'shipping-zone-edit': ('shipping-zone-edit', ('shipping.manage',), 'rw', False),
    'shipping-zone-toggle': ('shipping-zone-toggle', ('shipping.manage',), 'w', False),
    'shipping-method-list': ('shipping-method-list', ('shipping.view', 'shipping.manage'), 'r', False),
    'shipping-method-add': ('shipping-method-add', ('shipping.manage',), 'rw', False),
    'shipping-method-edit': ('shipping-method-edit', ('shipping.manage',), 'rw', False),
    'shipping-method-archive': ('shipping-method-archive', ('shipping.manage',), 'w', False),
    'shipping-rate-rule-list': ('shipping-rate-rule-list', ('shipping.view', 'shipping.manage'), 'r', False),
    'shipping-rate-rule-add': ('shipping-rate-rule-add', ('shipping.manage',), 'rw', False),
    'shipping-rate-rule-edit': ('shipping-rate-rule-edit', ('shipping.manage',), 'rw', False),
    'shipping-rate-rule-archive': ('shipping-rate-rule-archive', ('shipping.manage',), 'w', False),
    'tax-settings': ('tax-settings', ('tax.view', 'tax.manage'), 'rw', False),
    'tax-class-list': ('tax-class-list', ('tax.view', 'tax.manage'), 'r', False),
    'tax-class-add': ('tax-class-add', ('tax.manage',), 'rw', False),
    'tax-class-edit': ('tax-class-edit', ('tax.manage',), 'rw', False),
    'tax-class-archive': ('tax-class-archive', ('tax.manage',), 'w', False),
    'tax-rate-list': ('tax-rate-list', ('tax.view', 'tax.manage'), 'r', False),
    'tax-rate-add': ('tax-rate-add', ('tax.manage',), 'rw', False),
    'tax-rate-edit': ('tax-rate-edit', ('tax.manage',), 'rw', False),
    'tax-rate-archive': ('tax-rate-archive', ('tax.manage',), 'w', False),
    'subscription-overview': ('subscription-overview', ('subscription.view',), 'r', False),
    'usage-overview': ('usage-overview', ('usage.view',), 'r', False),
    'subscription-plans': ('subscription-plans', ('subscription.change',), 'r', True),
    'subscription-plan-preview': ('subscription-plan-preview', ('subscription.change',), 'w', True),
    'subscription-plan-execute': ('subscription-plan-execute', ('subscription.change',), 'w', True),
    'subscription-history': ('subscription-history', ('subscription.view',), 'r', False),
    'billing-overview': ('billing-overview', ('billing.view',), 'r', False),
    'billing-account': ('billing-account', ('billing.account_manage',), 'rw', False),
    'billing-invoices': ('billing-invoices', ('billing.view',), 'r', False),
    'billing-invoice-detail': ('billing-invoice-detail', ('billing.view',), 'r', False),
    'billing-invoice-print': ('billing-invoice-print', ('billing.view',), 'r', False),
    'billing-pay': ('billing-pay', ('billing.payment_manage',), 'w', False),
    'billing-card-claim': ('billing-card-claim', ('billing.payment_manage',), 'r', False),
    'billing-card-claim-cancel': ('billing-card-claim-cancel', ('billing.payment_manage',), 'w', False),
    'billing-card-claim-receipt': ('billing-card-claim-receipt', ('billing.view',), 'r', False),
    'sms-purchase-card-claim': ('sms-purchase-card-claim', ('settings.sms',), 'r', False),
    'sms-checkout': ('platform-checkout', ('billing.payment_manage', 'settings.sms'), 'r', False),
    'sms-checkout-pay': ('platform-checkout-pay', ('billing.payment_manage', 'settings.sms'), 'w', False),
    'sms-checkout-status': ('platform-checkout-status', ('billing.payment_manage', 'settings.sms'), 'w', False),
    'platform-checkout': ('platform-checkout', ('billing.payment_manage', 'settings.sms'), 'r', False),
    'platform-checkout-pay': ('platform-checkout-pay', ('billing.payment_manage', 'settings.sms'), 'w', False),
    'platform-checkout-coupon-apply': ('platform-checkout-coupon-apply', ('billing.payment_manage', 'settings.sms'), 'w', False),
    'platform-checkout-coupon-remove': ('platform-checkout-coupon-remove', ('billing.payment_manage', 'settings.sms'), 'w', False),
    'platform-checkout-status': ('platform-checkout-status', ('billing.payment_manage', 'settings.sms'), 'w', False),
    'billing-payment-result': ('billing-payment-result', ('billing.payment_manage',), 'r', False),
    'billing-cancel': ('billing-cancel', ('subscription.cancel',), 'rw', True),
}
# New routes are explicit opt-in for v2 profiles, not legacy role grants.
NEW_ROUTES = {}
PERSONAL_ROUTES = frozenset(['account-security', 'exit-support-mode', 'handoff', 'inbox-action', 'inbox-detail', 'inbox-go', 'inbox-home', 'inbox-preferences', 'inbox-push-subscribe', 'inbox-push-unsubscribe', 'inbox-read-all', 'inbox-summary', 'inbox-sw', 'inbox-test', 'login', 'password-setup', 'storefront-builder-v4-draft-overlay'])
ROUTES = {**BASELINE_ROUTES, **NEW_ROUTES}

def route_key(name, method="GET"):
    row = ROUTES.get(name)
    if row is None:
        return None
    # The product-add entry creates a persisted draft even on GET/HEAD.
    kind = "w" if name == "product-add" and method in ("GET", "HEAD") else "r" if method in ("GET", "HEAD") else "w" if method == "POST" else None
    if not kind or kind not in row[2]:
        return None
    return f"route.{row[0]}.{kind}"

SETTINGS_SECTIONS = {
    "general": "اطلاعات فروشگاه", "finance": "مالی و مالیات",
    "unpaid-orders": "سفارش‌های پرداخت‌نشده", "delivery-payment": "ارسال و پرداخت",
    "payment-config": "پیکربندی اعتبارنامه پرداخت", "sms": "پیامک و اعتبار",
    "industry": "صنف فروشگاه", "integrations": "یکپارچه‌سازی‌ها", "domain": "دامنه و آدرس",
}
SEMANTIC = {
    "field.product.price": ("product.create", "product.edit", "variant.manage", "import_export.manage"),
    "field.product.publish": ("product.create", "product.edit", "variant.manage", "import_export.manage"),
    "field.product.stock": ("product.create", "product.edit", "variant.manage", "inventory.manage", "import_export.manage"),
    "field.product.cost": ("variant.manage", "import_export.manage", "import_export.view"),
    "field.storefront.publish": ("storefront_layout.manage", "content.manage"),
}

SEMANTIC.update({f"section.settings.{name}": ("settings.manage",) for name in SETTINGS_SECTIONS})

def operation_catalog(base):
    """Available operation IDs for a base grants set. No owner-only grants."""
    base = set(base)
    result = {}
    for name, (canonical, required, methods, owner_only) in ROUTES.items():
        if owner_only or not base.intersection(required):
            continue
        for kind in methods:
            result[f"route.{canonical}.{kind}"] = (required, canonical, kind)
    from .action_registry import BASELINE_ACTIONS, NEW_ACTIONS
    for key, (required, label) in {**BASELINE_ACTIONS, **NEW_ACTIONS}.items():
        if required in base:
            result[key] = ((required,), key, "w")
    for key, required in SEMANTIC.items():
        if base.intersection(required):
            result[key] = (required, key, "w")
    return result

def initial_operations(base):
    catalog = operation_catalog(base)
    baseline_keys = {f"route.{row[0]}.{kind}" for row in BASELINE_ROUTES.values() for kind in row[2]}
    from .action_registry import BASELINE_ACTIONS
    return frozenset(k for k in catalog if k in baseline_keys or k in SEMANTIC or k in BASELINE_ACTIONS)

def effective_operations(membership):
    from apps.stores.authorization import effective_permissions
    if membership is None:
        return frozenset()
    base = effective_permissions(membership)
    catalog = operation_catalog(base)
    snapshot = membership.operation_snapshot
    if snapshot is None:
        return initial_operations(base)
    if not isinstance(snapshot, list) or any(not isinstance(key, str) for key in snapshot):
        return frozenset()
    return frozenset(snapshot) & catalog.keys()

def operation_allowed(membership, name, method="GET"):
    from apps.stores.models import StoreMembership
    if membership is None or membership.status != StoreMembership.MembershipStatus.ACTIVE:
        return False
    if membership.role == StoreMembership.Role.OWNER:
        return True
    if name in PERSONAL_ROUTES:
        return True
    row = ROUTES.get(name)
    if not row or row[3]:
        return False
    # Legacy permissions are unchanged for existing known routes. New routes
    # require an explicit snapshot, even if they reuse a coarse base key.
    if membership.operation_snapshot is None:
        return name in BASELINE_ROUTES
    key = route_key(name, method)
    return bool(key and key in effective_operations(membership))

def semantic_allowed(membership, key):
    from apps.stores.models import StoreMembership
    if membership is None:
        return False
    if membership.role == StoreMembership.Role.OWNER:
        return True
    if membership.operation_snapshot is None:
        return True  # compatibility for the reviewed original role behavior
    return key in effective_operations(membership)

# Combined endpoints are conservatively blocked when a field is withheld.
# Product-form writes separately compare the actual submitted field changes.
def required_semantics(name, method):
    if method != "POST":
        return ()
    if name in {"product-variant-set-price"}:
        return ("field.product.price",)
    if name in {"product-variants-bulk-stock"}:
        return ("field.product.stock",)
    if name in {"product-variant-toggle", "product-variants-bulk-activate", "product-variant-set-default"}:
        return ("field.product.publish",)
    if name == "product-variants-bulk-update":
        return ("field.product.price", "field.product.stock", "field.product.cost")
    if name in {"product-variant-edit", "product-variant-bulk-add",
                "product-variant-manual-add", "product-variants-generate", "product-variant-duplicate",
                "product-variant-matrix-duplicate", "product-set-type"}:
        return ("field.product.price", "field.product.stock", "field.product.publish") + (("field.product.cost",) if name in {"product-variant-duplicate", "product-variant-matrix-duplicate"} else ())
    if name.startswith(("storefront-builder-section-media-", "storefront-builder-hero-")) and name not in {
        "storefront-builder-section-media-start-edit", "storefront-builder-section-media-start-edit-stable"}:
        return ("field.storefront.publish",)
    if name in {"storefront-builder-r4-publish", "vision-studio-publish", "journal-publish", "page-publish"} or name.startswith(("hero-", "banner-", "popup-", "social-link-", "menu-", "menu-item-")):
        return ("field.storefront.publish",)
    return ()
