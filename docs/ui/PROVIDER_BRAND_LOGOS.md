# Payment and shipping provider logos
2027-01-01 — presentation only. No new provider, no API or activation change.

The logos are local PNG assets in `static/rastisi/provider-logos/`; the template tag
`provider_logo "payment" code` or `provider_logo "shipping" slug` accepts only the
explicit identifiers in `apps/core/templatetags/provider_logos.py`. It returns no
logo for unknown or generic methods (including demo-only legacy zarin/payping).
The existing visible labels remain the accessible names; the accompanying images
are decorative. Merchant-defined footer logo uploads are not overwritten.

| Code | Source | Treatment |
|---|---|---|
| zibal | https://zibal.ir/_next/static/media/logo-zibal.a6e7a0b1.svg | Official site logo, rasterized |
| zarinpal | https://www.zarinpal.com/icons/apple-touch-icon.png | Official site icon |
| pasargad | https://github.com/snapp-store/iranian-banks-react-icons/blob/e3c68fceb51620ed817568aa78210a4a5e17c31b/optimized/pasargad%20pep-color.svg | PEP mark; public MIT collection, official site refused access |
| saman | https://www.sep.ir/uploads/1/2022/Sep/06/SEP-NEW-LOGO-104x65.png | Official SEP logo |
| parsian | https://top.ir/_ipx/_/img/site/tejarat.svg | Official TOP site, PEC corporate mark (not Tejarat Bank) |
| mellat | https://www.webpouya.com/images/Receive-the-Mellat-payment-portal.jpg | Behpardakht mark cropped from provider tutorial artwork; official site unavailable |
| sadad | https://github.com/snapp-store/iranian-banks-react-icons/blob/e3c68fceb51620ed817568aa78210a4a5e17c31b/optimized/sadad-color.svg | SADAD mark; public MIT collection, official site unavailable |
| tejarat | https://github.com/snapp-store/iranian-banks-react-icons/blob/e3c68fceb51620ed817568aa78210a4a5e17c31b/optimized/tejarat-color.svg | Bank Tejarat display mark, not a technical PSP identity claim |
| snappay | https://snapppay.ir/wp-content/uploads/2025/10/snapppay-logo.svg | Official logo |
| torobpay | https://torobpay.com/apple-touch-icon-180x180.png | Official site icon |
| post | https://posttracking.org/carriers/iran-post/ (image https://static.posttracking.org/images/carriers/iran-post.png) | Search-returned image of National Post mark, official site unavailable; removed outer blank margin |
| tipax | https://tipaxco.com/UI/Styles/Default/images/logo.svg | Official white logo on the site's green #00784a background |
| chapar | https://www.chaparnet.com/images/logo.svg | Official logo |
| mahex | https://mahex.com/images/mahexlogo.svg | Official logo |
| snappbox | https://snapp-box.com/images/snappbox-logo.svg | Official logo |
| alopeyk | https://alopeyk.com/icon.ico?d0d79b21e8ba9b34 | Official favicon, largest 48px frame |

Files are rasterized/size-bounded for safe local display (maximum 240px each
dimension), without recreating or recoloring the logos. For the three MIT
collection files the license is retained in `PROVIDER_LOGOS_MIT_LICENSE.txt`.
The marks belong to their respective owners; inclusion identifies the provider,
not an endorsement nor permission to use a payment integration in production.
The third-party assets should be replaced with a current brand-kit version if the
owner supplies one or a primary source becomes accessible.

**Surfaces:** store finance accordion (including HTMX responses), shipping setup
and advanced list, combined settings summary, platform admin gateway cards,
standard checkout, live composition checkout, and platform purchase checkout for subscriptions/SMS. No changes to R4 editor,
availability logic, credentials, pricing, carrier rates, tax, or database schema.
The user can still choose whether to place marketing/payment logos in their
storefront footer using its existing manual configuration.
