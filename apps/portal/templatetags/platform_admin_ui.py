"""تگ‌هایِ رابطِ پنلِ مالکِ پلتفرم (فقط در قالب‌هایِ platform_admin بارگذاری می‌شوند)."""

from django import template

from apps.portal.platform_admin_nav import build_nav

register = template.Library()


@register.inclusion_tag("portal/platform_admin/_sidebar.html", takes_context=True)
def pa_sidebar(context):
    request = context.get("request")
    match = getattr(request, "resolver_match", None)
    return {"nav": build_nav(match.url_name if match else "", getattr(request, "user", None)), "request": request}


@register.simple_tag(takes_context=True)
def pa_breadcrumb(context):
    request = context.get("request")
    match = getattr(request, "resolver_match", None)
    return build_nav(match.url_name if match else "", getattr(request, "user", None))["breadcrumb"]


@register.simple_tag(takes_context=True)
def pa_can(context, route, method="GET"):
    from apps.portal.platform_access import allowed, has_managed_profile
    user = context["request"].user
    # Specialized legacy teams retain their existing capability-specific UI.
    return allowed(user, route, method) if has_managed_profile(user) else True
