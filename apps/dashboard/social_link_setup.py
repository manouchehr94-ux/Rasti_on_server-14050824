"""Simple, tenant-scoped social link setup using the existing SocialLink model."""
from django.core import signing
from django.core.exceptions import ValidationError

from apps.content.models import SOCIAL_ICON_MAP, SocialLink

PLATFORMS = tuple((key, label) for key, label in SocialLink.Platform.choices if key != "custom")
LOCATIONS = (
    ("footer", "پایین سایت (فوتر)"),
    ("header", "بالای سایت (هدر)"),
    ("both", "بالا و پایین سایت"),
    ("hidden", "عدم نمایش"),
)
SALT = "dashboard.social-link-setup.v1"


def _location(link):
    if link is None:
        return "footer"
    if not link.is_active:
        return "hidden"
    if link.show_in_header and link.show_in_footer:
        return "both"
    if link.show_in_header:
        return "header"
    return "footer" if link.show_in_footer else "hidden"


def _snapshot(store, links):
    return [store.pk, [[link.pk, link.updated_at.isoformat()] for link in links]]


def make_revision(store, links):
    return signing.dumps(_snapshot(store, links), salt=SALT)


def revision_matches(store, links, token):
    try:
        return signing.loads(token, salt=SALT) == _snapshot(store, links)
    except (signing.BadSignature, TypeError, ValueError):
        return False


def prepare_rows(links):
    primary = {}
    extras = []
    for link in links:
        if link.platform == "custom" or link.platform in primary:
            extras.append(link)
        else:
            primary[link.platform] = link
    rows = []
    for key, label in PLATFORMS:
        link = primary.get(key)
        rows.append({
            "key": key, "label": label, "icon": SOCIAL_ICON_MAP[key],
            "link": link, "url": link.url if link else "",
            "location": _location(link),
            "has_extra": any(item.platform == key for item in extras),
        })
    return rows, extras


def validate_rows(store, rows, posted):
    """Validate ALL proposed edits before writing; omitted rows are not deletions."""
    changes = []
    for row in rows:
        key, link = row["key"], row["link"]
        url_name, location_name = f"url_{key}", f"location_{key}"
        if url_name not in posted or location_name not in posted:
            row["error"] = "اطلاعات این ردیف کامل ارسال نشده است."
            continue
        url = posted.get(url_name, "").strip()
        location = posted.get(location_name, "")
        old_url, old_location = row["url"], row["location"]
        row.update(url=url, location=location)
        if location not in dict(LOCATIONS):
            row["error"] = "محل نمایش معتبر نیست."
            continue
        if url == old_url and location == old_location:
            continue
        if not url:
            if link:
                changes.append(("delete", link))
            continue
        # Preserve existing titles, icons, ordering, and hidden location flags.
        obj = link or SocialLink(store=store, platform=key, title=row["label"])
        obj.url = url
        obj.is_active = location != "hidden"
        if location != "hidden":
            obj.show_in_header = location in ("header", "both")
            obj.show_in_footer = location in ("footer", "both")
        try:
            obj.full_clean()
        except ValidationError as exc:
            row["error"] = " ".join(exc.messages)
            continue
        changes.append(("save", obj))
    return changes
