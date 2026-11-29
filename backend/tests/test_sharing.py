from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest
from app.api.auth import create_access_token
from app.models.interaction import Comment, Favorite
from app.models.listing import Listing, ListingPhoto
from app.models.user import Household, User
from app.services.public_listing import public_listing_url


@pytest.fixture
async def favorite(db_session, sample_listing, test_user):
    item = Favorite(
        household_id=test_user.household_id,
        listing_id=sample_listing.id,
        visit_date=datetime(2026, 12, 1, tzinfo=UTC),
        location="Private meeting place",
        seller_name="Private contact",
        seller_phone="06 12 34 56 78",
        owner_id=test_user.id,
        offer_price=450000,
        renovation_budget=35000,
    )
    db_session.add(item)
    await db_session.flush()
    db_session.add(
        Comment(favorite_id=item.id, user_id=test_user.id, body="Private note")
    )
    await db_session.commit()
    return item


async def shared_url(client, auth_headers, favorite):
    response = await client.post(
        f"/api/v1/favorites/{favorite.id}/share", headers=auth_headers
    )
    assert response.status_code == 200
    return f"/api/v1/public/listings/{urlsplit(response.json()['url']).path.rsplit('/', 1)[1]}"


async def test_share_is_explicit_stable_and_public_response_is_allowlisted(
    client, auth_headers, favorite, sample_listing, db_session
):
    management = f"/api/v1/favorites/{favorite.id}/share"
    assert (await client.get(management, headers=auth_headers)).json() == {"url": None}
    sample_listing.external_url = (
        "https://www.seloger.com/annonces/achat/123456.htm?utm_source=private#contact"
    )
    sample_listing.description = "Bright apartment with a balcony."
    sample_listing.contact_phone = "01 23 45 67 89"
    sample_listing.location_detail = "Private additional location"
    sample_listing.agent_name = "Agent contact"
    await db_session.commit()
    public = await shared_url(client, auth_headers, favorite)
    stable = (await client.post(management, headers=auth_headers)).json()["url"]
    assert stable.endswith(public.rsplit("/", 1)[1])
    assert (await client.get(management, headers=auth_headers)).json() == {
        "url": stable
    }
    response = await client.get(public)
    assert response.status_code == 200
    data = response.json()
    assert set(data) == {
        "source",
        "title",
        "description",
        "price",
        "sqm",
        "price_per_sqm",
        "bedrooms",
        "rooms",
        "toilets",
        "floor",
        "city",
        "district",
        "external_url",
        "photos",
    }
    assert data["title"] == "Test Apartment"
    assert data["external_url"] == "https://www.seloger.com/annonces/achat/123456.htm"
    assert data["description"] == "Bright apartment with a balcony."
    assert set(data["photos"][0]) == {"id", "url", "position"}
    assert data["photos"][0]["url"].startswith(public + "/photos/")
    assert "Private" not in response.text
    assert "photos/test.jpg" not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"


async def test_rotating_revoking_and_removing_favorite_invalidate_links(
    client, auth_headers, favorite, db_session
):
    management = f"/api/v1/favorites/{favorite.id}/share"
    first = await shared_url(client, auth_headers, favorite)
    replaced = await client.put(management, headers=auth_headers)
    assert replaced.status_code == 200
    second = "/api/v1/public/listings/" + replaced.json()["url"].rsplit("/", 1)[1]
    assert second != first
    assert (await client.get(first)).status_code == 404
    assert (await client.get(second)).status_code == 200
    assert (await client.delete(management, headers=auth_headers)).status_code == 204
    assert (await client.delete(management, headers=auth_headers)).status_code == 204
    assert (await client.get(second)).status_code == 404
    third = await shared_url(client, auth_headers, favorite)
    assert third not in {first, second}
    listing_id, household_id = favorite.listing_id, favorite.household_id
    deleted = await client.delete(
        f"/api/v1/favorites/{favorite.id}", headers=auth_headers
    )
    assert deleted.status_code == 200
    assert (await client.get(third)).status_code == 404
    recreated = Favorite(listing_id=listing_id, household_id=household_id)
    db_session.add(recreated)
    await db_session.commit()
    assert (await client.get(third)).status_code == 404
    assert (
        await client.get(
            f"/api/v1/favorites/{recreated.id}/share", headers=auth_headers
        )
    ).json() == {"url": None}


@pytest.mark.parametrize("method", ["get", "post", "put", "delete"])
async def test_share_management_requires_own_household(
    client, auth_headers, favorite, db_session, method
):
    await shared_url(client, auth_headers, favorite)
    household = Household(name="Other household")
    db_session.add(household)
    await db_session.flush()
    other = User(
        google_id="other",
        email="other@example.com",
        name="Other",
        household_id=household.id,
    )
    db_session.add(other)
    await db_session.commit()
    url = f"/api/v1/favorites/{favorite.id}/share"
    response = await getattr(client, method)(
        url, headers={"Authorization": f"Bearer {create_access_token(other.id)}"}
    )
    assert response.status_code == 404
    assert (await getattr(client, method)(url)).status_code in {401, 403}


async def test_share_token_cannot_authenticate_private_endpoints(
    client, auth_headers, favorite
):
    public = await shared_url(client, auth_headers, favorite)
    token = public.rsplit("/", 1)[1]
    response = await client.get(
        f"/api/v1/favorites/{favorite.id}", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 401
    response = await client.get(f"/api/v1/photos/photos/test.jpg?token={token}")
    assert response.status_code == 403


async def test_shared_link_resolves_to_editable_favorite_for_household_member(
    client, auth_headers, favorite, db_session, test_user
):
    member = User(
        google_id="member",
        email="member@example.com",
        name="Member",
        household_id=test_user.household_id,
    )
    db_session.add(member)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(member.id)}"}
    public = await shared_url(client, auth_headers, favorite)
    response = await client.get(public + "/favorite", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"favorite_id": favorite.id}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    normal = f"/api/v1/favorites/{response.json()['favorite_id']}"
    detail = await client.get(normal, headers=headers)
    assert detail.status_code == 200
    assert detail.json()["comments"][0]["body"] == "Private note"
    comment = await client.post(
        normal + "/comments", json={"body": "Let's visit!"}, headers=headers
    )
    assert comment.status_code == 200
    assert comment.json()["user_name"] == "Member"
    # The public response remains allowlisted, even for an authenticated member.
    assert "comments" not in (await client.get(public, headers=headers)).json()
    await client.delete(f"/api/v1/favorites/{favorite.id}/share", headers=auth_headers)
    assert (await client.get(public + "/favorite", headers=headers)).status_code == 404


async def test_shared_favorite_resolution_requires_household_membership(
    client, auth_headers, favorite, db_session
):
    public = await shared_url(client, auth_headers, favorite)
    household = Household(name="Other household")
    db_session.add(household)
    await db_session.flush()
    other = User(
        google_id="other",
        email="other@example.com",
        name="Other",
        household_id=household.id,
    )
    db_session.add(other)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(other.id)}"}
    denied = await client.get(public + "/favorite", headers=headers)
    invalid = await client.get(
        "/api/v1/public/listings/" + "x" * 43 + "/favorite", headers=headers
    )
    malformed = await client.get(
        "/api/v1/public/listings/invalid/favorite", headers=auth_headers
    )
    assert denied.status_code == invalid.status_code == malformed.status_code == 404
    assert denied.json() == invalid.json() == malformed.json()
    assert (await client.get(public + "/favorite")).status_code in {401, 403}
    share_token = public.rsplit("/", 1)[1]
    assert (
        await client.get(
            public + "/favorite", headers={"Authorization": f"Bearer {share_token}"}
        )
    ).status_code == 401
    assert (await client.get(public, headers=headers)).status_code == 200


@pytest.mark.parametrize("stored_type", ["image/jpeg", "image/jpg"])
async def test_photo_access_is_scoped_to_shared_listing_and_revocation(
    client, auth_headers, favorite, db_session, test_user, monkeypatch, stored_type
):
    from app.api import sharing

    public = await shared_url(client, auth_headers, favorite)
    own = (await client.get(public)).json()["photos"][0]["url"]
    other_listing = Listing(
        household_id=test_user.household_id,
        user_id=test_user.id,
        source="pap",
        title="Unshared",
    )
    db_session.add(other_listing)
    await db_session.flush()
    other_photo = ListingPhoto(
        listing_id=other_listing.id, s3_key="private.jpg", position=0
    )
    db_session.add(other_photo)
    await db_session.commit()
    storage = SimpleNamespace(
        read=AsyncMock(return_value=b"jpeg"),
        stat=AsyncMock(return_value=SimpleNamespace(content_type=stored_type)),
    )
    monkeypatch.setattr(
        sharing,
        "get_storage",
        lambda: SimpleNamespace(to_async_operator=lambda: storage),
    )
    response = await client.get(own)
    assert response.status_code == 200
    assert response.content == b"jpeg"
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "no-store"
    assert (await client.get(public + f"/photos/{other_photo.id}")).status_code == 404
    assert storage.read.await_count == 1
    await client.delete(f"/api/v1/favorites/{favorite.id}/share", headers=auth_headers)
    assert (await client.get(own)).status_code == 404
    assert storage.read.await_count == 1


async def test_invalid_and_revoked_links_have_same_response(
    client, auth_headers, favorite
):
    public = await shared_url(client, auth_headers, favorite)
    await client.delete(f"/api/v1/favorites/{favorite.id}/share", headers=auth_headers)
    revoked = await client.get(public)
    invalid = await client.get("/api/v1/public/listings/" + "x" * 43)
    assert revoked.status_code == invalid.status_code == 404
    assert revoked.json() == invalid.json()


async def test_household_member_can_manage_link_and_listing_updates_are_live(
    client, auth_headers, favorite, sample_listing, db_session, test_user
):
    member = User(
        google_id="member",
        email="member@example.com",
        name="Member",
        household_id=test_user.household_id,
    )
    db_session.add(member)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(member.id)}"}
    public = await shared_url(client, headers, favorite)
    sample_listing.price = 480000
    await db_session.commit()
    assert (await client.get(public)).json()["price"] == 480000
    assert (
        (
            await client.get(
                f"/api/v1/favorites/{favorite.id}/share", headers=auth_headers
            )
        )
        .json()["url"]
        .endswith(public.rsplit("/", 1)[1])
    )
    assert (
        await client.delete(f"/api/v1/favorites/{favorite.id}/share", headers=headers)
    ).status_code == 204
    assert (await client.get(public)).status_code == 404


@pytest.mark.parametrize(
    "source,url,expected",
    [
        (
            "pap",
            "https://www.pap.fr/annonces/-r462402727?a=private&email=private%40example.com",
            "https://www.pap.fr/annonces/-r462402727",
        ),
        (
            "pap",
            "https://www.pap.fr/annonces/appartement-paris-r464700536#private",
            "https://www.pap.fr/annonces/appartement-paris-r464700536",
        ),
        (
            "bellesdemeures",
            "https://www.bellesdemeures.com/annonces/vente/tt-2-tb-1-pl-48259/281994839/?tracking=private",
            "https://www.bellesdemeures.com/annonces/vente/tt-2-tb-1-pl-48259/281994839/",
        ),
        (
            "seloger",
            "https://www.bellesdemeures.com/annonces/vente/282384907/?tracking=private",
            "https://www.bellesdemeures.com/annonces/vente/282384907/",
        ),
        (
            "leboncoin",
            "https://www.leboncoin.fr/ad/ventes_immobilieres/3183368834?token=private",
            "https://www.leboncoin.fr/ad/ventes_immobilieres/3183368834",
        ),
        (
            "seloger",
            "https://www.seloger.com/annonce/achat/paris/26GX2GLYEDPN?email=private",
            "https://www.seloger.com/annonce/achat/paris/26GX2GLYEDPN",
        ),
        ("pap", "https://www.pap.fr/annonces/%74oken-r123", None),
        ("pap", "https://www.pap.fr:1234/annonces/test-r123", None),
        ("pap", "https://www.seloger.com/annonces/achat/123.htm", None),
    ],
)
def test_public_listing_urls_only_include_vetted_canonical_paths(source, url, expected):
    assert public_listing_url(url, source) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://ap.immo/p/123?u=private&p=secret",
        "https://r.info.junot.fr/tr/cl/private-email-token",
        "https://www.seloger.com/redirect/private-token",
        "https://www.seloger.com.evil.test/annonces/achat/123.htm",
        "https://private:secret@www.seloger.com/annonces/achat/123.htm",
        "javascript:alert(1)",
    ],
)
async def test_public_response_omits_unsafe_external_urls(
    client, auth_headers, favorite, sample_listing, db_session, url
):
    sample_listing.external_url = url
    await db_session.commit()
    public = await shared_url(client, auth_headers, favorite)
    assert (await client.get(public)).json()["external_url"] is None


@pytest.mark.parametrize(
    "description",
    [
        "Bonjour Thomas, voici votre sélection personnalisée.",
        "Write to private@example.com for details.",
        "Contactez le 06 12 34 56 78.",
        "See https://ap.immo/p/123?u=private&p=secret",
        '<a href="https://private.example/token">Apartment</a>',
    ],
)
async def test_public_response_suppresses_personalized_description(
    client, auth_headers, favorite, sample_listing, db_session, description
):
    sample_listing.description = description
    await db_session.commit()
    public = await shared_url(client, auth_headers, favorite)
    assert (await client.get(public)).json()["description"] is None
