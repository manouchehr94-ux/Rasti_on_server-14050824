from django import forms


class StoreContactForm(forms.Form):
    name = forms.CharField(label="نام", max_length=120, widget=forms.TextInput(attrs={"autocomplete": "name"}))
    email = forms.EmailField(label="ایمیل", widget=forms.EmailInput(attrs={"autocomplete": "email"}))
    body = forms.CharField(label="پیام", max_length=3000, widget=forms.Textarea(attrs={"rows": 6}))
    consent = forms.BooleanField(label="رضایت دارم فروشگاه از این اطلاعات برای پاسخ به پیام استفاده کند.")
