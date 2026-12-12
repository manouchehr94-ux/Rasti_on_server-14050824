"""Dedicated, hard-isolated Django settings for the local Windows Owner Acceptance Preview.

Security & Isolation guarantees (checked BEFORE importing base ``shop_core.settings``):
- Refuses to load unless ``RASTISI_OPS_MODE=local_preview`` and ``RASTISI_OPS_PREVIEW_ROOT``
  points to an explicit, non-symlink directory containing a regular ``.rastisi-ops-preview-root``
  marker file.
- Rejects any real external DB, cache, media, static, SMS, email, payment, DNS, or production
  state environment variables BEFORE importing base settings so no external connection or host
  path can ever be initialized.
- Verifies that every isolated child path (``db.sqlite3``, ``media``, ``private_media``,
  ``staticfiles``, ``logs``, ``ops_state``) resolves strictly inside ``RASTISI_OPS_PREVIEW_ROOT``
  and rejects any symlink/junction escape.
- Overrides the actual base settings ``MEDIA_ROOT``, ``PRIVATE_MEDIA_ROOT``, ``STATIC_ROOT``,
  ``DATABASES``, and ``CACHES`` (both ``default`` and ``ratelimit`` aliases).
"""

from __future__ import annotations

import os
from pathlib import Path

# ---------------------------------------------------------------------------
# 1. Fail-closed pre-import environment & path isolation checks
# ---------------------------------------------------------------------------
_MODE = os.environ.get("RASTISI_OPS_MODE", "").strip().lower()
if _MODE != "local_preview":
    raise RuntimeError(
        "settings_ops_preview requires RASTISI_OPS_MODE=local_preview (refusing to start)."
    )

_FORBIDDEN_PROD_ENV_VARS = (
    # External / production databases
    "DATABASE_URL",
    "PGHOST",
    "PGPORT",
    "PGDATABASE",
    "PGUSER",
    "PGPASSWORD",
    "POSTGRES_DB",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "DJANGO_DB_ENGINE",
    "DJANGO_DB_NAME",
    # External cache / Redis
    "REDIS_URL",
    "RASTISI_RATE_LIMIT_CACHE_URL",
    # External / host media & production ops state paths
    "DJANGO_MEDIA_ROOT",
    "DJANGO_PRIVATE_MEDIA_ROOT",
    "DJANGO_STATIC_ROOT",
    "RASTISI_BACKUP_STATE_DIR",
    "RASTISI_RELEASE_STATE_DIR",
    # External SMS / Email / Payment / DNS credentials
    "RASTISI_OWNER_SMS_API_KEY",
    "RASTISI_OWNER_SMS_PASSWORD",
    "RASTISI_OWNER_SMS_USERNAME",
    "DJANGO_EMAIL_HOST",
    "DJANGO_EMAIL_HOST_USER",
    "DJANGO_EMAIL_HOST_PASSWORD",
    "PAYMENT_CREDENTIAL_KEY",
    "RASTISI_EMAIL_DNS_RFC2136_KEY_SECRET",
)

for _env_key in _FORBIDDEN_PROD_ENV_VARS:
    if os.environ.get(_env_key, "").strip():
        raise RuntimeError(
            f"{_env_key} must not be set in local preview mode (refusing to import base settings)."
        )

_RAW_PREVIEW_ROOT = os.environ.get("RASTISI_OPS_PREVIEW_ROOT", "").strip()
if not _RAW_PREVIEW_ROOT:
    raise RuntimeError(
        "RASTISI_OPS_PREVIEW_ROOT must be set to a dedicated isolated preview directory."
    )

_RAW_ROOT_PATH = Path(_RAW_PREVIEW_ROOT)
if _RAW_ROOT_PATH.is_symlink():
    raise RuntimeError(f"Symlink/junction RASTISI_OPS_PREVIEW_ROOT rejected: {_RAW_ROOT_PATH}")
if not _RAW_ROOT_PATH.is_dir():
    raise RuntimeError(f"RASTISI_OPS_PREVIEW_ROOT does not exist or is not a directory: {_RAW_ROOT_PATH}")

_PREVIEW_ROOT = _RAW_ROOT_PATH.resolve(strict=True)
if str(_RAW_ROOT_PATH.absolute()) != str(_PREVIEW_ROOT) and os.path.islink(str(_RAW_ROOT_PATH)):
    raise RuntimeError(f"Symlink/junction RASTISI_OPS_PREVIEW_ROOT rejected: {_RAW_ROOT_PATH}")

_REPO_ROOT = Path(__file__).resolve().parent.parent
if _PREVIEW_ROOT == _REPO_ROOT:
    raise RuntimeError("RASTISI_OPS_PREVIEW_ROOT must not be the repository root.")

_FORBIDDEN_PREFIXES = ("/srv", "/var/lib", "/etc", "/usr", "/opt", "/root")
_POSIX_ROOT = _PREVIEW_ROOT.as_posix()
for _prefix in _FORBIDDEN_PREFIXES:
    if _POSIX_ROOT == _prefix or _POSIX_ROOT.startswith(_prefix + "/"):
        raise RuntimeError(f"Unsafe RASTISI_OPS_PREVIEW_ROOT rejected: {_PREVIEW_ROOT}")

_MARKER_FILE = _PREVIEW_ROOT / ".rastisi-ops-preview-root"
if _MARKER_FILE.is_symlink() or not _MARKER_FILE.is_file():
    raise RuntimeError(
        f"Preview root {_PREVIEW_ROOT} is missing required non-symlink marker file '.rastisi-ops-preview-root'."
    )


def _ensure_safe_child(name: str, *, is_dir: bool = True) -> Path:
    child = _PREVIEW_ROOT / name
    if child.is_symlink():
        raise RuntimeError(f"Symlink/junction child path rejected inside preview root: {child}")
    if is_dir:
        child.mkdir(parents=True, exist_ok=True)
    resolved = child.resolve()
    try:
        resolved.relative_to(_PREVIEW_ROOT)
    except ValueError as exc:
        raise RuntimeError(f"Preview child path escapes preview root: {child} -> {resolved}") from exc
    return resolved


_DB_PATH = _ensure_safe_child("db.sqlite3", is_dir=False)
_MEDIA_DIR = _ensure_safe_child("media", is_dir=True)
_PRIVATE_MEDIA_DIR = _ensure_safe_child("private_media", is_dir=True)
_STATIC_DIR = _ensure_safe_child("staticfiles", is_dir=True)
_LOGS_DIR = _ensure_safe_child("logs", is_dir=True)
_OPS_STATE_DIR = _ensure_safe_child("ops_state", is_dir=True)

# ---------------------------------------------------------------------------
# 2. Import base settings only AFTER pre-import isolation guards pass
# ---------------------------------------------------------------------------
from shop_core.settings import *  # noqa: E402, F401, F403

DEBUG = True
ALLOWED_HOSTS = [
    "platformadmins.rastisi.localhost",
    "rastisi.localhost",
    "127.0.0.1",
    "localhost",
]

# Dedicated isolated SQLite database (never touches owner's db.sqlite3 or PostgreSQL)
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": str(_DB_PATH),
    }
}

# Override ACTUAL base storage/media settings (MEDIA_ROOT, PRIVATE_MEDIA_ROOT, STATIC_ROOT)
MEDIA_ROOT = _MEDIA_DIR
PRIVATE_MEDIA_ROOT = _PRIVATE_MEDIA_DIR
STATIC_ROOT = _STATIC_DIR

# Provide BOTH isolated local cache aliases used by the app ('default' and 'ratelimit')
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "rastisi-ops-preview-default-cache",
    },
    "ratelimit": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "rastisi-ops-preview-ratelimit-cache",
    },
}
RASTISI_RATE_LIMIT_CACHE_ALIAS = "ratelimit"

# Guarantee zero outbound network/SMS/email/payment side effects in local preview
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
EMAIL_HOST = ""
EMAIL_HOST_USER = ""
EMAIL_HOST_PASSWORD = ""
RASTISI_EMAIL_PROVIDER = "fake"
RASTISI_NOTIF_EMAIL_ENABLED = False
RASTISI_OWNER_SMS_BACKEND = "console"
RASTISI_OWNER_SMS_API_KEY = ""
RASTISI_OWNER_SMS_PASSWORD = ""
RASTISI_OWNER_SMS_USERNAME = ""
PAYMENTS_SIMULATION_ENABLED = True

# Console-only logging in preview so no host log files are touched
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
}

RASTISI_OPS_MODE = "local_preview"
RASTISI_OPS_PREVIEW_DIR = str(_OPS_STATE_DIR)
RASTISI_OPS_PREVIEW_ROOT = str(_PREVIEW_ROOT)

# Silence empty-industry-registry warning strictly in isolated local ops preview
SILENCED_SYSTEM_CHECKS = list(globals().get("SILENCED_SYSTEM_CHECKS", []))
if "rastisi.W010" not in SILENCED_SYSTEM_CHECKS:
    SILENCED_SYSTEM_CHECKS.append("rastisi.W010")
