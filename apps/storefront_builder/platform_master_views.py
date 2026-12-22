"""Independent Platform Admin Master Studio views (mounted on Platform Admin host).

All endpoints here live under ``shop_core.urls_platform_admin`` and are host-isolated
from tenant storefronts and merchant admin portals. Platform authoring uses the
dedicated internal platform workspace store so it never depends on selecting an
arbitrary merchant store or touching any customer draft.
"""

from functools import wraps

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.core.services.rate_limit import RateLimitExceeded, enforce_rate_limit

from . import master_factory
from .layout_preset_registry import list_layout_presets


_MEDIA_UPLOAD_RATE_LIMIT = {"max_attempts": 60, "window_seconds": 60}


def _platform_master_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        user = getattr(request, "user", None)
        if not (user and user.is_authenticated and user.is_active):
            return redirect(f"{reverse('portal_platform_admin:login')}?next={request.get_full_path()}")
        if not user.is_superuser:
            raise PermissionDenied
        if not getattr(settings, "RASTISI_R4_COMPOSITION_ENABLED", False):
            raise Http404
        return view_func(request, *args, **kwargs)

    return _wrapped


@never_cache
@require_GET
@_platform_master_required
def platform_master_studio(request):
    """Independent Platform Master Studio V4 workspace on the Platform Admin host."""
    from .v4_workspace import render_workspace

    platform_store = master_factory.get_or_create_platform_master_store()
    if "master" in request.GET:
        template = master_factory.authoring_template(
            request, platform_store, request.GET["master"], private=False,
        )
        pages = dict(master_factory.master_pages(template.draft, template.registered_preset))
        page = request.GET.get("page", next(iter(pages)))
        if page not in pages:
            target = request.GET.copy()
            target.pop("page", None)
            return redirect(f"{request.path}?{target.urlencode()}")
        return render_workspace(
            request, platform_store, None, page, [], [], master=template, platform_master=True,
        )
    return render_workspace(
        request, platform_store, None, "home", [], [], master=None, platform_master=True,
    )


@never_cache
@xframe_options_sameorigin
@require_http_methods(["GET", "POST"])
@_platform_master_required
def platform_master_templates(request):
    """Platform-scoped Master template CRUD, preview, canvas, export, import, and publish API."""
    platform_store = master_factory.get_or_create_platform_master_store()
    return master_factory.handle_master_templates_for_store(request, store=platform_store, private=False)


@never_cache
@require_http_methods(["GET", "POST"])
@_platform_master_required
def platform_master_instruction(request):
    """Platform-scoped Instruction Builder and Technical Standard download API."""
    return master_factory.handle_instruction_builder(request, private=False)


@never_cache
@require_GET
@_platform_master_required
def platform_master_gallery_catalogue(request):
    """Read-only public Gallery catalogue for Platform Master Studio."""
    return JsonResponse({
        "templates": master_factory.gallery_catalogue(
            url_name="portal_platform_admin:master-studio-gallery-preview",
            include_install=False,
        ),
    })


@never_cache
@xframe_options_sameorigin
@require_GET
@_platform_master_required
def platform_master_gallery_preview(request, release_id):
    """Read-only preview of a published Gallery release on the Platform Admin host."""
    platform_store = master_factory.get_or_create_platform_master_store()
    release = master_factory.gallery_releases().filter(pk=release_id).first()
    if release is None:
        raise Http404
    reference = release.metadata.get("registered_preset", {})
    source_stores = master_factory._platform_media_stores(release.template, platform_store)
    design = master_factory._map_release_products(release.document, platform_store, [], preview=True)
    return master_factory._render_preview(
        request,
        platform_store,
        design,
        release.metadata["name"],
        registered_preset=reference,
        media_store=source_stores,
        thumbnail_page=release.metadata.get("thumbnail_page", ""),
    )


@never_cache
@require_POST
@_platform_master_required
def platform_master_media_upload(request):
    """Upload a platform-owned MediaAsset for Master templates."""
    from apps.content.models import MediaAsset

    platform_store = master_factory.get_or_create_platform_master_store()
    upload = request.FILES.get("image")
    if upload is None:
        return JsonResponse({"ok": False, "message": "فایلی برای بارگذاری انتخاب نشده است."}, status=400)
    try:
        enforce_rate_limit("platform_master.media_upload", str(request.user.pk), **_MEDIA_UPLOAD_RATE_LIMIT)
    except RateLimitExceeded:
        return JsonResponse({"ok": False, "message": "تعداد بارگذاری‌ها زیاد است؛ کمی بعد دوباره امتحان کنید."}, status=429)
    asset = MediaAsset(store=platform_store, image=upload)
    try:
        asset.full_clean()
    except ValidationError as exc:
        return JsonResponse(
            {"ok": False, "message": " ".join(exc.messages) or "این فایل به‌عنوان تصویر پذیرفته نشد."},
            status=400,
        )
    asset.save()
    return JsonResponse({"ok": True, "id": asset.pk, "url": asset.image.url, "name": asset.display_name})


@never_cache
@xframe_options_sameorigin
@require_GET
@_platform_master_required
def platform_master_template_live_preview(request, key):
    """Preview any of the 69 registered presets on the Platform Admin host."""
    preset = next((item for item in list_layout_presets() if item.key == key), None)
    if preset is None:
        raise Http404
    platform_store = master_factory.get_or_create_platform_master_store()
    return master_factory._render_preview(
        request,
        platform_store,
        {},
        preset.label_fa,
        registered_preset={"key": preset.key, "version": preset.version},
    )
