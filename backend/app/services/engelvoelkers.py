"""Read the property data embedded in Engel & Völkers Hub pages."""

import json
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

UUID_PATTERN = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"


def photo_id(url: str) -> str | None:
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or parsed.hostname != "property-engine.engelvoelkers.com"
        or parsed.username
        or parsed.password
    ):
        return None
    match = re.fullmatch(rf"/api/image/({UUID_PATTERN})(?:/-/[^?#]*)?/?", parsed.path)
    return match[1].lower() if match else None


def extract_listing(soup: BeautifulSoup) -> dict:
    chunks = []
    decoder = json.JSONDecoder()
    for script in soup.find_all("script"):
        text = script.string or ""
        match = re.search(r"self\.__next_f\.push\(\s*", text)
        if not match:
            continue
        try:
            entry, _ = decoder.raw_decode(text[match.end() :])
        except ValueError:
            continue
        if (
            isinstance(entry, list)
            and len(entry) == 2
            and entry[0] == 1
            and isinstance(entry[1], str)
        ):
            chunks.append(entry[1])
    flight = "".join(chunks)
    for match in re.finditer(r'"initialExpose"\s*:\s*', flight):
        try:
            expose, _ = decoder.raw_decode(flight[match.end() :])
        except ValueError:
            continue
        if isinstance(expose, dict) and isinstance(expose.get("listing"), dict):
            return expose["listing"]
    return {}


def listing_text(listing: dict) -> str:
    fields = (
        "utag",
        "listingTitleFeatures",
        "address",
        "price",
        "features",
        "numberOfBedRooms",
        "numberOfBathrooms",
        "numberOfRooms",
        "livingArea",
        "totalSurfaceArea",
        "energyProfile",
        "frenchFeatures",
    )
    details = {key: listing[key] for key in fields if key in listing}
    return json.dumps(details, ensure_ascii=False)
