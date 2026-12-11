import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup
from curl_cffi import CurlFollow
from curl_cffi.requests import AsyncSession

from app.config import settings
from app.services import engelvoelkers, listing_metrics, web_data_scraper
from app.services.listing_contact import extract_contact, normalize_phone

logger = logging.getLogger(__name__)

# Sources that require proxy to bypass bot protection
PROXY_SOURCES = {"seloger", "leboncoin"}

REQUEST_TIMEOUT = 30
MAX_PHOTOS_PER_LISTING = 30

# Minimum delay between consecutive scrape requests to a bot-protected source.
# A backlog of queued emails processed back-to-back can otherwise fire dozens
# of requests within seconds and trip anti-bot rate limiting (e.g. SeLoger's
# DataDome returning 403 on click.by.seloger.com redirect resolution).
MIN_REQUEST_INTERVAL_SECONDS = {"seloger": 5.0, "leboncoin": 5.0}
_last_request_at: dict[str, float] = {}

# Response codes that indicate bot-detection/rate-limiting rather than a
# real "page doesn't exist" — worth a short retry instead of giving up.
THROTTLE_STATUS_CODES = {403, 429}
RETRY_DELAYS_SECONDS = [5.0, 15.0]

# Tracking / UTM params to strip from final URLs
STRIP_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_content",
    "utm_term",
    "ci",
    "si",
    "pi",
    "at_medium",
    "at_campaign",
    "at_creation",
    "at_platform",
    "at_variant",
    "at_channel",
    "xtor",
    "a",
    "email",
    "md5",
}


# Patterns to exclude (logos, icons, tracking pixels, etc.)
EXCLUDE_PATTERNS = [
    "logo",
    "icon",
    "pixel",
    "tracking",
    "spacer",
    "blank",
    "badge",
    "favicon",
    "sprite",
    "arrow",
    "button",
    "banner",
    "footer",
    "header",
    "social",
    "facebook",
    "twitter",
    "instagram",
    "linkedin",
    "google",
    "apple",
    "play-store",
    "app-store",
    "avatar",
    "profile",
    "tampon",
    "contact",
    "1x1",
    "transparent",
    "emails/images",
]

# SeLoger's own site (the modern seloger.com template, not the older
# bellesdemeures.com one) runs an AWS SageMaker scene classifier on every
# photo and embeds the result in the page's hydration JSON. We reuse that
# instead of our own GPT-4o-mini vision call where we can.
#
# Only labels we've actually observed in the wild are listed here — anything
# else (including no label at all) falls back to vision classification, so
# an unrecognized label can never cause a real photo to be silently dropped
# or a bad one to be silently kept.
_SELOGER_CLASSIFICATION_RE = re.compile(
    r'classification\\?"\s*:\s*\{\\?"name\\?"\s*:\s*\\?"([A-Z_]+)\\?"'
)
SELOGER_PHOTO_ACCEPT_LABELS = {
    "LIVING_ROOM",
    "KITCHEN",
    "BEDROOM",
    "BATHROOM",
    "EXTERIOR_VIEW",
    "HALLWAY",
    "BUILDING_FACADE",
}
SELOGER_PHOTO_REJECT_LABELS = {"LOGO"}

# Warm-up URLs per source (visit homepage first to establish trust)
WARMUP_URLS = {
    "seloger": "https://www.seloger.com/",
    "pap": "https://www.pap.fr/",
    "leboncoin": "https://www.leboncoin.fr/",
}

# Referer to send when fetching a listing directly (not via an email redirect chain)
LISTING_REFERERS = {
    "seloger": "https://www.seloger.com/immobilier/achat/",
    "pap": "https://www.pap.fr/annonce/ventes-immobilieres",
    "leboncoin": "https://www.leboncoin.fr/recherche?category=9&real_estate_type=2",
}

URL_SOURCE_MAP = {
    "seloger.com": "seloger",
    "bellesdemeures.com": "seloger",
    "pap.fr": "pap",
    "consultantsimmobilier.com": "consultantsimmobilier",
    "ap.immo": "consultantsimmobilier",
    "barnes-international.com": "barnes",
    "junot.fr": "junot",
    "leboncoin.fr": "leboncoin",
    "jinka.fr": "jinka",
    "engelvoelkers.com": "engelvoelkers",
    "cobalt-immobilier.fr": "cobalt",
}


def detect_source_from_url(url: str) -> str | None:
    """Detect listing source from a URL's hostname. Returns None for unknown domains."""
    try:
        hostname = urlparse(url).hostname or ""
    except Exception:
        return None
    hostname = hostname.lower().removeprefix("www.")
    for domain, source in URL_SOURCE_MAP.items():
        if hostname == domain or hostname.endswith(f".{domain}"):
            return source
    return None


HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept-Encoding": "gzip, deflate, br",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}


PAGE_TEXT_MAX_CHARS = 30_000


@dataclass
class ScrapedListing:
    resolved_url: str | None = None
    source_id: str | None = None
    photo_urls: list[str] = field(default_factory=list)
    # Maps a photo_urls entry to a pre-approved room label when SeLoger's own
    # scene classifier already confirmed it (see SELOGER_PHOTO_ACCEPT_LABELS).
    # Absence from this dict means "no confident signal, needs vision".
    photo_labels: dict[str, str] = field(default_factory=dict)
    page_text: str | None = None
    contact_phone: str | None = None
    agency_name: str | None = None
    agent_name: str | None = None
    unavailable: bool = False


def _clean_url(url: str) -> str:
    """Strip tracking/UTM parameters from a URL."""
    parsed = urlparse(url)
    params = parse_qs(parsed.query, keep_blank_values=True)
    cleaned = {k: v for k, v in params.items() if k.lower() not in STRIP_PARAMS}
    new_query = urlencode(cleaned, doseq=True)
    return urlunparse(parsed._replace(query=new_query, fragment=""))


def _extract_source_id(url: str, source: str) -> str | None:
    """Extract the listing source ID from a resolved URL."""
    if source == "engelvoelkers":
        match = re.search(
            rf"/(?:exposee|exposes)/({engelvoelkers.UUID_PATTERN})/?$",
            urlparse(url).path,
        )
        return match[1].lower() if match else None
    if source == "seloger":
        # Current SeLoger URLs end in an alphanumeric ID (no .htm suffix).
        match = re.fullmatch(r"/annonce/[^?#]+/([A-Za-z0-9]{8,})/?", urlparse(url).path)
        if match:
            return match.group(1)
        # URL like: https://www.seloger.com/annonces/achat/.../228288697.htm
        match = re.search(r"/(\d{6,})\.htm", url)
        if match:
            return match.group(1)
        # bellesdemeures.com redirects from seloger emails
        # URL like: https://www.bellesdemeures.com/annonces/vente/tt-2-tb-1-pl-48258/256203535/
        path = urlparse(url).path
        match = re.search(r"/(\d{6,})/?$", path)
        return match.group(1) if match else None
    elif source == "pap":
        # URL like: https://www.pap.fr/annonces/-r461702551
        match = re.search(r"-r(\d+)", url)
        if match:
            return match.group(1)
        # Resolved URL like: https://www.pap.fr/annonce/vente-...-g37783
        match = re.search(r"-g(\d+)$", url.rstrip("/"))
        if match:
            return match.group(1)
        return None
    elif source in ("consultantsimmobilier", "barnes", "junot"):
        # ap.immo URL like: https://ap.immo/p/86783633?u=...&p=...
        match = re.search(r"/p/(\d+)", url)
        if match:
            return match.group(1)
        return None
    elif source == "leboncoin":
        # URL like: https://www.leboncoin.fr/vi/3173154827.htm
        # or: https://www.leboncoin.fr/ad/ventes_immobilieres/3183368834
        match = re.search(r"/(?:vi|ad/[^/]+)/(\d+)", url)
        return match.group(1) if match else None
    elif source == "cobalt":
        match = re.fullmatch(r"/vente/(?:[^/]+/)+(\d+)-[^/]+/?", urlparse(url).path)
        return match[1] if match else None
    elif source == "jinka":
        match = re.fullmatch(
            r"/ad/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/?",
            urlparse(url).path,
        )
        return match.group(1).lower() if match else None
    return None


def _jinka_photo_target(url: str) -> str | None:
    """Identify Jinka's image proxy without relying on a filename extension."""
    try:
        parsed = urlparse(url)
        target = parse_qs(parsed.query).get("url", [""])[0]
        target_url = urlparse(target)
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or parsed.hostname != "api.jinka.fr"
        or parsed.path != "/apiv2/media/imgsrv"
    ):
        return None
    if target_url.scheme in {"http", "https"} and target_url.netloc:
        return target
    return None


def _is_valid_photo(url: str, source: str) -> bool:
    """Check if a URL looks like a valid property photo."""
    if source == "engelvoelkers":
        return engelvoelkers.photo_id(url) is not None
    lower = url.lower()
    if not lower.startswith("http"):
        return False
    if source == "jinka" and _jinka_photo_target(url):
        # The downloader validates the response MIME type, image and dimensions.
        return True
    if not re.search(r"\.(jpe?g|png|webp)", lower):
        return False
    if any(p in lower for p in EXCLUDE_PATTERNS):
        return False
    return True


def _normalize_photo_url(url: str) -> str:
    """Remove size constraints from URLs to get higher resolution images."""
    # SeLoger: replace /s/crop/NNNxNNN/ or /s/width/NNN/ with high-res variant
    normalized = url
    normalized = re.sub(r"/s/crop/\d+x\d+/", "/s/width/1280/", normalized)
    normalized = re.sub(r"/s/width/\d+/", "/s/width/1280/", normalized)
    # Remove h=xxx&w=xxx query params
    normalized = re.sub(r"[&?]h=\d+", "", normalized)
    normalized = re.sub(r"[&?]w=\d+", "", normalized)
    normalized = re.sub(r"&&+", "&", normalized)
    normalized = re.sub(r"[&?]$", "", normalized)
    # Apimo: prefer -original over -medium/-big variants
    normalized = re.sub(
        r"-(?:medium|big)\.(jpe?g|png|webp)", r"-original.\1", normalized
    )
    return normalized


def _seloger_gallery_urls(soup: BeautifulSoup) -> list[str]:
    """Read the current property's gallery independently of its image CDN."""
    script = soup.find("script", id="__UFRN_LIFECYCLE_SERVERREQUEST__")
    if script is None:
        return []
    try:
        text = script.string or ""
        start = text.index("JSON.parse(") + len("JSON.parse(")
        encoded, _ = json.JSONDecoder().raw_decode(text[start:].lstrip())
        data = json.loads(encoded)
        medias = data["app_cldp"]["data"]["classified"]["domains"]["medias"]
        urls = []
        for key in ("images", "floorplans"):
            images = medias.get(key, [])
            if isinstance(images, list):
                urls.extend(
                    image["url"]
                    for image in images
                    if isinstance(image, dict) and isinstance(image.get("url"), str)
                )
        return urls
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def _extract_photos_from_html(
    html: str, source: str
) -> tuple[list[str], dict[str, str]]:
    """Extract property photo URLs (and any pre-approved room labels) from rendered listing page HTML."""
    soup = BeautifulSoup(html, "html.parser")

    # Remove recommendation / cross-sell / similar listings sections
    # so we only get photos from the current listing.
    to_remove = []
    for tag in soup.find_all(["section", "div", "aside"], class_=True):
        classes = " ".join(tag["class"]).lower()
        if any(
            kw in classes
            for kw in ("crosslink", "cross-sell", "similar", "recommend", "suggestion")
        ):
            to_remove.append(tag)
    for tag in to_remove:
        tag.decompose()

    seen_base: set[str] = set()
    photos: list[str] = []
    seloger_urls = _seloger_gallery_urls(soup) if source == "seloger" else []

    engel_listing = (
        engelvoelkers.extract_listing(soup) if source == "engelvoelkers" else {}
    )
    pictures = engel_listing.get("pictures", [])
    engel_urls = (
        [
            picture["url"]
            for picture in pictures
            if isinstance(picture, dict)
            and isinstance(picture.get("url"), str)
            and picture.get("pictureType") == "PICTURE"
        ]
        if isinstance(pictures, list)
        else []
    )

    # Jinka renders only the first five gallery images. Its listing JSON-LD
    # includes the full gallery; use that instead of agency logos and UI images.
    jinka_urls: list[str] = []
    if source == "jinka":
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or "")
            except ValueError:
                continue
            entries = data if isinstance(data, list) else [data]
            for entry in entries:
                if (
                    not isinstance(entry, dict)
                    or entry.get("@type") != "RealEstateListing"
                ):
                    continue
                images = entry.get("image", [])
                if isinstance(images, str):
                    images = [images]
                if isinstance(images, list):
                    jinka_urls.extend(
                        image for image in images if isinstance(image, str)
                    )

    # Inline JSON/JS data — the modern seloger.com template embeds its full
    # photo gallery in a script tag with double-escaped JSON (\" becomes
    # \\"), alongside SeLoger's own scene classification label for each
    # photo.  When present, this JSON is the *only* source of real gallery
    # photos on that template — every plain <img>/<source>/og:image tag on
    # the page is a UI icon or map thumbnail, not a property photo, so we
    # skip the generic scan entirely to avoid sending junk to vision.
    mms_seloger_urls: list[str] = []
    raw_labels: dict[str, str] = {}
    for script in soup.find_all("script"):
        text = script.string or ""
        if "mms.seloger" not in text:
            continue
        for m in re.finditer(
            r"https?://mms\.seloger\.com/[^\"\s\\]+\.(?:jpe?g|png|webp)[^\"\s\\]*",
            text,
        ):
            url = m.group(0)
            mms_seloger_urls.append(url)
            window = text[m.end() : m.end() + 300]
            label_match = _SELOGER_CLASSIFICATION_RE.search(window)
            if label_match:
                raw_labels[url] = label_match.group(1)

    if source == "cobalt":
        # The carousel uses protocol-relative URLs in its lazy-loaded images.
        candidate_urls = [
            urljoin("https://www.cobalt-immobilier.fr/", url)
            for image in soup.find_all("img", class_="slider-img__img")
            if (url := image.get("data-src") or image.get("src"))
        ]
    elif engel_listing:
        candidate_urls = engel_urls
    elif jinka_urls:
        candidate_urls = jinka_urls
    elif seloger_urls:
        candidate_urls = seloger_urls
    elif mms_seloger_urls:
        candidate_urls = mms_seloger_urls
    else:
        # Older templates (e.g. bellesdemeures.com) render their gallery as
        # plain HTML, so fall back to scanning generic image attributes.
        candidate_urls = []

        # img src / data-src attributes
        for img in soup.find_all("img"):
            for attr in ("src", "data-src", "data-lazy", "data-original"):
                val = img.get(attr, "")
                if val:
                    candidate_urls.append(val)
            # srcset
            srcset = img.get("srcset", "")
            for part in srcset.split(","):
                url = part.strip().split(" ")[0]
                if url:
                    candidate_urls.append(url)

        # picture > source srcset
        for source_tag in soup.find_all("source"):
            srcset = source_tag.get("srcset", "")
            for part in srcset.split(","):
                url = part.strip().split(" ")[0]
                if url:
                    candidate_urls.append(url)

        # Background images in style attributes
        for tag in soup.find_all(style=True):
            style = tag.get("style", "")
            urls = re.findall(r'url\(["\']?(https?://[^"\')\s]+)', style)
            candidate_urls.extend(urls)

        # og:image meta tags (main photo)
        for meta in soup.find_all("meta", property="og:image"):
            content = meta.get("content", "")
            if content:
                candidate_urls.insert(0, content)

    # Drop images SeLoger's own classifier already confirmed are not property
    # photos (e.g. agency logos) before they ever reach dedup/download.
    candidate_urls = [
        url
        for url in candidate_urls
        if raw_labels.get(url) not in SELOGER_PHOTO_REJECT_LABELS
    ]

    # Filter, deduplicate, normalize
    # Use the filename (last path segment) as dedup key so different sizes
    # of the same image (e.g. v.seloger.com/s/crop/48x48/.../HASH.jpg vs
    # /s/crop/933x645/.../HASH.jpg) are treated as one image. Jinka proxy URLs
    # all have the same path: identify them by their underlying image URL.
    # PAP reuses filenames across distinct photo directories, so keep its full
    # image path when identifying duplicates.
    photo_labels: dict[str, str] = {}
    for url in candidate_urls:
        if not _is_valid_photo(url, source):
            continue
        jinka_target = _jinka_photo_target(url) if source == "jinka" else None
        engel_id = engelvoelkers.photo_id(url) if source == "engelvoelkers" else None
        # Gallery URLs can be signed, including their transformation parameters.
        normalized = (
            url
            if jinka_target or engel_id or url in seloger_urls or source == "cobalt"
            else _normalize_photo_url(url)
        )
        base = normalized.split("?")[0]
        photo_id = (
            base
            if source == "pap"
            else jinka_target or engel_id or base.rsplit("/", 1)[-1]
        )
        if photo_id in seen_base:
            continue
        seen_base.add(photo_id)
        photos.append(normalized)
        label = raw_labels.get(url)
        if label in SELOGER_PHOTO_ACCEPT_LABELS:
            photo_labels[normalized] = label

    photos = photos[:MAX_PHOTOS_PER_LISTING]
    photo_labels = {url: label for url, label in photo_labels.items() if url in photos}
    return photos, photo_labels


async def _throttle(source: str) -> None:
    """Enforce a minimum gap since the last request to this source."""
    min_interval = MIN_REQUEST_INTERVAL_SECONDS.get(source)
    if not min_interval:
        return
    loop = asyncio.get_event_loop()
    last = _last_request_at.get(source)
    if last is not None:
        wait = min_interval - (loop.time() - last)
        if wait > 0:
            await asyncio.sleep(wait)
    _last_request_at[source] = loop.time()


def _extract_page_text(html: str) -> str | None:
    """Extract readable text from listing page HTML, stripping nav/scripts."""
    soup = BeautifulSoup(html, "html.parser")
    # Remove non-content elements
    for tag in soup(
        ["script", "style", "nav", "footer", "header", "noscript", "svg", "iframe"]
    ):
        tag.decompose()
    text = soup.get_text(separator="\n", strip=True)
    # Collapse multiple blank lines
    text = re.sub(r"\n{3,}", "\n\n", text)
    if not text or len(text) < 50:
        return None
    return text[:PAGE_TEXT_MAX_CHARS]


def _is_datadome_challenge(response) -> bool:
    """Do not mistake an interstitial (even one with status 200) for listing text."""
    body = response.text.lower()
    return response.headers.get("x-datadome", "").lower() == "protected" or (
        "captcha-delivery.com" in body and "please enable js" in body
    )


BROWSER_HOSTS = {
    "seloger": {
        "seloger.com",
        "www.seloger.com",
        "click.by.seloger.com",
        "bellesdemeures.com",
        "www.bellesdemeures.com",
    },
    "pap": {"pap.fr", "www.pap.fr"},
    "leboncoin": {"leboncoin.fr", "www.leboncoin.fr"},
}


def _is_challenge_html(html: str) -> bool:
    body = html.lower()
    return (
        (
            "captcha-delivery.com" in body
            and (
                "please enable js" in body
                or bool(re.search(r"<iframe[^>]+captcha-delivery\.com", body))
            )
        )
        or bool(re.search(r"<title[^>]*>\s*just a moment", body))
        or 'id="challenge-form"' in body
    )


def _is_access_challenge(response) -> bool:
    return (
        _is_datadome_challenge(response)
        or response.headers.get("cf-mitigated", "").lower() == "challenge"
        or _is_challenge_html(response.text)
    )


def _browser_listing_url(url: str, source: str, *, tracking: bool = False) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.netloc not in BROWSER_HOSTS.get(
            source, set()
        ):
            return False
        if parsed.hostname == "click.by.seloger.com":
            return tracking
        if source == "seloger":
            return bool(
                parsed.path.startswith(("/annonce/", "/annonces/"))
                or re.fullmatch(r"/\d+/detail\.htm", parsed.path)
            )
        if source == "pap":
            # PAP emails also use ID-only links such as /annonces/-r465701919.
            return bool(re.fullmatch(r"/annonces?/[^/]*-[rg]\d+/?", parsed.path))
        if source == "leboncoin":
            return bool(
                re.fullmatch(
                    r"/(?:ad/ventes_immobilieres/\d+/?|vi/\d+\.htm)", parsed.path
                )
            )
    except ValueError:
        return False
    return False


async def _scrape_seloger_browser(url: str) -> ScrapedListing | None:
    return await _scrape_browser(url, "seloger")


async def _scrape_browser(url: str, source: str) -> ScrapedListing | None:
    """One bounded rendered-page fallback, restricted to public listing URLs."""
    # Keep the deployed endpoint setting compatible while sharing the renderer.
    if not settings.seloger_browser_url or not _browser_listing_url(
        url, source, tracking=True
    ):
        return None
    parsed = urlparse(url)

    target = (
        url
        if parsed.hostname == "click.by.seloger.com"
        else urlunparse(parsed._replace(query="", fragment=""))
    )
    try:
        async with httpx.AsyncClient(timeout=80) as client:
            response = await client.post(
                settings.seloger_browser_url.rstrip("/") + "/render",
                json={"url": target},
            )
            response.raise_for_status()
        data = response.json()
        final_url = data["url"]
        if not _browser_listing_url(final_url, source):
            return None
        if data.get("unavailable") is True and data.get("http_status") in {404, 410}:
            logger.info(
                "Rendered listing unavailable: source=%s http_status=%s",
                listing_metrics.access_source(source, final_url),
                data["http_status"],
            )
            return ScrapedListing(
                resolved_url=_clean_url(final_url),
                source_id=_extract_source_id(final_url, source),
                unavailable=True,
            )
        html = data["html"]
        if _is_challenge_html(html):
            return None
        page_text = _extract_page_text(html)
        if not page_text:
            return None
        photos, labels = _extract_photos_from_html(html, source)
        contact = extract_contact(html, final_url)
        if urlparse(final_url).hostname in {
            "bellesdemeures.com",
            "www.bellesdemeures.com",
        }:
            if phone := normalize_phone(data.get("contact_phone")):
                contact["contact_phone"] = phone
        logger.info(
            "Rendered fallback succeeded: source=%s photos=%d page_text=%d chars",
            source,
            len(photos),
            len(page_text),
        )
        return ScrapedListing(
            resolved_url=_clean_url(final_url),
            source_id=_extract_source_id(final_url, source),
            photo_urls=photos,
            photo_labels=labels,
            page_text=page_text,
            **contact,
        )
    except Exception as exc:
        # Proxy exceptions may embed credentials; never log their message/traceback.
        diagnostic = {}
        if isinstance(exc, httpx.HTTPStatusError):
            try:
                detail = exc.response.json().get("detail", {})
                identifier = detail.get("diagnostic_id")
                if isinstance(identifier, str) and re.fullmatch(
                    r"[a-f0-9]{32}", identifier
                ):
                    diagnostic["diagnostic_id"] = identifier
                if detail.get("stage") in {
                    "queue",
                    "browser_start",
                    "page_open",
                    "navigation",
                    "challenge_wait",
                    "page_content",
                }:
                    diagnostic["browser_stage"] = detail["stage"]
                if detail.get("challenge") in {
                    "unknown",
                    "none",
                    "datadome_captcha",
                    "datadome_device_check",
                    "cloudflare",
                }:
                    diagnostic["challenge"] = detail["challenge"]
            except (ValueError, TypeError, AttributeError):
                diagnostic["browser_diagnostic_invalid"] = True
        logger.warning(
            "Rendered fallback failed: source=%s error_type=%s",
            source,
            type(exc).__name__,
            extra={
                "event": "browser_render_failed",
                "listing_source": listing_metrics.access_source(source, url),
                "listing_host": parsed.hostname,
                **diagnostic,
            },
        )
        return None


async def scrape_listing(
    tracking_url: str, source: str, *, purpose: str = "import"
) -> ScrapedListing:
    """Measure the final outcome once, after all applicable recovery paths."""
    metric_source = listing_metrics.access_source(source, tracking_url)
    listing_metrics.scrape_attempt(metric_source, purpose)
    try:
        result = None
        if source == "seloger" and purpose != "probe":
            result = await web_data_scraper.cached_listing(tracking_url)
        if result is None:
            result = await _scrape_listing(
                tracking_url, source, allow_paid=purpose != "probe"
            )
    except Exception:
        listing_metrics.scrape_outcome(metric_source, purpose, "failure")
        raise
    outcome = (
        "success"
        if result.page_text
        else "unavailable"
        if result.unavailable
        else "failure"
    )
    listing_metrics.scrape_outcome(metric_source, purpose, outcome)
    return result


async def _scrape_listing(
    tracking_url: str, source: str, *, allow_paid: bool = True
) -> ScrapedListing:
    """
    Fetch a listing URL using curl-impersonate (Chrome TLS fingerprint),
    follow redirects, capture the final permanent URL and scrape photos.
    """
    result = ScrapedListing()
    resolved_target = tracking_url
    fallback_needed = False
    http_status = None
    failure_reason = "empty_page"
    error_type = None

    use_proxy = source in PROXY_SOURCES and settings.proxy_url
    proxy = settings.proxy_url if use_proxy else None
    if use_proxy:
        logger.info("Using residential proxy for source=%s", source)

    try:
        async with AsyncSession(
            impersonate="chrome", proxy=proxy, allow_redirects=CurlFollow.SAFE
        ) as session:
            # A paid homepage fetch cannot execute a JavaScript challenge and
            # duplicates traffic before every listing. Fetch the listing first;
            # retain the existing browser fallback when access is blocked.
            warmup_url = WARMUP_URLS.get(source)
            if warmup_url and not use_proxy:
                try:
                    await session.get(
                        warmup_url,
                        headers=HEADERS,
                        timeout=REQUEST_TIMEOUT,
                    )
                    logger.debug("Warm-up request to %s completed", warmup_url)
                except Exception:
                    logger.debug(
                        "Warm-up request to %s failed (non-critical)", warmup_url
                    )

            # Fetch the actual listing page (follows redirects automatically)
            listing_headers = HEADERS.copy()
            if referer := LISTING_REFERERS.get(source):
                listing_headers["Referer"] = referer

            for attempt in range(len(RETRY_DELAYS_SECONDS) + 1):
                await _throttle(source)
                resp = await session.get(
                    tracking_url,
                    headers=listing_headers,
                    timeout=REQUEST_TIMEOUT,
                    allow_redirects=CurlFollow.SAFE,
                )
                # Preserve the resolved destination if a later retry has a transport error.
                http_status = resp.status_code
                resolved_target = str(resp.url)
                result.resolved_url = _clean_url(resolved_target)
                result.source_id = _extract_source_id(resolved_target, source)
                if _is_access_challenge(resp):
                    fallback_needed = True
                    failure_reason = "anti_bot_challenge"
                    break
                if resp.status_code not in THROTTLE_STATUS_CODES:
                    break
                if attempt == len(RETRY_DELAYS_SECONDS):
                    break
                delay = RETRY_DELAYS_SECONDS[attempt]
                logger.warning(
                    "Possible rate-limiting (status %d) for %s, retrying in %.0fs (attempt %d/%d)",
                    resp.status_code,
                    tracking_url,
                    delay,
                    attempt + 1,
                    len(RETRY_DELAYS_SECONDS),
                )
                await asyncio.sleep(delay)

            # Capture the final URL after all redirects
            final_url = resolved_target
            if final_url and final_url != tracking_url:
                logger.info("Resolved URL: %s -> %s", tracking_url, final_url)

            result.resolved_url = _clean_url(final_url)
            result.source_id = _extract_source_id(final_url, source)

            if resp.status_code == 200 and not _is_access_challenge(resp):
                result.photo_urls, result.photo_labels = _extract_photos_from_html(
                    resp.text, source
                )
                result.page_text = _extract_page_text(resp.text)
                if source == "engelvoelkers":
                    details = engelvoelkers.extract_listing(
                        BeautifulSoup(resp.text, "html.parser")
                    )
                    if re.fullmatch(r"W-[A-Z0-9]+", str(details.get("utag", ""))):
                        result.source_id = details["utag"]
                    if details:
                        result.page_text = (
                            engelvoelkers.listing_text(details)
                            + "\n"
                            + (result.page_text or "")
                        )[:PAGE_TEXT_MAX_CHARS]
                for key, value in extract_contact(resp.text, final_url).items():
                    setattr(result, key, value)
                logger.info(
                    "Scraped listing: url=%s source_id=%s photos=%d page_text=%d chars",
                    result.resolved_url,
                    result.source_id,
                    len(result.photo_urls),
                    len(result.page_text) if result.page_text else 0,
                )
            else:
                if not fallback_needed:
                    failure_reason = "http_error"
                logger.warning(
                    "Page load failed (status %d) for %s",
                    resp.status_code,
                    tracking_url,
                )
                logger.warning(
                    "Scrape blocked: host=%s status=%d datadome_challenge=%s",
                    urlparse(final_url).hostname,
                    resp.status_code,
                    _is_datadome_challenge(resp),
                )

    except Exception as exc:
        fallback_needed = True
        failure_reason = "request_error"
        error_type = type(exc).__name__
        logger.warning(
            "Listing request failed: source=%s error_type=%s", source, error_type
        )

    result.unavailable = (
        not result.page_text and http_status in {404, 410} and not fallback_needed
    )
    if source in BROWSER_HOSTS and not result.page_text and not result.unavailable:
        # Keep the original signed link if a failed redirect ended off-site.
        fallback_url = (
            resolved_target
            if _browser_listing_url(resolved_target, source, tracking=True)
            else tracking_url
        )
        use_web_data = source == "seloger" and allow_paid
        if (
            use_web_data
            and fallback_url != tracking_url
            and (cached := await web_data_scraper.cached_listing(fallback_url))
        ):
            return cached
        use_browser = (
            fallback_needed
            or http_status in THROTTLE_STATUS_CODES
            or http_status == 200
        )
        if use_browser and (recovered := await _scrape_browser(fallback_url, source)):
            return recovered
        if use_web_data:
            recovered = await web_data_scraper.recover_listing(
                fallback_url, cache_url=tracking_url
            )
            if recovered:
                return recovered

    # Belles Demeures resolves its displayed phone only after a browser action,
    # even when the initial HTML fetch succeeds. Keep the usable scrape if the
    # optional contact enrichment fails.
    if (
        result.page_text
        and not result.contact_phone
        and urlparse(result.resolved_url or "").hostname
        in {"bellesdemeures.com", "www.bellesdemeures.com"}
    ):
        enriched = await _scrape_browser(result.resolved_url, source)
        if enriched:
            for key in ("contact_phone", "agency_name", "agent_name"):
                if value := getattr(enriched, key):
                    setattr(result, key, value)

    if not result.page_text:
        # Recovered listings have already returned. Removals are a separate outcome.
        event = "listing_unavailable" if result.unavailable else "listing_access_failed"
        log = logger.warning if result.unavailable else logger.error
        log(
            event,
            extra={
                "event": event,
                "listing_source": listing_metrics.access_source(
                    source, result.resolved_url or tracking_url
                ),
                "listing_host": urlparse(result.resolved_url or tracking_url).hostname,
                "reason": failure_reason,
                "http_status": http_status,
                "error_type": error_type,
            },
        )

    return result
