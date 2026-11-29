from pydantic import BaseModel


class ShareLinkResponse(BaseModel):
    url: str | None


class SharedFavoriteResponse(BaseModel):
    favorite_id: int


class PublicPhotoResponse(BaseModel):
    id: int
    url: str
    position: int


class PublicListingResponse(BaseModel):
    source: str
    title: str
    description: str | None
    price: float | None
    sqm: float | None
    price_per_sqm: float | None
    bedrooms: int | None
    rooms: int | None
    toilets: int | None
    floor: int | None
    city: str | None
    district: str | None
    external_url: str | None
    photos: list[PublicPhotoResponse]
