"""Tiny helper shared by tests that need to drive the canonical R4 mutation route."""

import json

from django.urls import reverse


def r4_mutate(client, draft, mutation, *, base_revision=None):
    """POST one R4 mutation for ``draft`` through the real route (fresh revision unless given)."""
    draft.refresh_from_db()
    return client.post(
        reverse("dashboard:storefront-builder-r4-mutation"),
        data=json.dumps({
            "base_revision": draft.edit_revision if base_revision is None else base_revision,
            "mutation": mutation,
        }),
        content_type="application/json",
    )


def html_import_payload(payload_or_upload, **extra):
    """Attach required analyzed_package_sha256 & warnings_accepted for server-enforced import_html."""
    import hashlib
    if isinstance(payload_or_upload, dict):
        data = dict(payload_or_upload)
        upload = data["file"]
    else:
        upload = payload_or_upload
        data = {"action": "import_html", "file": upload, **extra}
    pos = upload.tell() if hasattr(upload, "tell") else 0
    if hasattr(upload, "seek"):
        upload.seek(0)
    raw = upload.read()
    if hasattr(upload, "seek"):
        upload.seek(pos)
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    data.setdefault("analyzed_package_sha256", hashlib.sha256(raw).hexdigest())
    data.setdefault("warnings_accepted", "true")
    return data
