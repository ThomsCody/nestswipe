from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from app.api.auth import create_access_token
from app.models.interaction import Favorite, FavoriteStatus
from app.models.listing import Listing
from app.models.user import Household, User
from app.services.pdf_listing import PdfListing, read_listing_pdf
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
