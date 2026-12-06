"""Reuse deterministic WebP fixture bytes while still writing each store's media."""

from collections import OrderedDict
from hashlib import sha256
from unittest.mock import patch

from apps.catalog.services import product_image_service

_encode = product_image_service._encode
_prepared = OrderedDict()
_MAX_PREPARED_IMAGES = 384


def _prepared_encode(image, fmt):
    if fmt != "WEBP" or image.mode not in {"RGB", "RGBA"}:
        return _encode(image, fmt)

    key = (image.mode, image.size, sha256(image.tobytes()).digest())
    if key not in _prepared:
        _prepared[key] = _encode(image, fmt)
        if len(_prepared) > _MAX_PREPARED_IMAGES:
            _prepared.popitem(last=False)
    _prepared.move_to_end(key)
    return _prepared[key]


def reuse_prepared_demo_media():
    """Only opt in around fixture setup in downstream integration tests."""
    return patch.object(product_image_service, "_encode", _prepared_encode)
