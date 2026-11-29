import base64
import json
from contextlib import ExitStack
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from app.models.listing import Listing
from app.services import browser_scraper as scraper
from app.services import listing_metrics
from app.services.email_processor import (
    _build_query,
    _detect_source,
    process_emails_for_user,
)
from app.services.email_url_extractor import extract_listing_urls
from sqlalchemy import select

from tests.test_email_processor import FAKE_GMAIL_MESSAGE, _apply_all_patches

SOURCE = "engelvoelkers"
SHARE_ID = "12345678-1234-4234-8234-123456789abc"
URL = f"https://hub.engelvoelkers.com/fr/exposee/{SHARE_ID}"
IMAGE_IDS = [f"fc70c689-c43d-4ce9-bd8f-{i:012d}" for i in range(14)]
PHOTOS = [
    f"https://property-engine.engelvoelkers.com/api/image/{image}?hash=test"
    for image in IMAGE_IDS
]
DETAILS = {
    "utag": "W-04ASF5",
    "addressLine": "75116 Paris",
    "listingTitleFeatures": [
        {"title": "Appartement familial de 137 m²", "language": "FR"}
    ],
    "price": {"askingPrice": 1450000, "currency": "EUR"},
    "livingArea": 137,
    "numberOfBedRooms": 4,
    "pictures": [{"url": url, "pictureType": "PICTURE"} for url in PHOTOS],
    "exposes": [{"downloadUrl": "https://example.com/private-document-token.pdf"}],
}


def listing_html(details=DETAILS, split=False):
    flight = (
        'b:["$","component",null,'
        + json.dumps({"initialExpose": {"listing": details}})
        + "]\n"
    )
    chunks = (
        [flight[: len(flight) // 2], flight[len(flight) // 2 :]] if split else [flight]
    )
    scripts = "".join(
        f"<script>self.__next_f.push({json.dumps([1, chunk])})</script>"
        for chunk in chunks
    )
    return f'''<html><body><h1>75116 Paris</h1><p>Appartement 6 pièces, 4 chambres, 137 m², prix 1 450 000 euros.</p>{scripts}
    <img src="{PHOTOS[0]}"><img src="https://example.com/agent.jpg">
    <div class="similar-listings"><img src="{PHOTOS[-1].replace(IMAGE_IDS[-1], SHARE_ID)}"></div></body></html>'''


def test_email_discovery_and_source():
    assert "from:engelvoelkers.com" in _build_query(None)
    assert _detect_source("Agent <agent@engelvoelkers.com>") == SOURCE
    assert _detect_source("Alerts <alerts@MAIL.ENGELVOELKERS.COM>") == SOURCE
    assert SOURCE in listing_metrics.SOURCES


@pytest.mark.parametrize(
    "url", [URL, "https://www.engelvoelkers.com/fr/fr/exposes/" + SHARE_ID]
)
def test_url_detection(url):
    assert scraper.detect_source_from_url(url) == SOURCE
    assert scraper._extract_source_id(url + "?utm_source=email", SOURCE) == SHARE_ID


@pytest.mark.parametrize(
    "url",
    [
        "https://engelvoelkers.com.evil.test/fr/exposee/" + SHARE_ID,
        "https://engelvoelkers.com@evil.test/fr/exposee/" + SHARE_ID,
    ],
)
def test_unrelated_hosts_are_rejected(url):
    assert scraper.detect_source_from_url(url) is None


@pytest.mark.parametrize("split", [False, True])
def test_full_gallery_from_flight_excludes_agent_and_recommendations(split):
    assert scraper._extract_photos_from_html(listing_html(split=split), SOURCE) == (
        PHOTOS,
        {},
    )


def test_gallery_filters_invalid_entries_and_deduplicates_image_variants():
    details = {
        **DETAILS,
        "pictures": [
            None,
            {},
            {"url": PHOTOS[0], "pictureType": "PICTURE"},
            {"url": PHOTOS[0].replace("?", "/-/resize/750?"), "pictureType": "PICTURE"},
            {"url": PHOTOS[1], "pictureType": "FLOORPLAN"},
            {"url": "https://evil.test/photo.jpg", "pictureType": "PICTURE"},
        ],
    }
    assert scraper._extract_photos_from_html(listing_html(details), SOURCE) == (
        [PHOTOS[0]],
        {},
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://property-engine.engelvoelkers.com/api/image/" + IMAGE_IDS[0],
        "https://property-engine.engelvoelkers.com.evil.test/api/image/" + IMAGE_IDS[0],
        "https://property-engine.engelvoelkers.com/other/" + IMAGE_IDS[0],
        "https://property-engine.engelvoelkers.com/api/image/not-a-uuid",
        "https://[invalid/api/image/test",
    ],
)
def test_extensionless_image_exception_is_scoped(url):
    assert not scraper._is_valid_photo(url, SOURCE)


def test_malformed_flight_falls_back_to_rendered_property_images():
    html = f'<script>self.__next_f.push([1,"invalid)</script><img src="{PHOTOS[0]}"><img src="https://example.com/agent.jpg">'
    assert scraper._extract_photos_from_html(html, SOURCE) == ([PHOTOS[0]], {})


async def test_all_six_email_links_are_selected_without_llm_or_footer_links():
    urls = [
        "https://email.mail-leadhub.engelvoelkers.com/c/" + "a" * 120 + str(i)
        for i in range(6)
    ]
    cards = "".join(
        f'<a href="{url}"><img src="{PHOTOS[0]}"></a>'
        f'<a href="{url}">Afficher l\'exposé</a>'
        for url in urls
    )
    footer = '<a href="https://email.mail-leadhub.engelvoelkers.com/c/legal">Imprint</a><a href="https://email.mail-leadhub.engelvoelkers.com.evil.test/c/test">Afficher l\'exposé</a>'
    with patch("app.services.email_url_extractor.AsyncOpenAI") as llm:
        assert await extract_listing_urls("test-key", cards + footer, SOURCE) == (
            urls,
            0,
            0,
        )
    llm.assert_not_called()


async def test_direct_expose_links_are_selected_without_llm():
    html = f'<a href="{URL}">Appartement familial</a><a href="https://www.engelvoelkers.com/">Accueil</a>'
    assert await extract_listing_urls("test-key", html, SOURCE) == ([URL], 0, 0)


async def test_scrape_keeps_stable_property_identity_and_hidden_details():
    response = SimpleNamespace(
        status_code=200, url=URL + "?utm_source=email", text=listing_html(), headers={}
    )
    http = MagicMock()
    http.__aenter__ = AsyncMock(return_value=http)
    http.__aexit__ = AsyncMock(return_value=None)
    http.get = AsyncMock(return_value=response)
    with patch.object(scraper, "AsyncSession", return_value=http):
        result = await scraper.scrape_listing(URL, SOURCE)
    assert result.source_id == "W-04ASF5"
    assert result.resolved_url == URL
    assert result.photo_urls == PHOTOS
    assert "Appartement familial de 137 m²" in result.page_text
    assert "private-document-token" not in result.page_text


async def test_provider_email_is_processed_once(db_session, test_user):
    test_user.gmail_refresh_token = "test-token"
    test_user.openai_api_key = "test-key"
    await db_session.commit()
    message = deepcopy(FAKE_GMAIL_MESSAGE)
    message["payload"]["headers"][0]["value"] = "Agent <agent@engelvoelkers.com>"
    message["payload"]["body"]["data"] = base64.urlsafe_b64encode(
        b'<a href="https://hub.engelvoelkers.com/fr/exposee/test">Afficher l\'expose</a>'
    ).decode()
    with ExitStack() as stack:
        _apply_all_patches(stack)
        stack.enter_context(
            patch(
                "app.services.email_processor._gmail_get_message", return_value=message
            )
        )
        stack.enter_context(
            patch(
                "app.services.email_processor.extract_listing_urls",
                AsyncMock(return_value=([URL], 8, 2)),
            )
        )
        scrape = stack.enter_context(
            patch(
                "app.services.email_processor.scrape_listing",
                AsyncMock(
                    return_value=scraper.ScrapedListing(
                        resolved_url=URL,
                        source_id="W-04ASF5",
                        photo_urls=PHOTOS[:1],
                        page_text="Appartement familial 137 m² 1 450 000 euros",
                    )
                ),
            )
        )
        assert await process_emails_for_user(test_user, db_session) == 1
        assert await process_emails_for_user(test_user, db_session) == 0
    scrape.assert_awaited_once_with(URL, SOURCE, purpose="email")
    listing = (await db_session.execute(select(Listing))).scalar_one()
    assert listing.source == SOURCE
    assert listing.source_id == "W-04ASF5"
    assert listing.external_url == URL
