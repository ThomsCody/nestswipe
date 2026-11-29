import json

import pytest
from app.services import browser_scraper as scraper

PHOTOS = [
    f"https://cdnihddipa.cloudimg.io/gallery/room-{i}.jpg?ci_seal=test-{i}"
    for i in range(14)
]


def listing_html(images=None, floorplans=None):
    payload = {
        "app_cldp": {
            "data": {
                "classified": {
                    "domains": {
                        "medias": {
                            "images": images
                            if images is not None
                            else [
                                {"url": url, "description": "Salon"} for url in PHOTOS
                            ],
                            "floorplans": floorplans or [],
                        }
                    },
                    "recommendations": [
                        {"url": "https://cdnihddipa.cloudimg.io/other-property.jpg"}
                    ],
                    "contactSections": {
                        "image": "https://cdnihddipa.cloudimg.io/agency.jpg"
                    },
                }
            }
        }
    }
    return (
        '<script id="__UFRN_LIFECYCLE_SERVERREQUEST__">window["data"]=JSON.parse('
        + json.dumps(json.dumps(payload))
        + ");</script>"
        + f'<img src="{PHOTOS[0]}">'
        + '<img src="https://www.seloger.com/shared/images/map/address-map.png">'
        + '<img src="https://cdnihddipa.cloudimg.io/agency.jpg">'
    )


def test_full_cloudimg_gallery_is_extracted_without_ui_or_agency_images():
    assert scraper._extract_photos_from_html(listing_html(), "seloger") == (PHOTOS, {})


def test_gallery_preserves_signed_urls_and_deduplicates_variants():
    signed = PHOTOS[0] + "&w=1200&h=900"
    photos, _ = scraper._extract_photos_from_html(
        listing_html(
            images=[
                {"url": signed},
                {"url": signed + "&quality=80"},
                {"url": PHOTOS[1]},
                None,
                {},
                {"url": 42},
            ]
        ),
        "seloger",
    )
    assert photos == [signed, PHOTOS[1]]


def test_structured_gallery_keeps_the_photo_limit_and_includes_floorplans():
    plan = "https://cdnihddipa.cloudimg.io/gallery/floorplan.jpg?ci_seal=plan"
    photos, _ = scraper._extract_photos_from_html(
        listing_html(floorplans=[{"url": plan}]), "seloger"
    )
    assert photos == [*PHOTOS, plan]
    gallery = [
        {"url": f"https://cdnihddipa.cloudimg.io/gallery/room-{i}.jpg"}
        for i in range(40)
    ]
    photos, _ = scraper._extract_photos_from_html(
        listing_html(images=gallery), "seloger"
    )
    assert len(photos) == scraper.MAX_PHOTOS_PER_LISTING


@pytest.mark.parametrize(
    "contents",
    [
        "broken",
        "JSON.parse(null)",
        'JSON.parse("null")',
        'JSON.parse("[]")',
        'JSON.parse("{}")',
    ],
)
def test_invalid_structured_data_keeps_existing_fallback(contents):
    html = (
        f'<script id="__UFRN_LIFECYCLE_SERVERREQUEST__">{contents}</script>'
        f'<img src="{PHOTOS[0]}">'
    )
    assert scraper._extract_photos_from_html(html, "seloger") == ([PHOTOS[0]], {})


def test_legacy_mms_scene_labels_still_exclude_logos_and_preapprove_rooms():
    room = "https://mms.seloger.com/photos/room.jpg"
    logo = "https://mms.seloger.com/photos/agency.jpg"
    html = (
        "<script>"
        + json.dumps(
            {
                "images": [
                    {"url": room, "classification": {"name": "LIVING_ROOM"}},
                    {"url": logo, "classification": {"name": "LOGO"}},
                ]
            }
        )
        + '</script><img src="https://example.com/other.jpg">'
    )
    assert scraper._extract_photos_from_html(html, "seloger") == (
        [room],
        {room: "LIVING_ROOM"},
    )
