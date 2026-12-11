from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_current_user
from app.database import get_db
from app.models.interaction import Favorite, SwipeAction, SwipeDirection
from app.models.listing import Listing, ListingPhoto
from app.models.user import User
from app.schemas.listing import (
    ImportResponse,
    ImportUrlRequest,
    ImportUrlResponse,
    ListingResponse,
    PhotoResponse,
    PriceHistoryItem,
    QueueResponse,
    SwipeRequest,
)
from app.services.email_processing_state import get_polling_state
from app.services.import_listing import ImportError as ImportListingError
from app.services.import_listing import (
    ImportResult,
    import_listing_from_pdf,
    import_listing_from_url,
)
from app.services.pdf_listing import MAX_PDF_BYTES

router = APIRouter()


@router.get("/poll-status")
async def poll_status(user: User = Depends(get_current_user)):
    return get_polling_state(user.household_id)


@router.get("/queue", response_model=QueueResponse)
async def get_queue(
    limit: int = Query(default=10, le=50),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # Get listing IDs the user has already swiped on
    swiped_subq = (
        select(SwipeAction.listing_id).where(SwipeAction.user_id == user.id).subquery()
    )

    # Only show listings that have at least one photo
    has_photos_subq = select(ListingPhoto.listing_id).distinct().subquery()

    # Exclude listings already in household favorites
    fav_subq = (
        select(Favorite.listing_id)
        .where(Favorite.household_id == user.household_id)
        .subquery()
    )

    # Get unseen listings for this household
    queue_filters = [
        Listing.user_id == user.id,
        Listing.id.notin_(select(swiped_subq)),
        Listing.id.notin_(select(fav_subq)),
        Listing.id.in_(select(has_photos_subq)),
    ]
    query = (
        select(Listing)
        .options(selectinload(Listing.photos), selectinload(Listing.price_history))
        .where(*queue_filters)
        .order_by(Listing.first_seen_at.desc())
        .limit(limit)
    )
    result = await db.execute(query)
    listings = result.scalars().unique().all()

    # Count remaining
    count_query = select(func.count(Listing.id)).where(*queue_filters)
    count_result = await db.execute(count_query)
    remaining = count_result.scalar() or 0

    return QueueResponse(
        listings=[
            ListingResponse(
                id=l.id,
                source=l.source,
                title=l.title,
                description=l.description,
                price=l.price,
                sqm=l.sqm,
                price_per_sqm=l.price_per_sqm,
                bedrooms=l.bedrooms,
                rooms=l.rooms,
                toilets=l.toilets,
                floor=l.floor,
                city=l.city,
                district=l.district,
                location_detail=l.location_detail,
                external_url=l.external_url,
                contact_phone=l.contact_phone,
                agency_name=l.agency_name,
                agent_name=l.agent_name,
                photos=[
                    PhotoResponse.model_validate(p)
                    for p in sorted(l.photos, key=lambda p: p.position)
                ],
                price_history=[
                    PriceHistoryItem(
                        price=ph.price, observed_at=ph.observed_at.isoformat()
                    )
                    for ph in sorted(l.price_history, key=lambda ph: ph.observed_at)
                ],
                first_seen_at=l.first_seen_at.isoformat() if l.first_seen_at else None,
                last_seen_at=l.last_seen_at.isoformat() if l.last_seen_at else None,
            )
            for l in listings
        ],
        remaining=remaining,
    )


@router.post("/import", response_model=ImportUrlResponse)
async def import_url(
    body: ImportUrlRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await import_listing_from_url(body.url, user, db)
    except ImportListingError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)

    return await _import_response(result, db)


@router.post(
    "/import-pdf",
    response_model=ImportResponse,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/pdf": {"schema": {"type": "string", "format": "binary"}}
            },
        },
    },
)
async def import_pdf(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/pdf"
    ):
        raise HTTPException(status_code=415, detail="Select a PDF file.")

    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_PDF_BYTES:
            raise HTTPException(
                status_code=413, detail="The PDF must be at most 10 MB."
            )
        data.extend(chunk)
    try:
        result = await import_listing_from_pdf(bytes(data), user, db)
    except ImportListingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return await _import_response(result, db)


async def _import_response(result: ImportResult, db: AsyncSession) -> ImportResponse:
    # Re-fetch with eager loading to avoid lazy-load in async context
    listing_result = await db.execute(
        select(Listing)
        .options(selectinload(Listing.photos), selectinload(Listing.price_history))
        .where(Listing.id == result.listing.id)
    )
    listing = listing_result.scalar_one()

    photos = sorted(listing.photos, key=lambda p: p.position)
    price_history = sorted(listing.price_history, key=lambda ph: ph.observed_at)

    return ImportResponse(
        favorite_id=result.favorite.id,
        listing=ListingResponse(
            id=listing.id,
            source=listing.source,
            title=listing.title,
            description=listing.description,
            price=listing.price,
            sqm=listing.sqm,
            price_per_sqm=listing.price_per_sqm,
            bedrooms=listing.bedrooms,
            rooms=listing.rooms,
            toilets=listing.toilets,
            floor=listing.floor,
            city=listing.city,
            district=listing.district,
            location_detail=listing.location_detail,
            external_url=listing.external_url,
            contact_phone=listing.contact_phone,
            agency_name=listing.agency_name,
            agent_name=listing.agent_name,
            photos=[PhotoResponse.model_validate(p) for p in photos],
            price_history=[
                PriceHistoryItem(price=ph.price, observed_at=ph.observed_at.isoformat())
                for ph in price_history
            ],
            first_seen_at=listing.first_seen_at.isoformat()
            if listing.first_seen_at
            else None,
            last_seen_at=listing.last_seen_at.isoformat()
            if listing.last_seen_at
            else None,
        ),
        created=result.created,
        already_favorited=result.already_favorited,
    )


@router.post("/{listing_id}/swipe")
async def swipe(
    listing_id: int,
    body: SwipeRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if body.action not in ("like", "pass"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Action must be 'like' or 'pass'",
        )

    # Verify listing belongs to user's household
    result = await db.execute(
        select(Listing).where(Listing.id == listing_id, Listing.user_id == user.id)
    )
    listing = result.scalar_one_or_none()
    if not listing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Listing not found"
        )

    # Check if already swiped
    existing = await db.execute(
        select(SwipeAction).where(
            SwipeAction.user_id == user.id, SwipeAction.listing_id == listing_id
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Already swiped"
        )

    direction = SwipeDirection.like if body.action == "like" else SwipeDirection.pass_
    db.add(SwipeAction(user_id=user.id, listing_id=listing_id, action=direction))

    # If liked, create a household favorite (if not exists)
    if body.action == "like":
        fav_result = await db.execute(
            select(Favorite).where(
                Favorite.household_id == user.household_id,
                Favorite.listing_id == listing_id,
            )
        )
        if not fav_result.scalar_one_or_none():
            db.add(
                Favorite(
                    household_id=user.household_id,
                    listing_id=listing_id,
                    seller_name=listing.agency_name or listing.agent_name,
                    seller_phone=listing.contact_phone,
                    seller_is_agency=bool(listing.agency_name),
                )
            )

    await db.commit()
    return {"status": "ok"}
