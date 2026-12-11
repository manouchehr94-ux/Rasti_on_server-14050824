"""Canonical routes for authored R4 storefront packages."""

import re

_ROUTE_ALIASES: dict[str, str] = {
    "/home": "/",
    "/shop": "/products",
    "/product": "/product-detail",
    "/category": "/collections",
    "/collection": "/collections",
    "/brand": "/brands",
    "/register": "/login",
    "/categories": "/collections",
    "/blog": "/journal",
    "/article": "/journal-article",
    "/blog-post": "/journal-article",
}


def normalize_canonical_route(raw: str) -> tuple[str, str | None]:
    """Resolve one authored HTML path or storefront route to its canonical path."""
    text = str(raw or "").strip()
    if not text:
        return "/", "empty_route_defaulted_to_home"
    if text.startswith("//") or not re.fullmatch(r"[a-zA-Z0-9_./-]+", text):
        raise ValueError(f"invalid_route_path:{text}")
    if any(part in {".", ".."} for part in text.split("/")):
        raise ValueError(f"unsafe_route_path:{text}")
    path = "/" + "/".join(part.lower() for part in text.split("/") if part)
    path = re.sub(r"\.html?$", "", path)
    if path == "/index" or path.endswith("/index"):
        path = path.removesuffix("/index") or "/"
    if not re.fullmatch(r"/(?:[a-z0-9_-]+(?:/[a-z0-9_-]+)*)?", path):
        raise ValueError(f"invalid_route_path:{text}")
    route = _ROUTE_ALIASES.get(path, path)
    return route, f"normalized_route:{text}->{route}" if route != text else None
