"""PAP uses repeated filenames in distinct photo directories."""

from app.services.browser_scraper import _extract_photos_from_html

PHOTOS = [
    f"https://cdn.pap.fr/photos/pap/{index:02x}/00/{index:032x}/{filename}-p1.jpg"
    for index, filename in enumerate("08accfa083a7")
]


def test_pap_keeps_distinct_photos_with_repeated_filenames():
    html = "".join(f'<img src="{url}">' for url in PHOTOS)

    photos, labels = _extract_photos_from_html(html, "pap")

    assert photos == PHOTOS
    assert labels == {}


def test_pap_deduplicates_gallery_thumbnails_and_main_photo():
    html = f'<meta property="og:image" content="{PHOTOS[0]}">'
    html += "".join(f'<img src="{url}"><img src="{url}?w=200&h=200">' for url in PHOTOS)

    photos, _ = _extract_photos_from_html(html, "pap")

    assert photos == PHOTOS
