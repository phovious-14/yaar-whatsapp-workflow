from datetime import datetime

from pydantic import BaseModel, Field


class ExtractedInquiry(BaseModel):
    product_type: str | None = None
    specification: str | None = None
    material: str | None = None
    quantity: int | None = None
    unit: str | None = None
    urgency: str | None = None
    location: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    location_address: str | None = None
    language: str = "en"
    missing_fields: list[str] = Field(default_factory=list)
    clarification_question: str | None = None
    spam_score: float = 0
    duplicate_key: str | None = None
    confidence: float = 0


class InquiryRead(BaseModel):
    id: str
    short_code: str | None
    status: str
    raw_text: str
    product_type: str | None
    specification: str | None
    material: str | None
    quantity: int | None
    urgency: str | None
    location: str | None
    latitude: float | None
    longitude: float | None
    location_address: str | None
    expires_at: datetime | None

    model_config = {"from_attributes": True}
