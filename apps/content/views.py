from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from apps.core.services.client_ip import get_client_ip_bucket
from apps.core.services.rate_limit import (
    UNAVAILABLE_MESSAGE,
    RateLimitExceeded,
    RateLimitUnavailable,
    enforce_rate_limit,
)
from apps.stores.resolution import resolve_store_for_storefront

from .forms import StoreContactForm
from .models import ContentPage, StoreContactMessage
from .services import NewsletterSubscribeError, subscribe_to_newsletter


def _render_page(request, store, page, form, *, status=200, contact_error=""):
    from apps.storefront_builder.services.storefront_context_service import (
        build_universal_storefront_context,
    )

    context = {"page": page, "contact_form": form, "contact_error": contact_error}
    context.update(build_universal_storefront_context(
        request, store, "content_page", page_context=context, shell_only=True,
    ))
    return render(request, "content/page_detail.html", context, status=status)


@require_safe
def page_detail(request, slug):
    store = resolve_store_for_storefront(request)
    page = get_object_or_404(ContentPage, slug=slug, status=ContentPage.Status.PUBLISHED, store=store)
    form = StoreContactForm() if page.contact_form_enabled else None
    return _render_page(request, store, page, form)


@never_cache
@require_POST
def page_contact_submit(request, slug):
    store = resolve_store_for_storefront(request)
    page = get_object_or_404(
        ContentPage, store=store, slug=slug,
        status=ContentPage.Status.PUBLISHED, contact_form_enabled=True,
    )
    try:
        enforce_rate_limit(
            "store_contact_ip", f"{store.pk}:{get_client_ip_bucket(request)}",
            max_attempts=6, window_seconds=600,
        )
    except RateLimitExceeded as exc:
        return _render_page(request, store, page, StoreContactForm(), status=429, contact_error=str(exc))
    except RateLimitUnavailable:
        return _render_page(
            request, store, page, StoreContactForm(), status=503, contact_error=UNAVAILABLE_MESSAGE,
        )

    form = StoreContactForm(request.POST)
    if not form.is_valid():
        return _render_page(request, store, page, form, status=400)

    StoreContactMessage.objects.create(
        page=page, name=form.cleaned_data["name"], email=form.cleaned_data["email"],
        body=form.cleaned_data["body"],
    )
    messages.success(request, "پیام شما برای فروشگاه ثبت شد.")
    return redirect("content:page-detail", slug=page.slug)


@require_POST
def newsletter_subscribe(request):
    """ثبتِ ایمیل از بلوکِ «خبرنامه»یِ سازنده بصری — عمومی (بدونِ نیازِ
    لاگین)، پس با ``enforce_rate_limit`` (همان زیرساختِ فرم‌هایِ عمومیِ
    سایت — OTP/فرمِ تماس) در برابرِ اسپم محافظت می‌شود. htmx-اول: پاسخ
    همیشه همان partial را دوباره رندر می‌کند (فرم یا وضعیتِ موفق)، نه
    redirect — دقیقاً همان الگویِ ``product_review_create``."""
    store = resolve_store_for_storefront(request)
    ip_address = get_client_ip_bucket(request)

    try:
        enforce_rate_limit("newsletter_subscribe_ip", ip_address, max_attempts=8, window_seconds=300)
    except RateLimitExceeded as exc:
        return render(request, "content/partials/newsletter_form.html", {"error": str(exc)})
    except RateLimitUnavailable:
        return render(request, "content/partials/newsletter_form.html", {"error": UNAVAILABLE_MESSAGE})

    if request.POST.get("consent") != "yes":
        return render(request, "content/partials/newsletter_form.html", {
            "error": "برای دریافت خبرنامه، رضایت خود را تأیید کنید.",
        })

    try:
        subscribe_to_newsletter(store, request.POST.get("email", ""))
    except NewsletterSubscribeError as exc:
        return render(request, "content/partials/newsletter_form.html", {"error": str(exc)})

    return render(request, "content/partials/newsletter_form.html", {"subscribed": True})
