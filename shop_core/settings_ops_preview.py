"""Dedicated, hard-isolated Django settings for the local Windows Owner Acceptance Preview.

Security & Isolation guarantees:
- Refuses to load unless ``RASTISI_OPS_MODE=local_preview`` and ``RASTISI_OPS_PREVIEW_ROOT``
  points to an explicit directory containing the ``.rastisi-ops-preview-root`` marker file.
- Rejects any system path (``/srv``, ``/var/lib``, ``/etc``, ``/usr``, ``/opt``, ``/root``),
  rejects the repository root itself, and rejects any production database/environment leakage
  (e.g., ``DATABASE_URL`` pointing to PostgreSQL or a non-preview path).
- Uses a dedicated SQLite database, isolated media, private storage, staticfiles, in-memory
  cache, logs, and isolated synthetic ops state strictly inside ``RASTISI_OPS_PREVIEW_ROOT``.
"""

from __future__ import annotations

import os
from pathlib import Path

from shop_core.settings import *  # noqa: F401, F403

_MODE = os.environ.get("RASTISI_OPS_MODE", "").strip().lower()
if _MODE != "local_preview":
    raise RuntimeError(
        "settings_ops_preview requires RASTISI_OPS_MODE=local_preview (refusing to start)."
    )

# Fail closed if production database or production environment variables are present
_RAW_DB_URL = os.environ.get("DATABASE_URL", "").strip()
if _RAW_DB_URL:
    raise RuntimeError(
        "DATABASE_URL must be unset in local preview mode to guarantee zero production/dev DB contact."
    )
for _prod_env in ("RASTISI_BACKUP_STATE_DIR", "RASTISI_RELEASE_STATE_DIR"):
    if os.environ.get(_prod_env, "").strip():
        raise RuntimeError(
            f"{_prod_env} must not be set in local preview mode."
        )

_RAW_PREVIEW_ROOT = os.environ.get("RASTISI_OPS_PREVIEW_ROOT", "").strip()
if not _RAW_PREVIEW_ROOT:
    raise RuntimeError(
        "RASTISI_OPS_PREVIEW_ROOT must be set to a dedicated isolated preview directory."
    )

_PREVIEW_ROOT = Path(_RAW_PREVIEW_ROOT).resolve()
_REPO_ROOT = Path(BASE_DIR).resolve()  # noqa: F405

if _PREVIEW_ROOT == _REPO_ROOT:
    raise RuntimeError("RASTISI_OPS_PREVIEW_ROOT must not be the repository root.")

_FORBIDDEN_PREFIXES = ("/srv", "/var/lib", "/etc", "/usr", "/opt", "/root")
_POSIX_ROOT = _PREVIEW_ROOT.as_posix()
for _prefix in _FORBIDDEN_PREFIXES:
    if _POSIX_ROOT == _prefix or _POSIX_ROOT.startswith(_prefix + "/"):
        raise RuntimeError(f"Unsafe RASTISI_OPS_PREVIEW_ROOT rejected: {_PREVIEW_ROOT}")

_MARKER_FILE = _PREVIEW_ROOT / ".rastisi-ops-preview-root"
if not _MARKER_FILE.is_file():
    raise RuntimeError(
        f"Preview root {_PREVIEW_ROOT} is missing required marker file '.rastisi-ops-preview-root'."
    )

# Ensure isolated subdirectories exist strictly inside _PREVIEW_ROOT
for _sub in ("media", "private", "staticfiles", "logs", "ops_state"):
    (_PREVIEW_ROOT / _sub).mkdir(parents=True, exist_ok=True)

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
        "NAME": str(_PREVIEW_ROOT / "db.sqlite3"),
    }
}

# Isolated media, private storage, staticfiles, and in-memory cache
MEDIA_ROOT = str(_PREVIEW_ROOT / "media")
PRIVATE_STORAGE_ROOT = str(_PREVIEW_ROOT / "private")
STATIC_ROOT = str(_PREVIEW_ROOT / "staticfiles")

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "rastisi-ops-preview-isolated-cache",
    }
}

# Keep logging strictly console-only in preview so no host log files are touched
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
RASTISI_OPS_PREVIEW_DIR = str(_PREVIEW_ROOT / "ops_state")
RASTISI_OPS_PREVIEW_ROOT = str(_PREVIEW_ROOT)
