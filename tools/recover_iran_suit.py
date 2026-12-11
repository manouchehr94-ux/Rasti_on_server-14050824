"""Repair the original Iran Suit authoring ZIP and preserve its canonical inventory."""
import argparse
from hashlib import sha256
import re
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from bs4 import BeautifulSoup

ORIGINAL_SHA256 = "4ace3ffeda18e43c000392449730a6f01b7695ed21b0e7f82e35624e53280e46"


def recover(source, destination):
    with open(source, "rb") as stream:
        if sha256(stream.read()).hexdigest() != ORIGINAL_SHA256:
            raise ValueError("Iran Suit reference package checksum mismatch")
    with ZipFile(source) as original, ZipFile(destination, "w") as corrected:
        for name in sorted(original.namelist()):
            if name.endswith("/index.html") and name != "index.html":
                continue
            data = original.read(name)
            if name == "contact.html":
                html = BeautifulSoup(data.decode("utf-8"), "html.parser")
                # Keep the section, heading, form and contact details. The
                # inner wrapper duplicates the section's layout container.
                wrapper = html.select_one("main .section-block > .container")
                wrapper.unwrap()
                data = str(html).encode("utf-8")
            elif name == "index.html":
                # The four explicitly authored cards must be children of a
                # native layout group. Catalog Grid is a runtime leaf.
                html = data.decode("utf-8")
                html = html.replace(
                    'class="products-grid" data-r4-element="catalog_grid"',
                    'class="products-grid" data-r4-element="group"',
                )
                page = BeautifulSoup(html, "html.parser")
                for card in page.select(".products-grid article[data-product-slot]"):
                    card.select_one(".product-body").unwrap()
                    badge = card.select_one(".product-media .product-badge")
                    if badge:
                        card.select_one(".product-media").insert_after(badge.extract())
                data = str(page).encode("utf-8")
            elif name == "assets/style.css":
                css = data.decode("utf-8")
                css = re.sub(r"(?m)^\*\s*\{", "html, body, h1, h2, h3, p, ul, ol, figure {", css)
                css = re.sub(r"(?m)^  margin-(left|right): auto;\n", "", css)
                css = re.sub(r"(?m)^  border-top-(width|style|color): [^;]+;\n", "", css)
                css = css.replace("border-radius: 999px;", "border-radius: 256px;")
                css += "\n/* Keep the contact controls inside the mobile column. */\n* { box-sizing: border-box; }\n"
                css = css.replace("  width: 100%;\n  padding-left: 32px;", "  padding-left: 32px;")
                data = css.encode("utf-8")
            corrected.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("destination")
    args = parser.parse_args()
    recover(args.source, args.destination)
