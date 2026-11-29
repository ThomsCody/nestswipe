import re
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from opendal.exceptions import NotFound
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_current_user
from app.config import settings
from app.database import get_db
from app.models.interaction import Favorite
from app.models.listing import Listing, ListingPhoto
from app.models.sharing import FavoriteShare
from app.models.user import User
from app.schemas.sharing import (
    PublicListingResponse,
    PublicPhotoResponse,
    SharedFavoriteResponse,
    ShareLinkResponse,
)
from app.services.photo_storage import get_storage
from app.services.public_listing import public_listing_url, public_property_text

management_router = APIRouter()
public_router = APIRouter()
CurrentUser = Annotated[User, Depends(get_current_user)]
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]


def unavailable() -> HTTPException:
    return HTTPException(status_code=404, detail="Shared listing unavailable")


async def owned_favorite(favorite_id: int, user: User, db: AsyncSession) -> Favorite:
    result = await db.execute(
        select(Favorite)
        .where(Favorite.id == favorite_id, Favorite.household_id == user.household_id)
        .with_for_update()
    )
    favorite = result.scalar_one_or_none()
    if favorite is None:
        raise HTTPException(status_code=404, detail="Favorite not found")
    return favorite


async def favorite_share(favorite_id: int, db: AsyncSession) -> FavoriteShare | None:
    return await db.scalar(
        select(FavoriteShare).where(FavoriteShare.favorite_id == favorite_id)
    )


def share_response(share: FavoriteShare | None) -> ShareLinkResponse:
    return ShareLinkResponse(
        url=f"{settings.frontend_url.rstrip('/')}/s/{share.token}" if share else None
    )


@management_router.get("/{favorite_id}/share", response_model=ShareLinkResponse)
async def get_share_link(
    favorite_id: int,
    user: CurrentUser,
    db: DatabaseSession,
):
    await owned_favorite(favorite_id, user, db)
    return share_response(await favorite_share(favorite_id, db))


@management_router.post("/{favorite_id}/share", response_model=ShareLinkResponse)
async def create_share_link(
    favorite_id: int,
    user: CurrentUser,
    db: DatabaseSession,
):
    await owned_favorite(favorite_id, user, db)
    share = await favorite_share(favorite_id, db)
    if share is None:
        share = FavoriteShare(
            favorite_id=favorite_id, token=secrets.token_urlsafe(32), created_by=user.id
        )
        db.add(share)
    await db.commit()
    return share_response(share)


@management_router.put("/{favorite_id}/share", response_model=ShareLinkResponse)
async def replace_share_link(
    favorite_id: int,
    user: CurrentUser,
    db: DatabaseSession,
):
    await owned_favorite(favorite_id, user, db)
    share = await favorite_share(favorite_id, db)
    if share is None:
        share = FavoriteShare(
            favorite_id=favorite_id, token=secrets.token_urlsafe(32), created_by=user.id
        )
        db.add(share)
    else:
        share.token = secrets.token_urlsafe(32)
        share.created_by = user.id
    await db.commit()
    return share_response(share)


@management_router.delete("/{favorite_id}/share", status_code=204)
async def revoke_share_link(
    favorite_id: int,
    user: CurrentUser,
    db: DatabaseSession,
):
    await owned_favorite(favorite_id, user, db)
    share = await favorite_share(favorite_id, db)
    if share is not None:
        await db.delete(share)
    await db.commit()
    return Response(status_code=204)


def valid_token(token: str) -> bool:
    return re.fullmatch(r"[A-Za-z0-9_-]{43}", token) is not None


@public_router.get("/{token}/favorite", response_model=SharedFavoriteResponse)
async def resolve_shared_favorite(token: str, user: CurrentUser, db: DatabaseSession):
    if not valid_token(token):
        raise unavailable()
    favorite_id = await db.scalar(
        select(Favorite.id)
        .join(FavoriteShare, FavoriteShare.favorite_id == Favorite.id)
        .where(
            FavoriteShare.token == token,
            Favorite.household_id == user.household_id,
        )
    )
    if favorite_id is None:
        raise unavailable()
    return SharedFavoriteResponse(favorite_id=favorite_id)


@public_router.get("/{token}", response_model=PublicListingResponse)
async def get_public_listing(token: str, db: DatabaseSession):
    if not valid_token(token):
        raise unavailable()
    listing = await db.scalar(
        select(Listing)
        .join(Favorite, Favorite.listing_id == Listing.id)
        .join(FavoriteShare, FavoriteShare.favorite_id == Favorite.id)
        .where(FavoriteShare.token == token)
        .options(selectinload(Listing.photos))
    )
    if listing is None:
        raise unavailable()
    return PublicListingResponse(
        source=public_property_text(listing.source) or "listing",
        title=public_property_text(listing.title) or "Property listing",
        description=public_property_text(listing.description),
        price=listing.price,
        sqm=listing.sqm,
        price_per_sqm=listing.price_per_sqm,
        bedrooms=listing.bedrooms,
        rooms=listing.rooms,
        toilets=listing.toilets,
        floor=listing.floor,
        city=public_property_text(listing.city),
        district=public_property_text(listing.district),
        external_url=public_listing_url(listing.external_url, listing.source),
        photos=[
            PublicPhotoResponse(
                id=photo.id,
                position=photo.position,
                url=f"/api/v1/public/listings/{token}/photos/{photo.id}",
            )
            for photo in sorted(listing.photos, key=lambda photo: photo.position)
        ],
    )


@public_router.get("/{token}/photos/{photo_id}")
async def get_public_photo(token: str, photo_id: int, db: DatabaseSession):
    if not valid_token(token):
        raise unavailable()
    photo = await db.scalar(
        select(ListingPhoto)
        .join(Favorite, Favorite.listing_id == ListingPhoto.listing_id)
        .join(FavoriteShare, FavoriteShare.favorite_id == Favorite.id)
        .where(FavoriteShare.token == token, ListingPhoto.id == photo_id)
    )
    if photo is None:
        raise unavailable()
    storage = get_storage().to_async_operator()
    try:
        metadata = await storage.stat(photo.s3_key)
        data = await storage.read(photo.s3_key)
    except NotFound:
        raise unavailable() from None
    content_type = metadata.content_type or "image/jpeg"
    if content_type == "image/jpg":
        content_type = "image/jpeg"
    if content_type not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
        content_type = "application/octet-stream"
    return Response(content=data, media_type=content_type)
