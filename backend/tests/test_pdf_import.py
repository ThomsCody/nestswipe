from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from app.api.auth import create_access_token
from app.models.interaction import Favorite, FavoriteStatus
from app.models.listing import Listing, ListingPhoto
from app.models.user import Household, User
from app.services.pdf_listing import ListingPdf, PdfListing, read_listing_pdf
from PIL import Image, ImageDraw
from sqlalchemy import select


@pytest.fixture
def brochure():
    output = BytesIO()
    photo = Image.new("RGB", (480, 320), "white")
    ImageDraw.Draw(photo).rectangle((20, 20, 300, 280), fill="orange")
    photo.save(output, format="PDF")
    return output.getvalue()


async def test_pdf_import_creates_favorite_with_gallery_and_reuses_it(
    client, auth_headers, db_session, test_user, brochure
):
    test_user.openai_api_key = "test-key"
    await db_session.commit()
    extracted = PdfListing(
        is_listing=True,
        title="Appartement familial à Passy",
        price=1244000,
        sqm=120,
        city="Paris",
        district="16e - Passy",
        rooms=5,
        bedrooms=3,
        floor=2,
        toilets=2,
        agency_name="Agence Test",
        contact_phone="01 23 45 67 89",
        external_url="https://example.com/unverified",
        keep_photo_numbers=[1, 99, 1],
    )
    completion = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=extracted.model_dump_json())
            )
        ],
        usage=None,
    )
    headers = {**auth_headers, "Content-Type": "application/pdf"}
    with (
        patch("app.services.pdf_listing.AsyncOpenAI") as openai,
        patch("app.services.import_listing.get_storage"),
        patch("app.services.import_listing.ensure_storage"),
        patch(
            "app.services.import_listing.upload_photo",
            return_value="photos/brochure.jpg",
        ) as upload,
    ):
        sdk = openai.return_value
        sdk.__aenter__ = AsyncMock(return_value=sdk)
        sdk.__aexit__ = AsyncMock(return_value=None)
        sdk.post = AsyncMock(return_value=completion)
        response = await client.post(
            "/api/v1/listings/import-pdf", content=brochure, headers=headers
        )
        assert response.status_code == 200, response.text
        imported = response.json()
        favorite = await db_session.get(Favorite, imported["favorite_id"])
        assert favorite.seller_name == "Agence Test"
        assert favorite.seller_phone == "01 23 45 67 89"
        favorite.status = FavoriteStatus.visit_planned
        await db_session.commit()

        repeated = await client.post(
            "/api/v1/listings/import-pdf", content=brochure, headers=headers
        )

    assert imported["created"] is True
    listing = imported["listing"]
    assert listing["source"] == "pdf"
    assert listing["external_url"] is None
    assert listing["price_per_sqm"] == 10366.67
    assert listing["bedrooms"] == 3
    assert listing["district"] == "16e - Passy"
    assert [photo["s3_key"] for photo in listing["photos"]] == ["photos/brochure.jpg"]
    assert [price["price"] for price in listing["price_history"]] == [1244000]
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["favorite_id"] == favorite.id
    assert repeated.json()["already_favorited"] is True
    assert repeated.json()["created"] is False
    stored_pdf = await client.get(
        f"/api/v1/favorites/{favorite.id}/brochure", headers=auth_headers
    )
    assert stored_pdf.status_code == 200
    assert stored_pdf.content == brochure
    await db_session.refresh(favorite)
    assert favorite.status == FavoriteStatus.visit_planned
    upload.assert_called_once()
    sdk.post.assert_awaited_once()
    request = sdk.post.call_args.kwargs["body"]
    assert request["store"] is False
    content = request["messages"][1]["content"]
    assert [part["type"] for part in content] == [
        "text",
        "image_url",
        "text",
        "image_url",
    ]
    assert content[2]["text"] == "Candidate image 1"


async def test_reupload_attaches_brochure_to_older_favorite(
    client, auth_headers, db_session, test_user, brochure
):
    listing = Listing(
        household_id=test_user.household_id,
        user_id=test_user.id,
        source="pdf",
        source_id=sha256(brochure).hexdigest(),
        title="Previously imported brochure",
    )
    db_session.add(listing)
    await db_session.flush()
    favorite = Favorite(
        household_id=test_user.household_id,
        listing_id=listing.id,
        status=FavoriteStatus.visit_planned,
    )
    db_session.add(favorite)
    other_household = Household(name="Other household")
    db_session.add(other_household)
    await db_session.flush()
    other_user = User(
        household_id=other_household.id,
        google_id="other-google-id",
        email="other@example.com",
        name="Other user",
    )
    db_session.add(other_user)
    await db_session.commit()

    favorite_url = f"/api/v1/favorites/{favorite.id}"
    brochure_url = f"{favorite_url}/brochure"
    detail = await client.get(favorite_url, headers=auth_headers)
    assert detail.json()["has_brochure"] is False
    assert (await client.get(brochure_url, headers=auth_headers)).status_code == 404

    with patch(
        "app.services.import_listing.extract_listing_from_pdf", new_callable=AsyncMock
    ) as extract:
        imported = await client.post(
            "/api/v1/listings/import-pdf",
            content=brochure,
            headers={**auth_headers, "Content-Type": "application/pdf"},
        )
    assert imported.status_code == 200, imported.text
    assert imported.json()["favorite_id"] == favorite.id
    extract.assert_not_awaited()

    detail = await client.get(favorite_url, headers=auth_headers)
    assert detail.json()["has_brochure"] is True
    assert detail.json()["status"] == "visit_planned"
    response = await client.get(brochure_url, headers=auth_headers)
    assert response.status_code == 200
    assert response.content == brochure
    assert response.headers["Content-Type"] == "application/pdf"
    assert response.headers["Cache-Control"] == "private, no-store"

    other_headers = {"Authorization": f"Bearer {create_access_token(other_user.id)}"}
    assert (await client.get(brochure_url, headers=other_headers)).status_code == 404
    assert (await client.get(brochure_url)).status_code == 401


async def test_not_a_listing_is_not_saved(
    client, auth_headers, db_session, test_user, brochure
):
    test_user.openai_api_key = "test-key"
    await db_session.commit()

    with patch(
        "app.services.import_listing.extract_listing_from_pdf",
        AsyncMock(return_value=PdfListing(is_listing=False)),
    ):
        response = await client.post(
            "/api/v1/listings/import-pdf",
            content=brochure,
            headers={**auth_headers, "Content-Type": "application/pdf"},
        )

    assert response.status_code == 422
    assert await db_session.scalar(select(Listing)) is None


@pytest.mark.parametrize(
    ("body", "content_type", "authenticated", "status"),
    [
        (b"%PDF-", "application/pdf", False, 401),
        (b"%PDF-", "text/plain", True, 415),
        (b"%PDF- " + b"x" * 64, "application/pdf", True, 413),
        (b"not a PDF", "application/pdf", True, 422),
        (b"%PDF-broken", "application/pdf", True, 422),
    ],
)
async def test_rejected_uploads_do_not_call_openai(
    client,
    auth_headers,
    db_session,
    test_user,
    monkeypatch,
    body,
    content_type,
    authenticated,
    status,
):
    test_user.openai_api_key = "test-key"
    await db_session.commit()
    monkeypatch.setattr("app.api.listings.MAX_PDF_BYTES", 32)
    headers = dict(auth_headers) if authenticated else {}
    headers["Content-Type"] = content_type

    with patch(
        "app.services.import_listing.extract_listing_from_pdf", new_callable=AsyncMock
    ) as extract:
        response = await client.post(
            "/api/v1/listings/import-pdf", content=body, headers=headers
        )

    assert response.status_code == status, response.text
    extract.assert_not_awaited()


def test_pdf_page_limit_applies_before_rendering(monkeypatch, brochure):
    from app.services.pdf_listing import InvalidListingPdf

    monkeypatch.setattr("app.services.pdf_listing.MAX_PDF_PAGES", 0)
    with pytest.raises(InvalidListingPdf, match="at most"):
        read_listing_pdf(brochure)


@pytest.mark.parametrize("ambiguous", [False, True])
async def test_pdf_compares_with_web_listings_in_household(
    client, auth_headers, db_session, test_user, brochure, ambiguous
):
    partner = User(
        household_id=test_user.household_id,
        google_id="partner-google-id",
        email="partner@example.com",
        name="Partner",
        openai_api_key="test-key",
    )
    db_session.add(partner)
    await db_session.flush()
    web_url = "https://www.bellesdemeures.com/annonces/vente/288916059/"
    first_seen = datetime(2026, 10, 1, tzinfo=UTC)
    old_update = datetime(2026, 10, 2, tzinfo=UTC)
    attachment_time = datetime(2026, 10, 3, tzinfo=UTC)
    reupload_time = datetime(2026, 10, 4, tzinfo=UTC)
    existing = Listing(
        household_id=partner.household_id,
        user_id=partner.id,
        source="seloger",
        source_id="288916059",
        external_url=web_url,
        title="Penthouse in Passy",
        bedrooms=4,
        first_seen_at=first_seen,
        last_seen_at=old_update,
    )
    db_session.add(existing)
    await db_session.flush()
    favorite = Favorite(
        household_id=partner.household_id,
        listing_id=existing.id,
        status=FavoriteStatus.visit_planned,
    )
    db_session.add(favorite)
    galleries = [existing]
    if ambiguous:
        second = Listing(
            household_id=partner.household_id,
            user_id=partner.id,
            source="pap",
            title="Another property with the same gallery",
        )
        db_session.add(second)
        await db_session.flush()
        galleries.append(second)

    saved_hashes = ["0000000000000000", "ffffffffffffffff", "a5a5a5a5a5a5a5a5"]
    gallery = ["photos/living.jpg", "photos/bedroom.jpg", "photos/floorplan.jpg"]
    for listing in galleries:
        for position, (key, phash) in enumerate(
            zip(gallery, saved_hashes, strict=True)
        ):
            db_session.add(
                ListingPhoto(
                    listing_id=listing.id, s3_key=key, phash=phash, position=position
                )
            )
    await db_session.commit()

    parsed = ListingPdf(pages=[], photos=[b"living room", b"bedroom", b"floor plan"])
    extraction = PdfListing(
        is_listing=True,
        title="Family apartment in Paris 16e",
        bedrooms=3,
        keep_photo_numbers=[1, 2, 3],
    )
    headers = {**auth_headers, "Content-Type": "application/pdf"}
    with (
        patch("app.services.import_listing.datetime", wraps=datetime) as clock,
        patch("app.services.import_listing.read_listing_pdf", return_value=parsed),
        patch(
            "app.services.import_listing.extract_listing_from_pdf",
            AsyncMock(return_value=extraction),
        ) as extract,
        patch(
            "app.services.import_listing.compute_phash",
            side_effect=["0000000000000003", *saved_hashes[1:]],
        ),
        patch("app.services.import_listing.get_storage"),
        patch("app.services.import_listing.ensure_storage"),
        patch(
            "app.services.import_listing.upload_photo",
            side_effect=[f"photos/pdf-{i}.jpg" for i in range(3)],
        ) as upload,
    ):
        clock.now.side_effect = [attachment_time, reupload_time]
        response = await client.post(
            "/api/v1/listings/import-pdf", content=brochure, headers=headers
        )
        assert response.status_code == 200, response.text
        repeated = await client.post(
            "/api/v1/listings/import-pdf", content=brochure, headers=headers
        )
        assert repeated.status_code == 200, repeated.text

    imported = response.json()
    assert repeated.json()["favorite_id"] == imported["favorite_id"]
    extract.assert_awaited_once()
    assert imported["created"] is ambiguous
    assert (imported["favorite_id"] != favorite.id) is ambiguous
    if ambiguous:
        assert upload.call_count == 3
    else:
        upload.assert_not_called()
        assert existing.source_id == "288916059"
        assert imported["listing"]["source"] == "seloger"
        assert imported["listing"]["external_url"] == web_url
        assert imported["listing"]["bedrooms"] == 4
        assert (
            datetime.fromisoformat(imported["listing"]["first_seen_at"]).replace(
                tzinfo=UTC
            )
            == first_seen
        )
        assert (
            datetime.fromisoformat(imported["listing"]["last_seen_at"]).replace(
                tzinfo=UTC
            )
            == attachment_time
        )
        assert (
            datetime.fromisoformat(repeated.json()["listing"]["last_seen_at"]).replace(
                tzinfo=UTC
            )
            == reupload_time
        )
        assert [photo["s3_key"] for photo in imported["listing"]["photos"]] == gallery
        assert favorite.status == FavoriteStatus.visit_planned
        assert len((await db_session.scalars(select(Listing))).all()) == 1

    favorite_url = f"/api/v1/favorites/{imported['favorite_id']}"
    detail = await client.get(favorite_url, headers=auth_headers)
    assert detail.json()["has_brochure"] is True
    pdf = await client.get(f"{favorite_url}/brochure", headers=auth_headers)
    assert pdf.status_code == 200
    assert pdf.content == brochure
