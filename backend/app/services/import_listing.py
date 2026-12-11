import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.models.interaction import Favorite, FavoriteStatus
from app.models.listing import Listing, ListingBrochure, ListingPhoto, PriceHistory
from app.models.user import Household, User
from app.services.browser_scraper import (
    MAX_PHOTOS_PER_LISTING,
    detect_source_from_url,
    scrape_listing,
)
from app.services.duplicate_detector import (
    compute_fingerprint,
    find_duplicate,
    find_unique_photo_match_in_household,
)
from app.services.listing_urls import reusable_listing_url
from app.services.llm_extractor import ExtractedListing, extract_listing_from_page
from app.services.pdf_listing import (
    InvalidListingPdf,
    PdfExtractionError,
    extract_listing_from_pdf,
    read_listing_pdf,
)
from app.services.photo_classifier import classify_photos
from app.services.photo_cleanup import PLACEHOLDER_S3_KEY
from app.services.photo_storage import (
    compute_phash,
    download_photo,
    ensure_storage,
    get_storage,
    upload_photo,
)

logger = logging.getLogger(__name__)


class ImportError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


@dataclass
class ImportResult:
    favorite: Favorite
    listing: Listing
    created: bool
    already_favorited: bool


PhotoData = tuple[bytes, str | None, str | None]


async def _import_api_key(user: User, db: AsyncSession) -> str:
    api_key = user.openai_api_key
    if not api_key:
        result = await db.execute(
            select(User.openai_api_key)
            .where(
                User.household_id == user.household_id,
                User.openai_api_key.isnot(None),
            )
            .limit(1)
        )
        api_key = result.scalar_one_or_none()
        if api_key:
            logger.info(
                "User %d has no OpenAI key, falling back to household %d key",
                user.id,
                user.household_id,
            )
    if not api_key:
        raise ImportError(
            "No OpenAI API key available. You or a household member must set one in Settings."
        )

    return api_key


async def import_listing_from_url(
    url: str, user: User, db: AsyncSession
) -> ImportResult:
    """Import a listing from a URL directly into the user's favorites."""

    source = detect_source_from_url(url)
    if not source:
        raise ImportError(
            "Unsupported domain. Supported: seloger, pap, leboncoin, consultantsimmobilier, barnes, junot, jinka, engelvoelkers, cobalt."
        )

    api_key = await _import_api_key(user, db)

    scraped = await scrape_listing(url, source)
    if not scraped.page_text:
        raise ImportError(
            "Could not load the listing page. The site may be blocking requests.",
            status_code=502,
        )

    extracted, _, _ = await extract_listing_from_page(
        api_key, scraped.page_text, source
    )
    if not extracted or not extracted.title:
        raise ImportError(
            "Could not extract listing data from the page.", status_code=502
        )

    extracted.external_url = reusable_listing_url(url, scraped.resolved_url, source)
    for field in ("contact_phone", "agency_name", "agent_name"):
        if value := getattr(scraped, field):
            setattr(extracted, field, value)
    if scraped.source_id:
        extracted.source_id = scraped.source_id

    fingerprint = compute_fingerprint(
        source,
        extracted.city,
        extracted.district,
        extracted.sqm,
        extracted.bedrooms,
        extracted.price,
    )

    # Manual imports can proceed without photos.
    photo_data: list[tuple[bytes, str | None, str]] = []
    photo_urls = scraped.photo_urls or []
    for photo_url in photo_urls[:MAX_PHOTOS_PER_LISTING]:
        img_bytes = await download_photo(photo_url)
        if img_bytes:
            phash = compute_phash(img_bytes)
            photo_data.append((img_bytes, phash, photo_url))

    if photo_data:
        photo_data, _, _ = await classify_photos(api_key, photo_data)
    photo_phashes = [phash for _, phash, _ in photo_data if phash]

    existing = await find_duplicate(
        db,
        user.id,
        source,
        extracted.source_id,
        extracted.external_url,
        fingerprint,
        photo_phashes,
    )

    return await _save_import(
        user, db, source, extracted, fingerprint, photo_data, existing
    )


async def _find_pdf_import(
    db: AsyncSession, household_id: int, file_sha256: str
) -> Listing | None:
    attached = await db.scalar(
        select(Listing)
        .join(ListingBrochure, ListingBrochure.listing_id == Listing.id)
        .where(
            Listing.household_id == household_id,
            ListingBrochure.file_sha256 == file_sha256,
        )
        .order_by(Listing.id)
        .limit(1)
    )
    if attached is not None:
        return attached

    # PDF imports predating brochure hashes recorded the digest as their source ID.
    return await db.scalar(
        select(Listing)
        .where(
            Listing.household_id == household_id,
            Listing.source == "pdf",
            Listing.source_id == file_sha256,
        )
        .order_by(Listing.id)
        .limit(1)
    )


async def _attach_brochure(
    db: AsyncSession, listing_id: int, data: bytes, file_sha256: str
) -> None:
    row = (
        await db.execute(
            select(ListingBrochure.file_sha256).where(
                ListingBrochure.listing_id == listing_id
            )
        )
    ).one_or_none()
    if row is None:
        db.add(
            ListingBrochure(listing_id=listing_id, data=data, file_sha256=file_sha256)
        )
    elif row.file_sha256 != file_sha256:
        await db.execute(
            update(ListingBrochure)
            .where(ListingBrochure.listing_id == listing_id)
            .values(data=data, file_sha256=file_sha256)
        )


async def import_listing_from_pdf(
    data: bytes, user: User, db: AsyncSession
) -> ImportResult:
    source_id = sha256(data).hexdigest()
    household_id = user.household_id
    prepared = None
    if await _find_pdf_import(db, household_id, source_id) is None:
        api_key = await _import_api_key(user, db)
        try:
            pdf = await run_in_threadpool(read_listing_pdf, data)
        except InvalidListingPdf as exc:
            raise ImportError(str(exc), status_code=422) from exc
        try:
            extracted = await extract_listing_from_pdf(api_key, pdf)
        except PdfExtractionError as exc:
            raise ImportError(
                "Could not read listing details with OpenAI. Please try again.",
                status_code=502,
            ) from exc

        if not extracted.is_listing or not extracted.title:
            raise ImportError(
                "The PDF must contain a single residential listing for sale.",
                status_code=422,
            )
        extracted.source_id = source_id
        # PDF imports have no verified listing URL.
        extracted.external_url = None
        photo_numbers = set(extracted.keep_photo_numbers)
        photos = [
            (photo, compute_phash(photo), None)
            for number, photo in enumerate(pdf.photos, start=1)
            if number in photo_numbers
        ]
        prepared = (extracted, photos)

    # Serialize the duplicate check and write across imports in this household.
    await db.execute(
        select(Household.id).where(Household.id == household_id).with_for_update()
    )
    existing = await _find_pdf_import(db, household_id, source_id)
    if existing is None and prepared is not None:
        _, photos = prepared
        existing = await find_unique_photo_match_in_household(
            db, household_id, (phash for _, phash, _ in photos if phash)
        )
    if existing is not None:
        await _attach_brochure(db, existing.id, data, source_id)
        existing.last_seen_at = datetime.now(UTC)
        favorite, already_favorited = await _get_or_create_favorite(
            db, existing, household_id
        )
        await db.commit()
        await db.refresh(favorite)
        return ImportResult(
            favorite, existing, created=False, already_favorited=already_favorited
        )

    if prepared is None:
        raise ImportError(
            "The previous import was removed. Please try again.", status_code=409
        )
    extracted, photos = prepared
    return await _save_import(user, db, "pdf", extracted, None, photos, brochure=data)


async def _save_import(
    user: User,
    db: AsyncSession,
    source: str,
    extracted: ExtractedListing,
    fingerprint: str | None,
    photo_data: Sequence[PhotoData],
    existing: Listing | None = None,
    *,
    brochure: bytes | None = None,
) -> ImportResult:
    price_per_sqm = None
    if extracted.price and extracted.sqm and extracted.sqm > 0:
        price_per_sqm = round(extracted.price / extracted.sqm, 2)

    now = datetime.now(UTC)
    created = False

    if existing:
        listing = existing
        listing.last_seen_at = now
        # A manual import may point to a newer publication of the same property.
        listing.external_url = extracted.external_url
        if extracted.price and extracted.price != existing.price:
            db.add(PriceHistory(listing_id=existing.id, price=extracted.price))
            listing.price = extracted.price
            if listing.sqm and listing.sqm > 0:
                listing.price_per_sqm = round(extracted.price / listing.sqm, 2)
        # Backfill missing fields
        for fld in (
            "title",
            "description",
            "sqm",
            "bedrooms",
            "rooms",
            "toilets",
            "floor",
            "city",
            "district",
            "location_detail",
            "source_id",
            "contact_phone",
            "agency_name",
            "agent_name",
        ):
            new_val = getattr(extracted, fld, None)
            if new_val is not None and getattr(listing, fld, None) is None:
                setattr(listing, fld, new_val)
    else:
        listing = Listing(
            household_id=user.household_id,
            user_id=user.id,
            source=source,
            source_id=extracted.source_id,
            external_url=extracted.external_url,
            title=extracted.title,
            description=extracted.description,
            price=extracted.price,
            sqm=extracted.sqm,
            price_per_sqm=price_per_sqm,
            bedrooms=extracted.bedrooms,
            rooms=extracted.rooms,
            toilets=extracted.toilets,
            floor=extracted.floor,
            city=extracted.city,
            district=extracted.district,
            location_detail=extracted.location_detail,
            contact_phone=extracted.contact_phone,
            agency_name=extracted.agency_name,
            agent_name=extracted.agent_name,
            fingerprint=fingerprint,
        )
        db.add(listing)
        await db.flush()
        created = True

        if extracted.price:
            db.add(PriceHistory(listing_id=listing.id, price=extracted.price))

        logger.info("Created new listing %d from %s", listing.id, source)

    if brochure is not None:
        db.add(
            ListingBrochure(
                listing_id=listing.id, data=brochure, file_sha256=extracted.source_id
            )
        )

    # Replace the gallery only once fresh photos have downloaded and passed classification.
    replaced_keys: set[str] = set()
    uploaded_keys: list[str] = []
    try:
        if photo_data:
            stored_photos = list(
                (
                    await db.scalars(
                        select(ListingPhoto).where(
                            ListingPhoto.listing_id == listing.id
                        )
                    )
                ).all()
            )
            storage = get_storage()
            ensure_storage(storage)
            for i, (img_bytes, phash, original_url) in enumerate(photo_data):
                s3_key = upload_photo(storage, img_bytes)
                uploaded_keys.append(s3_key)
                db.add(
                    ListingPhoto(
                        listing_id=listing.id,
                        s3_key=s3_key,
                        original_url=original_url,
                        phash=phash,
                        position=i,
                    )
                )
            for photo in stored_photos:
                await db.delete(photo)
            logger.info(
                "Stored %d photos for imported listing %d", len(photo_data), listing.id
            )
            replaced_keys = {
                photo.s3_key
                for photo in stored_photos
                if photo.s3_key != PLACEHOLDER_S3_KEY
            }

        favorite, already_favorited = await _get_or_create_favorite(
            db, listing, user.household_id
        )
        if already_favorited:
            favorite.status = FavoriteStatus.to_contact

        await db.flush()
    except Exception:
        # No database commit has happened, so these new objects are unreferenced.
        for key in uploaded_keys:
            try:
                storage.delete(key)
            except Exception:
                logger.exception("Failed to remove photo after aborted import: %s", key)
        raise

    await db.commit()
    await db.refresh(favorite)
    await db.refresh(listing)

    # Old objects stay available until the replacement gallery is committed.
    for key in replaced_keys:
        try:
            referenced = await db.scalar(
                select(ListingPhoto.id).where(ListingPhoto.s3_key == key).limit(1)
            )
            if referenced is None:
                storage.delete(key)
        except Exception:
            logger.exception("Failed to remove replaced photo %s", key)

    return ImportResult(
        favorite=favorite,
        listing=listing,
        created=created,
        already_favorited=already_favorited,
    )


async def _get_or_create_favorite(
    db: AsyncSession, listing: Listing, household_id: int
) -> tuple[Favorite, bool]:
    fav_result = await db.execute(
        select(Favorite).where(
            Favorite.household_id == household_id,
            Favorite.listing_id == listing.id,
        )
    )
    favorite = fav_result.scalar_one_or_none()

    if favorite:
        return favorite, True

    favorite = Favorite(
        household_id=household_id,
        listing_id=listing.id,
        seller_name=listing.agency_name or listing.agent_name,
        seller_phone=listing.contact_phone,
        seller_is_agency=bool(listing.agency_name),
    )
    db.add(favorite)
    return favorite, False
