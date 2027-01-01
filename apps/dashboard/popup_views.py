"""Merchant-owned popup campaigns; standard store membership and CSRF gates."""
from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from apps.content.models import StorefrontPopup
from apps.stores.authorization import CONTENT_MANAGE
from .decorators import staff_required, permission_required


class PopupForm(forms.ModelForm):
    selected_pages = forms.MultipleChoiceField(
        label="صفحات انتخابی", choices=StorefrontPopup.PAGE_CHOICES, required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = StorefrontPopup
        exclude = ("store",)
        widgets = {
            "body": forms.Textarea(attrs={"rows": 4, "placeholder": "یلدا مبارک!\nکد تخفیف یلدایی YALDA1405"}),
            "starts_at": forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}),
            "ends_at": forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}),
            "background": forms.TextInput(attrs={"placeholder": "#FFFFFF", "dir": "ltr"}),
            "foreground": forms.TextInput(attrs={"placeholder": "#171717", "dir": "ltr"}),
            "image": forms.ClearableFileInput(attrs={"accept": ".jpg,.jpeg,.png,.webp"}),
            "mobile_image": forms.ClearableFileInput(attrs={"accept": ".jpg,.jpeg,.png,.webp"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if not isinstance(field.widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple)):
                field.widget.attrs["class"] = "inp"
        for key in ("image", "mobile_image"):
            # Shared uploader renders a Persian picker and thumbnail. Do not
            # expose a raw storage path through Django's clearable widget.
            self.fields[key].widget = forms.FileInput(attrs={"class": "inp", "accept": ".jpg,.jpeg,.png,.webp"})
            self.fields[key].required = False
        for key in ("image", "mobile_image"):
            self.fields["remove_" + key] = forms.BooleanField(required=False, label="حذف تصویر فعلی")

    def clean(self):
        data = super().clean()
        for key in ("image", "mobile_image"):
            if data.get("remove_" + key) and key not in self.files:
                data[key] = False
        return data


@staff_required
@permission_required(CONTENT_MANAGE)
@require_http_methods(["GET"])
def popup_list(request):
    return render(request, "dashboard/popup_list.html", {
        "campaigns": StorefrontPopup.objects.filter(store=request.store),
        "active_page": "popup_campaigns",
    })


@staff_required
@permission_required(CONTENT_MANAGE)
@require_http_methods(["GET", "POST"])
def popup_form(request, pk=None):
    campaign = get_object_or_404(StorefrontPopup, store=request.store, pk=pk) if pk else StorefrontPopup(store=request.store)
    current_image_url = campaign.image.url if campaign.image else ""
    current_mobile_image_url = campaign.mobile_image.url if campaign.mobile_image else ""
    # The model form validates all advanced values, even when collapsed.
    form = PopupForm(request.POST, request.FILES, instance=campaign) if request.method == "POST" else PopupForm(instance=campaign)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "اطلاعیه ذخیره شد. برای نمایش نیازی به انتشار طراحی نیست.")
        return redirect("dashboard:popup-list")
    return render(request, "dashboard/popup_form.html", {
        "form": form, "campaign": campaign,
        "current_image_url": current_image_url, "current_mobile_image_url": current_mobile_image_url,
        "active_page": "popup_campaigns",
        "advanced_fields": [form[k] for k in ("title", "image_alt", "coupon_code", "button_label", "button_url",
                           "scope", "selected_pages", "frequency", "delay_seconds", "starts_at", "ends_at", "priority",
                           "size", "radius", "font", "background", "foreground")],
    })


@staff_required
@permission_required(CONTENT_MANAGE)
@require_POST
def popup_toggle(request, pk):
    campaign = get_object_or_404(StorefrontPopup, store=request.store, pk=pk)
    campaign.is_active = not campaign.is_active
    campaign.save(update_fields=["is_active", "updated_at"])
    return redirect("dashboard:popup-list")


@staff_required
@permission_required(CONTENT_MANAGE)
@require_POST
def popup_delete(request, pk):
    campaign = get_object_or_404(StorefrontPopup, store=request.store, pk=pk)
    campaign.delete()  # retention-first; never delete a storage object implicitly
    return redirect("dashboard:popup-list")
